# Claim Relay

An event-driven insurance claim intake pipeline on AWS, built from five small services that talk only through events (SNS → SQS).

When a policyholder submits a claim, several things have to happen: read the claim document, check it against the policy, get a person to look at whatever the rules can't decide, and keep an audit trail. If one big service did all of that, a slow document parser would block everything and a double-clicked "Submit" button would create duplicate claims. Here, each step is its own service, reacts to an event, retries on its own, and can fail without taking the others down.

## Why I built this

I wanted to practise building an event-driven system on AWS end to end, the way it happens on a real project: start from an idea, write down the requirements, make the technical decisions and record why, then build not only the service code but also the infrastructure underneath it, as Terraform, deployed to AWS by a CI/CD pipeline. I built it working with Claude (Claude Code) as a pair-programming partner.

## Why event-driven

I've worked on backends where services talk to each other with plain HTTP request/response. That works well for asking a question and waiting for the answer. It gets painful when one service has to tell several others that something happened: the caller has to know every receiver, waits for each one, and has to handle retries itself when one of them is down.

Events aren't the only way to connect microservices, but for a workflow like this one they scale and cope with failure better:

* The producer publishes an event and moves on. It doesn't know or care who listens.
* Each consumer has its own queue, so a slow or broken service doesn't hold up the others, and its messages wait for it instead of being lost.
* Adding a consumer is a new subscription, not a change to the producer. The audit service works this way.

It has a price: the system is eventually consistent, a message can arrive twice, and following one request across services is harder. Most of [Reliability](#reliability) and [Observability](#observability) below exists to deal with exactly that.

## Architecture
![architecture](docs/architecture.svg)


Every queue has a dead-letter queue (DLQ): a message that fails 3 times is parked there and raises a CloudWatch alarm instead of retrying forever.

## Services

| Service | Listens to | Publishes | Owns |
|---|---|---|---|
| [Claim intake](services/claim_intake/) | HTTP `POST /claims` | `ClaimSubmitted` | `claims` table, `documents` bucket |
| [Document parser](services/document_parser/) | `ClaimSubmitted` | `ClaimDocumentParsed` | `parsed-claims` table, a Bedrock Guardrail |
| [Coverage check](services/coverage_check/) | `ClaimDocumentParsed` | `CoverageAssessed` | `assessments` table, policy terms |
| [Notification](services/notification/) | `CoverageAssessed` | nothing | `notifications` table (sent log) |
| [Audit](services/audit/) | all three events | nothing | `audit-log` table |
| [Alerts](services/alerts/) | CloudWatch alarms (SNS `alarms`) | readable emails (SNS `ops-alerts`) | nothing |

Each service owns its own data. No service reads another service's table; everything it needs arrives in an event or is stored by itself.

### Who decides what

The document parser only extracts facts: what caused the loss (perils), when it happened, how much is claimed and what was damaged. The coverage check applies plain rules to those facts and the policy's terms, and every claim ends in one of three decisions:

| Decision | When | What happens |
|---|---|---|
| `covered` | no rule fires | recorded; payout is out of scope here |
| `not_covered` | outside the policy period, no covered peril, or at most the deductible | recorded, with the rule that fired |
| `needs_review` | partly covered, above the limit, high value, or a fact is missing | an adjuster gets an email |

The rules are in [`coverage.py`](services/coverage_check/src/coverage_check_service/coverage.py). Every reason that fired travels in the event, so a decision can always be explained.

## Events

All events share one [envelope](docs/events/envelope.schema.json):

```json
{
  "event_id": "0b7c5a52-6a7e-4f0e-9c1a-2a8f3b1d9e44",
  "event_type": "ClaimSubmitted",
  "event_version": 1,
  "occurred_at": "2026-10-05T18:40:00Z",
  "correlation_id": "clm_5f1d7a0c9e2b",
  "producer": "claim-intake-service",
  "data": { "...": "event-specific payload" }
}
```

* `event_id` is unique per event, so consumers can safely ignore a message delivered twice (SQS guarantees *at least once*, not *exactly once*).
* `correlation_id` is the claim ID. It travels through every event, so one claim can be traced end to end.
* `event_version` lets a payload change without breaking older consumers.

| Event | Payload schema |
|---|---|
| `ClaimSubmitted` | [claim-submitted.schema.json](docs/events/claim-submitted.schema.json) |
| `ClaimDocumentParsed` | [claim-document-parsed.schema.json](docs/events/claim-document-parsed.schema.json) |
| `CoverageAssessed` | [coverage-assessed.schema.json](docs/events/coverage-assessed.schema.json) |

Only `ClaimSubmitted` carries the claimant's name and email. Later events, logs and emails don't.

## Reliability

| Risk | How it's handled |
|---|---|
| The claimant clicks "Submit" twice | The claim ID is derived from the policy ID + a hash of the document, and DynamoDB writes it with a condition (`attribute_not_exists`). The second request gets the original claim back, and no second event is published. |
| SQS delivers a message twice | Each consumer records what it already published and skips repeats. |
| A service is down or throws | SQS keeps the message and retries; after 3 failures it moves to the DLQ and an alarm fires. Other services are unaffected. |
| A bad message blocks a queue | Lambda reports partial batch failures, so only the failing message is retried. |
| "Where did this claim get stuck?" | `correlation_id` in every log line plus AWS X-Ray traces across services. |

## Observability

| Question | Where to look |
|---|---|
| Is anything broken right now? | 10 CloudWatch alarms email you when a dead-letter queue gets a message, a queue has a backlog older than 15 minutes, or the API returns 5xx. The alerts service rewrites each one as "what happened / what to do / links" |
| How is the pipeline doing? | the `claim-relay-dev-pipeline` CloudWatch dashboard (`terraform output dashboard_url`) |
| What happened to claim `clm_...`? | `python scripts/trace_claim.py clm_...` reads its event history from the audit log |
| Where did it get slow or fail? | X-Ray: Lambdas and SNS topics have active tracing, so one claim is one connected trace across all five services |
| What did the services log about it? | the saved Logs Insights query `claim-relay-dev/trace-one-claim`; every log line is JSON with `correlation_id` |

## Tech stack

Python 3.12 · AWS Lambda · API Gateway · SNS · SQS · DynamoDB · S3 · SES · Amazon Bedrock (Claude Haiku 5.5, Guardrails) · CloudWatch · X-Ray · Terraform · GitHub Actions (OIDC, no stored AWS keys)

The stack is 100% serverless: no servers to patch, capacity follows traffic automatically (including bursts, like a wave of claims after a storm), and it costs close to nothing while idle.

### Why Lambda instead of ECS Fargate

Each service does a few seconds of work per message, and traffic comes in bursts with long quiet periods in between. Lambda fits that: it runs only when there's a message, and its SQS integration takes care of polling, batching, retries and partial batch failures. Fargate tasks would run (and bill) around the clock, and each service would need its own polling loop and autoscaling.

The trade-offs are cold starts and the 15-minute limit per run. Neither matters here, and because services only share events, any one of them could move to Fargate later without touching the others. More in [ADR 0001](docs/decisions/0001-lambda-over-fargate.md).

### Why SNS + SQS fan-out

In this workflow, one event usually has several independent consumers. `ClaimSubmitted` goes to the document parser and the audit log. `CoverageAssessed` goes to the audit log and, for claims that need a review only, to the notification service. SNS does the fan-out, and the filtering through a subscription filter policy. An SQS queue per consumer gives each service its own buffer, retries and dead-letter queue.

EventBridge would also work, but would still need SQS behind it for buffering. Amazon MQ (RabbitMQ) means a broker that runs, bills and needs patching all the time. Lambdas calling each other directly would bring back exactly the coupling I wanted to avoid. More in [ADR 0002](docs/decisions/0002-sns-sqs-fanout.md).

## Roadmap: adding AI

Next, the document parser will read claim documents with Claude (Amazon Bedrock) instead of keyword rules, measured against a golden set of claim letters. The coverage check will then learn per-category sub-limits. The model only ever extracts facts; the rules keep deciding. The decisions behind it and each step's scope are in the [plan](docs/plans/ai-extension.md). Each step is one pull request:

| Step | What it adds | Status |
|---|---|---|
| 1. Eval harness | 25 synthetic claim letters with human-checked labels, metrics, and a keyword-extractor baseline that CI guards | Done |
| 2. LLM extraction | Claude Haiku 5.5 on Bedrock reads the document after Bedrock Guardrails mask personal data. Output limited to the canonical perils and item categories, cost and token metrics, Terraform and IAM. Off by default (`document_extractor = "keyword"`) | In review ([#1](https://github.com/lrasata/claim-relay/pull/1)) |
| 3. Live eval in CI | The golden set runs against Bedrock on document parser changes; the PR fails below minimum scores or the baseline | Planned |
| 4. `CoverageAssessed` v2 consumers | Notification and audit accept v1 and v2 | Planned |
| 5. Sub-limits | Per-category limits (jewellery, bicycles), published as `CoverageAssessed` v2 | Planned |

Current keyword baseline: peril F1 0.79, exact incident date for 92% of letters, amount within 1% for 80%, decision agreement 88% (details in [`services/document_parser/evals/`](services/document_parser/evals/)).

## Project layout

```
├── docs/
│   ├── events/        # JSON Schemas: the contracts between services
│   ├── decisions/     # architecture decision records
│   └── plans/         # plans for work in progress
├── services/          # one folder per microservice (code, tests, own README)
├── scripts/           # build_lambda.py (packages a service), draw_architecture.py (the diagram), trace_claim.py
├── infra/             # Terraform
└── .github/workflows/ # CI on pull requests, deploy on main
```
