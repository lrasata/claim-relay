"""Run the golden-set eval and print the metrics next to the committed baseline.

    python services/document_parser/evals/run_eval.py                    # keyword extractor
    python services/document_parser/evals/run_eval.py --details          # plus every mismatch
    python services/document_parser/evals/run_eval.py --check            # exit 1 below baseline
    python services/document_parser/evals/run_eval.py --write-baseline   # after a reviewed improvement

    # Claude on Bedrock (calls AWS, costs about 2 cents; needs the deployed Guardrail):
    python services/document_parser/evals/run_eval.py --extractor llm --guardrail-id <id> --details

The metrics table is also appended to $GITHUB_STEP_SUMMARY when it is set (CI).
"""

import argparse
import json
import os
import sys
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
sys.path[:0] = [str(EVALS_DIR.parent / "src"), str(EVALS_DIR)]

import harness  # noqa: E402  (needs the paths above)


def _fmt(values) -> str:
    return ", ".join(sorted(values)) or "-"


def table(current: dict, baseline: dict, ceiling: float) -> str:
    lines = ["| Metric | Now | Baseline |", "|---|---|---|"]
    for name, value in current.items():
        base = baseline.get(name)
        lines.append(f"| `{name}` | {value:.3f} | {'-' if base is None else f'{base:.3f}'} |")
    lines.append(f"| `decision_ceiling` (not gated) | {ceiling:.3f} | |")
    return "\n".join(lines)


def tag_table(results) -> str:
    lines = [
        "| Tag | Letters | Peril precision | Peril recall | Date | Amount | Items | Decision |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for tag, (count, m) in harness.by_tag(results).items():
        lines.append(
            f"| `{tag}` | {count} | {m['perils_precision']:.2f} | {m['perils_recall']:.2f} | "
            f"{m['incident_date_exact']:.2f} | {m['amount_within_1pct']:.2f} | {m['damaged_items_exact']:.2f} | "
            f"{m['decision_agreement']:.2f} |"
        )
    return "\n".join(lines)


def details(results) -> str:
    lines = []
    for r in results:
        problems = []
        if r.missed_perils:
            problems.append(f"missed perils: {_fmt(r.missed_perils)}")
        if r.extra_perils:
            problems.append(f"extra perils: {_fmt(r.extra_perils)}")
        if not r.date_ok:
            problems.append(f"date {r.incident_date} (expected {r.case.incident_date})")
        if not r.amount_ok:
            problems.append(f"amount {r.amount_claimed} (expected {r.case.amount_claimed})")
        if not r.items_ok:
            problems.append(f"items {_fmt(r.damaged_items)} (expected {_fmt(r.case.damaged_items)})")
        if not r.decision_ok:
            problems.append(f"{r.decision} (expected {r.case.decision})")
        if problems:
            lines.append(f"- **{r.case.id}**: " + "; ".join(problems))
    return "\n".join(lines) or "No mismatches."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--extractor", choices=sorted(harness.EXTRACTORS), default="keyword")
    parser.add_argument("--details", action="store_true", help="list every case that doesn't match its labels")
    parser.add_argument("--check", action="store_true", help="exit 1 if a metric is below the baseline")
    parser.add_argument("--tolerance", type=float, default=0.0, help="allowed drop below the baseline")
    parser.add_argument("--write-baseline", action="store_true", help="save these metrics as the new baseline")
    llm = parser.add_argument_group("llm extractor (calls Bedrock)")
    llm.add_argument("--guardrail-id", help="ID of the deployed Guardrail (terraform output document_parser_guardrail_id)")
    llm.add_argument("--model-id", default="eu.anthropic.claude-haiku-5-5")
    llm.add_argument("--effort", default="low", choices=["low", "medium", "high"])
    llm.add_argument("--region", default="eu-central-1")
    args = parser.parse_args()

    if args.extractor == "llm":
        if not args.guardrail_id:
            parser.error("--extractor llm needs --guardrail-id")
        # The handler reads its settings from the environment, as on Lambda.
        os.environ.update({
            "GUARDRAIL_ID": args.guardrail_id,
            "MODEL_ID": args.model_id,
            "MODEL_EFFORT": args.effort,
            "AWS_REGION": args.region,
        })

    results = harness.run(harness.EXTRACTORS[args.extractor])
    current = harness.metrics(results)
    ceiling = harness.decision_ceiling(results)

    if args.write_baseline:
        baseline = {"extractor": args.extractor, "metrics": current, "decision_ceiling": ceiling}
        harness.BASELINE_FILE.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {harness.BASELINE_FILE}")

    baseline = harness.load_baseline()["metrics"] if harness.BASELINE_FILE.exists() else {}
    report = f"## Claim extraction eval ({args.extractor}, {len(results)} letters)\n\n" + table(current, baseline, ceiling)
    report += "\n\n### By tag (not gated)\n\n" + tag_table(results)
    if args.details:
        report += "\n\n### Mismatches\n\n" + details(results)
    print(report)

    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as out:
            out.write(report + "\n")

    if args.check:
        failed = harness.regressions(current, baseline, args.tolerance)
        for line in failed:
            print(f"REGRESSION {line}", file=sys.stderr)
        return 1 if failed else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
