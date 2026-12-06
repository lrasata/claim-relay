"""Lambda entry point: SQS queue `document-parser` (subscribed to ClaimSubmitted).

For each message:

1. Skip it if this claim's ClaimDocumentParsed event was already published (SQS can
   deliver the same message more than once).
2. Read the claim document from S3 and extract perils, incident date, amount and damaged
   items, with the extractor EXTRACTOR names:
   - "keyword": the rules in extraction.py;
   - "llm": Bedrock Guardrails masks personal data, then Claude reads the masked text
     (llm_extraction.py).
3. Store the result with `event_published = false`, publish ClaimDocumentParsed, flip the flag.

A crash between 3's steps is retried by SQS and republishes the *stored* result with the
stored event_id, so consumers can de-duplicate and the model isn't asked twice. Failures
are reported per message (ReportBatchItemFailures): only the failing message is retried,
and after 3 attempts it moves to the dead-letter queue. That includes a model or Guardrail
error and a document the Guardrail blocks as a prompt attack: there is no fallback extractor.
"""

import json
import logging
import os
import time
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import lru_cache

import boto3
from anthropic import AnthropicBedrock
from botocore.exceptions import ClientError

from document_parser_service.extraction import ParsedClaim, extract_text, parse_claim
from document_parser_service.llm_extraction import (
    OUTPUT_SCHEMA,
    SYSTEM_PROMPT,
    GuardrailBlocked,
    Usage,
    masked_text,
    metrics_log_line,
    prompt_attack_log_line,
    read_answer,
    user_message,
)

EVENT_TYPE = "ClaimDocumentParsed"
EVENT_VERSION = 1
PRODUCER = "document-parser-service"
CONSUMES = ("ClaimSubmitted", 1)
EXTRACTORS = ("keyword", "llm")
# Extraction needs a few hundred output tokens; the rest is room for adaptive thinking.
MAX_TOKENS = 16000

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


@lru_cache(maxsize=1)
def _aws():
    return {
        "table": boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"]),
        "s3": boto3.client("s3"),
        "sns": boto3.client("sns"),
    }


@lru_cache(maxsize=1)
def _bedrock():
    # Separate from _aws() so the eval can call the model without the service's table.
    # The region comes from AWS_REGION (set by Lambda); the model ID is an EU inference
    # profile, so Bedrock may run the request in any EU region it lists.
    return {
        "guardrails": boto3.client("bedrock-runtime"),
        # SDK retries (with backoff) cover throttling; SQS retries cover the rest.
        "claude": AnthropicBedrock(timeout=60.0, max_retries=2),
    }


def _log(level: int, message: str, **fields) -> None:
    logger.log(level, json.dumps({"message": message, "service": PRODUCER, **fields}))


def _emit(line: str) -> None:
    # print, not the logger: CloudWatch only reads Embedded Metric Format from lines that
    # are pure JSON, and the Lambda log handler prefixes level and request ID.
    print(line, flush=True)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_ms() -> int:
    return int(time.time() * 1000)


class UnsupportedEvent(Exception):
    """Wrong event type or a newer version than this service understands."""


def parse_with_llm(content: bytes, content_type: str, today: date,
                   correlation_id: str | None = None) -> tuple[ParsedClaim, Usage]:
    """Guardrails, then Claude. Also used by the eval (evals/harness.py)."""
    text = extract_text(content, content_type)
    if not text.strip():
        # A scanned PDF has no text layer: nothing to read, so don't pay for a model call.
        return ParsedClaim(perils=[], incident_date=None, amount_claimed=None, damaged_items=[]), Usage(0, 0)

    bedrock = _bedrock()
    guardrail = bedrock["guardrails"].apply_guardrail(
        guardrailIdentifier=os.environ["GUARDRAIL_ID"],
        guardrailVersion=os.environ.get("GUARDRAIL_VERSION", "DRAFT"),
        source="INPUT",
        content=[{"text": {"text": text}}],
    )
    try:
        safe_text = masked_text(guardrail, text)
    except GuardrailBlocked:
        _emit(prompt_attack_log_line(service=PRODUCER, correlation_id=correlation_id, timestamp_ms=_now_ms()))
        raise

    model_id = os.environ["MODEL_ID"]
    started = time.monotonic()
    response = bedrock["claude"].messages.create(
        model=model_id,
        max_tokens=MAX_TOKENS,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_message(safe_text, today)}],
        output_config={
            "effort": os.environ.get("MODEL_EFFORT", "low"),
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
    )
    latency_ms = int((time.monotonic() - started) * 1000)

    answer = next((block.text for block in response.content if block.type == "text"), None)
    parsed = read_answer(response.stop_reason, answer, today)
    usage = Usage(response.usage.input_tokens, response.usage.output_tokens)
    cost = usage.cost_usd(
        float(os.environ.get("MODEL_INPUT_PRICE_PER_MTOK", "0")),
        float(os.environ.get("MODEL_OUTPUT_PRICE_PER_MTOK", "0")),
    )
    _emit(metrics_log_line(
        service=PRODUCER, correlation_id=correlation_id, model_id=model_id, usage=usage,
        latency_ms=latency_ms, cost_usd=cost, timestamp_ms=_now_ms(),
    ))
    return parsed, usage


def extract(content: bytes, content_type: str, correlation_id: str | None) -> tuple[ParsedClaim, dict]:
    """Parse with the configured extractor. Returns the result and what to store about how."""
    extractor = os.environ.get("EXTRACTOR", "keyword")
    if extractor not in EXTRACTORS:
        raise ValueError(f"unknown EXTRACTOR {extractor!r}")  # a config error: fail loudly
    if extractor == "keyword":
        return parse_claim(content, content_type), {"extraction_method": "keyword"}
    parsed, usage = parse_with_llm(content, content_type, date.today(), correlation_id)
    return parsed, {
        "extraction_method": "llm",
        "model_id": os.environ["MODEL_ID"],
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
    }


def build_event(item: dict) -> dict:
    amount = item["amount_claimed"]
    return {
        "event_id": item["event_id"],
        "event_type": EVENT_TYPE,
        "event_version": EVENT_VERSION,
        "occurred_at": item["parsed_at"],
        "correlation_id": item["claim_id"],
        "producer": PRODUCER,
        "data": {
            "claim_id": item["claim_id"],
            "policy_id": item["policy_id"],
            "perils": list(item["perils"]),
            "incident_date": item["incident_date"],
            "amount_claimed": None if amount is None else float(amount),
            "damaged_items": list(item["damaged_items"]),
            "parsed_at": item["parsed_at"],
            "extraction_method": item.get("extraction_method", "keyword"),
        },
    }


def process(envelope: dict) -> str:
    """Handle one ClaimSubmitted envelope. Returns what happened, for logs and tests."""
    if (envelope.get("event_type"), envelope.get("event_version")) != CONSUMES:
        raise UnsupportedEvent(f"{envelope.get('event_type')} v{envelope.get('event_version')}")

    aws = _aws()
    data = envelope["data"]
    claim_id = data["claim_id"]

    existing = aws["table"].get_item(Key={"claim_id": claim_id}, ConsistentRead=True).get("Item")
    if existing and existing["event_published"]:
        return "duplicate"

    if existing:
        # Stored by an earlier attempt that crashed before publishing: publish exactly that,
        # rather than parsing again (a model can answer differently, and costs money).
        item = existing
    else:
        document = aws["s3"].get_object(Bucket=data["document"]["bucket"], Key=data["document"]["key"])
        parsed, how = extract(document["Body"].read(), data["document"]["content_type"], claim_id)
        item = {
            "claim_id": claim_id,
            "policy_id": data["policy_id"],
            "perils": parsed.perils,
            "incident_date": parsed.incident_date,
            "amount_claimed": None if parsed.amount_claimed is None else Decimal(str(parsed.amount_claimed)),
            "damaged_items": parsed.damaged_items,
            "source_event_id": envelope["event_id"],
            "event_id": str(uuid.uuid4()),
            "parsed_at": _utc_now(),
            "event_published": False,
            **how,
        }
        try:
            aws["table"].put_item(Item=item, ConditionExpression="attribute_not_exists(claim_id)")
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return "duplicate"  # a concurrent delivery of the same message won the race
            raise

    aws["sns"].publish(
        TopicArn=os.environ["TOPIC_ARN"],
        Message=json.dumps(build_event(item)),
        MessageAttributes={
            "event_type": {"DataType": "String", "StringValue": EVENT_TYPE},
            "event_version": {"DataType": "Number", "StringValue": str(EVENT_VERSION)},
        },
    )
    aws["table"].update_item(
        Key={"claim_id": claim_id},
        UpdateExpression="SET event_published = :true",
        ExpressionAttributeValues={":true": True},
    )
    _log(
        logging.INFO,
        "claim document parsed",
        correlation_id=claim_id,
        event_id=item["event_id"],
        extraction_method=item.get("extraction_method", "keyword"),
        perils=list(item["perils"]),
        amount_found=item["amount_claimed"] is not None,
    )
    return "published"


def handler(event: dict, context: object) -> dict:
    failures = []
    for record in event.get("Records", []):
        correlation_id = None
        try:
            envelope = json.loads(record["body"])
            correlation_id = envelope.get("correlation_id")
            outcome = process(envelope)
            if outcome == "duplicate":
                _log(logging.INFO, "duplicate delivery skipped", correlation_id=correlation_id)
        except Exception as exc:
            _log(
                logging.ERROR,
                "processing failed",
                correlation_id=correlation_id,
                message_id=record.get("messageId"),
                error=f"{type(exc).__name__}: {exc}",
            )
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
