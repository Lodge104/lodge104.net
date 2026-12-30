output "document_name" {
  description = "Automation document that applies the schedules."
  value       = aws_ssm_document.this.name
}
