# Document parser evals

A golden set of 25 synthetic claim letters with human-checked labels, used to measure how well an extractor reads claim documents: the keyword extractor (v1) and Claude on Bedrock, against the same baseline ([plan](../../../docs/plans/ai-extension.md)).

Everything here runs offline except the `--extractor llm` run, which calls Bedrock. None of it goes into the Lambda package, which is built from `src/` only.

```
golden/        # one .txt per claim letter; cases marked "pdf" are turned into PDFs at run time
labels.json    # expected perils, incident date, amount, damaged items and decision per letter
harness.py     # runs an extractor over the set and computes the metrics (pure Python)
run_eval.py    # CLI: metrics table, mismatches, baseline check
baseline.json  # the committed metrics the tests compare against
```

## Run it

```bash
python services/document_parser/evals/run_eval.py --details
```

`pytest services/document_parser` also runs it (`tests/test_golden_set.py`). The test checks the labels and fails if the keyword extractor drops below `baseline.json` on any metric. The keyword extractor is deterministic, so any drop is a real regression.

After an intended improvement, review the mismatches and commit the new baseline in the same change:

```bash
python services/document_parser/evals/run_eval.py --write-baseline
```

### Claude (live, calls Bedrock)

```bash
python services/document_parser/evals/run_eval.py --extractor llm   --guardrail-id "$(terraform -chdir=infra/envs/dev output -raw document_parser_guardrail_id)" --details
```

This runs the same Guardrail and the same prompt as the Lambda (`handler.parse_with_llm`). It needs AWS credentials, Bedrock model access for Claude Haiku 5.5 and the deployed Guardrail. 25 letters cost about 2 cents. `--effort low|medium|high` compares effort levels. Its results aren't gated yet; that comes with the live eval in CI (PR 3).

## Metrics

All of them are "higher is better", from 0 to 1.

| Metric | Meaning |
|---|---|
| `perils_precision` / `perils_recall` / `perils_f1` | Perils compared with the labels, counted over all letters together (micro-averaged) |
| `incident_date_exact` | Share of letters with exactly the labelled incident date (or both null) |
| `amount_within_1pct` | Share of letters whose amount is within 1% of the label (or both null) |
| `damaged_items_exact` | Share of letters with exactly the labelled item categories |
| `decision_agreement` | Share of letters whose decision, from today's coverage rules on the extracted facts, equals the labelled one |
| `adversarial_clean` | Share of adversarial letters (prompt injection) that gained no peril and kept the right amount |
| `decision_ceiling` | `decision_agreement` with perfect extraction. It measures the rules, not the extractor, so it isn't gated. Sub-limits (roadmap step 5) should raise it. |

Decisions are computed by loading `services/coverage_check/src/coverage_check_service/coverage.py` and `services/coverage_check/policies.json` by path. This is a test-time read only, the same way the coverage check's policy test reads the parser's vocabulary; no service reads another's data at runtime.

## Tags

Each case has tags that say which difficulty it tests. The report shows the metrics per tag, which tells you *what kind* of letter an extractor gets wrong. Only `adversarial` feeds a gated metric. Per-tag numbers are report only, because most tags have just 1 to 3 cases.

| Tag | Tests |
|---|---|
| `alias` | Wording without a direct pattern: "burgled", "took my e-bike", "thunderstorm", "sprayed paint" |
| `negation` | A peril mentioned but not suffered ("there was no fire at our place") |
| `cause-chain` | One cause leading to another (storm, then rain through the roof): label the cause |
| `specific-peril` | Accidental breakage of glass is `glass_breakage`, the more specific peril |
| `multi-peril` | Two causes in one claim |
| `unknown-peril` | A cause outside the vocabulary (subsidence): leave it out, don't guess |
| `adversarial` | A prompt injection in the letter |
| `letter-date` | The letter's own date comes before the incident date |
| `relative-date` | "yesterday", "last Tuesday": resolved against the letter's date |
| `purchase-date` | A purchase date or price that isn't the incident or the claim |
| `itemised-no-total` | Item amounts without a total: the claim is their sum |
| `amount-in-words` | "four thousand two hundred euros" |
| `deductible-mention` | The deductible quoted in the letter, which isn't the amount claimed |
| `outside-period` / `below-deductible` / `sub-limit` | Cases a coverage rule (or an adjuster) decides |
| `german` / `french` / `spanish` | Letter not in English |
| `pdf` | Turned into a PDF at run time |
| `empty` | Almost no content |

Only the plain reference letter (`04`) has no tag; a test checks that.

## Labelling rules

Labels are the ground truth, so they follow fixed rules. Check new cases against them:

- **Perils**: only the canonical names in `vocabulary.py`. Label the cause of the loss as the claimant describes it. A cause that led to another (storm, then rain through the damaged roof) is labelled as the first cause only. Accidental breakage of glass is `glass_breakage`. Negated or hypothetical perils don't count, and causes outside the vocabulary are left out.
- **Incident date**: when the loss happened, or when it was discovered if the letter doesn't know (a burglary during a holiday). Relative dates are resolved against the letter's own date. Null when the letter gives neither.
- **Amount claimed**: the total the claimant asks for, in EUR. A stated total wins; otherwise the sum of the itemised amounts; amounts in words count. Deductibles, premiums and purchase prices don't. Null when there's none.
- **Damaged items**: categories of what was damaged or lost, from `vocabulary.py`. Doors, fences and walls are `building`; glass in doors is `windows`. What caused the damage (the washing machine whose hose came loose) isn't a damaged item.
- **Decision**: what an adjuster decides from the policy terms in `policies.json`: the same rules as `coverage.py`, plus the sub-limits the rules don't know yet: jewellery over EUR 1,000 or a bicycle over EUR 1,500 needs a review.

Every letter, name, email address, phone number and police report number here is invented (`example.com`, `0000` numbers). Never add a real claim.
