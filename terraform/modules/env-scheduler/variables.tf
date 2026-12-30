variable "name" {
  description = "Name of the Automation document, association, IAM roles and failure rule."
  type        = string
}

variable "time_zone" {
  description = "IANA time zone that `Schedule` tag times are written in."
  type        = string
  default     = "America/New_York"
}

variable "alert_topic_arn" {
  description = "SNS topic notified when a scheduler run fails."
  type        = string
}
