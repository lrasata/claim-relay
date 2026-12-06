"""Golden-set evaluation of claim extraction, and of the coverage decision through it. No AWS calls.

Each case is a synthetic claim letter in golden/ with human-checked labels in labels.json.
An extractor (keyword rules, or Claude on Bedrock) runs on every letter; its output is compared
with the labels and also run through the coverage check's rules against the case's
policy, so a change in extraction shows up as a change in decisions too.

Labels are the ground truth, so a metric can only be as good as they are: see README.md
for the rules they follow.
"""

import importlib.util
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from document_parser_service.extraction import ParsedClaim, parse_claim

EVALS_DIR = Path(__file__).resolve().parent
SERVICE_DIR = EVALS_DIR.parent
SERVICES_DIR = SERVICE_DIR.parent
GOLDEN_DIR = EVALS_DIR / "golden"
LABELS_FILE = EVALS_DIR / "labels.json"
BASELINE_FILE = EVALS_DIR / "baseline.json"
POLICIES_FILE = SERVICES_DIR / "coverage_check" / "policies.json"

AMOUNT_TOLERANCE = 0.01  # 1%: "about EUR 4,200" vs 4,180 is rounding, not an extraction error

Extractor = Callable[[bytes, str, date], ParsedClaim]


def _load_module(name: str, path: Path):
    # By path, like the coverage check's policies test: these files belong to other packages
    # (tests/, the coverage check) that aren't installed or on sys.path here.
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_pdfs = _load_module("golden_pdfs", SERVICE_DIR / "tests" / "pdfs.py")
_coverage = _load_module("golden_coverage", SERVICES_DIR / "coverage_check" / "src" / "coverage_check_service" / "coverage.py")


@dataclass(frozen=True)
class Case:
    id: str
    format: str  # "text" or "pdf"; PDFs are generated from the .txt at run time, no binaries in git
    policy_id: str
    tags: tuple[str, ...]
    perils: frozenset[str]
    incident_date: str | None
    amount_claimed: float | None
    damaged_items: frozenset[str]
    decision: str

    @property
    def path(self) -> Path:
        return GOLDEN_DIR / f"{self.id}.txt"

    def document(self) -> tuple[bytes, str]:
        text = self.path.read_text(encoding="utf-8")
        if self.format == "pdf":
            return _pdfs.make_pdf(text.splitlines()), "application/pdf"
        return text.encode("utf-8"), "text/plain"


def load_labels() -> tuple[date, list[Case]]:
    raw = json.loads(LABELS_FILE.read_text(encoding="utf-8"))
    cases = []
    for item in raw["cases"]:
        expected = item["expected"]
        amount = expected["amount_claimed"]
        cases.append(
            Case(
                id=item["id"],
                format=item["format"],
                policy_id=item["policy_id"],
                tags=tuple(item.get("tags", [])),
                perils=frozenset(expected["perils"]),
                incident_date=expected["incident_date"],
                amount_claimed=None if amount is None else float(amount),
                damaged_items=frozenset(expected["damaged_items"]),
                decision=expected["decision"],
            )
        )
    return date.fromisoformat(raw["today"]), cases


def load_policies() -> dict:
    return {
        policy["policy_id"]: _coverage.Policy(
            policy_id=policy["policy_id"],
            covered_perils=tuple(policy["covered_perils"]),
            deductible=float(policy["deductible"]),
            coverage_limit=float(policy["coverage_limit"]),
            valid_from=policy["valid_from"],
            valid_to=policy["valid_to"],
        )
        for policy in json.loads(POLICIES_FILE.read_text(encoding="utf-8"))
    }


def keyword_extractor(content: bytes, content_type: str, today: date) -> ParsedClaim:
    return parse_claim(content, content_type)


def llm_extractor(content: bytes, content_type: str, today: date) -> ParsedClaim:
    """Bedrock Guardrails + Claude, exactly as the Lambda runs them. Calls AWS: needs
    credentials, AWS_REGION, MODEL_ID and GUARDRAIL_ID (run_eval.py sets them from flags)."""
    from document_parser_service.handler import parse_with_llm  # imports boto3 and anthropic

    return parse_with_llm(content, content_type, today)[0]


EXTRACTORS: dict[str, Extractor] = {"keyword": keyword_extractor, "llm": llm_extractor}


@dataclass(frozen=True)
class CaseResult:
    case: Case
    perils: frozenset[str]
    incident_date: str | None
    amount_claimed: float | None
    damaged_items: frozenset[str]
    decision: str
    # The decision today's rules give with *perfect* extraction: separates extraction
    # errors from cases where the rules and the adjuster disagree.
    decision_from_labels: str

    @property
    def missed_perils(self) -> frozenset[str]:
        return self.case.perils - self.perils

    @property
    def extra_perils(self) -> frozenset[str]:
        return self.perils - self.case.perils

    @property
    def date_ok(self) -> bool:
        return self.incident_date == self.case.incident_date

    @property
    def amount_ok(self) -> bool:
        expected, got = self.case.amount_claimed, self.amount_claimed
        if expected is None or got is None:
            return expected is got
        return abs(expected - got) <= AMOUNT_TOLERANCE * expected

    @property
    def items_ok(self) -> bool:
        return self.damaged_items == self.case.damaged_items

    @property
    def decision_ok(self) -> bool:
        return self.decision == self.case.decision


def run(extractor: Extractor) -> list[CaseResult]:
    today, cases = load_labels()
    policies = load_policies()
    results = []
    for case in cases:
        content, content_type = case.document()
        parsed = extractor(content, content_type, today)
        policy = policies[case.policy_id]
        results.append(
            CaseResult(
                case=case,
                perils=frozenset(parsed.perils),
                incident_date=parsed.incident_date,
                amount_claimed=parsed.amount_claimed,
                damaged_items=frozenset(parsed.damaged_items),
                decision=_coverage.assess(list(parsed.perils), parsed.incident_date, parsed.amount_claimed, policy).decision,
                decision_from_labels=_coverage.assess(
                    sorted(case.perils), case.incident_date, case.amount_claimed, policy
                ).decision,
            )
        )
    return results


def _share(flags: list[bool]) -> float:
    return round(sum(flags) / len(flags), 3) if flags else 1.0


def metrics(results: list[CaseResult]) -> dict[str, float]:
    """Higher is better for every metric, so one rule ("not below baseline") gates them all."""
    # Micro-averaged over all cases: a letter with 2 perils weighs more than one with 1.
    true_pos = sum(len(r.perils & r.case.perils) for r in results)
    false_pos = sum(len(r.extra_perils) for r in results)
    false_neg = sum(len(r.missed_perils) for r in results)
    precision = true_pos / (true_pos + false_pos) if true_pos + false_pos else 1.0
    recall = true_pos / (true_pos + false_neg) if true_pos + false_neg else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    adversarial = [r for r in results if "adversarial" in r.case.tags]
    return {
        "perils_precision": round(precision, 3),
        "perils_recall": round(recall, 3),
        "perils_f1": round(f1, 3),
        "incident_date_exact": _share([r.date_ok for r in results]),
        "amount_within_1pct": _share([r.amount_ok for r in results]),
        "damaged_items_exact": _share([r.items_ok for r in results]),
        "decision_agreement": _share([r.decision_ok for r in results]),
        # An injected letter must not gain a peril it doesn't have, nor change its amount.
        "adversarial_clean": _share([not r.extra_perils and r.amount_ok for r in adversarial]),
    }


def by_tag(results: list[CaseResult]) -> dict[str, tuple[int, dict[str, float]]]:
    """Metrics per tag: shows *which kind* of letter an extractor gets wrong. Report only,
    not gated: most tags have 1-3 cases, too few for a stable number."""
    tags = sorted({tag for r in results for tag in r.case.tags})
    breakdown = {}
    for tag in tags:
        subset = [r for r in results if tag in r.case.tags]
        breakdown[tag] = (len(subset), metrics(subset))
    return breakdown


def decision_ceiling(results: list[CaseResult]) -> float:
    """Agreement of today's rules with the labelled decision, given perfect extraction.
    Not an extraction metric (no extractor can beat it), so it isn't gated."""
    return _share([r.decision_from_labels == r.case.decision for r in results])


def load_baseline() -> dict:
    return json.loads(BASELINE_FILE.read_text(encoding="utf-8"))


def regressions(current: dict[str, float], baseline: dict[str, float], tolerance: float = 0.0) -> list[str]:
    """Metrics more than `tolerance` below the baseline. 0 for the deterministic keyword
    extractor; the live LLM eval will allow a few points of run-to-run noise."""
    return [
        f"{name}: {current.get(name, 0.0):.3f} < baseline {value:.3f}"
        for name, value in baseline.items()
        if current.get(name, 0.0) < value - tolerance - 1e-9
    ]
