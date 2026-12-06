import pytest

from document_parser_service.extraction import (
    UnreadableDocument,
    find_amount,
    find_damaged_items,
    find_incident_date,
    find_perils,
    parse_claim,
)
from pdfs import make_pdf


def test_perils_are_canonical_sorted_and_unique():
    text = "A burst pipe caused water damage. Later, a burglary: the TV was stolen."
    assert find_perils(text) == ["theft", "water_damage"]


@pytest.mark.parametrize(
    "text, present, absent",
    [
        ("Wasserschaden nach Rohrbruch", {"water_damage"}, set()),
        ("Cambriolage, ordinateur volé", {"theft"}, set()),
        ("the volume of water", set(), {"theft"}),  # "vol" only as a whole word
        ("hail broke two windows", {"storm"}, set()),
        ("the river overflowed and flooded the cellar", {"flood"}, set()),
        ("the fireplace was fine", set(), {"fire"}),
    ],
)
def test_peril_boundaries(text, present, absent):
    found = set(find_perils(text))
    assert present <= found
    assert not (absent & found)


def test_damaged_items_in_several_languages():
    assert find_damaged_items("Laptop, Fernseher, sofa, parquet, e-bike") == [
        "bicycle",
        "electronics",
        "flooring",
        "furniture",
    ]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("The pipe burst on 14 March 2026.", "2026-03-14"),
        ("Der Schaden ist am 03.02.2026 passiert.", "2026-02-03"),
        ("Le sinistre est survenu le 5 mai 2026.", "2026-05-05"),
        ("Ocurrió el 7 de junio de 2026.", "2026-06-07"),
        ("It happened on March 9, 2026.", "2026-03-09"),
        ("Munich, 20 March 2026\nThe break-in was discovered on 2026-03-18.", "2026-03-18"),
        ("Munich, 20 March 2026\nWe were away.", "2026-03-20"),  # no cue: first date
        ("Invalid 31.02.2026 only", None),
        ("No dates here", None),
    ],
)
def test_incident_date(text, expected):
    assert find_incident_date(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Total claimed: EUR 2,400.00", 2400.0),
        ("Gesamtbetrag 1.234,50 €", 1234.5),
        ("Laptop €1,200\nTV €800\nTotal claim €2,000", 2000.0),
        ("Laptop €1,200\nTV €800", 1200.0),  # no total line: the largest amount
        ("My deductible is €250. The repair cost 890 EUR.", None),  # one line, skipped
        ("Repair: 890 EUR\nMy deductible is €250.", 890.0),
        ("Nothing to claim yet", None),
        ("Montant réclamé : 3 450 euros", 3450.0),
    ],
)
def test_amount(text, expected):
    assert find_amount(text) == expected


def test_parse_pdf_claim():
    pdf = make_pdf(
        [
            "Claim for policy pol_home_basic_001",
            "A pipe burst under the kitchen sink on 14 March 2026.",
            "The water ruined the laminate floor and the base of the kitchen walls.",
            "Total claimed: EUR 2,400",
        ]
    )
    parsed = parse_claim(pdf, "application/pdf")
    assert parsed.perils == ["water_damage"]
    assert parsed.incident_date == "2026-03-14"
    assert parsed.amount_claimed == 2400.0
    assert parsed.damaged_items == ["building", "flooring"]


def test_corrupt_pdf_is_unreadable():
    with pytest.raises(UnreadableDocument):
        parse_claim(b"%PDF-1.4 this is not really a pdf", "application/pdf")
