# Infrastructure

All AWS resources are defined in Terraform (>= 1.10, AWS provider 5.x).

```
infra/
├── bootstrap/            # one-time: S3 bucket + DynamoDB lock table for Terraform state
├── ci/                   # one-time: GitHub OIDC provider and the CI roles
├── envs/dev/             # the dev environment (wires the modules together)
└── modules/
    ├── event_topic/      # one SNS topic per event type
    └── consumer_queue/   # SQS queue + DLQ + SNS subscriptions + DLQ alarm, per consuming service
```

## What step 2 creates (32 resources)

| | Resources |
|---|---|
| Event topics | `claim-relay-dev-claim-submitted`, `claim-relay-dev-claim-document-parsed`, `claim-relay-dev-coverage-assessed` (SNS, encrypted at rest) |
| Consumer queues | `claim-relay-dev-document-parser`, `claim-relay-dev-coverage-check`, `claim-relay-dev-notification`, `claim-relay-dev-audit` (SQS, encrypted, long polling) |
| Dead-letter queues | one `-dlq` per queue, 14-day retention; a message moves there after 3 failed attempts |
| Wiring | SNS → SQS subscriptions with raw delivery, and queue policies that only accept messages from the subscribed topics |
| Alerts | a CloudWatch alarm per DLQ ("anything landed here?") → `claim-relay-dev-ops-alerts` SNS topic → your email |
| Cost guardrail | an account-wide monthly AWS budget (default $5) that emails you at 80% forecast and 100% actual |

The wiring lives in one map in [`envs/dev/main.tf`](envs/dev/main.tf):

```hcl
consumers = {
  document-parser = ["claim-submitted"]
  coverage-check  = ["claim-document-parsed"]
  notification    = ["coverage-assessed"]
  audit           = ["claim-submitted", "claim-document-parsed", "coverage-assessed"]
}
```

Adding a consumer, or subscribing one to another event, is a one-line change.

## What step 3 adds (14 resources)

| | Resources |
|---|---|
| Public API | `claim-relay-dev-api` HTTP API with one route, `POST /claims`, throttled to 5 requests/s (burst 10) |
| Function | `claim-relay-dev-claim-intake` Lambda (Python 3.12, arm64), X-Ray tracing, logs kept 14 days |
| Data | `claim-relay-dev-claims` DynamoDB table (on-demand) and `claim-relay-dev-documents-<account-id>` S3 bucket (private, encrypted, documents deleted after 30 days) |
| Permissions | one IAM role that can only write its own table, put documents, and publish to `claim-submitted` |

Terraform zips `services/claim_intake/src` itself (via the `archive` provider), so there is no separate build step.

## What step 4 adds (7 resources)

| | Resources |
|---|---|
| Function | `claim-relay-dev-document-parser` Lambda (Python 3.12, arm64, 512 MB, 120 s timeout), triggered by the `claim-relay-dev-document-parser` queue in batches of 5, at most 2 running at once |
| Data | `claim-relay-dev-parsed-claims` DynamoDB table (on-demand) |
| Guardrail | `claim-relay-dev-document-parser` Bedrock Guardrail: masks names, emails, phones, addresses, URLs and IBANs, and blocks prompt attacks |
| Permissions | one IAM role that can read its queue and the claim documents, write its own table, publish to `claim-document-parsed`, apply its Guardrail, and call Claude Haiku 5.5 only through the `eu.` inference profile |

This function bundles `pypdf` and the Anthropic SDK, so its package is built first with `python scripts/build_lambda.py document_parser` (see "Deploy it yourself").

`document_extractor` chooses how documents are read: `keyword` (the default) or `llm`. The Guardrail and permissions exist either way, so switching is a variable change. Before switching to `llm`, do the steps in [Turn on Claude for the document parser](#turn-on-claude-for-the-document-parser).

## What step 5 adds (10 resources)

| | Resources |
|---|---|
| Function | `claim-relay-dev-coverage-check` Lambda (Python 3.12, arm64), triggered by the `claim-relay-dev-coverage-check` queue in batches of 10, at most 2 running at once |
| Data | `claim-relay-dev-assessments` table, and `claim-relay-dev-policies` table seeded with the 3 policies in [`services/coverage_check/policies.json`](../services/coverage_check/policies.json) |
| Permissions | one IAM role that can read its queue and the policies, write its own assessments, and publish to `coverage-assessed` |

To add or change a policy, edit `policies.json` and apply; Terraform updates the table items.

## What step 7 adds (21 resources)

| | Resources |
|---|---|
| Notification | `claim-relay-dev-notification` Lambda, `claim-relay-dev-notifications` table (sent log), an SES email identity. The queue's SNS subscription has a filter policy, so only `needs_review` events reach it |
| Audit | `claim-relay-dev-audit` Lambda (append-only: it can `PutItem` and nothing else), `claim-relay-dev-audit-log` table keyed by claim and time, with a TTL (365 days by default, `audit_retention_days`) |
| Alarms | a backlog alarm per queue (oldest message > 15 min) and an API 5xx alarm, on top of the 4 DLQ alarms |
| Dashboard | `claim-relay-dev-pipeline`: API traffic, events published, Lambda errors and p95 duration, queue and DLQ depth |
| Queries | saved Logs Insights queries `claim-relay-dev/trace-one-claim` and `claim-relay-dev/errors` |
| Tracing | X-Ray active tracing on the three SNS topics (all Lambdas already had it) |

Review emails go to `adjuster_email` (defaults to `alert_email`) and are sent from that same address. AWS emails it a verification link on apply; click it once, or the notification messages will fail and land in the DLQ. A new account's SES sandbox only sends to verified addresses, which is all this project needs.

**Expected cost:** effectively $0 while idle. SNS, SQS, Lambda and DynamoDB on-demand are within the free tier at portfolio traffic, API Gateway HTTP APIs cost about $1 per million requests, the first 10 CloudWatch alarms and the first 2 budgets are free, and the state bucket holds a few KB.

## Readable alert emails (8 resources)

CloudWatch's own alarm email is a fixed format: mostly metric settings, nothing about what to do. So alarms don't email you directly:

```
CloudWatch alarm -> SNS claim-relay-dev-alarms -> Lambda claim-relay-dev-alerts -> SNS claim-relay-dev-ops-alerts -> your email
```

The [alerts function](../services/alerts/) rewrites each alarm as "what happened / what to do / links", with the exact command to run and console links to the queue, logs and dashboard. It isn't one of the `services`: alarms exist from the first apply, so it does too. A message it can't parse is forwarded as is, and a 10th alarm (still inside the 10 free ones) watches the function itself and emails you in CloudWatch's own format if it fails.

## Deploy it yourself

Prerequisites: Terraform >= 1.10, AWS CLI v2, and credentials for your account (`aws sts get-caller-identity` should work). Default region is `eu-central-1` (Frankfurt).

The commands below are for bash. In PowerShell, quote any argument that has a dot after `=`, e.g. `terraform init "-backend-config=backend.hcl"` and `terraform plan "-var-file=dev.tfvars"`. Unquoted, PowerShell splits it at the dot and Terraform fails with "Too many command line arguments".

**1. Create the state bucket and lock table (once).**

```bash
cd infra/bootstrap
terraform init
terraform apply            # note the state_bucket and lock_table outputs
```

**2. Configure the dev environment.**

```bash
cd ../envs/dev
cp backend.hcl.example backend.hcl     # put the bucket and lock_table names from step 1 in it
cp example.tfvars dev.tfvars           # put your email in it
```

**3. Deploy the services one at a time.**

`services` in `dev.tfvars` lists the services to deploy. The example starts with `["claim-intake"]`. Apply, check that the service works, then add the next one and apply again:

```bash
terraform init -backend-config=backend.hcl
terraform plan -var-file=dev.tfvars
terraform apply -var-file=dev.tfvars
```

| Add to `services` | Before applying | Check with a new test submission |
|---|---|---|
| `claim-intake` | | `POST <api_url>/claims` returns `201`; an item in `claim-relay-dev-claims`, the document in the `documents` bucket |
| `document-parser` | `python ../../../scripts/build_lambda.py document_parser` (bundles pypdf and the Anthropic SDK) | an item in `claim-relay-dev-parsed-claims` |
| `coverage-check` | | 3 policies in `claim-relay-dev-policies`, an item in `claim-relay-dev-assessments` |
| `notification` | | claims that need a review email `adjuster_email` (after step 4) |
| `audit` | | one item per event in `claim-relay-dev-audit-log` |

A service's queue is created with the service, so nothing piles up in a queue no one reads; events published before their consumer exists are dropped, which is why each check needs a new submission (a new document). `document-parser` requires `claim-intake`, since it reads documents from that service's bucket. The dashboard is created once all five are deployed. With all five (or with `services` removed from `dev.tfvars`, as CI does), the plan says `Plan: 92 to add`.

**4. Confirm two emails.** AWS sends `alert_email` a "Subscription Confirmation" (for alarms) on the first apply, and an "Email Address Verification Request" (from SES, for review emails) when `notification` is added. Click both links once.

## Turn on Claude for the document parser

The document parser reads claim documents with keyword rules until `document_extractor = "llm"`. Claude on Bedrock needs these steps first. Until they're done, every document fails 3 times and lands in the DLQ.

| # | Step | How |
|---|---|---|
| 1 | Give CI the Bedrock permissions | `cd infra/ci && terraform apply` (by hand, as always for this stack). It adds Bedrock to the Lambda boundary and lets the deploy role manage Guardrails. |
| 2 | Deploy the Guardrail | Merge to `main` and approve the `dev` deploy, still with `keyword` |
| 3 | Enable model access | AWS console → Bedrock (Frankfurt) → **Model access** → request **Claude Haiku 5.5**. Anthropic models ask for a short use-case form the first time. |
| 4 | Check it works | `aws bedrock-runtime converse --region eu-central-1 --model-id eu.anthropic.claude-haiku-5-5 --messages '[{"role":"user","content":[{"text":"hi"}]}]'` answers instead of `AccessDeniedException` |
| 5 | Measure it | `python services/document_parser/evals/run_eval.py --extractor llm --guardrail-id $(terraform -chdir=infra/envs/dev output -raw document_parser_guardrail_id) --details` (about 2 cents) |
| 6 | Switch | A PR that sets the `document_extractor` default to `"llm"` in `variables.tf` (CI deploys without tfvars) |

To switch back, set `document_extractor` to `"keyword"` again: the code, Guardrail and permissions stay.

## CI/CD with GitHub Actions

| Workflow | When | What |
|---|---|---|
| [`ci.yml`](../.github/workflows/ci.yml) | every pull request | tests for each service (Python 3.12), `terraform fmt` and `validate` for all three stacks, then a `terraform plan` for dev shown in the run summary |
| [`deploy.yml`](../.github/workflows/deploy.yml) | push to `main` | the same CI, then build, plan and apply to dev in the GitHub environment `dev` |
| [`destroy.yml`](../.github/workflows/destroy.yml) | manual | removes the services (or everything) from dev, after the same approval as a deploy |

There are no AWS keys in GitHub. Jobs exchange GitHub's OIDC token for 1-hour credentials, and [`ci/`](ci/) defines who can get which:

| Role | Who can assume it | Can do |
|---|---|---|
| `claim-relay-github-plan` | pull requests and `main` of your repo | read-only (`ReadOnlyAccess`), minus claim documents and claim data; read/write the state lock |
| `claim-relay-github-deploy` | only jobs running in the GitHub environment `dev` | create and change `claim-relay-*` resources only; cannot touch the CI roles or delete the state bucket |

Every Lambda role CI creates must carry the `claim-relay-lambda-boundary` permissions boundary, so even a malicious change to a service's IAM policy in a pull request can't grant more than the services need.

Until the repository variables below exist, the AWS jobs are skipped and CI just runs the tests and checks.

**Set it up (once, after step 1 above):** CI doesn't set `services`, so its first deploy creates every service at once.

```bash
cd infra/ci
cp example.tfvars ci.tfvars                       # put your owner/repo in it
terraform init -backend-config=../envs/dev/backend.hcl
terraform apply -var-file=ci.tfvars               # 7 resources
```

If your account already has a GitHub OIDC provider, set `create_oidc_provider = false` in `ci.tfvars`.

If the deploy fails with `Not authorized to perform sts:AssumeRoleWithWebIdentity`, your repository probably uses GitHub's *immutable* OIDC subject: the token's `sub` is `repo:owner@<owner-id>/name@<repo-id>:...` instead of `repo:owner/name:...`. Read the prefix from `https://api.github.com/repos/<owner>/<name>/actions/oidc/customization/sub` (`sub_claim_prefix`), set it as `github_subject_prefix` in `ci.tfvars` and apply again.

Then in GitHub, under *Settings → Secrets and variables → Actions → Variables*, add:

| Variable | Value |
|---|---|
| `AWS_PLAN_ROLE_ARN` | `terraform output -raw plan_role_arn` |
| `AWS_DEPLOY_ROLE_ARN` | `terraform output -raw deploy_role_arn` |
| `LAMBDA_PERMISSIONS_BOUNDARY_ARN` | `terraform output -raw lambda_permissions_boundary_arn` |
| `TF_STATE_BUCKET` | the bucket from `infra/bootstrap` |
| `ALERT_EMAIL` | your email |
| `AWS_REGION` | optional, defaults to `eu-central-1` |

Finally create the environment `dev` under *Settings → Environments*. Adding yourself as a required reviewer there makes every deploy wait for your approval.

## Try the fan-out without any code

Publish a test event to the first topic and watch it arrive in two queues (the document parser's and the audit's):

```bash
TOPIC=$(terraform output -json topic_arns | jq -r '."claim-submitted"')
aws sns publish --topic-arn "$TOPIC" --message '{"event_type":"ClaimSubmitted","note":"hello"}'

for q in document-parser audit coverage-check; do
  URL=$(terraform output -json queue_urls | jq -r ".\"$q\"")
  echo "$q: $(aws sqs get-queue-attributes --queue-url "$URL" \
    --attribute-names ApproximateNumberOfMessages --query Attributes.ApproximateNumberOfMessages --output text)"
done
# document-parser: 1, audit: 1, coverage-check: 0  <- coverage-check only listens to claim-document-parsed
```

Purge the queues afterwards (`aws sqs purge-queue --queue-url ...`) so the test message doesn't reach the services once they exist.

## Tear it down

```bash
cd infra/envs/dev && terraform destroy -var-file=dev.tfvars
```

The state bucket has `prevent_destroy` so it isn't deleted by accident. Remove that line first if you really want to delete it.
