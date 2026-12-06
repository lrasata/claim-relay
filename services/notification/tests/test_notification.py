from unittest import mock

from botocore.exceptions import ClientError

from conftest import ADJUSTER, SENDER, coverage_assessed, sqs_event
from notification_service import handler as handler_module
from notification_service.handler import handler
from notification_service.message import build_email, console_links

SUBJECT = "Review needed: Home Plus, water damage, EUR 6,400"


def test_email_content():
    email = build_email(coverage_assessed("clm_1")["data"])
    assert email.subject == SUBJECT
    assert "- High-value claim: needs a sign-off." in email.text
    assert "Policy:         Home Plus (pol_home_plus_002)" in email.text
    assert "Cause:          water damage (covered)" in email.text
    assert "Damaged:        building, flooring" in email.text
    assert "Policy terms:   deductible EUR 150, limit EUR 25,000" in email.text
    assert "Estimate:       EUR 6,250" in email.text
    assert "clm_1" in email.text
    assert "Claim clm_1: Home Plus" in email.html


def test_email_lists_every_reason_and_both_kinds_of_peril():
    data = {
        **coverage_assessed("clm_1", reasons=["partly_covered", "missing_incident_date"])["data"],
        "perils": ["flood", "storm"], "covered_perils": ["storm"], "uncovered_perils": ["flood"], "incident_date": None,
    }
    email = build_email(data)
    assert "- Some causes are covered, some aren't." in email.text
    assert "- The document doesn't say when it happened." in email.text
    assert "Cause:          storm (covered); flood (not covered)" in email.text
    assert "Incident date:  not stated" in email.text


def test_email_without_an_amount():
    data = {**coverage_assessed("clm_1", reasons=["missing_amount"])["data"], "amount_claimed": None, "payable_estimate": None}
    email = build_email(data)
    assert email.subject == "Review needed: Home Plus, water damage, amount unknown"
    assert "Estimate:       not possible without an amount" in email.text


def test_email_from_an_event_without_the_optional_fields():
    data = coverage_assessed("clm_1")["data"]
    for field in ("product_name", "damaged_items"):
        del data[field]
    email = build_email(data)
    assert email.subject == "Review needed: pol_home_plus_002, water damage, EUR 6,400"
    assert "Damaged:        none" in email.text


def test_email_links_to_the_document_and_the_claim():
    links = console_links("clm_1", "eu-central-1", "claim-relay-dev-documents-123", "claim-relay-dev-claims")
    email = build_email(coverage_assessed("clm_1")["data"], links)
    assert links.document == (
        "https://s3.console.aws.amazon.com/s3/buckets/claim-relay-dev-documents-123"
        "?region=eu-central-1&prefix=claims/clm_1/"
    )
    assert "table=claim-relay-dev-claims" in links.claim and "pk=clm_1" in links.claim
    assert f"Document:  {links.document}" in email.text
    assert "Open the document" in email.html and "Open the claim" in email.html


def test_html_escapes_values():
    data = {**coverage_assessed("clm_1")["data"], "product_name": "<script>x</script>"}
    assert "<script>" not in build_email(data).html


def test_review_emails_the_adjuster_once_and_logs_it(aws):
    assert handler(sqs_event(coverage_assessed("clm_1")), None) == {"batchItemFailures": []}

    emails = aws["sent_emails"]()
    assert len(emails) == 1
    assert emails[0].source == SENDER
    assert emails[0].destinations["ToAddresses"] == [ADJUSTER]
    assert emails[0].subject == SUBJECT
    assert "Review needed" in emails[0].body  # moto keeps the HTML part when there is one

    item = aws["table"].get_item(Key={"claim_id": "clm_1"})["Item"]
    assert item["status"] == "sent"
    assert item["ses_message_id"] == emails[0].id


def test_duplicate_delivery_sends_one_email(aws):
    incoming = coverage_assessed("clm_1")
    handler(sqs_event(incoming), None)
    assert handler(sqs_event(incoming), None) == {"batchItemFailures": []}
    assert len(aws["sent_emails"]()) == 1


def test_decided_claims_send_nothing(aws):
    result = handler(
        sqs_event(
            coverage_assessed("clm_covered", "covered", []),
            coverage_assessed("clm_out", "not_covered", ["peril_not_covered"]),
        ),
        None,
    )
    assert result == {"batchItemFailures": []}
    assert aws["sent_emails"]() == []
    assert aws["table"].scan()["Count"] == 0


def test_ses_failure_is_retried_and_then_sends(aws):
    incoming = coverage_assessed("clm_1")
    real = handler_module._aws()
    broken_ses = mock.Mock()
    broken_ses.send_email.side_effect = ClientError({"Error": {"Code": "Throttling"}}, "SendEmail")
    with mock.patch.object(handler_module, "_aws", return_value={**real, "ses": broken_ses}):
        assert handler(sqs_event(incoming), None) == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}
    assert aws["table"].get_item(Key={"claim_id": "clm_1"})["Item"]["status"] == "sending"

    assert handler(sqs_event(incoming), None) == {"batchItemFailures": []}
    assert len(aws["sent_emails"]()) == 1
    assert aws["table"].get_item(Key={"claim_id": "clm_1"})["Item"]["status"] == "sent"


def test_unverified_sender_fails_the_message(aws, monkeypatch):
    monkeypatch.setenv("SENDER_EMAIL", "not-verified@example.com")
    result = handler(sqs_event(coverage_assessed("clm_1")), None)
    assert result == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}
    assert aws["sent_emails"]() == []


def test_unknown_event_type_or_version_fails(aws):
    result = handler(
        sqs_event(coverage_assessed("a", event_type="ClaimDocumentParsed"), coverage_assessed("b", event_version=2)), None
    )
    assert len(result["batchItemFailures"]) == 2
    assert aws["sent_emails"]() == []
