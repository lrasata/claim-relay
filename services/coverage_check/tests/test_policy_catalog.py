"""policies.json is checked against the document parser's output, so every covered peril
must be one the parser can actually produce; a typo like "burglary" would never match."""

import importlib.util
import sys
from datetime import date

import pytest

from conftest import POLICIES, SERVICE_DIR

VOCABULARY = SERVICE_DIR.parent / "document_parser" / "src" / "document_parser_service" / "vocabulary.py"


@pytest.fixture(scope="module")
def parser_perils():
    # Loaded by path: it's the document parser's file, not a package installed here.
    spec = importlib.util.spec_from_file_location("document_parser_vocabulary", VOCABULARY)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return set(module.PERILS)


@pytest.mark.parametrize("policy", POLICIES, ids=lambda policy: policy["policy_id"])
def test_covered_perils_are_known_to_the_document_parser(policy, parser_perils):
    assert set(policy["covered_perils"]) - parser_perils == set()


@pytest.mark.parametrize("policy", POLICIES, ids=lambda policy: policy["policy_id"])
def test_policy_figures_make_sense(policy):
    assert date.fromisoformat(policy["valid_from"]) < date.fromisoformat(policy["valid_to"])
    assert 0 <= policy["deductible"] < policy["coverage_limit"]


def test_policy_ids_are_unique():
    ids = [policy["policy_id"] for policy in POLICIES]
    assert len(ids) == len(set(ids))
