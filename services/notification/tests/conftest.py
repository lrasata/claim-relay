import json
import uuid

import boto3
import pytest
from moto import mock_aws
from moto.core import DEFAULT_ACCOUNT_ID
from moto.ses.models import ses_backends

from notification_service import handler as handler_module

REGION = "eu-central-1"
SENDER = "claims@example.com"
ADJUSTER = "adjuster@example.com"


@pytest.fixture
def aws(monkeypatch):
    """Fake AWS (moto): the notifications table and SES with a verified sender."""
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)

    with mock_aws():
        table = boto3.resource("dynamodb").create_table(
            TableName="claim-relay-test-notifications",
            KeySchema=[{"AttributeName": "claim_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "claim_id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("ses").verify_email_identity(EmailAddress=SENDER)

        monkeypatch.setenv("TABLE_NAME", "claim-relay-test-notifications")
        monkeypatch.setenv("SENDER_EMAIL", SENDER)
        monkeypatch.setenv("ADJUSTER_EMAIL", ADJUSTER)
        handler_module._aws.cache_clear()

        def sent_emails():
            return list(ses_backends[DEFAULT_ACCOUNT_ID][REGION].sent_messages)

        yield {"table": table, "sent_emails": sent_emails}

    handler_module._aws.cache_clear()


def coverage_assessed(claim_id, decision="needs_review", reasons=("high_value",), **overrides):
    """A CoverageAssessed envelope as the coverage check publishes it."""
    envelope = {
        "event_id": str(uuid.uuid4()),
        "event_type": "CoverageAssessed",
        "event_version": 1,
        "occurred_at": "2026-10-05T18:40:05Z",
        "correlation_id": claim_id,
        "producer": "coverage-check-service",
        "data": {
            "claim_id": claim_id,
            "policy_id": "pol_home_plus_002",
            "product_name": "Home Plus",
            "damaged_items": ["building", "flooring"],
            "decision": decision,
            "reasons": list(reasons),
            "perils": ["water_damage"],
            "covered_perils": ["water_damage"],
            "uncovered_perils": [],
            "incident_date": "2026-03-14",
            "amount_claimed": 6400.0,
            "deductible": 150.0,
            "coverage_limit": 25000.0,
            "payable_estimate": 6250.0,
            "assessed_at": "2026-10-05T18:40:05Z",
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
