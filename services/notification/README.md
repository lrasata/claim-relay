# Notification service

| | |
|---|---|
| Listens to | `CoverageAssessed`, `needs_review` only (SQS queue `notification`) |
| Publishes | nothing |
| Owns | `notifications` DynamoDB table (log of sent emails) |

## What it does

1. Ignore anything that isn't `needs_review`. The SNS subscription already filters on the `decision` message attribute, so decided claims never reach the queue; the handler checks again in case the filter is ever misconfigured.
2. Record the notification as `sending` (one item per claim, conditional write).
3. Send the adjuster an email with SES, then record it as `sent` with the SES message ID.

A claim already marked `sent` is skipped, so a duplicate delivery never sends a second email. If the function crashes after sending but before recording `sent`, the retry sends again: email is at-least-once, the safe side for "an adjuster must hear about this".

The email (plain text and HTML) says why the rules couldn't decide, then the policy, cause, incident date, damaged items, amount, policy terms and estimate. It also has links to the claim document and the claim in the AWS console. It contains no claimant name or email: the event doesn't carry them, and keeping personal data out of inboxes is a feature.

```
Subject: Review needed: Home Plus, water damage, EUR 6,400

WHY
- High-value claim: needs a sign-off.

CLAIM
Policy:         Home Plus (pol_home_plus_002)
Cause:          water damage (covered)
Incident date:  2026-03-14
Damaged:        building, flooring
Amount claimed: EUR 6,400
Policy terms:   deductible EUR 150, limit EUR 25,000
Estimate:       EUR 6,250
```

The product name and damaged items arrive in `CoverageAssessed`: the coverage check copies them from its policy catalogue and from `ClaimDocumentParsed`. Both are optional in the event, so an email is still sent without them.

## Code

```
src/notification_service/
├── message.py   # the email text (no AWS)
└── handler.py   # SQS batch handler: DynamoDB, SES
tests/           # pytest + moto (fake DynamoDB and SES)
```

## Run the tests

```bash
pip install -r services/notification/requirements-dev.txt
pytest services/notification
```
