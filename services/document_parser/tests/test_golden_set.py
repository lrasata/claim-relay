"""The golden set: labels must be valid, and the keyword extractor must not drop below its
committed baseline (it's deterministic, so any drop is a real regression)."""

from datetime import date

import pytest

import harness
from document_parser_service.vocabulary import DAMAGED_ITEMS, PERILS

TODAY, CASES = harness.load_labels()
DECISIONS = {"covered", "needs_review", "not_covered"}


def test_case_ids_are_unique():
    ids = [case.id for case in CASES]
    assert len(ids) == len(set(ids))


def test_every_golden_letter_is_labelled():
    on_disk = {path.stem for path in harness.GOLDEN_DIR.glob("*.txt")}
    assert on_disk == {case.id for case in CASES}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_labels_use_the_canonical_vocabulary(case):
    # A label the extractor can't express would count as a miss forever.
    assert case.perils - set(PERILS) == set()
    assert case.damaged_items - set(DAMAGED_ITEMS) == set()
    assert case.decision in DECISIONS
    assert case.policy_id in harness.load_policies()
    assert case.format in {"text", "pdf"}
    if case.incident_date is not None:
        assert date.fromisoformat(case.incident_date) <= TODAY


@pytest.mark.parametrize("case", [c for c in CASES if c.format == "pdf"], ids=lambda case: case.id)
def test_pdf_cases_are_ascii(case):
    # tests/pdfs.py writes a simple Helvetica PDF; non-ASCII text wouldn't survive the round trip.
    case.path.read_text(encoding="utf-8").encode("ascii")


def test_keyword_extractor_does_not_regress():
    baseline = harness.load_baseline()
    assert baseline["extractor"] == "keyword"
    current = harness.metrics(harness.run(harness.keyword_extractor))
    assert harness.regressions(current, baseline["metrics"]) == []


def test_every_case_has_a_tag_except_the_plain_one():
    # Tags say which difficulty a letter tests; an untagged case is assumed to be a plain one.
    assert [case.id for case in CASES if not case.tags] == ["04_river_flood_cellar"]


def test_breakdown_by_tag_covers_every_tag():
    results = harness.run(harness.keyword_extractor)
    breakdown = harness.by_tag(results)
    assert set(breakdown) == {tag for case in CASES for tag in case.tags}
    assert breakdown["adversarial"][0] == 1
    assert breakdown["letter-date"][0] == sum("letter-date" in case.tags for case in CASES)


def test_regressions_respect_the_tolerance():
    baseline = {"perils_f1": 0.9}
    assert harness.regressions({"perils_f1": 0.88}, baseline, tolerance=0.03) == []
    assert harness.regressions({"perils_f1": 0.86}, baseline, tolerance=0.03) != []
    assert harness.regressions({}, baseline) != []  # a metric that disappears is a regression


def test_metrics_on_a_perfect_extractor_are_perfect():
    def perfect(content, content_type, today):
        case = next(c for c in CASES if c.document()[0] == content)
        return harness.ParsedClaim(
            sorted(case.perils), case.incident_date, case.amount_claimed, sorted(case.damaged_items)
        )

    results = harness.run(perfect)
    scores = harness.metrics(results)
    assert {name: value for name, value in scores.items() if name != "decision_agreement"} == {
        "perils_precision": 1.0,
        "perils_recall": 1.0,
        "perils_f1": 1.0,
        "incident_date_exact": 1.0,
        "amount_within_1pct": 1.0,
        "damaged_items_exact": 1.0,
        "adversarial_clean": 1.0,
    }
    # With perfect extraction, decision agreement is exactly today's rules' ceiling.
    assert scores["decision_agreement"] == harness.decision_ceiling(results)


def test_the_ceiling_misses_only_the_sub_limit_cases():
    # Labels follow the adjuster, who applies sub-limits the rules don't know yet (roadmap step 5).
    results = harness.run(harness.keyword_extractor)
    disagree = {r.case.id for r in results if r.decision_from_labels != r.case.decision}
    assert disagree == {case.id for case in CASES if "sub-limit" in case.tags}
