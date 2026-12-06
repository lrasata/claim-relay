# Document parser service

| | |
|---|---|
| Listens to | `ClaimSubmitted` (SQS queue `document-parser`) |
| Publishes | `ClaimDocumentParsed` |
| Owns | `parsed-claims` DynamoDB table, a Bedrock Guardrail |
| Calls | Bedrock: Guardrails and Claude Haiku 5.5 (when `EXTRACTOR=llm`) |

## What it does

1. Skip the message if this claim's `ClaimDocumentParsed` was already published (SQS can deliver a message twice).
2. Read the claim document from S3 and extract four facts: perils (what caused the loss), incident date, amount claimed and damaged-item categories, with one of two extractors (below).
3. Store the result and publish `ClaimDocumentParsed`, with `extraction_method` saying which extractor ran.

It extracts facts only. Whether the claim is covered is decided by the [coverage check](../coverage_check/), from these facts and the policy.

Like the claim intake service, the stored result carries its `event_id` and an `event_published` flag, so a crash between storing and publishing is finished by the SQS retry with the same `event_id`. The retry publishes the *stored* result, so the model isn't asked a second time.

Messages are processed in batches of up to 5 with partial batch failures: a missing or corrupt document fails only its own message, which is retried and, after 3 attempts, moved to the dead-letter queue (raising the DLQ alarm). An event type or version this service doesn't understand fails the same way instead of being guessed at.

## Two extractors

`EXTRACTOR` (Terraform variable `document_extractor`) chooses one:

| | `keyword` (default) | `llm` |
|---|---|---|
| How | Regex rules in [`extraction.py`](src/document_parser_service/extraction.py) | Bedrock Guardrails masks personal data, then Claude Haiku 5.5 reads the text ([`llm_extraction.py`](src/document_parser_service/llm_extraction.py)) |
| Output | Perils and item categories from [`vocabulary.py`](src/document_parser_service/vocabulary.py) | The same: the model's output schema uses closed enums of that list; the date and amount are validated |
| Cost | Free | About $0.0005 per document |
| On failure | Corrupt document → DLQ | Also: Bedrock error, refusal, an invalid date or amount, or a document the Guardrail blocks as a prompt attack → retried 3 times, then DLQ. No fallback to keywords, by choice: a DLQ alarm is visible, a silent downgrade isn't. |

Both produce the same `ClaimDocumentParsed` event; the coverage check can't tell them apart except by `extraction_method`.

### What reaches the model (llm)

```
document text (pypdf) ──► Bedrock Guardrails ──────────────► Claude Haiku 5.5 (eu. profile)
                           masks NAME, EMAIL, PHONE,          answers JSON: perils, date,
                           ADDRESS, URL, IBAN                 amount, items (closed lists)
                           blocks prompt attacks ──► fail ──► retry ──► DLQ
```

- Only masked text is sent; tests check that an email address never appears in the prompt.
- The `eu.` inference profile runs requests only in EU regions.
- The document is wrapped in `<claim_document>` tags and the prompt says it is data, not instructions. With closed enums, an injection can't add a peril outside the list or write free text.
- The model is told it doesn't decide coverage, and its output has no field for it.
- Each call logs tokens, latency and an estimated cost as CloudWatch metrics (namespace `ClaimRelay/DocumentParser`, Embedded Metric Format); blocked documents count in `PromptAttacksBlocked`.

## How the keyword extractor works

All in [`extraction.py`](src/document_parser_service/extraction.py), deliberately simple and explainable. The perils and item categories it can report, with their aliases in English, German, French and Spanish, are in [`vocabulary.py`](src/document_parser_service/vocabulary.py).

| Field | Rule |
|---|---|
| `perils` | 10 canonical perils, each with aliases (`burst pipe`, `Rohrbruch`, `dégât des eaux` → `water_damage`). Boundaries are strict, so `vol` (French for theft) doesn't match `volume`. |
| `incident_date` | The first date on a line that talks about the incident (`occurred`, `discovered`, `passiert`, `survenu`, ...); otherwise the first date in the document. Day-first numeric dates, ISO dates and month names in four languages. |
| `amount_claimed` | The largest EUR amount on a line that mentions a total or the claim; otherwise the largest amount anywhere. Lines about the deductible or premium are ignored. |
| `damaged_items` | 9 categories (`building`, `flooring`, `electronics`, `jewellery`, ...), each with aliases. |

Text comes from `pypdf` for PDFs, for both extractors. Scanned PDFs (images only) yield no text, so the result is empty, no model is called, and the coverage check sends the claim for review; Amazon Textract would be the upgrade path.

## How well it works

[`evals/`](evals/) holds a golden set of 25 synthetic claim letters with human-checked labels. The keyword extractor's current scores are in [`evals/baseline.json`](evals/baseline.json): peril F1 0.79, the exact incident date for 92% of letters, the amount within 1% for 80%, and 88% of coverage decisions agree with the labels. It misses aliases it has no pattern for ("burgled", "thunderstorm"), takes a letter's own date for the incident date, can't resolve "yesterday", misreads negations ("no fire at our place") and is fooled by the prompt-injection letter. `pytest` fails if any of these numbers drop. The same eval runs Claude with `run_eval.py --extractor llm` (see [`evals/README.md`](evals/README.md)).

## Code

```
src/document_parser_service/
├── vocabulary.py      # the perils and item categories both extractors may report
├── extraction.py      # text extraction and keyword rules (no AWS)
├── llm_extraction.py  # prompt, output schema, reading answers (no AWS)
└── handler.py         # SQS batch handler: S3, DynamoDB, SNS, Bedrock
evals/              # golden claim letters, labels and the eval harness (not in the Lambda package)
tests/              # pytest + moto; test PDFs are generated in tests/pdfs.py
```

## Run the tests

From the repo root, with the venv from the claim intake service:

```bash
pip install -r services/document_parser/requirements-dev.txt
pytest services/document_parser
```

## Build the Lambda package

This service bundles `pypdf` and the Anthropic SDK, so build it before `terraform plan`:

```bash
python scripts/build_lambda.py document_parser
```

It downloads Linux arm64 / Python 3.12 wheels into `services/document_parser/build/package/`, which Terraform zips.
