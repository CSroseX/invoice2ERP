"""Unit tests for the deterministic number normalisation in src/extraction/postprocessing.py."""
import pytest

from src.extraction.postprocessing import apply_locale_decimal_parsing, parse_dot_decimal


@pytest.mark.parametrize("raw, expected", [
    ("1.628,16", "1628.16"),          # period thousands, comma decimal
    ("1.049.579,86", "1049579.86"),
    ("438,00", "438.00"),             # comma decimal only
    ("80 999 942.40", "80999942.40"),  # space thousands
    ("5,076.17", "5076.17"),          # comma thousands, period decimal
    ("28.031.70", "28031.70"),        # period as both thousands and decimal separator
    ("1234", "1234.00"),
    ("€ 12.50", "12.50"),
    ("-400,00", "-400.00"),
    ("(15.00)", "-15.00"),            # accounting-style negative
    ("0,521", "0.521"),               # printed 3-decimal unit price keeps its decimals
    ("0.2744", "0.2744"),             # printed 4-decimal quantity keeps its decimals
    ("1.646,2116", "1646.2116"),
])
def test_parse_dot_decimal(raw, expected):
    assert parse_dot_decimal(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "abc", None])
def test_parse_dot_decimal_empty_or_non_numeric(raw):
    assert parse_dot_decimal(raw) == ""


def test_apply_locale_decimal_parsing_normalises_all_levels():
    payable = {
        "gross_total": "1.234,50",
        "subtotal": "",
        "line_items": [{"quantity": "2", "unit_price": "617,25", "total": "1.234,50"}],
        "taxes": [{"tax_rate": "24", "tax_amount": "0,00"}],
    }
    out = apply_locale_decimal_parsing(payable)
    assert out["gross_total"] == "1234.50"
    assert out["subtotal"] == ""  # blanks stay blank
    assert out["line_items"][0] == {"quantity": "2.00", "unit_price": "617.25", "total": "1234.50"}
    assert out["taxes"][0] == {"tax_rate": "24.00", "tax_amount": "0.00"}
    assert payable["gross_total"] == "1.234,50"  # input not mutated


from src.extraction.postprocessing import apply_printed_line_discounts

_OCR = (
    "5601126039575  12422850  SICAL SUPER BAR Cafe Grao 6x1kg   24,000   34,69 51,00    407,95   23\n"
    "8445291766662  12616271  Chocolate Quente 12(25x20g)        1,000   10,01          10,01   23\n"
)


def test_printed_line_discount_is_restored():
    payable = {"line_items": [
        {"quantity": "24.00", "unit_price": "34.69", "total": "407.95", "discount_percentage": ""},
        {"quantity": "1.00", "unit_price": "10.01", "total": "10.01"},
    ]}
    out = apply_printed_line_discounts(payable, _OCR)

    assert out["line_items"][0]["discount_percentage"] == "51.00"
    assert "discount_percentage" not in out["line_items"][1]
    assert payable["line_items"][0]["discount_percentage"] == ""  # input not mutated


def test_no_discount_when_percentage_is_not_printed_on_the_line():
    ocr = "SICAL SUPER BAR   24,000   34,69   407,95   23\nDiscount 51,00 applies to coffee\n"
    payable = {"line_items": [{"quantity": "24.00", "unit_price": "34.69", "total": "407.95"}]}

    assert apply_printed_line_discounts(payable, ocr) is payable
