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
| `terraform/scheduler.tf` | Test environment scheduler |
| `terraform/modules/env-scheduler/` | State Manager association and runbook that apply `Schedule` tags |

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

### Test environment scheduler

A State Manager association runs the `lodge104-env-scheduler` Automation runbook every 30 minutes
(State Manager's shortest interval). It starts and stops the resources in `us-east-1` that carry a
`Schedule` tag. Resources without the tag are never touched.

#### The `Schedule` tag

Times are `America/New_York`, on `:00` or `:30`. A window includes its start and excludes its end.

| Value | Running |
| ----- | ------- |
| `weekends` | Saturday 00:00 to Monday 00:00 |
| `weekdays` | Monday to Friday, all day |
| `mon-fri:0800-1800` | a range of days, between these hours |
| `tue.thu:1800-2200` | a list of days (separated by `.`) |
| `tue.thu:1800-2200+sat` | several windows (separated by `+`) |
| `daily:0700-1900` | every day |
| `fri:2200-0200` | past midnight, from the day it opens |
| `always` / `never` | always on / always off |

Commas are not allowed because EKS rejects them in tag values.

A second, optional tag overrides the schedule: `ScheduleOverride` = `on` or `off`, or with an expiry
such as `on:2027-01-02T2200`. It only works on resources that also have `Schedule`.

An invalid value leaves the resource as it is and fails the run, which notifies the
`lodge104-lambda` SNS topic.

#### What is stopped

| Resource (where to put the tag) | Outside the schedule |
| ------------------------------- | -------------------- |
| Auto Scaling group | Min, max and desired set to 0. Waits for a running instance refresh |
| EKS managed node group (the node group, not its ASG) | Min and desired set to 0, instance launches suspended |
| Standalone EC2 instance | Stopped. Only instances the scheduler stopped are started again |
| CloudWatch alarm | Actions disabled. Re-enabled one run after the environment starts |

Sizes are saved in Parameter Store under `/lodge104/scheduler/` and restored on start. Allow a few
minutes, more for EKS, after the window opens.

Databases are not stopped: give test Aurora Serverless v2 clusters `min_capacity = 0` so they
auto-pause. Load balancers, EKS control planes, NAT gateways and ElastiCache keep billing. EKS Auto
Mode clusters (id.lodge104.net, docs.lodge104.net) have no managed node groups and are not covered.

Production is refused: a tagged resource with `prod` as a part of its name, or tagged
`Environment=prod`, fails the run and is not changed.

#### Adding the tag in a project

Set the value in the project's `test/env.hcl` and pass it to the resources:

- **support.lodge104.net:** the ASG in `_modules/osticket-asg` (`Schedule` in its `tag` blocks) and
  the alarms in `_modules/monitoring`. The AMI deploy on Sunday 00:17 ET updates test and then
  prod, so test must be running then. `weekends` covers it; otherwise add `+sat:2300-0200`.
- **wp.lodge104.net:** `tags = { Schedule = "..." }` on each node group in `test/env.hcl`
  (`_common/eks.hcl` merges it with the autoscaler tags). Check with `plan` that the tag is on the
  `aws_eks_node_group` resource.

Full steps are on the wiki:
[Test environment scheduler](https://docs.lodge104.net/infrastructure/lodge104-net/environment-scheduler).

#### Operations

- **Before `terraform apply` on a stopped environment**, set `ScheduleOverride=on` and wait for it to
  start. An apply against a stopped node group can fail, and one against a stopped ASG starts it until
  the next run.
- **Removing the tag** from a stopped resource leaves it stopped. Set `always`, wait for two runs,
  then remove it.
- **Preview** the next changes without making them:

  ```bash
  aws ssm start-automation-execution --region us-east-1 --document-name lodge104-env-scheduler \
    --parameters "DryRun=true,AutomationAssumeRole=arn:aws:iam::423971488961:role/lodge104-env-scheduler-automation"
  ```

  The planned changes are in the `applySchedules.actions` output of the execution.
- **Tests:** `python3 -m unittest discover terraform/modules/env-scheduler/tests`

### Copilot pull request workflows

The Copilot review and description workflows that use this runner live in
[Lodge104/.github](https://github.com/Lodge104/.github#copilot-pull-request-workflows).
