# Coverage check service

| | |
|---|---|
| Listens to | `ClaimDocumentParsed` (SQS queue `coverage-check`) |
| Publishes | `CoverageAssessed` |
| Owns | `assessments` DynamoDB table, `policies` table (policy terms) |

## What it does

1. Skip the message if this claim's `CoverageAssessed` was already published.
2. Look up the policy's covered perils, deductible, limit and period in its own `policies` table.
3. Apply the coverage rules, store the assessment and publish `CoverageAssessed`.

Every assessment is published, decided ones included, so the audit trail is complete. The event also carries `decision` as an SNS message attribute, so the notification queue's subscription only lets `needs_review` through.

Reliability is the same as the document parser: duplicate deliveries are skipped, a crash before publishing is finished by the retry with the same `event_id`, and a message for an unknown policy or an unsupported event version fails on its own and ends up in the dead-letter queue.

## Rules

In [`coverage.py`](src/coverage_check_service/coverage.py). Each rule either rules a claim out or says a person has to look at it; a claim no rule fires on is covered:

| Reason | Fires when | Decision |
|---|---|---|
| `outside_policy_period` | the incident date is outside the policy period | `not_covered` |
| `peril_not_covered` | perils were found, none of them is covered | `not_covered` |
| `below_deductible` | the amount is at most the deductible | `not_covered` |
| `partly_covered` | some perils are covered, some aren't | `needs_review` |
| `above_limit` | the amount is above the coverage limit | `needs_review` |
| `high_value` | the amount is EUR 5,000 or more | `needs_review` |
| `missing_incident_date` / `missing_amount` / `missing_peril` | the document doesn't say | `needs_review` |

`not_covered` wins over `needs_review`. Every reason that fired is listed in the event, in this order, so the adjuster email can say why. `payable_estimate` is `min(amount, limit) - deductible`: an estimate for the adjuster, not a payment.

The rules never guess. A fact the parser couldn't find is a reason for a review, not a default.

## Policies

The policy catalogue is [`policies.json`](policies.json): three sample policies (Home Basic, Home Plus, Contents Cover). Terraform loads it into the `policies` table, so adding a policy is an edit and an apply. A test checks that every covered peril is one the document parser can actually produce, so a typo like `burglary` fails the build instead of silently never applying.

## Code

```
policies.json                 # policy catalogue
src/coverage_check_service/
├── coverage.py               # the rules (no AWS)
└── handler.py                # SQS batch handler: DynamoDB, SNS
tests/                        # pytest + moto
```

## Run the tests

From the repo root:

```bash
pip install -r services/coverage_check/requirements-dev.txt
pytest services/coverage_check
```

The Lambda has no dependencies beyond `boto3`, so Terraform zips `src/` directly; no build step.
