import json
import uuid
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from coverage_check_service import handler as handler_module

REGION = "eu-central-1"
SERVICE_DIR = Path(__file__).resolve().parents[1]
EVENTS_DIR = SERVICE_DIR.parents[1] / "docs" / "events"
POLICIES = json.loads((SERVICE_DIR / "policies.json").read_text())


@pytest.fixture
def aws(monkeypatch):
    """Fake AWS (moto): assessments and policies tables (policies seeded from policies.json,
    as Terraform does), the coverage-assessed topic, and a queue subscribed to it."""
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)

    with mock_aws():
        dynamodb = boto3.resource("dynamodb")

        def create_table(name, key):
            return dynamodb.create_table(
                TableName=name,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )

        assessments = create_table("claim-relay-test-assessments", "claim_id")
        policies = create_table("claim-relay-test-policies", "policy_id")
        for policy in POLICIES:
            policies.put_item(Item=policy)

        sns = boto3.client("sns")
        topic_arn = sns.create_topic(Name="claim-relay-test-coverage-assessed")["TopicArn"]
        sqs = boto3.client("sqs")
        queue_url = sqs.create_queue(QueueName="claim-relay-test-notification")["QueueUrl"]
        queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        sns.subscribe(
            TopicArn=topic_arn, Protocol="sqs", Endpoint=queue_arn, Attributes={"RawMessageDelivery": "true"}
        )

        monkeypatch.setenv("ASSESSMENTS_TABLE", "claim-relay-test-assessments")
        monkeypatch.setenv("POLICIES_TABLE", "claim-relay-test-policies")
        monkeypatch.setenv("TOPIC_ARN", topic_arn)
        handler_module._aws.cache_clear()

        def published():
            """(envelope, message attributes) of every published event."""
            messages = sqs.receive_message(
                QueueUrl=queue_url, MaxNumberOfMessages=10, MessageAttributeNames=["All"]
            ).get("Messages", [])
            return [(json.loads(m["Body"]), m.get("MessageAttributes", {})) for m in messages]

        def published_events():
            return [envelope for envelope, _ in published()]

        yield {"assessments": assessments, "published": published, "published_events": published_events}

    handler_module._aws.cache_clear()


def claim_document_parsed(claim_id, perils, policy_id="pol_home_plus_002", amount=1200.0,
                          incident_date="2026-03-14", **overrides):
    """A ClaimDocumentParsed envelope as the document parser publishes it."""
    envelope = {
        "event_id": str(uuid.uuid4()),
        "event_type": "ClaimDocumentParsed",
        "event_version": 1,
        "occurred_at": "2026-10-05T18:40:03Z",
        "correlation_id": claim_id,
        "producer": "document-parser-service",
        "data": {
            "claim_id": claim_id,
            "policy_id": policy_id,
            "perils": perils,
            "incident_date": incident_date,
            "amount_claimed": amount,
            "damaged_items": ["flooring"],
            "parsed_at": "2026-10-05T18:40:03Z",
        },
    }
    envelope.update(overrides)
    return envelope


def sqs_event(*envelopes):
    return {
        "Records": [
            {"messageId": f"msg-{i}", "body": json.dumps(envelope), "eventSource": "aws:sqs"}
            for i, envelope in enumerate(envelopes)
        ]
    }


@pytest.fixture
def schemas():
    from jsonschema import Draft202012Validator

    def load(name):
        schema = json.loads((EVENTS_DIR / name).read_text())
        return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)

    return {"envelope": load("envelope.schema.json"), "coverage-assessed": load("coverage-assessed.schema.json")}
