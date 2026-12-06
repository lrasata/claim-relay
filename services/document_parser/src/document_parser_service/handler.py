"""Lambda entry point: SQS queue `document-parser` (subscribed to ClaimSubmitted).

For each message:

1. Skip it if this claim's ClaimDocumentParsed event was already published (SQS can
   deliver the same message more than once).
2. Read the claim document from S3 and extract perils, incident date, amount and damaged
   items with the keyword rules in extraction.py.
3. Store the result with `event_published = false`, publish ClaimDocumentParsed, flip the flag.

A crash between 3's steps is retried by SQS and republishes the *stored* result with the
stored event_id, so consumers can de-duplicate. Failures are reported per message
(ReportBatchItemFailures): only the failing message is retried, and after 3 attempts it
moves to the dead-letter queue.
"""

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache

import boto3
from botocore.exceptions import ClientError

from document_parser_service.extraction import parse_claim

EVENT_TYPE = "ClaimDocumentParsed"
EVENT_VERSION = 1
PRODUCER = "document-parser-service"
CONSUMES = ("ClaimSubmitted", 1)

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


@lru_cache(maxsize=1)
def _aws():
    return {
        "table": boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"]),
        "s3": boto3.client("s3"),
        "sns": boto3.client("sns"),
    }


def _log(level: int, message: str, **fields) -> None:
    logger.log(level, json.dumps({"message": message, "service": PRODUCER, **fields}))


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class UnsupportedEvent(Exception):
    """Wrong event type or a newer version than this service understands."""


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
        # Stored by an earlier attempt that crashed before publishing: publish exactly that.
        item = existing
    else:
        document = aws["s3"].get_object(Bucket=data["document"]["bucket"], Key=data["document"]["key"])
        parsed = parse_claim(document["Body"].read(), data["document"]["content_type"])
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
            "extraction_method": "keyword",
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
