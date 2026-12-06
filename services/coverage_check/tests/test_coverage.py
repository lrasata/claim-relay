import pytest

from coverage_check_service.coverage import HIGH_VALUE, Policy, assess

HOME = Policy(
    policy_id="pol_home",
    covered_perils=("fire", "storm", "theft", "water_damage"),
    deductible=250,
    coverage_limit=10000,
    valid_from="2026-01-01",
    valid_to="2026-12-31",
)


def check(perils=("water_damage",), incident_date="2026-03-14", amount=2400.0):
    return assess(list(perils), incident_date, amount, HOME)


def test_a_clear_covered_claim():
    result = check()
    assert result.decision == "covered"
    assert result.reasons == []
    assert result.covered_perils == ["water_damage"]
    assert result.payable_estimate == 2150.0  # 2400 - 250


@pytest.mark.parametrize(
    "kwargs, reasons",
    [
        ({"incident_date": "2025-12-31"}, ["outside_policy_period"]),
        ({"perils": ["flood"]}, ["peril_not_covered"]),
        ({"amount": 250.0}, ["below_deductible"]),
    ],
)
def test_rule_outs(kwargs, reasons):
    result = check(**kwargs)
    assert result.decision == "not_covered"
    assert result.reasons == reasons
    assert result.payable_estimate == 0.0


@pytest.mark.parametrize(
    "kwargs, reasons",
    [
        ({"perils": ["storm", "flood"]}, ["partly_covered"]),
        ({"amount": 12000.0}, ["above_limit", "high_value"]),
        ({"amount": float(HIGH_VALUE)}, ["high_value"]),
        ({"incident_date": None}, ["missing_incident_date"]),
        ({"perils": []}, ["missing_peril"]),
    ],
)
def test_reviews(kwargs, reasons):
    result = check(**kwargs)
    assert result.decision == "needs_review"
    assert result.reasons == reasons


def test_missing_amount_has_no_estimate():
    result = check(amount=None)
    assert result.decision == "needs_review"
    assert result.reasons == ["missing_amount"]
    assert result.payable_estimate is None


def test_the_estimate_is_capped_at_the_limit():
    assert check(amount=12000.0).payable_estimate == 9750.0  # 10000 - 250


def test_a_rule_out_wins_over_a_review():
    result = check(incident_date="2027-01-15", amount=None)
    assert result.decision == "not_covered"
    assert result.reasons == ["outside_policy_period", "missing_amount"]


def test_policy_period_bounds_are_inclusive():
    assert check(incident_date="2026-01-01").decision == "covered"
    assert check(incident_date="2026-12-31").decision == "covered"


def test_duplicate_perils_count_once():
    assert check(perils=["theft", "theft"]).covered_perils == ["theft"]


def test_a_malformed_date_raises_instead_of_guessing():
    with pytest.raises(ValueError):
        check(incident_date="14/03/2026")
