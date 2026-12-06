"""Builds the adjuster email from a CoverageAssessed payload. No AWS calls here.

The event deliberately carries no claimant name or email, so neither does the email: the
adjuster opens the claim (and its document) from the links. Less personal data in inboxes.

product_name and damaged_items are optional in the event, so every use of them is too.
"""

import html
from dataclasses import dataclass
from urllib.parse import quote

# What each rule means for the person reading the email (docs/events/coverage-assessed.schema.json).
REASON_TEXT = {
    "outside_policy_period": "The incident date is outside the policy period.",
    "peril_not_covered": "None of the causes is covered by the policy.",
    "below_deductible": "The amount is not above the deductible.",
    "partly_covered": "Some causes are covered, some aren't.",
    "above_limit": "The amount is above the coverage limit.",
    "high_value": "High-value claim: needs a sign-off.",
    "missing_incident_date": "The document doesn't say when it happened.",
    "missing_amount": "The document doesn't say how much is claimed.",
    "missing_peril": "The document doesn't say what caused the loss.",
}


@dataclass(frozen=True)
class Email:
    subject: str
    text: str
    html: str


@dataclass(frozen=True)
class Links:
    """AWS console links for the adjuster. Either may be empty when not configured."""

    document: str = ""
    claim: str = ""


def console_links(claim_id: str, region: str, documents_bucket: str, claims_table: str) -> Links:
    console = f"https://{region}.console.aws.amazon.com"
    document = (
        f"https://s3.console.aws.amazon.com/s3/buckets/{documents_bucket}"
        f"?region={region}&prefix={quote(f'claims/{claim_id}/')}"
        if documents_bucket
        else ""
    )
    claim = (
        f"{console}/dynamodbv2/home?region={region}#edit-item?itemMode=2"
        f"&pk={quote(claim_id)}&route=ROUTE_ITEM_EXPLORER&sk=&table={quote(claims_table)}"
        if claims_table
        else ""
    )
    return Links(document=document, claim=claim)


def _euros(value: float | None, unknown: str = "not stated") -> str:
    if value is None:
        return unknown
    return f"EUR {value:,.0f}" if value == int(value) else f"EUR {value:,.2f}"


def _list(values: list[str]) -> str:
    return ", ".join(v.replace("_", " ") for v in values) or "none"


def _when(timestamp: str) -> str:
    # "2026-10-05T18:40:05Z" -> "2026-10-05 18:40 UTC"
    return f"{timestamp[:10]} {timestamp[11:16]} UTC" if len(timestamp) >= 16 else timestamp


def _perils(assessment: dict) -> str:
    covered, uncovered = assessment["covered_perils"], assessment["uncovered_perils"]
    if not covered and not uncovered:
        return "none found"
    parts = []
    if covered:
        parts.append(f"{_list(covered)} (covered)")
    if uncovered:
        parts.append(f"{_list(uncovered)} (not covered)")
    return "; ".join(parts)


def build_email(assessment: dict, links: Links = Links()) -> Email:
    claim_id = assessment["claim_id"]
    product = assessment.get("product_name") or assessment["policy_id"]
    reasons = [REASON_TEXT.get(code, code) for code in assessment["reasons"]]
    rows = [
        ("Policy", f"{product} ({assessment['policy_id']})"),
        ("Cause", _perils(assessment)),
        ("Incident date", assessment["incident_date"] or "not stated"),
        ("Damaged", _list(assessment.get("damaged_items", []))),
        ("Amount claimed", _euros(assessment["amount_claimed"])),
        ("Policy terms", f"deductible {_euros(assessment['deductible'])}, limit {_euros(assessment['coverage_limit'])}"),
        ("Estimate", _euros(assessment["payable_estimate"], "not possible without an amount")),
    ]
    footer = (
        f"Claim {claim_id}, assessed {_when(assessment['assessed_at'])}. "
        "You only get these emails for claims the rules can't decide. The claimant's name and "
        "contact details are left out on purpose: they're in the claim."
    )

    text_lines = [f"Review needed: claim {claim_id}", "", "WHY"]
    text_lines += [f"- {reason}" for reason in reasons]
    text_lines += ["", "CLAIM"]
    text_lines += [f"{label + ':':<16}{value}" for label, value in rows]
    text_lines += ["", "NEXT STEP", "Read the document and decide:"]
    if links.document:
        text_lines.append(f"  Document:  {links.document}")
    if links.claim:
        text_lines.append(f"  Claim:     {links.claim}")
    if not (links.document or links.claim):
        text_lines.append(f"  look up claim {claim_id}")
    text_lines += ["", footer]

    e = html.escape
    table = "".join(
        f'<tr><td style="padding:4px 16px 4px 0;color:#666;white-space:nowrap">{e(label)}</td>'
        f'<td style="padding:4px 0">{e(value)}</td></tr>'
        for label, value in rows
    )
    why = "".join(f"<li>{e(reason)}</li>" for reason in reasons)
    buttons = "".join(
        f'<a href="{e(url)}" style="display:inline-block;margin:0 8px 8px 0;padding:8px 14px;'
        f'background:#1a73e8;color:#fff;text-decoration:none;border-radius:4px">{e(label)}</a>'
        for label, url in (("Open the document", links.document), ("Open the claim", links.claim))
        if url
    )
    body_html = (
        '<div style="font-family:Arial,sans-serif;font-size:14px;color:#222;max-width:560px">'
        '<p style="margin:0 0 4px;color:#b06000;font-weight:bold">Review needed</p>'
        f'<h2 style="margin:0 0 12px;font-size:20px">Claim {e(claim_id)}: {e(product)}</h2>'
        f'<ul style="margin:0 0 16px;padding-left:20px">{why}</ul>'
        f'<table style="border-collapse:collapse;margin-bottom:16px">{table}</table>'
        f"<p>{buttons}</p>"
        f'<p style="color:#888;font-size:12px">{e(footer)}</p>'
        "</div>"
    )

    subject = f"Review needed: {product}, {_list(assessment['perils'])}, {_euros(assessment['amount_claimed'], 'amount unknown')}"
    return Email(subject=subject, text="\n".join(text_lines), html=body_html)
