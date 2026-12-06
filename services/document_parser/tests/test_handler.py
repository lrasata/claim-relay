import json
from types import SimpleNamespace
from unittest import mock

import pytest
from botocore.exceptions import ClientError

from conftest import claim_submitted, sqs_event
from document_parser_service import handler as handler_module
from document_parser_service.handler import handler
from pdfs import make_pdf

DOCUMENT = (
    b"A pipe burst in the bathroom on 28 September 2026. The water soaked the parquet and the ceiling below.\n"
    b"Total claimed: EUR 3,450"
)
CLAUDE_ANSWER = {"perils": ["water_damage"], "incident_date": "2026-09-28", "amount_claimed": 3450, "damaged_items": ["building", "flooring"]}


@pytest.fixture
def llm(monkeypatch):
    """The "llm" extractor with fake Bedrock clients: Guardrails masks the email, Claude
    returns CLAUDE_ANSWER. Tests can change `guardrail_response` or `stop_reason`."""
    monkeypatch.setenv("EXTRACTOR", "llm")
    monkeypatch.setenv("MODEL_ID", "eu.anthropic.claude-haiku-5-5")
    monkeypatch.setenv("GUARDRAIL_ID", "gr123")
    state = {
        "guardrail_response": {"action": "GUARDRAIL_INTERVENED", "outputs": [{"text": "{EMAIL} burst pipe"}], "assessments": []},
        "stop_reason": "end_turn",
    }
    guardrails = mock.Mock()
    guardrails.apply_guardrail.side_effect = lambda **kwargs: state["guardrail_response"]
    claude = mock.Mock()
    claude.messages.create.side_effect = lambda **kwargs: SimpleNamespace(
        content=[SimpleNamespace(type="text", text=json.dumps(CLAUDE_ANSWER))],
        stop_reason=state["stop_reason"],
        usage=SimpleNamespace(input_tokens=1200, output_tokens=80),
    )
    monkeypatch.setattr(handler_module, "_bedrock", lambda: {"guardrails": guardrails, "claude": claude})
    return SimpleNamespace(guardrails=guardrails, claude=claude, state=state)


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


def test_keyword_is_the_default_extractor(aws, schemas):
    key = aws["upload_document"]("clm_1", DOCUMENT)

    handler(sqs_event(claim_submitted("clm_1", key)), None)

    data = aws["published_events"]()[0]["data"]
    schemas["claim-document-parsed"].validate(data)
    assert data["extraction_method"] == "keyword"


def test_llm_extractor_masks_then_asks_claude(aws, schemas, llm):
    key = aws["upload_document"]("clm_1", b"jordan@example.com burst pipe")

    assert handler(sqs_event(claim_submitted("clm_1", key)), None) == {"batchItemFailures": []}

    guardrail_call = llm.guardrails.apply_guardrail.call_args.kwargs
    assert guardrail_call["source"] == "INPUT"
    assert guardrail_call["guardrailIdentifier"] == "gr123"
    model_call = llm.claude.messages.create.call_args.kwargs
    assert model_call["model"] == "eu.anthropic.claude-haiku-5-5"
    prompt = model_call["messages"][0]["content"]
    assert "{EMAIL} burst pipe" in prompt
    assert "jordan@example.com" not in prompt  # only masked text reaches the model
    assert model_call["output_config"]["format"]["type"] == "json_schema"

    data = aws["published_events"]()[0]["data"]
    schemas["claim-document-parsed"].validate(data)
    assert data["perils"] == ["water_damage"]
    assert data["incident_date"] == "2026-09-28"
    assert data["amount_claimed"] == 3450.0
    assert data["extraction_method"] == "llm"
    item = aws["table"].get_item(Key={"claim_id": "clm_1"})["Item"]
    assert item["model_id"] == "eu.anthropic.claude-haiku-5-5"
    assert (item["input_tokens"], item["output_tokens"]) == (1200, 80)


def test_llm_retry_publishes_the_stored_result_without_asking_again(aws, llm):
    key = aws["upload_document"]("clm_1", DOCUMENT)
    incoming = claim_submitted("clm_1", key)

    real = handler_module._aws()
    broken_sns = mock.Mock()
    broken_sns.publish.side_effect = ClientError({"Error": {"Code": "InternalError"}}, "Publish")
    with mock.patch.object(handler_module, "_aws", return_value={**real, "sns": broken_sns}):
        handler(sqs_event(incoming), None)

    assert handler(sqs_event(incoming), None) == {"batchItemFailures": []}
    assert llm.claude.messages.create.call_count == 1  # the retry reused the stored answer
    assert aws["published_events"]()[0]["data"]["extraction_method"] == "llm"


def test_a_blocked_document_fails_without_calling_the_model(aws, llm):
    llm.state["guardrail_response"] = {
        "action": "GUARDRAIL_INTERVENED",
        "outputs": [{"text": "Blocked."}],
        "assessments": [{"contentPolicy": {"filters": [{"type": "PROMPT_ATTACK", "action": "BLOCKED"}]}}],
    }
    key = aws["upload_document"]("clm_1", DOCUMENT)

    result = handler(sqs_event(claim_submitted("clm_1", key)), None)

    assert result == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}  # retried, then the DLQ
    llm.claude.messages.create.assert_not_called()
    assert aws["published_events"]() == []


def test_a_refusal_fails_the_message(aws, llm):
    llm.state["stop_reason"] = "refusal"
    key = aws["upload_document"]("clm_1", DOCUMENT)

    assert handler(sqs_event(claim_submitted("clm_1", key)), None) == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}
    assert aws["table"].get_item(Key={"claim_id": "clm_1"}).get("Item") is None


def test_a_document_without_text_skips_the_model(aws, llm):
    key = aws["upload_document"]("clm_1", b"   \n ")

    handler(sqs_event(claim_submitted("clm_1", key)), None)

    llm.guardrails.apply_guardrail.assert_not_called()
    llm.claude.messages.create.assert_not_called()
    assert aws["published_events"]()[0]["data"]["perils"] == []


def test_unknown_extractor_is_a_loud_config_error(aws, monkeypatch):
    monkeypatch.setenv("EXTRACTOR", "regex-v2")
    key = aws["upload_document"]("clm_1", DOCUMENT)

    assert handler(sqs_event(claim_submitted("clm_1", key)), None) == {"batchItemFailures": [{"itemIdentifier": "msg-0"}]}
