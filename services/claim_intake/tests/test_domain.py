import base64

import pytest

from claim_intake_service import domain
from conftest import PDF_BYTES, make_body


def test_claim_id_is_deterministic_per_policy_and_document():
    a = domain.claim_id_for("pol_1", b"burst pipe")
    assert a == domain.claim_id_for("pol_1", b"burst pipe")
    assert a != domain.claim_id_for("pol_2", b"burst pipe")
    assert a != domain.claim_id_for("pol_1", b"stolen bicycle")
    assert a.startswith("clm_") and len(a) == 16


def test_claimant_id_is_case_insensitive_on_email():
    assert domain.claimant_id_for("alex@example.com") == domain.claimant_id_for("ALEX@example.com")


def test_parse_request_normalises_email_and_decodes_the_document():
    request = domain.parse_request(make_body())
    assert request.email == "alex@example.com"
    assert request.document_bytes == PDF_BYTES
    assert request.document_extension == "pdf"


def test_parse_request_reports_every_error_at_once():
    with pytest.raises(domain.ValidationError) as exc:
        domain.parse_request({"full_name": " ", "email": "not-an-email", "policy_id": "bad id!"})
    assert len(exc.value.errors) == 4  # name, email, policy_id, document


@pytest.mark.parametrize(
    "document, message",
    [
        ({"content_type": "image/png", "content_base64": "aGVsbG8="}, "content_type"),
        ({"content_type": "text/plain", "content_base64": "%%%"}, "base64"),
        ({"content_type": "text/plain", "content_base64": ""}, "empty"),
        ({"content_type": "application/pdf", "content_base64": "aGVsbG8="}, "not a PDF"),
        (
            {
                "content_type": "text/plain",
                "content_base64": base64.b64encode(b"x" * (domain.MAX_DOCUMENT_BYTES + 1)).decode(),
            },
            "at most",
        ),
    ],
)
def test_parse_request_rejects_bad_documents(document, message):
    with pytest.raises(domain.ValidationError) as exc:
        domain.parse_request(make_body(document=document))
    assert any(message in error for error in exc.value.errors)


def test_build_event_matches_the_published_contract(schemas):
    item = {
        "claim_id": "clm_5f1d7a0c9e2b",
        "policy_id": "pol_1",
        "claimant_id": "clmt_8a3e19c0d4f1",
        "full_name": "Alex Example",
        "email": "alex@example.com",
        "document_bucket": "bucket",
        "document_key": "claims/clm_5f1d7a0c9e2b/document.pdf",
        "document_content_type": "application/pdf",
        "submitted_at": "2026-10-05T18:40:00Z",
        "event_id": domain.new_event_id(),
    }
    envelope = domain.build_event(item)
    schemas["envelope"].validate(envelope)
    schemas["claim-submitted"].validate(envelope["data"])
