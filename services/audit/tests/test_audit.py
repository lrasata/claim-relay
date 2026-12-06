import json

from boto3.dynamodb.conditions import Key

from audit_service import handler as handler_module
from audit_service.handler import handler
from conftest import envelope, sqs_event


def history(table, correlation_id):
    return table.query(KeyConditionExpression=Key("correlation_id").eq(correlation_id))["Items"]


def test_full_history_of_one_claim_reads_in_order(aws):
    submitted = envelope("ClaimSubmitted", "clm_1", "2026-10-05T18:40:00Z", "claim-intake-service")
    parsed = envelope("ClaimDocumentParsed", "clm_1", "2026-10-05T18:40:03Z", "document-parser-service")
    assessed = envelope("CoverageAssessed", "clm_1", "2026-10-05T18:40:05Z", "coverage-check-service")
    other = envelope("ClaimSubmitted", "clm_2", "2026-10-05T18:40:01Z")

    # Delivered out of order and mixed with another claim, as SQS may do.
    assert handler(sqs_event(assessed, other, submitted, parsed), None) == {"batchItemFailures": []}

    items = history(aws["table"], "clm_1")
    assert [i["event_type"] for i in items] == ["ClaimSubmitted", "ClaimDocumentParsed", "CoverageAssessed"]
    assert [i["producer"] for i in items] == ["claim-intake-service", "document-parser-service", "coverage-check-service"]
    assert json.loads(items[0]["envelope"]) == submitted


def test_duplicate_delivery_is_stored_once(aws):
    event = envelope("ClaimDocumentParsed", "clm_1", "2026-10-05T18:40:03Z")
    handler(sqs_event(event), None)
    assert handler(sqs_event(event), None) == {"batchItemFailures": []}
    assert len(history(aws["table"], "clm_1")) == 1


def test_same_timestamp_different_events_are_both_kept(aws):
    a = envelope("ClaimDocumentParsed", "clm_1", "2026-10-05T18:40:03Z")
    b = envelope("CoverageAssessed", "clm_1", "2026-10-05T18:40:03Z")
    handler(sqs_event(a, b), None)
    assert len(history(aws["table"], "clm_1")) == 2


def test_unknown_event_types_are_still_recorded(aws):
    handler(sqs_event(envelope("ClaimClosed", "clm_1", "2026-10-06T09:00:00Z", event_version=3)), None)
    assert history(aws["table"], "clm_1")[0]["event_type"] == "ClaimClosed"


def test_items_expire_after_the_retention_period(aws):
    handler_module.process(json.dumps(envelope("ClaimDocumentParsed", "clm_1", "2026-10-05T18:40:03Z")), received_at=1_000_000)
    item = history(aws["table"], "clm_1")[0]
    assert item["recorded_at"] == 1_000_000
    assert item["expires_at"] == 1_000_000 + 365 * 86400


def test_no_expiry_when_retention_is_off(aws, monkeypatch):
    monkeypatch.setenv("RETENTION_DAYS", "0")
    handler(sqs_event(envelope("ClaimDocumentParsed", "clm_1", "2026-10-05T18:40:03Z")), None)
    assert "expires_at" not in history(aws["table"], "clm_1")[0]


def test_invalid_messages_fail_individually(aws):
    good = envelope("ClaimDocumentParsed", "clm_1", "2026-10-05T18:40:03Z")
    missing_fields = {"event_type": "ClaimDocumentParsed"}
    result = handler(sqs_event("not json", good, missing_fields, "[1, 2]"), None)
    assert result == {
        "batchItemFailures": [{"itemIdentifier": "msg-0"}, {"itemIdentifier": "msg-2"}, {"itemIdentifier": "msg-3"}]
    }
    assert len(history(aws["table"], "clm_1")) == 1
