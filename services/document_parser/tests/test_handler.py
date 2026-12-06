import json
from unittest import mock

from botocore.exceptions import ClientError

from conftest import claim_submitted, sqs_event
from document_parser_service import handler as handler_module
from document_parser_service.handler import handler
from pdfs import make_pdf

DOCUMENT = (
    b"A pipe burst in the bathroom on 28 September 2026. The water soaked the parquet and the ceiling below.\n"
    b"Total claimed: EUR 3,450"
)


def test_parses_document_stores_result_and_publishes(aws, schemas):
    key = aws["upload_document"]("clm_1", DOCUMENT)
    incoming = claim_submitted("clm_1", key)

    result = handler(sqs_event(incoming), None)

    assert result == {"batchItemFailures": []}
    events = aws["published_events"]()
    assert len(events) == 1
    envelope = events[0]
    schemas["envelope"].validate(envelope)
    schemas["claim-document-parsed"].validate(envelope["data"])
    assert envelope["event_type"] == "ClaimDocumentParsed"
    assert envelope["correlation_id"] == "clm_1"
    data = envelope["data"]
    assert data["policy_id"] == "pol_home_plus_002"
    assert data["perils"] == ["water_damage"]
    assert data["incident_date"] == "2026-09-28"
    assert data["amount_claimed"] == 3450.0
    assert data["damaged_items"] == ["building", "flooring"]
    assert data["extraction_method"] == "keyword"
    assert "Alex" not in json.dumps(envelope)  # no claimant details after ClaimSubmitted

    item = aws["table"].get_item(Key={"claim_id": "clm_1"})["Item"]
    assert item["event_published"] is True
    assert item["source_event_id"] == incoming["event_id"]
    assert item["event_id"] == envelope["event_id"]


def test_pdf_document(aws, schemas):
    pdf = make_pdf(["Our bicycle was stolen from the garage.", "No date or amount yet."])
    key = aws["upload_document"]("clm_pdf", pdf, "application/pdf")

    handler(sqs_event(claim_submitted("clm_pdf", key, "application/pdf")), None)

    data = aws["published_events"]()[0]["data"]
    schemas["claim-document-parsed"].validate(data)
    assert data["perils"] == ["theft"]
    assert data["incident_date"] is None
    assert data["amount_claimed"] is None
    assert data["damaged_items"] == ["bicycle"]


def test_duplicate_delivery_publishes_once(aws):
    key = aws["upload_document"]("clm_1", DOCUMENT)
    incoming = claim_submitted("clm_1", key)

    handler(sqs_event(incoming), None)
    result = handler(sqs_event(incoming), None)

    assert result == {"batchItemFailures": []}
    assert len(aws["published_events"]()) == 1


def test_retry_after_crash_before_publish_reuses_event_id(aws):
    key = aws["upload_document"]("clm_1", DOCUMENT)
    incoming = claim_submitted("clm_1", key)

    real = handler_module._aws()
    broken_sns = mock.Mock()
    broken_sns.publish.side_effect = ClientError({"Error": {"Code": "InternalError"}}, "Publish")
    with mock.patch.object(handler_module, "_aws", return_value={**real, "sns": broken_sns}):
        assert handler(sqs_event(incoming), None) == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}

    stored = aws["table"].get_item(Key={"claim_id": "clm_1"})["Item"]
    assert stored["event_published"] is False

    assert handler(sqs_event(incoming), None) == {"batchItemFailures": []}
    events = aws["published_events"]()
    assert len(events) == 1
    assert events[0]["event_id"] == stored["event_id"]
    assert events[0]["occurred_at"] == stored["parsed_at"]


def test_only_failing_messages_are_reported(aws):
    good_key = aws["upload_document"]("clm_good", DOCUMENT)
    good = claim_submitted("clm_good", good_key)
    missing = claim_submitted("clm_missing", "claims/clm_missing/document.txt")
    corrupt_key = aws["upload_document"]("clm_corrupt", b"%PDF-1.4 garbage", "application/pdf")
    corrupt = claim_submitted("clm_corrupt", corrupt_key, "application/pdf")

    result = handler(sqs_event(missing, good, corrupt), None)

    assert result == {"batchItemFailures": [{"itemIdentifier": "msg-0"}, {"itemIdentifier": "msg-2"}]}
    events = aws["published_events"]()
    assert [e["correlation_id"] for e in events] == ["clm_good"]


def test_unknown_event_type_or_version_fails_instead_of_guessing(aws):
    key = aws["upload_document"]("clm_1", DOCUMENT)
    wrong_type = claim_submitted("clm_1", key, event_type="ClaimDocumentParsed")
    newer_version = claim_submitted("clm_1", key, event_version=2)
    not_json = {"Records": [{"messageId": "msg-x", "body": "not json"}]}

    assert len(handler(sqs_event(wrong_type, newer_version), None)["batchItemFailures"]) == 2
    assert handler(not_json, None) == {"batchItemFailures": [{"itemIdentifier": "msg-x"}]}
    assert aws["published_events"]() == []
