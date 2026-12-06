# Claim intake service

| | |
|---|---|
| Listens to | HTTP `POST /claims` (via API Gateway) |
| Publishes | `ClaimSubmitted` |
| Owns | `claims` DynamoDB table, `documents` S3 bucket |

## What it does

1. Validate the request (name, email, policy ID, claim document).
2. Derive a deterministic `claim_id` from the policy ID and a hash of the document.
3. Write the claim with a conditional put; if it already exists, return the original (HTTP 200) and publish nothing.
4. Store the document in S3 and publish `ClaimSubmitted` (HTTP 201).

The stored claim carries its `event_id` and an `event_published` flag. If the function crashes after saving but before publishing, the next retry of the same request finishes the work with the **same** `event_id`, so the event is never lost and consumers can still de-duplicate it.

This is the only service that sees the claimant's name and email. They travel in `ClaimSubmitted` (for the audit trail) and in no later event.

## API

`POST /claims`

```json
{
  "full_name": "Alex Example",
  "email": "alex@example.com",
  "policy_id": "pol_home_plus_002",
  "document": { "content_type": "application/pdf", "content_base64": "JVBERi0xLjcK..." }
}
```

The document is the claimant's description of the loss: what happened, when, what was damaged and how much they claim.

| Response | When |
|---|---|
| `201` `{"claim_id", "policy_id", "claimant_id", "submitted_at", "status": "submitted"}` | New claim, event published |
| `200` same fields, `"status": "already_submitted"` | The same document was already submitted for this policy |
| `400` `{"error": "validation_failed", "details": [...]}` | Every problem with the request, listed at once |

Documents can be PDF or plain text, up to 2 MB. The document is sent base64-encoded in the JSON body to keep the API to one call; a production version would hand out a pre-signed S3 upload URL instead.

The policy ID is only checked for its shape. Policies belong to the [coverage check](../coverage_check/), so a claim on an unknown policy fails there and lands in its dead-letter queue.

## Code

```
src/claim_intake_service/
├── domain.py    # validation, IDs, event envelope (pure Python, no AWS)
└── handler.py   # Lambda entry point: DynamoDB, S3, SNS
tests/           # pytest + moto (fake AWS); events are checked against docs/events/*.schema.json
```

The Lambda has no dependencies beyond `boto3`, which the Python runtime already includes, so the deployment zip is just `src/`.

## Run the tests

From the repo root:

```bash
python -m venv .venv
.venv/Scripts/activate            # Windows; on macOS/Linux: source .venv/bin/activate
pip install -r services/claim_intake/requirements-dev.txt
pytest services/claim_intake
```

No AWS account or credentials are needed: every AWS call goes to [moto](https://github.com/getmoto/moto).

## Try it after deploying

```bash
API=$(terraform -chdir=infra/envs/dev output -raw api_url)
DOC=$(base64 -w0 services/document_parser/evals/golden/01_burst_pipe_kitchen.txt)
curl -s -X POST "${API%/}/claims" -H "Content-Type: application/json" \
  -d "{\"full_name\":\"Alex Example\",\"email\":\"alex@example.com\",\"policy_id\":\"pol_home_plus_002\",\"document\":{\"content_type\":\"text/plain\",\"content_base64\":\"$DOC\"}}"
```

Run the same command twice: the first returns `201`, the second `200` with `"already_submitted"`.
