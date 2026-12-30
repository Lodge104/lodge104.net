output "amplify_service_roles" {
  description = "Amplify service role ARN per app, keyed like local.amplify_apps."
  value = {
    for key, role in module.amplify_service_role : key => {
      app_id   = local.amplify_apps[key].app_id
      role_arn = role.role_arn
    }
  }
}

output "github_runner" {
  description = "GitHub Actions runner instance and IAM role."
  value = {
    instance_id = module.github_runner.instance_id
    role_arn    = module.github_runner.role_arn
  }
}

output "env_scheduler_document" {
  description = "Automation document that applies `Schedule` tags."
  value       = module.env_scheduler.document_name
}
