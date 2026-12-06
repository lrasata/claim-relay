"""Lambda entry point: SQS queue `coverage-check` (subscribed to ClaimDocumentParsed).

For each message:

1. Skip it if this claim's CoverageAssessed event was already published.
2. Look up the policy in the service's own `policies` table.
3. Apply the coverage rules, store the assessment with `event_published = false`, publish
   CoverageAssessed, flip the flag.

Same reliability pattern as the document parser: a crash before publishing is finished by
the SQS retry with the stored event_id, and failures are reported per message.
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

from coverage_check_service.coverage import Policy, assess

EVENT_TYPE = "CoverageAssessed"
EVENT_VERSION = 1
PRODUCER = "coverage-check-service"
CONSUMES = ("ClaimDocumentParsed", 1)

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


@lru_cache(maxsize=1)
def _aws():
    dynamodb = boto3.resource("dynamodb")
    return {
        "assessments": dynamodb.Table(os.environ["ASSESSMENTS_TABLE"]),
        "policies": dynamodb.Table(os.environ["POLICIES_TABLE"]),
        "sns": boto3.client("sns"),
    }


def _log(level: int, message: str, **fields) -> None:
    logger.log(level, json.dumps({"message": message, "service": PRODUCER, **fields}))


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _decimal(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _float(value) -> float | None:
    return None if value is None else float(value)


class UnsupportedEvent(Exception):
    """Wrong event type or a newer version than this service understands."""


class UnknownPolicy(Exception):
    """The claim refers to a policy this service doesn't have."""


def build_event(item: dict) -> dict:
    return {
        "event_id": item["event_id"],
        "event_type": EVENT_TYPE,
        "event_version": EVENT_VERSION,
        "occurred_at": item["assessed_at"],
        "correlation_id": item["claim_id"],
        "producer": PRODUCER,
        "data": {
            "claim_id": item["claim_id"],
            "policy_id": item["policy_id"],
            "product_name": item["product_name"],
            "damaged_items": list(item["damaged_items"]),
            "decision": item["decision"],
            "reasons": list(item["reasons"]),
            "perils": list(item["perils"]),
            "covered_perils": list(item["covered_perils"]),
            "uncovered_perils": list(item["uncovered_perils"]),
            "incident_date": item["incident_date"],
            "amount_claimed": _float(item["amount_claimed"]),
            "deductible": _float(item["deductible"]),
            "coverage_limit": _float(item["coverage_limit"]),
            "payable_estimate": _float(item["payable_estimate"]),
            "assessed_at": item["assessed_at"],
        },
    }


def load_policy(policy_id: str) -> Policy:
    item = _aws()["policies"].get_item(Key={"policy_id": policy_id}).get("Item")
    if not item:
        raise UnknownPolicy(policy_id)
    return Policy(
        policy_id=policy_id,
        covered_perils=tuple(item.get("covered_perils", [])),
        deductible=float(item["deductible"]),
        coverage_limit=float(item["coverage_limit"]),
        valid_from=item["valid_from"],
        valid_to=item["valid_to"],
        product_name=item.get("product_name", ""),
    )


def process(envelope: dict) -> str:
    """Handle one ClaimDocumentParsed envelope. Returns what happened, for logs and tests."""
    if (envelope.get("event_type"), envelope.get("event_version")) != CONSUMES:
        raise UnsupportedEvent(f"{envelope.get('event_type')} v{envelope.get('event_version')}")

    aws = _aws()
    data = envelope["data"]
    claim_id = data["claim_id"]

    existing = aws["assessments"].get_item(Key={"claim_id": claim_id}, ConsistentRead=True).get("Item")
    if existing and existing["event_published"]:
        return "duplicate"

    policy = load_policy(data["policy_id"])
    amount = data.get("amount_claimed")
    result = assess(data["perils"], data.get("incident_date"), amount, policy)

    item = {
        "claim_id": claim_id,
        "policy_id": data["policy_id"],
        # Carried along so the adjuster email can name the product and what was damaged,
        # without the notification service reading other services' tables.
        "product_name": policy.product_name,
        "damaged_items": data.get("damaged_items", []),
        "decision": result.decision,
        "reasons": result.reasons,
        "perils": sorted(set(data["perils"])),
        "covered_perils": result.covered_perils,
        "uncovered_perils": result.uncovered_perils,
        "incident_date": data.get("incident_date"),
        "amount_claimed": _decimal(amount),
        "deductible": _decimal(policy.deductible),
        "coverage_limit": _decimal(policy.coverage_limit),
        "payable_estimate": _decimal(result.payable_estimate),
        "source_event_id": envelope["event_id"],
        "event_id": existing["event_id"] if existing else str(uuid.uuid4()),
        "assessed_at": existing["assessed_at"] if existing else _utc_now(),
        "event_published": False,
    }
    try:
        aws["assessments"].put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(claim_id) OR event_published = :false",
            ExpressionAttributeValues={":false": False},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "duplicate"
        raise

    aws["sns"].publish(
        TopicArn=os.environ["TOPIC_ARN"],
        Message=json.dumps(build_event(item)),
        MessageAttributes={
            "event_type": {"DataType": "String", "StringValue": EVENT_TYPE},
            "event_version": {"DataType": "Number", "StringValue": str(EVENT_VERSION)},
            # The notification queue's SNS filter reads this, so only reviews reach it.
            "decision": {"DataType": "String", "StringValue": result.decision},
        },
    )
    aws["assessments"].update_item(
        Key={"claim_id": claim_id},
        UpdateExpression="SET event_published = :true",
        ExpressionAttributeValues={":true": True},
    )
    _log(
        logging.INFO,
        "coverage assessed",
        correlation_id=claim_id,
        event_id=item["event_id"],
        policy_id=data["policy_id"],
        decision=result.decision,
        reasons=result.reasons,
    )
    return "published"


def handler(event: dict, context: object) -> dict:
    failures = []
    for record in event.get("Records", []):
        correlation_id = None
        try:
            envelope = json.loads(record["body"])
            correlation_id = envelope.get("correlation_id")
            if process(envelope) == "duplicate":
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
