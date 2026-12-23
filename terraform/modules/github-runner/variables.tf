variable "name" {
  description = "Name used for the instance, IAM role and security group."
  type        = string
}

variable "github_org" {
  description = "GitHub organization the runner registers with."
  type        = string
}

variable "runner_group_name" {
  description = "Existing organization runner group. Registration fails if it does not exist."
  type        = string
}

variable "runner_labels" {
  description = "Labels assigned to the runner."
  type        = list(string)
}

variable "ssm_prefix" {
  description = "Parameter Store path holding `app-id` and `app-private-key`."
  type        = string
}

variable "bedrock_model_id" {
  description = "Bedrock inference profile ID Copilot CLI uses. Must support the OpenAI-compatible Chat Completions API on bedrock-runtime."
  type        = string

  validation {
    condition     = can(regex("^(us|global)\\.", var.bedrock_model_id))
    error_message = "bedrock_model_id must be a us. or global. inference profile ID."
  }
}

variable "instance_type" {
  description = "x86_64 EC2 instance type."
  type        = string
  default     = "t3.large"
}

variable "vpc_cidr" {
  description = "CIDR block of the runner's dedicated VPC and its single subnet."
  type        = string
  default     = "10.104.0.0/24"
}

variable "volume_size" {
  description = "Root volume size in GiB."
  type        = number
  default     = 50
}

variable "copilot_version" {
  description = "Copilot CLI release to install."
  type        = string
  default     = "1.0.129"
}

variable "copilot_sha256" {
  description = "SHA-256 of copilot-linux-x64.tar.gz for `copilot_version`."
  type        = string
  default     = "b505a3226876543e5f24a20fe00916b80ece8d349a78e7ab6d37dcb368bddf87"
}
