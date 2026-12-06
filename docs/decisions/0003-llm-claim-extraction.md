# 0003: Claude on Bedrock for claim document extraction

**Status:** accepted · 2026-12-06 · plan: [ai-extension.md](../plans/ai-extension.md)

## Context

The keyword extractor scores peril F1 0.79 on the golden set ([evals](../../services/document_parser/evals/)), but it misses wording it has no pattern for ("burgled", "thunderstorm"), takes a letter's own date for the incident date, can't resolve "yesterday" or add up itemised amounts, misreads negations and is fooled by a prompt injection. A language model can read a claim letter the way an adjuster does. It also brings new risks: personal data leaving the service, cost, quotas, and answers that change between runs.

## Decisions

| Question | Decision | Rejected |
|---|---|---|
| What the model does | Extracts four facts (perils, incident date, amount, damaged items). The coverage decision stays plain rules in `coverage.py` | Letting the model decide coverage: not explainable, not repeatable |
| Model | Claude Haiku 5.5, effort `low` (to be tuned with the eval) | Sonnet 5.5 / Opus 5.5: 20-40x the cost for a closed-list extraction |
| Endpoint | `bedrock-runtime` with the `eu.` cross-region inference profile, through the Anthropic SDK's `AnthropicBedrock` client | Mantle endpoint (`bedrock-mantle`): IAM scoped to an undocumented "project" ARN and no EU-only profile, only one region or global |
| Personal data | Bedrock Guardrails masks name, email, phone, address, URL and IBAN before the model sees the text | Raw text; Comprehend (another service to wire); own regex (misses names) |
| Output | Structured output whose perils and item categories are closed enums of `vocabulary.py`; the date and amount are validated after | Free text + normaliser: breaks coverage on unknown names, and gives an injection somewhere to write |
| Prompt attack | Guardrail **blocks** it: the message fails, retries 3 times, lands in the DLQ | Detect and log only |
| Failure | Retry, then DLQ. No fallback extractor | Falling back to keywords or a cheaper model: a silent downgrade |
| Rollout | `document_extractor` variable, `keyword` by default; switched in its own PR after model access and a live eval | On by default at merge |

## Consequences

- IAM stays exact: `bedrock:InvokeModel` on the profile, and on its EU foundation models only through that profile (`bedrock:InferenceProfileArn` condition). `bedrock:ApplyGuardrail` on the service's own Guardrail.
- The Lambda timeout goes from 30 s to 120 s and batches from 10 to 5, so a batch of model calls plus SDK retries fits. The queue's visibility timeout follows (6x).
- A blocked document costs 3 Guardrail calls before the DLQ, and a false positive would stop a real claim there. The live eval watches for this.
- A retry after a crash publishes the stored answer instead of asking the model again, so a claim's event never changes and isn't paid for twice.
- The package grows to about 34 MB zipped (the SDK and its AWS signing), under Lambda's 50 MB direct-upload limit.
- Model answers can vary between runs, so the live eval will allow a small tolerance against its baseline, where the keyword eval allows none.
