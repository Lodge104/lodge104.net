import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parents[1] / "files"))

import scheduler  # noqa: E402

ET = ZoneInfo("America/New_York")


def at(day, hhmm):
    """2027-01-04 is a Monday."""
    return datetime(2027, 1, 4 + scheduler.DAYS.index(day), int(hhmm[:2]), int(hhmm[2:]), tzinfo=ET)


def on(value, day, hhmm, **extra):
    return scheduler.desired_on({"Schedule": value, **extra}, at(day, hhmm))


class ScheduleTagTests(unittest.TestCase):
    def test_keywords(self):
        self.assertTrue(on("weekends", "sat", "0000"))
        self.assertFalse(on("weekends", "fri", "2330"))
        self.assertTrue(on("weekdays", "fri", "2330"))
        self.assertTrue(on("always", "wed", "0300"))
        self.assertFalse(on("never", "wed", "1200"))

    def test_hours_are_start_inclusive_end_exclusive(self):
        self.assertTrue(on("mon-fri:0800-1800", "mon", "0800"))
        self.assertFalse(on("mon-fri:0800-1800", "mon", "1800"))
        self.assertFalse(on("mon-fri:0800-1800", "sat", "1200"))

    def test_day_lists_and_multiple_windows(self):
        value = "Tue.Thu:1800-2200+sat"
        self.assertTrue(on(value, "thu", "1900"))
        self.assertTrue(on(value, "sat", "0100"))
        self.assertFalse(on(value, "wed", "1900"))

    def test_midnight_and_week_wrap(self):
        self.assertTrue(on("sun:2200-0200", "mon", "0130"))
        self.assertFalse(on("sun:2200-0200", "sun", "0130"))
        self.assertTrue(on("fri-mon", "sun", "1200"))
        self.assertFalse(on("fri-mon", "wed", "1200"))

    def test_override(self):
        self.assertTrue(on("never", "mon", "1200", ScheduleOverride="on"))
        self.assertFalse(on("always", "mon", "1200", ScheduleOverride="off:2027-01-04T1300"))
        self.assertTrue(on("always", "mon", "1300", ScheduleOverride="off:2027-01-04T1300"))

    def test_invalid_values(self):
        for value in ("", "weekend", "mon:8-17", "mon:0815-0900", "mon:0900-0900", "mon,tue"):
            with self.subTest(value), self.assertRaises(ValueError):
                on(value, "mon", "1200")


class NotFound(Exception):
    pass


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.clients = {}
        self.parameters = {}
        ssm = self.client("ssm")
        ssm.exceptions.ParameterNotFound = NotFound

        def get_parameter(Name):
            if Name not in self.parameters:
                raise NotFound()
            return {"Parameter": {"Value": self.parameters[Name]}}

        ssm.get_parameter.side_effect = get_parameter
        ssm.put_parameter.side_effect = lambda Name, Value, **_: self.parameters.update({Name: Value})
        ssm.delete_parameter.side_effect = lambda Name: self.parameters.pop(Name)
        self.client("autoscaling").describe_instance_refreshes.return_value = {"InstanceRefreshes": []}

    def client(self, name):
        return self.clients.setdefault(name, MagicMock(name=name))

    def scheduler(self, now, **kwargs):
        return scheduler.Scheduler(self.client, now, **kwargs)

    def group(self, minimum, maximum, desired):
        return {"MinSize": minimum, "MaxSize": maximum, "DesiredCapacity": desired}

    def nodegroup(self, minimum, desired):
        return {
            "clusterName": "c", "nodegroupName": "n", "status": "ACTIVE",
            "scalingConfig": {"minSize": minimum, "desiredSize": desired, "maxSize": 3},
            "resources": {"autoScalingGroups": [{"name": "eks-asg"}]},
        }

    def test_group_is_stopped_then_restored(self):
        update = self.client("autoscaling").update_auto_scaling_group
        self.scheduler(at("mon", "1200")).apply_group("web", False, self.group(2, 4, 3))
        update.assert_called_with(AutoScalingGroupName="web", MinSize=0, MaxSize=0, DesiredCapacity=0)

        self.scheduler(at("sat", "1200")).apply_group("web", True, self.group(0, 0, 0))
        update.assert_called_with(AutoScalingGroupName="web", MinSize=2, MaxSize=4, DesiredCapacity=3)
        self.assertEqual(self.parameters, {})

    def test_group_waits_for_instance_refresh(self):
        self.client("autoscaling").describe_instance_refreshes.return_value = {
            "InstanceRefreshes": [{"Status": "Baking"}]
        }
        self.scheduler(at("mon", "1200")).apply_group("web", False, self.group(2, 4, 2))
        self.client("autoscaling").update_auto_scaling_group.assert_not_called()

    def test_nodegroup_keeps_original_sizes_if_autoscaler_raises_desired(self):
        self.scheduler(at("mon", "1200")).apply_nodegroup("c:n", False, self.nodegroup(2, 2))
        self.scheduler(at("mon", "1230")).apply_nodegroup("c:n", False, self.nodegroup(0, 1))
        self.client("autoscaling").suspend_processes.assert_called_with(
            AutoScalingGroupName="eks-asg", ScalingProcesses=["Launch"]
        )

        self.scheduler(at("sat", "1200")).apply_nodegroup("c:n", True, self.nodegroup(0, 0))
        self.client("autoscaling").resume_processes.assert_called_once()
        self.client("eks").update_nodegroup_config.assert_called_with(
            scalingConfig={"minSize": 2, "desiredSize": 2}, clusterName="c", nodegroupName="n"
        )

    def test_instance_stopped_by_hand_stays_stopped(self):
        stopped = {"InstanceId": "i-1", "State": {"Name": "stopped"}}
        self.scheduler(at("sat", "1200")).apply_instance("box", True, stopped)
        self.client("ec2").start_instances.assert_not_called()

    def test_alarm_is_unmuted_one_run_after_start(self):
        cloudwatch = self.client("cloudwatch")
        self.scheduler(at("mon", "1200")).apply_alarm("a", False, {"ActionsEnabled": True})
        self.scheduler(at("sat", "0000")).apply_alarm("a", True, {"ActionsEnabled": False})
        cloudwatch.enable_alarm_actions.assert_not_called()
        self.scheduler(at("sat", "0030")).apply_alarm("a", True, {"ActionsEnabled": False})
        cloudwatch.enable_alarm_actions.assert_called_once_with(AlarmNames=["a"])

    def test_dry_run_changes_nothing(self):
        run = self.scheduler(at("mon", "1200"), dry_run=True)
        run.apply_group("web", False, self.group(1, 1, 1))
        self.assertEqual(run.actions, ["stop group web"])
        self.client("autoscaling").update_auto_scaling_group.assert_not_called()
        self.assertEqual(self.parameters, {})

    def test_production_is_refused(self):
        self.client("autoscaling").get_paginator.return_value.paginate.return_value = [
            {"AutoScalingGroups": [{
                "AutoScalingGroupName": "net-lodge104-support-prod-osticket",
                "Tags": [{"Key": "Schedule", "Value": "never"}],
                **self.group(2, 4, 2),
            }]}
        ]
        result = self.scheduler(at("mon", "1200")).run()
        self.assertIn("production", result["errors"][0])
        self.client("autoscaling").update_auto_scaling_group.assert_not_called()


if __name__ == "__main__":
    unittest.main()
