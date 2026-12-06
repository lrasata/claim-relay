"""Keyword-based claim parsing (v1). Pure Python apart from pypdf; no AWS calls here.

Deliberately simple and explainable: every peril found can be traced back to a pattern in
vocabulary.py, every date and amount to one of the rules below.
"""

import io
import re
from dataclasses import dataclass
from datetime import date

from pypdf import PdfReader

from document_parser_service.vocabulary import DAMAGED_ITEMS, MAX_AMOUNT, PERILS


def _compile(table: dict) -> dict:
    # (?<![\w#.]) / (?![\w#+]) instead of \b, so a pattern never matches inside a longer word.
    return {
        name: re.compile(r"(?<![\w#.])(?:" + "|".join(patterns) + r")(?![\w#+])", re.IGNORECASE)
        for name, patterns in table.items()
    }


PERIL_PATTERNS = _compile(PERILS)
ITEM_PATTERNS = _compile(DAMAGED_ITEMS)

MONTHS = {
    # English, German, French, Spanish; the first three letters are enough for most.
    1: ["january", "jan", "januar", "janvier", "enero"],
    2: ["february", "feb", "februar", "février", "fevrier", "febrero"],
    3: ["march", "mar", "märz", "maerz", "mars", "marzo"],
    4: ["april", "apr", "avril", "abril"],
    5: ["may", "mai", "mayo"],
    6: ["june", "jun", "juni", "juin", "junio"],
    7: ["july", "jul", "juli", "juillet", "julio"],
    8: ["august", "aug", "août", "aout", "agosto"],
    9: ["september", "sep", "sept", "septembre", "septiembre"],
    10: ["october", "oct", "oktober", "octobre", "octubre"],
    11: ["november", "nov", "novembre", "noviembre"],
    12: ["december", "dec", "dezember", "décembre", "decembre", "diciembre"],
}
MONTH_NUMBER = {name: number for number, names in MONTHS.items() for name in names}
_MONTH = "(" + "|".join(sorted(map(re.escape, MONTH_NUMBER), key=len, reverse=True)) + r")\.?"

DATE_PATTERNS = [
    # 2026-03-14
    (re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b"), lambda m: (m[1], m[2], m[3])),
    # 14.03.2026, 14/03/2026: day first, as in every country claims come from
    (re.compile(r"\b(\d{1,2})[./](\d{1,2})[./]((?:19|20)\d{2})\b"), lambda m: (m[3], m[2], m[1])),
    # 14 March 2026, 14. März 2026, 14 de marzo de 2026, 14th of March 2026
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th|er)?\.?\s+(?:of\s+|de\s+)?" + _MONTH + r"\s+(?:de\s+)?((?:19|20)\d{2})\b", re.IGNORECASE),
     lambda m: (m[3], MONTH_NUMBER[m[2].lower()], m[1])),
    # March 14, 2026
    (re.compile(r"\b" + _MONTH + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+((?:19|20)\d{2})\b", re.IGNORECASE),
     lambda m: (m[3], MONTH_NUMBER[m[1].lower()], m[2])),
]

# A date on a line with one of these words is about the incident; other dates (the
# letter's own date, a purchase date) only count when no line has one.
INCIDENT_CUES = re.compile(
    r"occurred|happened|discovered|noticed|night of|incident|broke|burst|stolen|"
    r"passiert|geschah|bemerkt|entdeckt|survenu|produit|constaté|ocurri|sucedi|descubr",
    re.IGNORECASE,
)

# 1,234.50 / 1.234,50 / 1 234 / 2400 / 89.90, before or after a currency marker.
_NUMBER = r"(\d{1,3}(?:[.,   ]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
_CURRENCY = r"(?:€|eur(?:os?)?\b)"
AMOUNT = re.compile(rf"{_CURRENCY}\s*{_NUMBER}|{_NUMBER}\s*{_CURRENCY}", re.IGNORECASE)
TOTAL_CUES = re.compile(r"total|in all|claim|insgesamt|gesamt|montant|réclam|reclam|summe", re.IGNORECASE)
# Policy figures quoted in a letter are not what the claimant asks for.
NOT_CLAIMED = re.compile(r"deductible|excess|selbstbeteiligung|franchise|deducible|premium|prämie", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedClaim:
    perils: list[str]
    incident_date: str | None  # YYYY-MM-DD
    amount_claimed: float | None  # EUR
    damaged_items: list[str]


class UnreadableDocument(Exception):
    """The file can't be turned into text (corrupt or encrypted PDF). Retrying won't help."""


def extract_text(content: bytes, content_type: str) -> str:
    if content_type == "text/plain":
        return content.decode("utf-8", errors="replace")
    if content_type == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(content))
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:  # pypdf raises many different error types
            raise UnreadableDocument(str(exc)) from exc
    raise UnreadableDocument(f"unsupported content type {content_type}")


def find_perils(text: str) -> list[str]:
    return sorted(name for name, pattern in PERIL_PATTERNS.items() if pattern.search(text))


def find_damaged_items(text: str) -> list[str]:
    return sorted(name for name, pattern in ITEM_PATTERNS.items() if pattern.search(text))


def _dates_in(line: str) -> list[tuple[int, str]]:
    found = []
    for pattern, parts in DATE_PATTERNS:
        for match in pattern.finditer(line):
            year, month, day = (int(p) for p in parts(match))
            try:
                found.append((match.start(), date(year, month, day).isoformat()))
            except ValueError:
                continue  # 31.02.2026 is not a date
    return [value for _, value in sorted(found)]


def find_incident_date(text: str) -> str | None:
    """The first date on a line that talks about the incident; otherwise the first date."""
    first = None
    for line in text.splitlines():
        dates = _dates_in(line)
        if not dates:
            continue
        if INCIDENT_CUES.search(line):
            return dates[0]
        first = first or dates[0]
    return first


def _to_number(raw: str) -> float:
    raw = re.sub(r"[   ]", "", raw)
    if "," in raw and "." in raw:
        decimal = "," if raw.rfind(",") > raw.rfind(".") else "."
        raw = raw.replace("." if decimal == "," else ",", "").replace(decimal, ".")
    elif "," in raw or "." in raw:
        sep = "," if "," in raw else "."
        head, _, tail = raw.rpartition(sep)
        # One separator followed by exactly three digits is a thousands separator (1.200, 2,400).
        raw = raw.replace(sep, "") if len(tail) == 3 and raw.count(sep) >= 1 and head else raw.replace(sep, ".")
    return float(raw)


def find_amount(text: str) -> float | None:
    """The largest amount on a line that mentions a total or the claim; otherwise the
    largest amount anywhere. Lines about the deductible or premium are ignored."""
    totals, others = [], []
    for line in text.splitlines():
        if NOT_CLAIMED.search(line):
            continue
        amounts = [_to_number(m.group(1) or m.group(2)) for m in AMOUNT.finditer(line)]
        (totals if TOTAL_CUES.search(line) else others).extend(amounts)
    found = totals or others
    if not found:
        return None
    return round(min(max(found), MAX_AMOUNT), 2)


def parse_claim(content: bytes, content_type: str) -> ParsedClaim:
    text = extract_text(content, content_type)
    return ParsedClaim(
        perils=find_perils(text),
        incident_date=find_incident_date(text),
        amount_claimed=find_amount(text),
        damaged_items=find_damaged_items(text),
    )
