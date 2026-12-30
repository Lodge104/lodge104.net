# -----------------------------------------------------------------------------
# Test environment scheduler (see README for the `Schedule` tag)
# -----------------------------------------------------------------------------

data "aws_sns_topic" "alerts" {
  name = "lodge104-lambda"
}

module "env_scheduler" {
  source = "./modules/env-scheduler"

  name            = "lodge104-env-scheduler"
  time_zone       = "America/New_York"
  alert_topic_arn = data.aws_sns_topic.alerts.arn
}
