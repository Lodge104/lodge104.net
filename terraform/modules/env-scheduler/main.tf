# -----------------------------------------------------------------------------
# Environment scheduler: a State Manager association runs an Automation
# runbook that starts and stops resources according to their `Schedule` tag.
# -----------------------------------------------------------------------------

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  arn        = "arn:${data.aws_partition.current.partition}"
  region     = data.aws_region.current.region
  scope      = "${local.region}:${local.account_id}"
}

resource "aws_ssm_document" "this" {
  name            = var.name
  document_type   = "Automation"
  document_format = "JSON"

  content = jsonencode({
    schemaVersion = "0.3"
    description   = "Start and stop resources according to their Schedule tag."
    assumeRole    = "{{ AutomationAssumeRole }}"
    parameters = {
      AutomationAssumeRole = {
        type        = "AWS::IAM::Role::Arn"
        description = "Role the runbook uses."
      }
      DryRun = {
        type          = "String"
        description   = "Report what would change without changing it."
        default       = "false"
        allowedValues = ["true", "false"]
      }
    }
    mainSteps = [{
      name           = "applySchedules"
      action         = "aws:executeScript"
      timeoutSeconds = 600
      isEnd          = true
      inputs = {
        Runtime = "python3.11"
        Handler = "handler"
        Script  = file("${path.module}/files/scheduler.py")
        InputPayload = {
          TimeZone = var.time_zone
          DryRun   = "{{ DryRun }}"
        }
      }
      outputs = [
        { Name = "actions", Selector = "$.Payload.actions", Type = "StringList" },
      ]
    }]
  })
}

resource "aws_ssm_association" "this" {
  association_name = var.name
  name             = aws_ssm_document.this.name
  # State Manager's shortest interval.
  schedule_expression = "cron(0 */30 * * * ? *)"

  parameters = {
    AutomationAssumeRole = aws_iam_role.automation.arn
    DryRun               = "false"
  }

  depends_on = [aws_iam_role_policy.automation]
}

# -----------------------------------------------------------------------------
# Runbook role
# -----------------------------------------------------------------------------

resource "aws_iam_role" "automation" {
  name = "${var.name}-automation"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ssm.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
      }
    }]
  })
}

resource "aws_iam_role_policy" "automation" {
  name = "scheduler"
  role = aws_iam_role.automation.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "Discover"
        Effect = "Allow"
        Action = [
          "autoscaling:DescribeAutoScalingGroups",
          "autoscaling:DescribeInstanceRefreshes",
          "cloudwatch:DescribeAlarms",
          "ec2:DescribeInstances",
          "eks:DescribeNodegroup",
          "eks:ListClusters",
          "eks:ListNodegroups",
          "tag:GetResources",
        ]
        Resource = "*"
      },
      {
        Sid    = "ChangeScheduled"
        Effect = "Allow"
        Action = [
          "autoscaling:UpdateAutoScalingGroup",
          "cloudwatch:DisableAlarmActions",
          "cloudwatch:EnableAlarmActions",
          "ec2:StartInstances",
          "ec2:StopInstances",
          "eks:UpdateNodegroupConfig",
        ]
        Resource  = "*"
        Condition = { StringLike = { "aws:ResourceTag/Schedule" = "*" } }
      },
      {
        # EKS does not copy node group tags to the Auto Scaling group.
        Sid    = "PauseNodeGroupLaunches"
        Effect = "Allow"
        Action = [
          "autoscaling:ResumeProcesses",
          "autoscaling:SuspendProcesses",
        ]
        Resource  = "*"
        Condition = { StringLike = { "aws:ResourceTag/eks:cluster-name" = "*" } }
      },
      {
        Sid    = "NeverProduction"
        Effect = "Deny"
        Action = [
          "autoscaling:ResumeProcesses",
          "autoscaling:SuspendProcesses",
          "autoscaling:UpdateAutoScalingGroup",
          "cloudwatch:DisableAlarmActions",
          "eks:UpdateNodegroupConfig",
        ]
        Resource = [
          "${local.arn}:autoscaling:${local.scope}:autoScalingGroup:*:autoScalingGroupName/*-prod-*",
          "${local.arn}:cloudwatch:${local.scope}:alarm:*-prod-*",
          "${local.arn}:eks:${local.scope}:nodegroup/*-prod/*",
        ]
      },
      {
        # Node group ASGs are named after the node group, not the cluster.
        Sid    = "NeverProductionNodeGroups"
        Effect = "Deny"
        Action = [
          "autoscaling:ResumeProcesses",
          "autoscaling:SuspendProcesses",
        ]
        Resource  = "*"
        Condition = { StringLike = { "aws:ResourceTag/eks:cluster-name" = "*-prod" } }
      },
      {
        Sid    = "SavedState"
        Effect = "Allow"
        Action = [
          "ssm:DeleteParameter",
          "ssm:GetParameter",
          "ssm:PutParameter",
        ]
        Resource = "${local.arn}:ssm:${local.scope}:parameter/lodge104/scheduler/*"
      },
    ]
  })
}

# -----------------------------------------------------------------------------
# Failure notification
# -----------------------------------------------------------------------------

resource "aws_cloudwatch_event_rule" "failed" {
  name        = "${var.name}-failed"
  description = "A scheduler run did not succeed."

  event_pattern = jsonencode({
    source      = ["aws.ssm"]
    detail-type = ["EC2 Automation Execution Status-change Notification"]
    detail = {
      Definition = [aws_ssm_document.this.name]
      Status     = ["Failed", "TimedOut", "Cancelled"]
    }
  })
}

resource "aws_cloudwatch_event_target" "failed" {
  rule     = aws_cloudwatch_event_rule.failed.name
  arn      = var.alert_topic_arn
  role_arn = aws_iam_role.events.arn

  depends_on = [aws_iam_role_policy.events]
}

resource "aws_iam_role" "events" {
  name = "${var.name}-events"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
      }
    }]
  })
}

resource "aws_iam_role_policy" "events" {
  name = "publish-alerts"
  role = aws_iam_role.events.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "sns:Publish"
      Resource = var.alert_topic_arn
    }]
  })
}
