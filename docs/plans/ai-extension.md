# Plan: LLM extraction, evals and policy sub-limits

Progress is tracked in the [Roadmap section of the root README](../../README.md#roadmap-adding-ai). Each step below is one pull request.
Decisions that turn into architecture get an ADR in `docs/decisions/` when they're built.

## Decisions

| Area | Decision | Why |
|---|---|---|
| Scope | Evals, LLM extraction in the document parser, sub-limits in the coverage check. Human review workflow (Step Functions) deferred. | A review workflow is a whole new service with its own approval endpoint; the rest fits the existing services. |
| Who decides | The model only extracts facts. Coverage stays plain rules in `coverage.py`; whatever they can't decide goes to `needs_review` and a person. | A coverage decision has to be explainable and repeatable. A rule that fired can be named in the email; a model's judgement can't. |
| Model | Claude Haiku 5.5 on Bedrock, through an EU cross-region inference profile | Extraction into a closed list is an easy task; Haiku is cheapest and fastest. The EU profile keeps claim text inside EU regions. |
| SDK and endpoint | Anthropic Python SDK, `AnthropicBedrock` client on `bedrock-runtime` | Structured output, typed errors and retries built in. The Mantle endpoint's IAM is scoped to an undocumented "project" ARN and it has no EU-only profile, so it couldn't keep both exact IAM and the EU profile. |
| Prompt attack | The Guardrail blocks it | Over detect-and-log. The claim goes to the DLQ like any failure. |
| Rollout | `document_extractor` Terraform variable, `keyword` by default; switched to `llm` in its own PR after model access and a live eval | Merging PR 2 changes no behaviour, and switching back is one variable. |
| Model input | Text from pypdf, with personal data masked by Bedrock Guardrails (`ApplyGuardrail`) first; the Guardrail's prompt-attack filter is on too | Redaction only works on text, not on a PDF sent as a document. Scanned PDFs still yield no text, as today. |
| Model output | Structured output whose perils and damaged items are closed enums of `vocabulary.py`; the date a `YYYY-MM-DD` string or null; the amount a number or null | Coverage only works on canonical peril names (the `policies.json` test enforces it). A closed enum also can't carry personal data or the effect of a prompt injection. |
| Failure handling | No fallback: a Bedrock error, refusal or Guardrail block fails the message, SQS retries it 3 times, then it goes to the DLQ and the alarm fires | Chosen over falling back to the keyword extractor or a cheaper model. A claim the Guardrail blocks therefore costs 3 paid attempts before the DLQ. |
| Sub-limits | Per-category limits (jewellery EUR 1,000, bicycles EUR 1,500) in `policies.json`; the parser reports an amount per damaged-item category | Today's rules only know one limit per claim, so the two sub-limit cases in the golden set are decided wrongly even with perfect extraction (`decision_ceiling` 0.92). |
| Event change | `CoverageAssessed` v2 (`payable_estimate` applies sub-limits, adds a per-category breakdown). Notification and audit accept v1 and v2. | Changing what `payable_estimate` means isn't an optional field, so per the schema rules it's a new version. |
| Golden dataset | 25 synthetic claim letters drafted by Claude; every expected label reviewed by a human before commit | Labels are the ground truth. Includes German, French and Spanish letters, letter dates and relative dates, amounts in words, a prompt-injection letter and a near-empty one. |
| Evals in CI | Offline eval on every PR (keyword extractor). Live Bedrock eval on PRs touching `services/document_parser/**` and on manual dispatch. | Real accuracy where it can change, without making every PR depend on Bedrock. A 25-letter Haiku run costs about 2 cents. |
| Eval role | New `claim-relay-ci-eval` role in `infra/ci`, OIDC trust for this repo's PRs and manual runs only, allowed only to invoke the Haiku profile and apply the dev Guardrail | The plan role stays read-only. |
| Eval gate | A PR fails if a metric is below its minimum (set after the first live run) or more than 3 points below the committed `baseline.json` | Catches both bad results and small regressions. |

## Steps

### PR 1: eval harness and keyword baseline (no AWS)

- `services/document_parser/evals/`: golden letters (`.txt`, and PDFs generated with `tests/pdfs.py`), `labels.json` with the expected perils, incident date, amount, damaged items and decision, and `run_eval.py`.
- Metrics: peril precision, recall and F1; share of letters with the exact incident date, the amount within 1% and the exact damaged items; decision agreement.
- `baseline.json` holds the keyword extractor's numbers.
- Offline eval runs in the existing CI test job.

### PR 2: LLM extraction in the document parser

- `llm_extraction.py`, pure logic tested without mocks: the prompt, the output schema, turning the response into `ParsedClaim`.
- `handler.py`: pypdf text, then `ApplyGuardrail` to mask personal data (name, email, phone, address, URL, IBAN), then Haiku 5.5 with structured output, then the existing store, publish and flag sequence.
- An `EXTRACTOR` env var (`keyword` | `llm`) to roll back. It's a switch, not a fallback.
- Effort: compare `low` against the default `medium` on the eval and keep the cheapest setting that passes.
- `ClaimDocumentParsed` v1 already has an optional `extraction_method` field. The own table also stores the model ID and token counts.
- Metrics through CloudWatch Embedded Metric Format (a log line, so no new IAM permission): input/output tokens, latency, estimated cost, Guardrail interventions. The dimension is the service; `claim_id` is a log field, not a dimension, because each claim ID would become its own billed metric.
- Never log claim text or raw model output.
- Terraform:
  - an `aws_bedrock_guardrail` resource;
  - Lambda permissions for the inference profile and the EU foundation-model ARNs, plus `ApplyGuardrail`;
  - smaller batches and a longer timeout (several seconds per LLM call plus backoff won't fit 10 messages in 30 s); the visibility timeout stays at 6x the timeout;
  - `build_lambda.py` bundles `anthropic`.
- `infra/ci` (applied by hand): the boundary allows the new Bedrock actions, and the deploy role can manage Guardrails.
- ADR 0003, and README updates for the document parser and the root README.

### PR 3: live eval in CI

- `infra/ci`: the `claim-relay-ci-eval` role (applied by hand).
- `.github/workflows/eval.yml`: runs when `services/document_parser/**` changes and on manual dispatch, posts a metrics table to the job summary, applies the gate.

### PR 4: consumers accept CoverageAssessed v2

- Notification and audit accept v1 and v2; the email shows the per-category breakdown.
- Ships before PR 5, so no consumer ever receives a version it rejects.

### PR 5: sub-limits

- `policies.json` gets `sub_limits` per damaged-item category; `ClaimDocumentParsed` gets an optional per-category amount.
- `coverage.py`: a category over its sub-limit caps the estimate and asks for a review. Tuned with the golden set's expected decisions.
- `docs/events/coverage-assessed.v2.schema.json` and contract tests.

## To check before writing code

- Haiku 5.5 is available on Bedrock through an EU inference profile, and what Bedrock charges for it.
- Whether `ApplyGuardrail` can mask input text or only block it.
- Manual setup: enable Anthropic model access in the Bedrock console; check the account's default Bedrock quotas.
