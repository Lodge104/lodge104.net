output "instance_id" {
  description = "Runner EC2 instance ID."
  value       = aws_instance.this.id
}

output "role_arn" {
  description = "ARN of the runner instance role."
  value       = aws_iam_role.this.arn
}
