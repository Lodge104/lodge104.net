# -----------------------------------------------------------------------------
# Ephemeral, organization-level GitHub Actions runner on EC2
# -----------------------------------------------------------------------------

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition

  foundation_model_id = replace(var.bedrock_model_id, "/^(us|global)\\./", "")

  user_data = templatefile("${path.module}/files/user-data.sh.tftpl", {
    region          = local.region
    github_org      = var.github_org
    runner_group    = var.runner_group_name
    runner_labels   = jsonencode(var.runner_labels)
    ssm_prefix      = var.ssm_prefix
    model_id        = var.bedrock_model_id
    copilot_version = var.copilot_version
    copilot_sha256  = var.copilot_sha256
    runner_loop     = file("${path.module}/files/runner-loop.sh")
    job_started     = file("${path.module}/files/job-started.sh")
    web_search_mcp  = file("${path.module}/files/web-search-mcp.py")
    repo_mcp_config = file("${path.module}/files/repo-mcp-config.py")
    mcp_broker      = file("${path.module}/files/mcp-config-broker.py")
  })
}

# --- Network: dedicated VPC, outbound only ------------------------------------
# Kept apart from other workloads (no peering) because the runner executes
# arbitrary job code. A public subnet avoids the cost of a NAT gateway.

# Not every AZ offers every instance type.
data "aws_ec2_instance_type_offerings" "this" {
  location_type = "availability-zone"

  filter {
    name   = "instance-type"
    values = [var.instance_type]
  }
}

resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name = var.name
  }
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id

  tags = {
    Name = var.name
  }
}

resource "aws_subnet" "this" {
  vpc_id            = aws_vpc.this.id
  cidr_block        = var.vpc_cidr
  availability_zone = sort(data.aws_ec2_instance_type_offerings.this.locations)[0]

  tags = {
    Name = var.name
  }
}

resource "aws_route_table" "this" {
  vpc_id = aws_vpc.this.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }

  tags = {
    Name = var.name
  }
}

resource "aws_route_table_association" "this" {
  subnet_id      = aws_subnet.this.id
  route_table_id = aws_route_table.this.id
}

resource "aws_security_group" "this" {
  name        = var.name
  description = "GitHub Actions runner: no inbound access"
  vpc_id      = aws_vpc.this.id
}

resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.this.id
  description       = "GitHub, Bedrock, SSM and package repositories"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

# --- IAM ----------------------------------------------------------------------

data "aws_iam_policy_document" "assume_role" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "runner" {
  statement {
    sid     = "InvokeModel"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [
      "arn:${local.partition}:bedrock:*:${local.account_id}:inference-profile/${var.bedrock_model_id}",
      "arn:${local.partition}:bedrock:*::foundation-model/${local.foundation_model_id}",
      # Global cross-Region inference uses a Region-less model ARN.
      "arn:${local.partition}:bedrock:::foundation-model/${local.foundation_model_id}",
      # The Responses API, used for web search, is also authorized on the project.
      "arn:${local.partition}:bedrock:${local.region}:${local.account_id}:project/default",
    ]
  }

  statement {
    sid       = "UseShortTermApiKey"
    actions   = ["bedrock:CallWithBearerToken"]
    resources = ["*"]
  }

  statement {
    sid       = "WebSearch"
    actions   = ["bedrock-websearch:InvokeSearch", "bedrock-websearch:InvokeFetch"]
    resources = ["*"]
  }

  statement {
    sid       = "ReadGitHubAppCredentials"
    actions   = ["ssm:GetParameter"]
    resources = ["arn:${local.partition}:ssm:${local.region}:${local.account_id}:parameter${var.ssm_prefix}/*"]
  }
}

resource "aws_iam_role" "this" {
  name               = var.name
  description        = "Instance role for the ${var.github_org} GitHub Actions runner"
  assume_role_policy = data.aws_iam_policy_document.assume_role.json
}

resource "aws_iam_role_policy" "runner" {
  name   = "runner"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.runner.json
}

# Session Manager access for administration (no SSH).
resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.this.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "this" {
  name = var.name
  role = aws_iam_role.this.name
}

# --- Instance -----------------------------------------------------------------

data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

resource "aws_instance" "this" {
  ami                         = data.aws_ssm_parameter.al2023.value
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.this.id
  vpc_security_group_ids      = [aws_security_group.this.id]
  associate_public_ip_address = true
  iam_instance_profile        = aws_iam_instance_profile.this.name

  user_data_base64            = base64gzip(local.user_data)
  user_data_replace_on_change = true

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = var.volume_size
    encrypted   = true
  }

  tags = {
    Name = var.name
  }

  # A new AL2023 release should not replace the runner on an unrelated apply.
  lifecycle {
    ignore_changes = [ami]
  }

  depends_on = [
    aws_iam_role_policy.runner,
    aws_vpc_security_group_egress_rule.all,
    aws_route_table_association.this,
  ]
}
