"""Start and stop resources according to their `Schedule` tag.

Runs inside an SSM Automation `aws:executeScript` step. SSM substitutes
double-brace expressions in documents, so this file must not contain any.
"""

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TAG = "Schedule"
OVERRIDE_TAG = "ScheduleOverride"
STATE_PREFIX = "/lodge104/scheduler"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
ALIASES = {"weekdays": DAYS[:5], "weekends": DAYS[5:], "daily": DAYS}
ACTIVE_REFRESHES = {"Pending", "InProgress", "Cancelling", "RollbackInProgress", "Baking"}
PROD = re.compile(r"(^|[-_.:])prod($|[-_.:])", re.IGNORECASE)


# -----------------------------------------------------------------------------
# Schedule tags
# -----------------------------------------------------------------------------

def _parse_days(text):
    days = set()
    for part in text.split("."):
        if part in ALIASES:
            days.update(DAYS.index(d) for d in ALIASES[part])
            continue
        first, dash, last = part.partition("-")
        if first not in DAYS or (dash and last not in DAYS):
            raise ValueError(f"unknown day '{part}'")
        start = DAYS.index(first)
        end = DAYS.index(last) if dash else start
        days.update((start + i) % 7 for i in range((end - start) % 7 + 1))
    return days


def _parse_time(text, is_end):
    match = re.fullmatch(r"([01]\d|2[0-4])(00|30)", text)
    minutes = int(match[1]) * 60 + int(match[2]) if match else None
    if minutes is None or minutes > (1440 if is_end else 1410):
        raise ValueError(f"bad time '{text}' (HHMM on :00 or :30)")
    return minutes


def parse_schedule(value):
    """Return a list of (weekdays, start_minute, end_minute) windows."""
    value = value.strip().lower()
    if value == "always":
        return [(set(range(7)), 0, 1440)]
    if value == "never":
        return []
    windows = []
    for window in value.split("+"):
        days, colon, hours = window.partition(":")
        start, end = 0, 1440
        if colon:
            first, _, last = hours.partition("-")
            start, end = _parse_time(first, False), _parse_time(last, True)
            if start == end:
                raise ValueError(f"empty window '{window}'")
        windows.append((_parse_days(days), start, end))
    return windows


def in_schedule(windows, now):
    minute = now.hour * 60 + now.minute
    today = now.weekday()
    for days, start, end in windows:
        if start < end:
            if today in days and start <= minute < end:
                return True
        # Crosses midnight: the listed day is the one the window opens on.
        elif (today in days and minute >= start) or ((today - 1) % 7 in days and minute < end):
            return True
    return False


def desired_on(tags, now):
    """Whether a resource should be running at `now` (an aware datetime)."""
    windows = parse_schedule(tags[TAG])
    override = tags.get(OVERRIDE_TAG, "").strip().lower()
    if override:
        mode, colon, until = override.partition(":")
        if mode not in ("on", "off"):
            raise ValueError(f"bad {OVERRIDE_TAG} '{override}'")
        if colon:
            expires = datetime.strptime(until.upper(), "%Y-%m-%dT%H%M").replace(tzinfo=now.tzinfo)
        if not colon or now < expires:
            return mode == "on"
    return in_schedule(windows, now)


# -----------------------------------------------------------------------------
# AWS resources
# -----------------------------------------------------------------------------

def _tags(items):
    return {t["Key"]: t["Value"] for t in items or []}


def _pages(client, operation, key, **kwargs):
    for page in client.get_paginator(operation).paginate(**kwargs):
        yield from page[key]


class Scheduler:
    def __init__(self, client, now, dry_run=False):
        self.now = now
        self.dry_run = dry_run
        self.asg = client("autoscaling")
        self.eks = client("eks")
        self.ec2 = client("ec2")
        self.cloudwatch = client("cloudwatch")
        self.tagging = client("resourcegroupstaggingapi")
        self.ssm = client("ssm")
        self.actions = []
        self.errors = []

    def run(self):
        # Alarms go first so they are muted before anything scales down.
        for find, apply in (
            (self.find_alarms, self.apply_alarm),
            (self.find_groups, self.apply_group),
            (self.find_nodegroups, self.apply_nodegroup),
            (self.find_instances, self.apply_instance),
        ):
            try:
                resources = list(find())
            except Exception as error:  # one service must not block the others
                self.errors.append(f"{find.__name__}: {error}")
                continue
            for name, tags, resource in resources:
                try:
                    if PROD.search(name) or tags.get("Environment", "").lower() in ("prod", "production"):
                        raise ValueError(f"refusing to schedule a production resource ({TAG} tag)")
                    apply(name, desired_on(tags, self.now), resource)
                except Exception as error:
                    self.errors.append(f"{name}: {error}")
        return {"actions": self.actions, "errors": self.errors}

    def change(self, description, call, **kwargs):
        self.actions.append(description)
        if not self.dry_run:
            call(**kwargs)

    # Saved state lives in Parameter Store so that a `terraform apply` in the
    # owning repository cannot remove it.
    def parameter(self, kind, name):
        return f"{STATE_PREFIX}/{kind}/{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}"

    def load(self, kind, name):
        try:
            response = self.ssm.get_parameter(Name=self.parameter(kind, name))
        except self.ssm.exceptions.ParameterNotFound:
            return None
        return json.loads(response["Parameter"]["Value"])

    def save(self, kind, name, value):
        if not self.dry_run:
            self.ssm.put_parameter(
                Name=self.parameter(kind, name), Value=json.dumps(value), Type="String", Overwrite=True
            )

    def forget(self, kind, name):
        if not self.dry_run:
            self.ssm.delete_parameter(Name=self.parameter(kind, name))

    # CloudWatch alarms -------------------------------------------------------

    def find_alarms(self):
        tagged = {}
        for item in _pages(
            self.tagging, "get_resources", "ResourceTagMappingList",
            TagFilters=[{"Key": TAG}], ResourceTypeFilters=["cloudwatch:alarm"],
        ):
            tagged[item["ResourceARN"].split(":alarm:", 1)[1]] = _tags(item["Tags"])
        names = sorted(tagged)
        for i in range(0, len(names), 100):
            response = self.cloudwatch.describe_alarms(
                AlarmNames=names[i:i + 100], AlarmTypes=["MetricAlarm", "CompositeAlarm"]
            )
            for alarm in response.get("MetricAlarms", []) + response.get("CompositeAlarms", []):
                yield alarm["AlarmName"], tagged[alarm["AlarmName"]], alarm

    def apply_alarm(self, name, on, alarm):
        state = self.load("alarm", name)
        if not on:
            if alarm["ActionsEnabled"] or state:
                self.save("alarm", name, "muted")
            if alarm["ActionsEnabled"]:
                self.change(f"mute alarm {name}", self.cloudwatch.disable_alarm_actions, AlarmNames=[name])
        elif state == "muted":
            # Give the environment one run to become healthy.
            self.save("alarm", name, "waking")
        elif state == "waking":
            self.change(f"unmute alarm {name}", self.cloudwatch.enable_alarm_actions, AlarmNames=[name])
            self.forget("alarm", name)

    # Auto Scaling groups -----------------------------------------------------

    def find_groups(self):
        for group in _pages(
            self.asg, "describe_auto_scaling_groups", "AutoScalingGroups",
            Filters=[{"Name": "tag-key", "Values": [TAG]}],
        ):
            tags = _tags(group["Tags"])
            if "eks:nodegroup-name" not in tags:  # handled through EKS
                yield group["AutoScalingGroupName"], tags, group

    def apply_group(self, name, on, group):
        current = {"min": group["MinSize"], "max": group["MaxSize"], "desired": group["DesiredCapacity"]}
        state = self.load("asg", name)
        if on:
            if not state:
                return
            if current["max"] == 0:
                self.change(
                    f"start group {name} {state}", self.asg.update_auto_scaling_group,
                    AutoScalingGroupName=name, MinSize=state["min"], MaxSize=state["max"],
                    DesiredCapacity=state["desired"],
                )
            self.forget("asg", name)
            return
        if not any(current.values()):
            return
        refreshes = self.asg.describe_instance_refreshes(AutoScalingGroupName=name, MaxRecords=5)
        if any(r["Status"] in ACTIVE_REFRESHES for r in refreshes["InstanceRefreshes"]):
            self.actions.append(f"wait for instance refresh on {name}")
            return
        if not state or current["min"] > 0:
            self.save("asg", name, current)
        self.change(
            f"stop group {name}", self.asg.update_auto_scaling_group,
            AutoScalingGroupName=name, MinSize=0, MaxSize=0, DesiredCapacity=0,
        )

    # EKS managed node groups -------------------------------------------------

    def find_nodegroups(self):
        for cluster in _pages(self.eks, "list_clusters", "clusters"):
            for nodegroup in _pages(self.eks, "list_nodegroups", "nodegroups", clusterName=cluster):
                detail = self.eks.describe_nodegroup(clusterName=cluster, nodegroupName=nodegroup)["nodegroup"]
                if TAG in detail.get("tags", {}):
                    yield f"{cluster}/{nodegroup}".replace("/", ":"), detail["tags"], detail

    def apply_nodegroup(self, name, on, detail):
        scaling = detail["scalingConfig"]
        current = {"min": scaling["minSize"], "desired": scaling["desiredSize"]}
        state = self.load("nodegroup", name)
        if on and not state:
            return
        if detail["status"] == "UPDATING":
            self.actions.append(f"wait for update of node group {name}")
            return
        groups = [g["name"] for g in detail["resources"]["autoScalingGroups"]]
        target = {"clusterName": detail["clusterName"], "nodegroupName": detail["nodegroupName"]}
        if on:
            for group in groups:
                self.change(
                    f"resume launches on {group}", self.asg.resume_processes,
                    AutoScalingGroupName=group, ScalingProcesses=["Launch"],
                )
            if current["min"] == 0 and current != state:
                self.change(
                    f"start node group {name} {state}", self.eks.update_nodegroup_config,
                    scalingConfig={"minSize": state["min"], "desiredSize": state["desired"]}, **target,
                )
            self.forget("nodegroup", name)
            return
        if not any(current.values()):
            return
        if not state or current["min"] > 0:
            self.save("nodegroup", name, current)
        # Stops the Cluster Autoscaler replacing nodes while they drain.
        for group in groups:
            self.change(
                f"suspend launches on {group}", self.asg.suspend_processes,
                AutoScalingGroupName=group, ScalingProcesses=["Launch"],
            )
        self.change(
            f"stop node group {name}", self.eks.update_nodegroup_config,
            scalingConfig={"minSize": 0, "desiredSize": 0}, **target,
        )

    # Standalone EC2 instances ------------------------------------------------

    def find_instances(self):
        for reservation in _pages(
            self.ec2, "describe_instances", "Reservations",
            Filters=[
                {"Name": "tag-key", "Values": [TAG]},
                {"Name": "instance-state-name", "Values": ["running", "stopped"]},
            ],
        ):
            for instance in reservation["Instances"]:
                tags = _tags(instance["Tags"])
                if "aws:autoscaling:groupName" not in tags:
                    label = f"{tags.get('Name', '')}:{instance['InstanceId']}"
                    yield label, tags, instance

    def apply_instance(self, name, on, instance):
        instance_id = instance["InstanceId"]
        running = instance["State"]["Name"] == "running"
        state = self.load("instance", instance_id)
        if not on and running:
            self.save("instance", instance_id, "stopped")
            self.change(f"stop instance {name}", self.ec2.stop_instances, InstanceIds=[instance_id])
        elif on and state:
            if not running:
                self.change(f"start instance {name}", self.ec2.start_instances, InstanceIds=[instance_id])
            self.forget("instance", instance_id)


def handler(events, context):
    import boto3
    from botocore.config import Config

    config = Config(retries={"mode": "adaptive", "max_attempts": 10})
    # The margin absorbs a run that starts just before a half-hour boundary.
    now = datetime.now(ZoneInfo(events["TimeZone"])) + timedelta(minutes=2)
    scheduler = Scheduler(
        lambda name: boto3.client(name, config=config),
        now,
        dry_run=str(events.get("DryRun")).lower() == "true",
    )
    result = scheduler.run()
    print(json.dumps(result))
    if result["errors"]:
        raise RuntimeError("; ".join(result["errors"]))
    return result
