"""Unit tests for src/reconciler.py (document-corroborated line reconciliation)."""
import pytest

from src.reconciler import (
    _format_price,
    charge_repeated_as_line,
    dedupe_charges_against_header_tax,
    detect_self_consistency_gap,
    drop_tax_inside_prices,
    drop_unbilled_charges,
    drop_uncharged_components,
    fill_missing_line_amount,
    fix_discount_lines,
    price_from_single_unit_total,
    price_from_total_on_row,
    reconcile_after_grounding,
    reconcile_line_items,
    reconcile_payable,
    sign_from_printed_total,
    withholding_not_invoiced,
)


def _payable(**overrides):
    # Header foots: 100.00 + 24.00 == 124.00. Line prints a rounded unit price (7 x 14.29 = 100.03).
    base = {
        "subtotal": "100.00",
        "total_tax_amount": "24.00",
        "gross_total": "124.00",
        "line_items": [{"quantity": "7", "unit_price": "14.29", "total": "100.00"}],
        "taxes": [],
    }
    base.update(overrides)
    return base


def test_rewrites_unit_price_when_header_corroborates():
    out, records = reconcile_line_items(_payable())

    assert abs(7 * float(out["line_items"][0]["unit_price"]) - 100.00) < 0.005  # books to the cent
    assert len(records) == 1
    assert records[0]["line_index"] == 0
    assert records[0]["before"] == "14.29"


def test_no_rewrite_when_header_does_not_foot():
    payable = _payable(gross_total="130.00")
    out, records = reconcile_line_items(payable)

    assert records == []
    assert out["line_items"][0]["unit_price"] == "14.29"


def test_no_rewrite_when_line_already_matches():
    payable = _payable(line_items=[{"quantity": "4", "unit_price": "25.00", "total": "100.00"}])
    _, records = reconcile_line_items(payable)
    assert records == []


def test_no_rewrite_without_printed_total_or_quantity():
    payable = _payable(line_items=[
        {"quantity": "7", "unit_price": "14.29", "total": ""},
        {"quantity": "", "unit_price": "14.29", "total": "100.00"},
    ])
    _, records = reconcile_line_items(payable)
    assert records == []


def test_reconcile_does_not_mutate_input():
    payable = _payable()
    reconcile_line_items(payable)
    assert payable["line_items"][0]["unit_price"] == "14.29"


def _charged_payable(**overrides):
    # Lines book 100.00 exactly; one header tax of 24.00.
    return _payable(
        line_items=[{"quantity": "4", "unit_price": "25.00", "total": "100.00"}],
        taxes=[{"tax_amount": "24.00"}],
        **overrides,
    )


def test_charge_equal_to_header_tax_is_blanked():
    # 100 + 24 tax + 10 freight = 134 printed; the 24.00 excise double-counts the tax.
    payable = _charged_payable(excise_duties="24.00", freight_charges="10.00", gross_total="134.00")
    out, warnings = dedupe_charges_against_header_tax(payable)

    assert out["excise_duties"] == ""
    assert out["freight_charges"] == "10.00"
    assert [w["field"] for w in warnings] == ["excise_duties"]


def test_genuine_charge_equal_to_header_tax_is_kept():
    # 100 + 24 tax + 24 freight = 148 printed: the freight is real and only coincides with the tax.
    payable = _charged_payable(freight_charges="24.00", gross_total="148.00")
    out, warnings = dedupe_charges_against_header_tax(payable)

    assert out["freight_charges"] == "24.00"
    assert warnings == []


def test_charge_kept_when_gross_missing():
    payable = _charged_payable(excise_duties="24.00", gross_total="")
    out, warnings = dedupe_charges_against_header_tax(payable)

    assert out["excise_duties"] == "24.00"
    assert warnings == []


def test_self_consistency_gap_detected():
    payable = _payable(line_items=[{"quantity": "1", "unit_price": "90.00", "total": "90.00"}])
    gap = detect_self_consistency_gap(payable)
    assert gap is not None
    assert gap["gap"] == 10.00


def test_reconcile_payable_audit_lists_changes():
    _, audit = reconcile_payable(_payable())
    assert "line_reconciliations" in audit
    assert "self_consistency_gap" not in audit


def test_derived_unit_price_rounded_to_six_decimals():
    out, _ = reconcile_line_items(_payable())
    assert out["line_items"][0]["unit_price"] == "14.285714"  # 100 / 7


@pytest.mark.parametrize("value, expected", [(1.6325, "1.6325"), (5.0, "5.00"), (2743.44, "2743.44"),
                                             (100 / 3, "33.333333")])
def test_format_price(value, expected):
    assert _format_price(value) == expected


def _inclusive(**overrides):
    # Prices printed with 23% VAT included: 400 x 0.40 + 200 x 0.08 = 176.00 = printed gross.
    base = {
        "gross_total": "176.00",
        "subtotal": "143.09",
        "total_tax_amount": "32.91",
        "taxes": [],
        "line_items": [
            {"quantity": "400", "unit_price": "0.40", "total": "160.00", "tax_rate": "23.00"},
            {"quantity": "200", "unit_price": "0.08", "total": "16.00", "tax_rate": "23.00"},
        ],
    }
    base.update(overrides)
    return base


def test_tax_inside_inclusive_prices_is_not_added_again():
    out, records = drop_tax_inside_prices(_inclusive())

    assert len(records) == 1
    assert all(li["tax_rate"] == "" for li in out["line_items"])
    assert out["total_tax_amount"] == "32.91"  # printed figure kept for reference


def test_header_tax_inside_inclusive_prices_is_dropped():
    lines = [{"quantity": "1", "unit_price": "1633.98"}]
    out, records = drop_tax_inside_prices(_inclusive(
        gross_total="1683.98", freight_charges="50.00", line_items=lines,
        taxes=[{"tax_rate": "", "tax_amount": "169.83"}]))

    assert records and out["taxes"] == []


def test_genuine_tax_on_net_prices_is_kept():
    # Net prices plus VAT foot to the gross: nothing is dropped.
    net = _inclusive(gross_total="216.48")
    out, records = drop_tax_inside_prices(net)

    assert records == [] and out is net


def test_tax_kept_when_neither_reading_books_the_gross():
    out, records = drop_tax_inside_prices(_inclusive(gross_total="999.00"))

    assert records == [] and out["line_items"][0]["tax_rate"] == "23.00"


def _charged(**overrides):
    # Two lines foot to subtotal == gross; the model added charges that are not billed.
    base = {
        "subtotal": "37767.32", "total_tax_amount": "0.00", "gross_total": "37767.32",
        "taxes": [],
        "line_items": [{"quantity": "1", "unit_price": "31889.09"}, {"quantity": "1", "unit_price": "5878.23"}],
        "excise_duties": "31889.09", "freight_charges": "6875.00", "extra_charges": "40.00",
    }
    base.update(overrides)
    return base


def test_unbilled_charges_are_blanked():
    out, records = drop_unbilled_charges(_charged())

    assert {r["field"] for r in records} == {"excise_duties", "freight_charges", "extra_charges"}
    assert out["excise_duties"] == out["freight_charges"] == out["extra_charges"] == ""


def test_only_the_unbilled_charge_is_blanked():
    # A real 50.00 freight is in the subtotal and gross; the 40.00 extra charge is not.
    out, records = drop_unbilled_charges(_charged(
        subtotal="37817.32", gross_total="37817.32", excise_duties="", freight_charges="50.00"))

    assert [r["field"] for r in records] == ["extra_charges"]
    assert out["freight_charges"] == "50.00"


def test_charges_kept_when_header_does_not_foot():
    out, records = drop_unbilled_charges(_charged(subtotal="30000.00"))

    assert records == [] and out["freight_charges"] == "6875.00"


def test_charges_kept_when_payable_already_books_the_gross():
    lines = [{"quantity": "1", "unit_price": "100.00"}]
    payable = _charged(subtotal="110.00", gross_total="110.00", line_items=lines,
                       excise_duties="", extra_charges="", freight_charges="10.00")
    out, records = drop_unbilled_charges(payable)

    assert records == [] and out is payable


def _kit(**overrides):
    # Kit line 103.60 is charged; its parts list a price but no amount. 54 + 103.60 = 157.60.
    base = {
        "subtotal": "157.60", "discount_amount": "", "gross_total": "157.60",
        "line_items": [
            {"description": "Led bar", "quantity": "9", "unit_price": "6.00", "total": "54.00"},
            {"description": "Speaker kit", "quantity": "1", "unit_price": "103.60", "total": "103.60"},
            {"description": "Speaker", "quantity": "2", "unit_price": "20.00", "total": ""},
            {"description": "Cable", "quantity": "4", "unit_price": "0.10", "total": ""},
        ],
    }
    base.update(overrides)
    return base


def test_kit_parts_without_amount_are_removed():
    out, records = drop_uncharged_components(_kit())

    assert [li["description"] for li in out["line_items"]] == ["Led bar", "Speaker kit"]
    assert [r["description"] for r in records] == ["Speaker", "Cable"]


def test_kit_parts_removed_when_amounts_cover_subtotal_before_discount():
    out, records = drop_uncharged_components(_kit(subtotal="141.84", discount_amount="15.76"))

    assert len(out["line_items"]) == 2 and len(records) == 2


def test_lines_kept_when_amounts_do_not_cover_subtotal():
    payable = _kit(subtotal="200.00")
    out, records = drop_uncharged_components(payable)

    assert records == [] and out is payable


_FEES_OCR = (
    "408 AGREED PICKUP FEE      24,0 %      5,00\n"
    "551 TARNEKULUD             24,0 %      53  40\n"
    "805 AGREED DELIVERY FEE    24,0 %      5,00\n"
)


def _fees(**overrides):
    base = {
        "gross_total": "78.62", "total_tax_amount": "15.22", "subtotal": "",
        "line_items": [
            {"description": "AGREED PICKUP FEE", "quantity": "1", "unit_price": "5.00", "total": "5.00"},
            {"description": "TARNEKULUD", "quantity": "1", "unit_price": "", "total": ""},
            {"description": "AGREED DELIVERY FEE", "quantity": "1", "unit_price": "5.00", "total": "5.00"},
        ],
    }
    base.update(overrides)
    return base


def test_missing_line_amount_filled_when_printed_on_its_row():
    out, records = fill_missing_line_amount(_fees(), _FEES_OCR)

    assert out["line_items"][1]["unit_price"] == "53.40"
    assert {(r["line_index"], r["field"]) for r in records} == {(1, "unit_price"), (1, "total")}


def test_missing_line_amount_not_filled_when_remainder_not_printed():
    payable = _fees(gross_total="80.00")
    out, records = fill_missing_line_amount(payable, _FEES_OCR)

    assert records == [] and out is payable


def test_missing_line_amount_needs_ocr_text():
    payable = _fees()
    assert fill_missing_line_amount(payable, "") == (payable, [])


def test_discount_line_read_as_deduction_when_remainder_confirms_it():
    ocr = "Parking fee A   1   300.00   300.00\nParking discount  -1  20.00  -20.00\n"
    payable = {
        "subtotal": "280.00", "total_tax_amount": "0.00", "gross_total": "280.00",
        "line_items": [
            {"description": "Parking fee A", "quantity": "1", "unit_price": "", "total": ""},
            {"description": "Parking discount", "quantity": "1", "unit_price": "20.00", "total": "20.00"},
        ],
    }
    out, records = fill_missing_line_amount(payable, ocr)

    assert out["line_items"][0]["unit_price"] == "300.00"
    assert out["line_items"][1]["quantity"] == "-1"


def test_percentage_not_applied_again_on_discount_line():
    payable = {"line_items": [
        {"description": "Parking fee discount 20%", "quantity": "1", "unit_price": "-215.17",
         "discount_percentage": "20.00"},
        {"description": "Volume discount 5%", "quantity": "2", "unit_price": "10.00",
         "discount_percentage": "5.00"},
    ]}
    out, records = fix_discount_lines(payable)

    assert out["line_items"][0]["discount_percentage"] == ""
    assert out["line_items"][1]["discount_percentage"] == "5.00"  # positive line: left alone
    assert [r["line_index"] for r in records] == [0]


def test_lost_quantity_restored_from_printed_total_and_price():
    # OCR lost the quantity column: 4 x 4896.42 = 19585.68. Header foots.
    payable = _payable(subtotal="19585.68", total_tax_amount="0.00", gross_total="19585.68",
                       line_items=[{"quantity": "1", "unit_price": "4896.42", "total": "19585.68"}])
    out, records = reconcile_line_items(payable)

    assert out["line_items"][0]["quantity"] == "4.00"
    assert out["line_items"][0]["unit_price"] == "4896.42"  # printed price kept
    assert records[0]["field"] == "quantity"


def test_blank_quantity_restored_without_header_corroboration():
    payable = _payable(subtotal="", line_items=[{"quantity": "", "unit_price": "8.18", "total": "4499.00"}])
    out, records = reconcile_line_items(payable)

    assert out["line_items"][0]["quantity"] == "550.00"


def test_price_still_rewritten_when_ratio_is_not_whole():
    out, records = reconcile_line_items(_payable())  # 100.00 / 14.29 is not a whole number

    assert records[0]["field"] == "unit_price"


def test_no_rewrite_when_line_totals_do_not_cover_subtotal():
    # Header foots, but the lines are a summary table read as items (sum 254.51 != 223.98).
    payable = _payable(subtotal="223.98", total_tax_amount="30.54", gross_total="254.52", line_items=[
        {"quantity": "4", "unit_price": "65.26", "total": "96.73"},
        {"quantity": "3", "unit_price": "38.00", "total": "157.78"},
    ])
    out, records = reconcile_line_items(payable)

    assert records == []
    assert out["line_items"][0]["unit_price"] == "65.26"


# --- second pass after grounding ---------------------------------------------------------

def test_credit_line_takes_sign_of_printed_total():
    payable = {"line_items": [{"description": "Parking discount 20%", "quantity": "1.00",
                               "unit_price": "200.00", "discount_percentage": "20.00",
                               "total": "-200.00"}]}
    out, records = sign_from_printed_total(payable)

    li = out["line_items"][0]
    assert li["quantity"] == "-1.00" and li["discount_percentage"] == ""
    assert records[0]["field"] == "quantity"


def test_sign_kept_when_printed_total_does_not_match_amount():
    payable = {"line_items": [{"description": "Fee", "quantity": "1", "unit_price": "200.00",
                               "total": "-150.00"}]}
    assert sign_from_printed_total(payable) == (payable, [])


def test_one_unit_price_taken_from_printed_total():
    payable = {"line_items": [{"description": "Fee", "quantity": "1.00", "unit_price": "",
                               "total": "63479.69"}]}
    out, records = price_from_single_unit_total(payable)

    assert out["line_items"][0]["unit_price"] == "63479.69" and len(records) == 1


def test_price_not_taken_from_total_for_several_units():
    payable = {"line_items": [{"description": "Fee", "quantity": "3", "unit_price": "",
                               "total": "30.00"}]}
    assert price_from_single_unit_total(payable) == (payable, [])


def test_second_pass_leaves_a_booking_payable_alone():
    # 9 x 6.00 + 2 x 20.00 books the printed 94.00, so the priced line without a total stays.
    payable = {"gross_total": "94.00", "subtotal": "54.00", "line_items": [
        {"description": "Led bar", "quantity": "9", "unit_price": "6.00", "total": "54.00"},
        {"description": "Speaker", "quantity": "2", "unit_price": "20.00", "total": ""}]}
    assert reconcile_after_grounding(payable) == (payable, [])


def test_second_pass_removes_kit_parts_whose_totals_grounding_blanked():
    out, records = reconcile_after_grounding(_kit())

    assert [li["description"] for li in out["line_items"]] == ["Led bar", "Speaker kit"]
    assert {r["step"] for r in records} == {"drop_uncharged_components"}


def test_second_pass_reads_discount_line_once_when_header_repeats_it():
    payable = {
        "subtotal": "", "gross_total": "91.70", "discount_amount": "8.30",
        "line_items": [
            {"description": "Coffee", "quantity": "1", "unit_price": "100.00", "total": "100.00"},
            {"description": "Desconto em Valor", "quantity": "1", "unit_price": "8.30", "total": "8.30"},
        ],
    }
    out, records = reconcile_after_grounding(payable)

    assert out["line_items"][1]["quantity"] == "-1" and out["discount_amount"] == ""
    assert [r["step"] for r in records] == ["discount_line_sign", "discount_line_sign"]


def test_second_pass_changes_nothing_unless_the_printed_gross_books():
    payable = {"gross_total": "500.00", "line_items": [
        {"description": "Fee", "quantity": "1", "unit_price": "", "total": "63.00"}]}
    assert reconcile_after_grounding(payable) == (payable, [])


_RENT_OCR = "Rental 2 Units X6 Days      12      600.001      7,200 00\nMANAGEMENT FEE 9%   648.00\n"


def test_price_from_total_when_its_digits_are_on_the_row():
    payable = {"line_items": [{"description": "Rental 2 Units", "quantity": "12",
                               "unit_price": "", "total": "7200.00"}]}
    out, records = price_from_total_on_row(payable, _RENT_OCR)

    assert out["line_items"][0]["unit_price"] == "600.00" and len(records) == 1


def test_price_not_derived_when_not_printed_on_the_row():
    payable = {"line_items": [{"description": "Rental 2 Units", "quantity": "12",
                               "unit_price": "", "total": "7200.00"}]}
    assert price_from_total_on_row(payable, "Rental 2 Units 12 7,200.00") == (payable, [])


def test_second_pass_charges_a_fee_printed_as_line_and_header_once():
    payable = {
        "subtotal": "7200.00", "gross_total": "7848.00", "extra_charges": "648.00",
        "line_items": [
            {"description": "Rental 2 Units", "quantity": "12", "unit_price": "", "total": "7200.00"},
            {"description": "MANAGEMENT FEE", "quantity": "1", "unit_price": "648.00", "total": "648.00"},
        ],
    }
    out, records = reconcile_after_grounding(payable, _RENT_OCR)

    assert out["extra_charges"] == "" and out["line_items"][0]["unit_price"] == "600.00"
    assert [r["step"] for r in records] == ["price_from_total_on_row", "charge_repeated_as_line"]


def test_withholding_left_out_of_the_invoice():
    payable = {"taxes": [{"tax_type": "VAT", "tax_amount": "549.36"},
                         {"tax_type": "WITHHOLDING TAX", "tax_amount": "-235.44"}]}
    out, records = withholding_not_invoiced(payable)

    assert out["taxes"] == [{"tax_type": "VAT", "tax_amount": "549.36"}] and len(records) == 1


def test_repeated_charge_needs_a_line_that_names_a_charge():
    payable = {"freight_charges": "25.00", "line_items": [
        {"description": "Widget", "quantity": "1", "unit_price": "25.00", "total": "25.00"}]}
    assert charge_repeated_as_line(payable) == (payable, [])

    payable["line_items"][0]["description"] = "Freight"
    out, records = charge_repeated_as_line(payable)
    assert out["freight_charges"] == "" and len(records) == 1


def test_one_unit_price_not_taken_from_total_after_a_discount():
    payable = {"line_items": [{"description": "Fee", "quantity": "1", "unit_price": "",
                               "discount_percentage": "10", "total": "90.00"}]}
    assert price_from_single_unit_total(payable) == (payable, [])


def test_second_pass_combines_repairs_and_leaves_out_withholding():
    payable = {
        "subtotal": "7200.00", "gross_total": "8397.36", "extra_charges": "648.00",
        "taxes": [{"tax_type": "VAT", "tax_amount": "549.36"},
                  {"tax_type": "WITHHOLDING TAX", "tax_amount": "-235.44"}],
        "line_items": [
            {"description": "Rental 2 Units", "quantity": "12", "unit_price": "", "total": "7200.00"},
            {"description": "MANAGEMENT FEE", "quantity": "1", "unit_price": "648.00", "total": "648.00"},
        ],
    }
    out, records = reconcile_after_grounding(payable, _RENT_OCR)

    assert {r["step"] for r in records} == {
        "price_from_total_on_row", "charge_repeated_as_line", "withholding_not_invoiced"}
    assert out["extra_charges"] == "" and len(out["taxes"]) == 1
