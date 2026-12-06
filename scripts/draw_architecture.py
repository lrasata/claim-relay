"""Draws the architecture diagram in the README as an SVG, so changing it is a code change.

    python scripts/draw_architecture.py docs/architecture.svg

Plain coordinates, one call per box or arrow, in the same column layout as before: intake,
topics, queues (with their DLQs), services, data.
"""
import sys

W, H = 2576, 1307
FONT = "Segoe UI, Helvetica, Arial, sans-serif"
STYLES = {
    "lambda": ("#eeeefc", "#7b6fd6", "#352a8a", "#6a5acd"),
    "sns": ("#faebd7", "#b07a2a", "#6b3f0c", "#8a5a1c"),
    "sqs": ("#e3f4ef", "#2f8a6a", "#1d5a46", "#2f7a60"),
    "dlq": ("#fbeaea", "#c0392b", "#8b1a1a", "#8b1a1a"),
    "data": ("#f2efe9", "#7a7a7a", "#3f3f3f", "#555555"),
    "api": ("#e5f0fa", "#3a78c3", "#163f72", "#163f72"),
    "ai": ("#fdeef6", "#b0458a", "#7a1f5c", "#9a3a76"),
}
out = []


def box(x, y, w, h, title, subtitle, style, title_size=17):
    fill, stroke, tcolor, scolor = STYLES[style]
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>')
    cx = x + w / 2
    if subtitle:
        out.append(f'<text x="{cx}" y="{y + h / 2 - 4}" text-anchor="middle" font-size="{title_size}" fill="{tcolor}" font-weight="600">{title}</text>')
        out.append(f'<text x="{cx}" y="{y + h / 2 + 18}" text-anchor="middle" font-size="14" fill="{scolor}">{subtitle}</text>')
    else:
        out.append(f'<text x="{cx}" y="{y + h / 2 + 6}" text-anchor="middle" font-size="{title_size}" fill="{tcolor}" font-weight="600">{title}</text>')


def ellipse(cx, cy, rx, ry, label, fill, stroke, color):
    out.append(f'<ellipse cx="{cx}" cy="{cy}" rx="{rx}" ry="{ry}" fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>')
    out.append(f'<text x="{cx}" y="{cy + 6}" text-anchor="middle" font-size="17" fill="{color}" font-weight="600">{label}</text>')


def arrow(points, dashed=False, color="#8a8a8a"):
    d = " ".join(f"{x},{y}" for x, y in points)
    dash = ' stroke-dasharray="6,5"' if dashed else ""
    head = "head-ai" if color != "#8a8a8a" else "head"
    out.append(f'<polyline points="{d}" fill="none" stroke="{color}" stroke-width="2"{dash} marker-end="url(#{head})"/>')


def line(points, color="#8a8a8a"):
    d = " ".join(f"{x},{y}" for x, y in points)
    out.append(f'<polyline points="{d}" fill="none" stroke="{color}" stroke-width="2"/>')


def label(x, y, text, anchor="start", size=14, color="#555555"):
    out.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" fill="{color}">{text}</text>')


# Title
label(W / 2, 56, "claim-relay: event-driven pipeline on AWS", "middle", 19, "#222222")

# Row 1: intake
ellipse(114, 311, 89, 44, "Claimant", "#e7f0fa", "#2b6cb0", "#163f72")
box(432, 267, 202, 88, "API Gateway", None, "api")
box(686, 267, 278, 88, "Claim intake service", "Lambda", "lambda")
box(686, 140, 132, 69, "S3", "documents", "data")
box(832, 394, 132, 69, "DynamoDB", "claims", "data")

arrow([(203, 311), (430, 311)]); label(213, 295, "POST /claims")
arrow([(634, 311), (684, 311)])
arrow([(752, 267), (752, 211)]); label(762, 246, "document")
arrow([(898, 355), (898, 392)]); label(908, 381, "conditional write")
arrow([(964, 311), (1191, 311)]); label(974, 295, "ClaimSubmitted")

# Topics, queues, services, data
topics = [("claim-submitted", 267), ("claim-document-parsed", 521), ("coverage-assessed", 774)]
for name, y in topics:
    box(1193, y, 279, 88, "SNS", name, "sns")

rows = [
    ("document-parser", 267, "Document parser service", ("DynamoDB", "parsed-claims")),
    ("coverage-check", 521, "Coverage check service", ("DynamoDB", "assessments")),
    ("notification", 774, "Notification service", None),
    ("audit", 1028, "Audit service", ("DynamoDB", "audit-log")),
]
for queue, y, service, data in rows:
    box(1599, y, 241, 88, "SQS", queue, "sqs")
    box(1599, y + 127, 241, 57, "DLQ", None, "dlq")
    arrow([(1719, y + 88), (1719, y + 125)], dashed=True)
    box(1967, y, 291, 88, service, "Lambda", "lambda")
    arrow([(1840, y + 44), (1965, y + 44)])
    if data:
        box(2360, y, 190, 88, data[0], data[1], "data")
        arrow([(2258, y + 44), (2358, y + 44)])

ellipse(2455, 819, 95, 44, "Adjuster", "#e8f3e0", "#4a8a2a", "#2d5a16")
arrow([(2258, 819), (2358, 819)]); label(2266, 802, "email")
label(1990, 905, "needs_review only", size=13)

# Fan-out: topic -> queue, and every topic -> audit
arrow([(1472, 294), (1597, 294)])
arrow([(1472, 548), (1597, 548)])
arrow([(1472, 802), (1597, 802)])
line([(1472, 332), (1535, 332), (1535, 1072)])
line([(1472, 586), (1535, 586)])
line([(1472, 840), (1535, 840)])
arrow([(1535, 1072), (1597, 1072)])

# Services publish the next event
arrow([(2005, 355), (2005, 488), (1333, 488), (1333, 519)]); label(1790, 480, "ClaimDocumentParsed")
arrow([(2005, 609), (2005, 742), (1333, 742), (1333, 772)]); label(1820, 734, "CoverageAssessed")

# The document parser reads the claim document
arrow([(2182, 267), (2182, 175), (820, 175)]); label(1560, 166, "reads document")

# Bedrock, called by the document parser when document_extractor = llm
box(2325, 84, 240, 64, "Bedrock Guardrails", "masks PII, blocks prompt attacks", "ai", 16)
box(2325, 166, 240, 64, "Amazon Bedrock", "Claude Haiku 5.5 (eu. profile)", "ai", 16)
ai = STYLES["ai"][1]
line([(2235, 267), (2235, 116)], ai)
arrow([(2235, 116), (2323, 116)], color=ai); label(2243, 108, "1 mask", size=13, color=ai)
arrow([(2235, 198), (2323, 198)], color=ai); label(2243, 190, "2 read", size=13, color=ai)

# Footer
label(26, 1262, "Each service owns its own data. Each SQS queue sends failed messages to its own dead-letter queue (dashed).")
label(26, 1286, "The document parser calls Bedrock only when document_extractor = \"llm\"; with \"keyword\" it reads documents with rules. The model only extracts facts; the coverage check decides.")

svg = (
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="{FONT}">\n'
    '<defs>'
    '<marker id="head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
    '<path d="M0,0 L10,5 L0,10 z" fill="#8a8a8a"/></marker>'
    '<marker id="head-ai" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
    f'<path d="M0,0 L10,5 L0,10 z" fill="{STYLES["ai"][1]}"/></marker>'
    '</defs>\n'
    f'<rect width="{W}" height="{H}" fill="#ffffff"/>\n'
    + "\n".join(out)
    + "\n</svg>\n"
)
open(sys.argv[1], "w", encoding="utf-8", newline="\n").write(svg)
print("wrote", sys.argv[1])
