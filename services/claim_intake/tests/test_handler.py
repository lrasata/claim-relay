import json
from unittest import mock

import pytest
from botocore.exceptions import ClientError

from claim_intake_service import domain, handler as handler_module
from claim_intake_service.handler import handler
from conftest import BUCKET, PDF_BYTES, api_event, make_body, text_document

CLAIM_ID = domain.claim_id_for("pol_home_plus_002", PDF_BYTES)


def call(body, **kwargs):
    response = handler(api_event(body, **kwargs), None)
    return response["statusCode"], json.loads(response["body"])


def test_new_claim_is_stored_and_published(aws, schemas):
    status, body = call(make_body())

    assert status == 201
    assert body["status"] == "submitted"
    assert body["claim_id"] == CLAIM_ID

    item = aws["table"].get_item(Key={"claim_id": CLAIM_ID})["Item"]
    assert item["event_published"] is True
    assert item["email"] == "alex@example.com"

    document = aws["s3"].get_object(Bucket=BUCKET, Key=f"claims/{CLAIM_ID}/document.pdf")
    assert document["Body"].read() == PDF_BYTES
    assert document["ContentType"] == "application/pdf"

    events = aws["published_events"]()
    assert len(events) == 1
    envelope = events[0]
    schemas["envelope"].validate(envelope)
    schemas["claim-submitted"].validate(envelope["data"])
    assert envelope["event_type"] == "ClaimSubmitted"
    assert envelope["correlation_id"] == CLAIM_ID
    assert envelope["event_id"] == item["event_id"]


def test_duplicate_submission_returns_original_and_publishes_nothing(aws):
    first_status, first = call(make_body())
    aws["published_events"]()  # drain the first event

    second_status, second = call(make_body(email="alex@EXAMPLE.com", full_name="Alex Again"))

    assert (first_status, second_status) == (201, 200)
    assert second["status"] == "already_submitted"
    assert second["claim_id"] == first["claim_id"]
    assert second["submitted_at"] == first["submitted_at"]
    assert aws["published_events"]() == []
    item = aws["table"].get_item(Key={"claim_id": first["claim_id"]})["Item"]
    assert item["full_name"] == "Alex Example"  # the original is never overwritten


def test_a_new_document_on_the_same_policy_is_a_new_claim(aws):
    _, first = call(make_body(document=text_document("Burst pipe in the kitchen")))
    status, second = call(make_body(document=text_document("Bicycle stolen from the garage")))

    assert status == 201
    assert first["claim_id"] != second["claim_id"]
    assert first["claimant_id"] == second["claimant_id"]
    assert len(aws["published_events"]()) == 2


def test_retry_after_crash_before_publish_publishes_once_with_same_event_id(aws, schemas):
    real = handler_module._aws()
    broken_sns = mock.Mock()
    broken_sns.publish.side_effect = ClientError({"Error": {"Code": "InternalError"}}, "Publish")
    with mock.patch.object(handler_module, "_aws", return_value={**real, "sns": broken_sns}):
        with pytest.raises(ClientError):
            call(make_body())

    stored = aws["table"].get_item(Key={"claim_id": CLAIM_ID})["Item"]
    assert stored["event_published"] is False
    assert aws["published_events"]() == []

    status, body = call(make_body())

    assert status == 200
    assert body["status"] == "submitted"
    events = aws["published_events"]()
    assert len(events) == 1
    assert events[0]["event_id"] == stored["event_id"]
    assert events[0]["occurred_at"] == stored["submitted_at"]
    assert aws["table"].get_item(Key={"claim_id": CLAIM_ID})["Item"]["event_published"] is True


def test_text_document_gets_txt_extension(aws):
    status, body = call(make_body(document=text_document("Storm damage to the roof")))
    assert status == 201
    obj = aws["s3"].get_object(Bucket=BUCKET, Key=f"claims/{body['claim_id']}/document.txt")
    assert obj["Body"].read() == b"Storm damage to the roof"


def test_base64_encoded_api_gateway_body_is_accepted(aws):
    status, _ = call(make_body(), base64_encoded=True)
    assert status == 201


@pytest.mark.parametrize("raw", ["not json", "[1, 2]", ""])
def test_malformed_body_is_a_400_and_touches_nothing(aws, raw):
    status, body = call(raw)
    assert status == 400
    assert body["error"] == "validation_failed"
    assert aws["table"].scan()["Count"] == 0
    assert aws["published_events"]() == []


def test_invalid_fields_are_a_400_listing_each_problem(aws):
    status, body = call(make_body(email="nope", policy_id=""))
    assert status == 400
    assert len(body["details"]) == 2
