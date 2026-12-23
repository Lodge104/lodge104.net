# lodge104.net

Infrastructure as Code for Account-Wide Services

## Terraform

All Terraform lives in [`terraform/`](terraform/). State is stored in the account-wide
`lodge104-terraform-state` S3 bucket (key `lodge104.net/terraform.tfstate`) with S3-native
locking.

```bash
cd terraform
terraform init
terraform plan -out=tfplan
terraform apply tfplan
```

Requirements: Terraform >= 1.10 and AWS credentials for account `423971488961` (`us-east-1`).

### Layout

| Path | Purpose |
| ---- | ------- |
| `terraform/backend.tf` | S3 remote state configuration |
| `terraform/main.tf` | Provider and default tags |
| `terraform/amplify.tf` | Amplify Hosting service roles (one per app) |
| `terraform/modules/amplify-service-role/` | IAM role assumable by Amplify, scoped to one app, with `AmplifyBackendDeployFullAccess` |
| `terraform/runner.tf` | Self-hosted GitHub Actions runner |
| `terraform/modules/github-runner/` | EC2 runner with Copilot CLI backed by Amazon Bedrock |

### Amplify service roles

Amplify Gen2 apps need a service role so `npx ampx pipeline-deploy` can deploy the backend.
The trust policy only allows `amplify.amazonaws.com` to assume the role on behalf of the specific
app (`aws:SourceArn` / `aws:SourceAccount` conditions).

| App | App ID | Role |
| --- | ------ | ---- |
| registration.lodge104.net | `d1c2x4zpjcxv7w` | `AmplifyServiceRole-registration-lodge104-net` |

**Adding an app:**

1. Add an entry to `local.amplify_apps` in `terraform/amplify.tf` and apply.
2. Attach the role to the app (the Amplify app itself is not managed here):

   ```bash
   aws amplify update-app --app-id <APP_ID> \
     --iam-service-role-arn "$(terraform output -json amplify_service_roles | jq -r '.["<key>"].role_arn')"
   ```

### GitHub Actions runner

A single EC2 instance (its own VPC, no inbound access) that serves the `Lodge104` organization.
Copilot CLI is preconfigured to use Amazon Ergo (`us.amazon.ergo-1.0`) on Bedrock, using short-term
API keys minted from the instance profile. No Copilot token or long-lived Bedrock key is needed.
Model usage is billed to this AWS account.

**Setup, before `terraform apply`:**

1. In the organization settings, create a GitHub App with the single organization permission
   **Self-hosted runners: Read and write** (no webhook). Generate a private key and install the app
   on `Lodge104`.
2. Store its credentials (kept out of Terraform state), then delete the downloaded key:

   ```bash
   aws ssm put-parameter --region us-east-1 --type SecureString \
     --name /lodge104/github-runner/app-id --value <APP_ID>
   aws ssm put-parameter --region us-east-1 --type SecureString \
     --name /lodge104/github-runner/app-private-key --value file://<KEY>.pem
   ```

3. Under **Organization settings > Actions > Runner groups**, create `aws-bedrock`. Limit it to the
   repositories that need it and enable **Allow public repositories**.
4. Under **Organization settings > Actions > General**:
   - Set fork pull request approval to **Require approval for all external contributors**.
   - For private repositories, leave **Run workflows from fork pull requests** off.

**Use it in a workflow:**

```yaml
jobs:
  copilot:
    runs-on: [self-hosted, bedrock]
    steps:
      - uses: actions/checkout@v4
      - run: copilot -p "Summarize this repository" --allow-all-tools --no-ask-user
```

**Security notes:**

- A job-start hook kills jobs from fork pull requests (`pull_request*` and `workflow_run` events).
  Such a job shows as failed after losing contact with the runner. Workflows that check out fork
  code on other events, such as `issue_comment`, are not covered.
- Each runner takes one job and its home directory is wiped afterwards. The VM is reused.
- Jobs run without root and cannot reach instance metadata. Their only AWS credential is a
  Bedrock API key, so the AWS CLI and SDKs have no instance profile access.
- Docker is not installed.

**Operations:** connect with `aws ssm start-session --target <instance_id>`; see
`journalctl -u github-runner` and `/var/log/cloud-init-output.log`. Changing the bootstrap scripts
or the model replaces the instance. To change the model, set `bedrock_model_id` in
`terraform/runner.tf` to another inference profile that supports Chat Completions, and adjust the
token limits in `files/user-data.sh.tftpl`.

### Copilot pull request review

[`.github/workflows/copilot-review.yml`](.github/workflows/copilot-review.yml) is a reusable workflow that reviews non-draft
pull requests into the default branch on the runner and posts the result as a comment review. It
never approves or blocks a merge. Fork pull requests are skipped. The agent's messages and tool calls stream into the job log, which
is public for public repositories.

Copilot gets read-only file tools limited to the checkout, with no shell, GitHub token or
repository custom instructions.

**Repository MCP servers.** Reviews use the servers configured under the repository's
**Settings > Copilot > MCP servers** (`.mcp.json` is ignored). This needs:

- The GitHub App's repository permission **Copilot agent settings: Read-only**, installed on the
  repository.
- `id-token: write` in the workflow. A root-owned helper takes the repository name from the verified
  OIDC token, so a job can only read its own repository's settings.

Differences from Copilot on GitHub:

- There is no Docker. `mcp/aws-documentation` runs from a preinstalled package instead; other Docker
  servers are skipped. `npx`, `uvx` and remote HTTP/SSE servers are passed through.
- `"tools": ["*"]` is accepted only for the preinstalled server. Other servers must name their
  tools; list read-only ones, because the `readOnlyHint` annotation is not checked.
- Agents secrets are not readable from Actions. For `$COPILOT_MCP_*` references, create an Actions
  secret holding `COPILOT_MCP_NAME=value` lines and pass it as `mcp_env` (see below).

To check findings against current documentation it can fetch any public URL (`web_fetch`) and search
with Bedrock web search, through an MCP server installed on the runner
(`files/web-search-mcp.py`). Because URLs are unrestricted, a prompt injection from a PR or a web
page could send checkout contents to an outside server. Keep that in mind before enabling it on a
private repository.

**Use it in another repository** by adding `.github/workflows/pr-review.yml`:

```yaml
name: PR review

on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review, edited]

jobs:
  copilot:
    permissions:
      contents: read
      pull-requests: write
      id-token: write
    uses: Lodge104/lodge104.net/.github/workflows/copilot-review.yml@v1
    # Only if an MCP server needs secrets:
    # secrets:
    #   mcp_env: ${{ secrets.COPILOT_MCP_ENV }}
```

The repository must also be allowed to use the `aws-bedrock` runner group. There is one runner, so
reviews across repositories queue.

### Copilot pull request description

[`.github/workflows/copilot-describe.yml`](.github/workflows/copilot-describe.yml) is a reusable workflow that writes the title and
description of draft pull requests, into any base branch, from their changes. It runs again on new
commits and stops once the PR is ready for review. Fork pull requests are skipped.

- The title is replaced on every run.
- The description is written between `<!-- copilot-description:start -->` and
  `<!-- copilot-description:end -->`. Edits between those markers are overwritten; text outside them,
  such as `Closes #12`, is kept.

Copilot gets read-only file tools limited to the checkout, with no shell, web access, MCP servers,
GitHub token or repository custom instructions. As with reviews, its messages stream into the job log.

**Use it in another repository** by adding `.github/workflows/pr-describe.yml`:

```yaml
name: PR description

on:
  pull_request:
    types: [opened, synchronize, reopened, converted_to_draft, edited]

jobs:
  copilot:
    permissions:
      contents: read
      pull-requests: write
    uses: Lodge104/lodge104.net/.github/workflows/copilot-describe.yml@v1
```

The repository needs access to the `aws-bedrock` runner group, as for reviews.

**Releasing changes** (both workflows): callers follow the `v1` tag. After merging a change to `main`, move it with
`git tag -f v1 origin/main && git push -f origin v1`. Make breaking changes under a new `v2` tag.
