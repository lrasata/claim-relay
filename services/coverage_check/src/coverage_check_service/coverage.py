"""Pure coverage rules, no AWS calls.

Each rule either rules a claim out (not_covered), or says a person has to look at it
(needs_review). A claim no rule fires on is covered:

    rule                    fires when                                      outcome
    outside_policy_period   the incident date is outside the policy period  not_covered
    peril_not_covered       perils were found, none of them is covered      not_covered
    below_deductible        the amount is at most the deductible            not_covered
    partly_covered          some perils are covered, some aren't            needs_review
    above_limit             the amount is above the coverage limit          needs_review
    high_value              the amount is at least HIGH_VALUE               needs_review
    missing_incident_date   the document gives no incident date             needs_review
    missing_amount          the document gives no amount                    needs_review
    missing_peril           the document names no peril                     needs_review

not_covered wins over needs_review: a claim outside the policy period is out, whatever
else is unclear about it. The rules decide; the language model (if any) only extracts.
"""

from dataclasses import dataclass
from datetime import date

HIGH_VALUE = 5000  # EUR: from here on a person signs off, whatever the policy limit

# Order of `reasons` in the event: rule-outs first, then what a reviewer should check.
NOT_COVERED_REASONS = ("outside_policy_period", "peril_not_covered", "below_deductible")
REVIEW_REASONS = ("partly_covered", "above_limit", "high_value", "missing_incident_date", "missing_amount", "missing_peril")


@dataclass(frozen=True)
class Policy:
    policy_id: str
    covered_perils: tuple[str, ...]
    deductible: float
    coverage_limit: float
    valid_from: str  # YYYY-MM-DD
    valid_to: str
    product_name: str = ""


@dataclass(frozen=True)
class Assessment:
    decision: str
    reasons: list[str]
    covered_perils: list[str]
    uncovered_perils: list[str]
    payable_estimate: float | None


def assess(perils: list[str], incident_date: str | None, amount: float | None, policy: Policy) -> Assessment:
    found = sorted(set(perils))
    covered = [p for p in found if p in policy.covered_perils]
    uncovered = [p for p in found if p not in policy.covered_perils]

    fired = set()
    if incident_date is None:
        fired.add("missing_incident_date")
    elif not policy.valid_from <= date.fromisoformat(incident_date).isoformat() <= policy.valid_to:
        fired.add("outside_policy_period")

    if not found:
        fired.add("missing_peril")
    elif not covered:
        fired.add("peril_not_covered")
    elif uncovered:
        fired.add("partly_covered")

    if amount is None:
        fired.add("missing_amount")
    else:
        if amount <= policy.deductible:
            fired.add("below_deductible")
        if amount > policy.coverage_limit:
            fired.add("above_limit")
        if amount >= HIGH_VALUE:
            fired.add("high_value")

    reasons = [r for r in NOT_COVERED_REASONS + REVIEW_REASONS if r in fired]
    if fired & set(NOT_COVERED_REASONS):
        decision = "not_covered"
    elif fired:
        decision = "needs_review"
    else:
        decision = "covered"

    if amount is None:
        payable = None
    elif decision == "not_covered":
        payable = 0.0
    else:
        payable = round(max(0.0, min(amount, policy.coverage_limit) - policy.deductible), 2)

    return Assessment(
        decision=decision,
        reasons=reasons,
        covered_perils=covered,
        uncovered_perils=uncovered,
        payable_estimate=payable,
    )
