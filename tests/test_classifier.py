"""Classifier keyword matching (offline)."""
from src.classifier import compute_payable_score


def _has_tax_id(text: str) -> bool:
    return "TaxID(+15)" in compute_payable_score(text)[1]


def test_tax_id_words_inside_other_words_do_not_count():
    for text in ("python scripts", "unit testing", "innovative concepts", "consulting services"):
        assert not _has_tax_id(text), text


def test_tax_id_labels_count_as_whole_words():
    for text in ("VAT No: DE123456789", "TIN: 4471", "PIN P051234567Z", "GSTIN 27ABCDE1234F1Z5",
                 "TRN 100234567800003", "ABN 51 824 753 556", "Tax ID: 12-3456789"):
        assert _has_tax_id(text), text


def test_portuguese_prefix_needs_a_number():
    assert _has_tax_id("NIF PT 501234567".replace("NIF ", ""))
    assert not _has_tax_id("pt of the report")


def test_title_and_total_match_whole_words():
    _, br = compute_payable_score("Carved wooden box, totally handmade")
    assert "PayableTitle(+40)" not in br and "FinancialTotal(+10)" not in br
    _, br = compute_payable_score("INVOICE\nTotal 120.00")
    assert "PayableTitle(+40)" in br and "FinancialTotal(+10)" in br
