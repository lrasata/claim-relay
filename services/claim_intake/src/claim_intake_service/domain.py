"""Pure logic: request validation, IDs and the event envelope. No AWS calls here."""

import base64
import binascii
import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

MAX_DOCUMENT_BYTES = 2 * 1024 * 1024  # 2 MB; API Gateway and Lambda payload limits are higher, claim letters aren't
ALLOWED_DOCUMENT_TYPES = {"application/pdf": "pdf", "text/plain": "txt"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
POLICY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

EVENT_TYPE = "ClaimSubmitted"
EVENT_VERSION = 1
PRODUCER = "claim-intake-service"


class ValidationError(Exception):
    """The request is malformed. Maps to HTTP 400."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class ClaimRequest:
    full_name: str
    email: str
    policy_id: str
    document_content_type: str
    document_bytes: bytes

    @property
    def document_extension(self) -> str:
        return ALLOWED_DOCUMENT_TYPES[self.document_content_type]


def parse_request(body: object) -> ClaimRequest:
    """Validate the JSON body of POST /claims. Collects every error, not just the first.

    The policy ID is only checked for shape: policies belong to the coverage check, so an
    unknown policy is found (and dead-lettered) there, not here.
    """
    if not isinstance(body, dict):
        raise ValidationError(["body must be a JSON object"])

    errors = []

    full_name = body.get("full_name")
    if not isinstance(full_name, str) or not full_name.strip():
        errors.append("full_name is required")
    elif len(full_name) > 200:
        errors.append("full_name must be at most 200 characters")

    email = body.get("email")
    if not isinstance(email, str) or not EMAIL_RE.match(email.strip()):
        errors.append("email must be a valid email address")

    policy_id = body.get("policy_id")
    if not isinstance(policy_id, str) or not POLICY_ID_RE.match(policy_id):
        errors.append("policy_id must be 1-64 letters, digits, '-' or '_'")

    document = body.get("document")
    document_bytes = b""
    content_type = None
    if not isinstance(document, dict):
        errors.append("document is required: {content_type, content_base64}")
    else:
        content_type = document.get("content_type")
        if content_type not in ALLOWED_DOCUMENT_TYPES:
            errors.append(f"document.content_type must be one of {sorted(ALLOWED_DOCUMENT_TYPES)}")
        try:
            document_bytes = base64.b64decode(document.get("content_base64") or "", validate=True)
        except (binascii.Error, TypeError, ValueError):
            errors.append("document.content_base64 must be valid base64")
        if not document_bytes:
            errors.append("document must not be empty")
        elif len(document_bytes) > MAX_DOCUMENT_BYTES:
            errors.append(f"document must be at most {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB")
        elif content_type == "application/pdf" and not document_bytes.startswith(b"%PDF-"):
            errors.append("document is not a PDF file")

    if errors:
        raise ValidationError(errors)

    return ClaimRequest(
        full_name=full_name.strip(),
        email=email.strip().lower(),
        policy_id=policy_id,
        document_content_type=content_type,
        document_bytes=document_bytes,
    )


def _short_hash(value: str | bytes) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()[:12]


def claimant_id_for(email: str) -> str:
    return f"clmt_{_short_hash(email.lower())}"


def claim_id_for(policy_id: str, document: bytes) -> str:
    """Deterministic, so the same document submitted twice for the same policy (a double
    click, a client retry) gets the same ID. A new document is a new claim."""
    return f"clm_{_short_hash(policy_id + '|' + hashlib.sha256(document).hexdigest())}"


def document_key_for(claim_id: str, extension: str) -> str:
    return f"claims/{claim_id}/document.{extension}"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_event_id() -> str:
    return str(uuid.uuid4())


def build_event(claim: dict) -> dict:
    """Build the ClaimSubmitted envelope from a stored claim item.

    The event_id and timestamps come from the stored item, so republishing after a crash
    produces the exact same event and consumers can de-duplicate it.
    """
    return {
        "event_id": claim["event_id"],
        "event_type": EVENT_TYPE,
        "event_version": EVENT_VERSION,
        "occurred_at": claim["submitted_at"],
        "correlation_id": claim["claim_id"],
        "producer": PRODUCER,
        "data": {
            "claim_id": claim["claim_id"],
            "policy_id": claim["policy_id"],
            "claimant": {
                "claimant_id": claim["claimant_id"],
                "full_name": claim["full_name"],
                "email": claim["email"],
            },
            "document": {
                "bucket": claim["document_bucket"],
                "key": claim["document_key"],
                "content_type": claim["document_content_type"],
            },
            "submitted_at": claim["submitted_at"],
        },
    }
