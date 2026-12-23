# -----------------------------------------------------------------------------
# Self-hosted GitHub Actions runner with Copilot CLI on Amazon Bedrock
#
# The GitHub App credentials are read from SSM Parameter Store at runtime and
# are created out of band, so they never enter Terraform state (see README).
# -----------------------------------------------------------------------------

module "github_runner" {
  source = "./modules/github-runner"

  name              = "lodge104-github-runner"
  github_org        = "Lodge104"
  runner_group_name = "aws-bedrock"
  runner_labels     = ["self-hosted", "linux", "x64", "bedrock"]
  ssm_prefix        = "/lodge104/github-runner"
  bedrock_model_id  = "us.amazon.ergo-1.0"
}
