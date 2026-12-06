from unittest import mock

from botocore.exceptions import ClientError

from conftest import claim_document_parsed, sqs_event
from coverage_check_service import handler as handler_module
from coverage_check_service.handler import handler


def test_assesses_claim_stores_it_and_publishes(aws, schemas):
    incoming = claim_document_parsed("clm_1", ["water_damage"], amount=3450.0)

    assert handler(sqs_event(incoming), None) == {"batchItemFailures": []}

    [(envelope, attributes)] = aws["published"]()
    schemas["envelope"].validate(envelope)
    schemas["coverage-assessed"].validate(envelope["data"])
    assert envelope["event_type"] == "CoverageAssessed"
    assert envelope["correlation_id"] == "clm_1"
    data = envelope["data"]
    assert data["decision"] == "covered"
    assert data["reasons"] == []
    assert data["payable_estimate"] == 3300.0  # 3450 - 150
    # Context for the adjuster email, from the policy catalogue and the parsed document.
    assert data["product_name"] == "Home Plus"
    assert (data["deductible"], data["coverage_limit"]) == (150.0, 25000.0)
    assert data["damaged_items"] == ["flooring"]
    assert attributes["decision"]["StringValue"] == "covered"

    item = aws["assessments"].get_item(Key={"claim_id": "clm_1"})["Item"]
    assert item["event_published"] is True
    assert item["source_event_id"] == incoming["event_id"]
    assert item["event_id"] == envelope["event_id"]


def test_not_covered_is_still_published(aws, schemas):
    handler(sqs_event(claim_document_parsed("clm_eq", ["earthquake"])), None)

    data = aws["published_events"]()[0]["data"]
    schemas["coverage-assessed"].validate(data)
    assert data["decision"] == "not_covered"
    assert data["reasons"] == ["peril_not_covered"]
    assert data["uncovered_perils"] == ["earthquake"]
    assert data["payable_estimate"] == 0.0


def test_missing_facts_need_a_review(aws, schemas):
    incoming = claim_document_parsed("clm_1", [], amount=None, incident_date=None)
    handler(sqs_event(incoming), None)

    data = aws["published_events"]()[0]["data"]
    schemas["coverage-assessed"].validate(data)
    assert data["decision"] == "needs_review"
    assert data["reasons"] == ["missing_incident_date", "missing_amount", "missing_peril"]
    assert data["payable_estimate"] is None


def test_each_policy_uses_its_own_terms(aws):
    handler(sqs_event(
        claim_document_parsed("clm_plus", ["flood"]),
        claim_document_parsed("clm_basic", ["flood"], policy_id="pol_home_basic_001"),
    ), None)

    decisions = {e["correlation_id"]: e["data"]["decision"] for e in aws["published_events"]()}
    assert decisions == {"clm_plus": "covered", "clm_basic": "not_covered"}


def test_duplicate_delivery_publishes_once(aws):
    incoming = claim_document_parsed("clm_1", ["theft"])
    handler(sqs_event(incoming), None)
    assert handler(sqs_event(incoming), None) == {"batchItemFailures": []}
    assert len(aws["published_events"]()) == 1


def test_retry_after_crash_before_publish_reuses_event_id(aws):
    incoming = claim_document_parsed("clm_1", ["theft"])
    real = handler_module._aws()
    broken_sns = mock.Mock()
    broken_sns.publish.side_effect = ClientError({"Error": {"Code": "InternalError"}}, "Publish")
    with mock.patch.object(handler_module, "_aws", return_value={**real, "sns": broken_sns}):
        assert handler(sqs_event(incoming), None) == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}

    stored = aws["assessments"].get_item(Key={"claim_id": "clm_1"})["Item"]
    assert stored["event_published"] is False

    assert handler(sqs_event(incoming), None) == {"batchItemFailures": []}
    events = aws["published_events"]()
    assert len(events) == 1
    assert events[0]["event_id"] == stored["event_id"]
    assert events[0]["occurred_at"] == stored["assessed_at"]


def test_unknown_policy_fails_only_its_message(aws):
    good = claim_document_parsed("clm_good", ["theft"])
    unknown = claim_document_parsed("clm_unknown", ["theft"], policy_id="pol_does_not_exist")

    result = handler(sqs_event(unknown, good), None)

    assert result == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}
    assert [e["correlation_id"] for e in aws["published_events"]()] == ["clm_good"]
    assert "Item" not in aws["assessments"].get_item(Key={"claim_id": "clm_unknown"})


def test_unknown_event_type_or_version_fails(aws):
    wrong_type = claim_document_parsed("clm_1", ["theft"], event_type="ClaimSubmitted")
    newer_version = claim_document_parsed("clm_1", ["theft"], event_version=2)

    assert len(handler(sqs_event(wrong_type, newer_version), None)["batchItemFailures"]) == 2
    assert aws["published_events"]() == []
