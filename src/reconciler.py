"""reconciler.py — Document-corroborated line reconciliation.

Invoices print unit prices rounded for display; erp.py recomputes every line from
quantity x unit_price and never reads line_items[].total. Copying the printed price
verbatim can therefore fail to book even though the record faithfully mirrors the page.

This module rewrites a line's unit_price ONLY when the document's own arithmetic proves
the residual is real: subtotal + total_tax_amount == gross_total, exactly as the document
states them. That corroboration is the independent fact required before a correction fires
(a payable already correct never satisfies gate 1, so this node cannot regress it). It never
uses erp_book to choose a number — an unprinted number chosen to satisfy the oracle is exactly
what Rule 1 forbids. Charge de-duplication calls erp_book only as evidence for dropping a
printed charge that the printed gross shows is double-counted.

Reuses num()/round2() from erp.py rather than reimplementing decimal parsing.
"""
from __future__ import annotations

import re
from typing import Any

from erp import erp_book, num, round2

_TOLERANCE = 0.05
_LINE_TOLERANCE = 0.02
_CHARGE_FIELDS = ("freight_charges", "insurance_charges", "extra_charges", "excise_duties")


def _format_price(value: float) -> str:
    """Round a derived unit price to 6 decimals, dropping trailing zeros but keeping at least 2
    ("14.285714", "1.6325", "5.00"). 6 decimals keep quantity x price within a cent of the
    printed total for any realistic quantity; 2 would reintroduce the rounding gap."""
    whole, _, frac = f"{value:.6f}".partition(".")
    frac = frac.rstrip("0").ljust(2, "0")
    return f"{whole}.{frac}"


def _document_self_consistent(payable: dict) -> bool:
    """Gate 1: does the document's own printed subtotal + tax foot to its own printed gross?"""
    sub = str(payable.get("subtotal") or "").strip()
    gross = str(payable.get("gross_total") or "").strip()
    if not sub or not gross:
        return False
    tax = str(payable.get("total_tax_amount") or "").strip()
    try:
        s = float(sub)
        t = float(tax) if tax else 0.0
        g = float(gross)
    except ValueError:
        return False
    return abs((s + t) - g) < _TOLERANCE


def _line_totals_cover_subtotal(payable: dict) -> bool:
    """Gate 2: do the printed line totals add up to the printed subtotal? Without it a header
    that foots says nothing about the lines: a summary table read as line items (lines 320.87
    against a 223.98 subtotal) would have its printed prices rewritten."""
    lines = [li for li in payable.get("line_items") or [] if isinstance(li, dict)]
    totals = [str(li.get("total") or "").strip() for li in lines]
    if not any(totals):
        return False
    # A line without a printed total may only be one that carries no amount.
    if any(not t and num(li.get("quantity")) * num(li.get("unit_price")) != 0
           for li, t in zip(lines, totals)):
        return False
    return abs(sum(num(t) for t in totals) - num(payable.get("subtotal"))) < _TOLERANCE


def _quantity_from_total(price: float, total: float) -> int | None:
    """The whole-number quantity that turns a printed unit price into a printed line total
    to the cent (19 585.68 / 4 896.42 = 4), or None."""
    if price <= 0 or total <= 0:
        return None
    q = round(total / price)
    if q >= 1 and abs(total / price - q) < 1e-6 and abs(round2(q * price) - total) <= 0.005:
        return q
    return None


def reconcile_line_items(payable: dict) -> tuple[dict, list[dict]]:
    """Repair a line whose quantity x unit_price disagrees with its own printed line total.

    First choice: when the printed total divided by the printed unit price is a whole number,
    the quantity is what was lost or misread (OCR often drops a quantity column), so the
    quantity is set. This happens when the line's quantity is missing, or on payables whose
    header arithmetic corroborates the gap. Otherwise, on corroborated payables only, the unit
    price is rewritten to total / quantity (prices printed rounded for display).

    Returns (payable_with_reconciliations, reconciliation_records). Each record documents
    the line index, before/after value, and the trigger, so no value changes silently.
    """
    records: list[dict] = []
    corroborated = _document_self_consistent(payable) and _line_totals_cover_subtotal(payable)

    line_items = payable.get("line_items")
    if not isinstance(line_items, list):
        return payable, records

    reconciled = dict(payable)
    new_lines = []
    for idx, li in enumerate(line_items):
        if not isinstance(li, dict):
            new_lines.append(li)
            continue

        printed_total = str(li.get("total") or "").strip()
        qty = num(li.get("quantity"))
        if not printed_total:
            new_lines.append(li)
            continue

        try:
            printed_total_val = float(printed_total)
        except ValueError:
            new_lines.append(li)
            continue

        current_price = num(li.get("unit_price"))
        recomputed = round2(qty * current_price)
        if abs(recomputed - printed_total_val) <= _LINE_TOLERANCE:
            new_lines.append(li)
            continue

        whole_qty = _quantity_from_total(current_price, printed_total_val)
        if whole_qty is not None and whole_qty != qty and (qty == 0 or corroborated):
            new_li = {**li, "quantity": f"{whole_qty}.00"}
            new_lines.append(new_li)
            records.append({
                "line_index": idx,
                "field": "quantity",
                "before": li.get("quantity"),
                "after": new_li["quantity"],
                "trigger": (
                    f"printed line total {printed_total_val} / printed unit price {current_price} "
                    f"= {whole_qty} exactly"
                ),
            })
            continue

        if not corroborated or qty == 0:
            new_lines.append(li)
            continue

        derived_price = printed_total_val / qty
        new_li = dict(li)
        new_li["unit_price"] = _format_price(derived_price)
        new_lines.append(new_li)
        records.append({
            "line_index": idx,
            "field": "unit_price",
            "before": li.get("unit_price"),
            "after": new_li["unit_price"],
            "trigger": (
                f"qty*unit_price={recomputed} disagreed with printed line total="
                f"{printed_total_val}; document's subtotal+tax==gross corroborates the residual"
            ),
        })

    reconciled["line_items"] = new_lines
    return reconciled, records


def dedupe_charges_against_header_tax(payable: dict) -> tuple[dict, list[dict]]:
    """Drop a header-level charge field when the same amount is also stated as a header tax
    and the charge is provably double-counted.

    A matching amount alone is not proof: a genuine freight charge can coincidentally equal
    the tax. The charge is dropped only when the payable books the document's printed gross
    without it and does not book it with it. No number is invented — the choice is between
    two printed values. Without a printed gross the charge is kept.
    """
    warnings: list[dict] = []
    taxes = payable.get("taxes")
    if not isinstance(taxes, list) or not taxes:
        return payable, warnings

    printed_gross = num(payable.get("gross_total"))
    if printed_gross == 0:
        # Missing or unparseable gross: no evidence either way, so keep every charge.
        return payable, warnings

    tax_amounts = []
    for t in taxes:
        if isinstance(t, dict):
            amt = num(t.get("tax_amount"))
            if amt != 0:
                tax_amounts.append(amt)

    if not tax_amounts:
        return payable, warnings

    reconciled = dict(payable)
    for field in _CHARGE_FIELDS:
        charge_val = num(reconciled.get(field))
        if charge_val == 0:
            continue
        if not any(abs(charge_val - ta) < _TOLERANCE for ta in tax_amounts):
            continue
        without_charge = {**reconciled, field: ""}
        foots_with = abs(erp_book(reconciled)["will_book_gross"] - printed_gross) < _TOLERANCE
        foots_without = abs(erp_book(without_charge)["will_book_gross"] - printed_gross) < _TOLERANCE
        if foots_without and not foots_with:
            warnings.append({
                "field": field,
                "value": reconciled.get(field),
                "reason": f"duplicates a header tax_amount ({charge_val}); "
                          f"kept at header-tax placement, blanked duplicate charge field",
            })
            reconciled[field] = ""

    return reconciled, warnings


_DISCOUNT_WORDS = ("discount", "rabatt", "desconto", "descuento", "allahindlus", "remise",
                   "sconto", "korting", "alennus")


def _is_discount_line(li: dict) -> bool:
    desc = str(li.get("description") or "").lower()
    return any(w in desc for w in _DISCOUNT_WORDS)


def _line_amount(li: dict) -> float:
    """What erp.py books for one line before tax (quantity x price less line discount)."""
    probe = {"line_items": [{**li, "tax_rate": "", "tax_amount": "", "taxes": []}]}
    return erp_book(probe)["will_book_gross"]


def fix_discount_lines(payable: dict) -> tuple[dict, list[dict]]:
    """A discount line already prints its own amount ("Parking fee discount 20%  -12 695.94").

    The percentage in its name describes how that amount was computed; applying it again as
    discount_percentage shrinks the discount. Cleared only on discount lines whose amount is
    negative, i.e. already a deduction.
    """
    lines = payable.get("line_items")
    if not isinstance(lines, list):
        return payable, []
    records, out = [], []
    for idx, li in enumerate(lines):
        if (isinstance(li, dict) and _is_discount_line(li)
                and num(li.get("discount_percentage")) != 0
                and num(li.get("quantity")) * num(li.get("unit_price")) < 0):
            li = {**li, "discount_percentage": ""}
            records.append({"line_index": idx, "field": "discount_percentage",
                            "reason": "discount line already prints its amount"})
        out.append(li)
    if not records:
        return payable, []
    return {**payable, "line_items": out}, records


def _digits_pattern(value: float) -> str:
    """Regex for an amount as OCR may print it: thousands and decimal separators may be a
    dot, comma, space or missing ("53,40", "53 40", "63 479.69")."""
    whole, _, frac = f"{abs(value):.2f}".partition(".")
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    body = r"[\s.,']?".join(groups)
    return r"(?<![\d.,])" + body + r"\s*[.,]?\s*" + frac + r"(?![\d])"


def _net_target(payable: dict) -> float | None:
    """The document's printed net: printed subtotal when it foots with tax to the gross,
    else printed gross less printed total tax."""
    if _document_self_consistent(payable):
        return num(payable.get("subtotal"))
    if str(payable.get("subtotal") or "").strip():
        return None
    gross, tax = str(payable.get("gross_total") or "").strip(), str(payable.get("total_tax_amount") or "").strip()
    if gross and tax:
        return round2(num(gross) - num(tax))
    return None


def fill_missing_line_amount(payable: dict, ocr_text: str) -> tuple[dict, list[dict]]:
    """Fill the one line the model left without an amount, from the printed totals.

    Allowed only when every condition holds: the document's printed net is known (printed
    subtotal that foots with tax to gross, or printed gross less printed tax); exactly one
    line with quantity 1 has neither unit price nor total; the remainder of that net after all
    other lines is positive; and those exact digits are printed on an OCR row that also names
    that line. A discount line the model read as positive may be read as negative instead,
    but only when that is what makes the remainder appear on the page. No unprinted number
    is used: the amount is the one printed on that row.
    """
    lines = payable.get("line_items")
    target = _net_target(payable)
    if not ocr_text or not isinstance(lines, list) or target is None:
        return payable, []
    blanks = [i for i, li in enumerate(lines) if isinstance(li, dict)
              and num(li.get("quantity")) == 1
              and not str(li.get("unit_price") or "").strip()
              and not str(li.get("total") or "").strip()]
    if not blanks:
        return payable, []
    flippable = [i for i, li in enumerate(lines) if isinstance(li, dict) and _is_discount_line(li)
                 and str(li.get("quantity") or "").strip() and _line_amount(li) > 0]
    rows = ocr_text.splitlines()

    for flip in ([], flippable) if flippable else ([],):
        trial = [dict(li) if isinstance(li, dict) else li for li in lines]
        for i in flip:
            trial[i]["quantity"] = _negated(trial[i].get("quantity"))
            if str(trial[i].get("total") or "").strip():
                trial[i]["total"] = f"-{abs(num(trial[i].get('total'))):.2f}"
        others = sum(_line_amount(li) for j, li in enumerate(trial)
                     if isinstance(li, dict) and j not in blanks)
        residual = round2(target - others)
        if residual <= 0:
            continue
        pattern = _digits_pattern(residual)
        hits = []
        for i in blanks:
            words = [w for w in str(lines[i].get("description") or "").split() if len(w) > 2][:3]
            if not words:
                continue
            for row in rows:
                if all(w.lower() in row.lower() for w in words) and re.search(pattern, row):
                    hits.append(i)
                    break
        if len(hits) != 1:
            continue
        i = hits[0]
        trial[i]["unit_price"] = f"{residual:.2f}"
        trial[i]["total"] = f"{residual:.2f}"
        records = [{"line_index": i, "field": f, "before": "", "after": f"{residual:.2f}",
                    "trigger": "only line without an amount; the remainder of the printed net "
                               "is printed on its row"} for f in ("unit_price", "total")]
        records += [{"line_index": j, "field": "quantity", "before": lines[j].get("quantity"),
                     "after": trial[j]["quantity"],
                     "trigger": "discount line read as a deduction; confirmed by the printed remainder"}
                    for j in flip]
        return {**payable, "line_items": trial}, records
    return payable, []


def drop_uncharged_components(payable: dict) -> tuple[dict, list[dict]]:
    """Remove lines that list a price but no amount when the amounts already cover the subtotal.

    Rental and kit invoices often list the parts of a package under it ("1 x Speaker kit
    103,60" followed by "2 x Speaker 20,00", "4 x Cable 0,10" with no amount column). Only the
    package is charged. Those parts are removed only when the lines that do print an amount add
    up to the printed subtotal (before or after the printed discount), so the parts provably
    carry no charge of their own.
    """
    lines = payable.get("line_items")
    if not isinstance(lines, list):
        return payable, []
    with_total = [li for li in lines if isinstance(li, dict) and str(li.get("total") or "").strip()]
    without = [li for li in lines if isinstance(li, dict) and not str(li.get("total") or "").strip()
               and num(li.get("unit_price")) != 0]
    if not with_total or not without:
        return payable, []
    printed_sub = num(payable.get("subtotal"))
    if printed_sub == 0:
        return payable, []
    covered = sum(num(li.get("total")) for li in with_total)
    discount = abs(num(payable.get("discount_amount")))
    if not (abs(covered - printed_sub) < _TOLERANCE
            or (discount and abs(covered - discount - printed_sub) < _TOLERANCE)):
        return payable, []
    kept = [li for li in lines if not any(li is w for w in without)]
    return {**payable, "line_items": kept}, [{
        "description": li.get("description", ""),
        "reason": "no printed amount; the lines with amounts already add up to the printed subtotal",
    } for li in without]


def drop_unbilled_charges(payable: dict) -> tuple[dict, list[dict]]:
    """Blank header charge fields that the document's own totals show are not billed.

    The model sometimes fills freight/insurance/extra/excise from text that is not part of
    the bill: an attached customs declaration, late-payment small print, or a line item it
    already extracted. When the printed subtotal + tax equals the printed gross, the gross
    has no room for a separate charge. A charge is blanked only if the payable then books the
    printed gross and did not before. No number is invented; printed charges are only removed.
    """
    if not _document_self_consistent(payable):
        return payable, []
    printed_gross = num(payable.get("gross_total"))
    present = [f for f in _CHARGE_FIELDS if num(payable.get(f)) != 0]
    if not present or abs(erp_book(payable)["will_book_gross"] - printed_gross) < _TOLERANCE:
        return payable, []

    candidates = [present] + [[f] for f in present] if len(present) > 1 else [present]
    for fields in candidates:
        trial = {**payable, **{f: "" for f in fields}}
        if abs(erp_book(trial)["will_book_gross"] - printed_gross) < _TOLERANCE:
            return trial, [{
                "field": f,
                "value": payable.get(f),
                "reason": "printed subtotal + tax equals the printed gross, and the payable books "
                          "that gross only without this charge",
            } for f in fields]
    return payable, []


def _without_taxes(payable: dict) -> dict:
    """The payable with every header and line tax removed (amounts and rates)."""
    stripped = dict(payable)
    stripped["taxes"] = []
    lines = []
    for li in payable.get("line_items") or []:
        if isinstance(li, dict):
            li = {**li, "tax_rate": "", "tax_amount": "", "taxes": []}
        lines.append(li)
    stripped["line_items"] = lines
    return stripped


def _has_any_tax(payable: dict) -> bool:
    for t in payable.get("taxes") or []:
        if isinstance(t, dict) and (num(t.get("tax_amount")) or num(t.get("tax_rate"))):
            return True
    for li in payable.get("line_items") or []:
        if not isinstance(li, dict):
            continue
        if num(li.get("tax_amount")) or num(li.get("tax_rate")) or li.get("taxes"):
            return True
    return False


def drop_tax_inside_prices(payable: dict) -> tuple[dict, list[dict]]:
    """Remove taxes that are already inside tax-inclusive prices.

    Some documents print prices and line totals with VAT included ("P.VENDA C/IVA",
    "Unit Price (incl vat)"). The lines alone then add up to the printed gross, and adding
    the printed VAT again double-counts it. The taxes are dropped only when the payable books
    the printed gross without them and does not book it with them: the choice is between two
    readings of printed values, no number is invented. The printed total_tax_amount is kept.
    """
    printed_gross = num(payable.get("gross_total"))
    if printed_gross == 0 or not _has_any_tax(payable):
        return payable, []
    stripped = _without_taxes(payable)
    foots_with = abs(erp_book(payable)["will_book_gross"] - printed_gross) < _TOLERANCE
    foots_without = abs(erp_book(stripped)["will_book_gross"] - printed_gross) < _TOLERANCE
    if foots_without and not foots_with:
        return stripped, [{
            "reason": "lines add up to the printed gross without tax: prices include tax, "
                      "so header and line taxes were not added again",
        }]
    return payable, []


def detect_self_consistency_gap(payable: dict) -> dict | None:
    """Detection only — flags a payable whose header arithmetic foots (subtotal+tax==gross)
    but whose assembled line/tax components do not foot to that same subtotal+tax. This is
    the class of gap that silently drops a real discount or charge; it is not auto-repaired
    because doing so needs inference to validate which component was actually missed.
    """
    if not _document_self_consistent(payable):
        return None

    line_items = payable.get("line_items") or []
    line_sum = sum(
        num(li.get("total")) for li in line_items if isinstance(li, dict) and str(li.get("total") or "").strip()
    )
    printed_sub = num(payable.get("subtotal"))
    if printed_sub and abs(line_sum - printed_sub) >= _TOLERANCE:
        return {
            "reason": "header footed (subtotal+tax==gross) but sum(line totals) != subtotal",
            "printed_subtotal": printed_sub,
            "sum_of_line_totals": line_sum,
            "gap": round2(printed_sub - line_sum),
        }
    return None


def _books_printed_gross(payable: dict) -> bool:
    gross = str(payable.get("gross_total") or "").strip()
    if not gross:
        return False
    return abs(erp_book(payable)["will_book_gross"] - num(gross)) < _TOLERANCE


def _negated(quantity) -> str:
    """The printed quantity with a minus sign, digits unchanged ("1.00" -> "-1.00")."""
    return "-" + (str(quantity or "").strip().lstrip("+-") or "1")


def sign_from_printed_total(payable: dict) -> tuple[dict, list[dict]]:
    """Credit lines print a negative amount ("-1  12 695.94  -12 695.94"). When the model kept
    the printed negative total but a positive quantity and price, the line is booked as a
    charge. The quantity takes the sign of the printed total, provided quantity x price
    (with or without the line's discount percentage) equals that total in size. A percentage
    that only made sense as the line's name ("discount 20%") is cleared when the amount
    already matches without it."""
    lines = payable.get("line_items")
    if not isinstance(lines, list):
        return payable, []
    records, out = [], []
    for idx, li in enumerate(lines):
        if isinstance(li, dict):
            total_s = str(li.get("total") or "").strip()
            qty, price = num(li.get("quantity")), num(li.get("unit_price"))
            total = num(total_s) if total_s else 0.0
            if total < 0 and qty * price > 0:
                plain = round2(abs(qty * price))
                pct = num(li.get("discount_percentage"))
                with_pct = round2(abs(qty * price) * (1 - pct / 100)) if pct else None
                if abs(plain - abs(total)) < _LINE_TOLERANCE or (
                        with_pct is not None and abs(with_pct - abs(total)) < _LINE_TOLERANCE):
                    new = {**li, "quantity": _negated(li.get("quantity"))}
                    if pct and abs(plain - abs(total)) < _LINE_TOLERANCE:
                        new["discount_percentage"] = ""
                    records.append({"line_index": idx, "field": "quantity",
                                    "before": li.get("quantity"), "after": new["quantity"],
                                    "trigger": "printed line total is negative"})
                    li = new
        out.append(li)
    if not records:
        return payable, []
    return {**payable, "line_items": out}, records


def price_from_single_unit_total(payable: dict) -> tuple[dict, list[dict]]:
    """A one-unit line whose price was blanked (not printed as the model gave it) but whose
    printed total survived: for one unit the price is that printed amount. Not for a line
    with a discount, whose total is after the discount."""
    lines = payable.get("line_items")
    if not isinstance(lines, list):
        return payable, []
    records, out = [], []
    for idx, li in enumerate(lines):
        if (isinstance(li, dict) and abs(num(li.get("quantity"))) == 1
                and not str(li.get("unit_price") or "").strip()
                and num(li.get("total")) != 0
                and not num(li.get("discount_percentage")) and not num(li.get("discount_amount"))):
            price = round2(num(li.get("total")) / num(li.get("quantity")))
            li = {**li, "unit_price": f"{price:.2f}"}
            records.append({"line_index": idx, "field": "unit_price", "before": "",
                            "after": li["unit_price"], "trigger": "one unit; printed line total"})
        out.append(li)
    if not records:
        return payable, []
    return {**payable, "line_items": out}, records


def _description_rows(li: dict, rows: list[str]) -> list[str]:
    """OCR rows that name this line (its first three words longer than two letters)."""
    words = [w.lower() for w in str(li.get("description") or "").split() if len(w) > 2][:3]
    if not words:
        return []
    return [row for row in rows if all(w in row.lower() for w in words)]


def price_from_total_on_row(payable: dict, ocr_text: str) -> tuple[dict, list[dict]]:
    """A line whose price was blanked while its quantity and total survived: total / quantity
    is taken only when it divides exactly to cents and those digits are printed on the line's
    own row (an OCR stray digit after them is tolerated, "600.001" for "600.00")."""
    lines = payable.get("line_items")
    if not ocr_text or not isinstance(lines, list):
        return payable, []
    rows = ocr_text.splitlines()
    records, out = [], []
    for idx, li in enumerate(lines):
        if isinstance(li, dict) and not str(li.get("unit_price") or "").strip():
            qty, total = num(li.get("quantity")), num(li.get("total"))
            if qty and total and abs(qty) != 1:
                price = round2(total / qty)
                if abs(round2(price * qty) - total) < 0.005 and price > 0:
                    pattern = _digits_pattern(price)[:-len(r"(?![\d])")]
                    if any(re.search(pattern, row) for row in _description_rows(li, rows)):
                        li = {**li, "unit_price": f"{price:.2f}"}
                        records.append({"line_index": idx, "field": "unit_price", "before": "",
                                        "after": li["unit_price"],
                                        "trigger": "printed total / printed quantity, printed on its row"})
        out.append(li)
    if not records:
        return payable, []
    return {**payable, "line_items": out}, records


_CHARGE_WORDS = ("fee", "charge", "freight", "shipping", "transport", "delivery", "handling",
                 "insurance", "surcharge", "excise", "duty", "frete", "fracht", "porto", "versand",
                 "tasu", "kulu", "frais", "envio", "envío", "spedizione", "trasporto", "toll")
_WITHHOLDING_WORDS = ("withholding", "wht", "retention", "retenção", "retencao", "retención",
                      "retencion", "ritenuta", "irpf", "quellensteuer")


def charge_repeated_as_line(payable: dict) -> tuple[dict, list[dict]]:
    """A header charge (freight, fee...) whose amount is already a line that names a charge is
    not charged a second time."""
    lines = [li for li in payable.get("line_items") or [] if isinstance(li, dict)]
    charge_amounts = [_line_amount(li) for li in lines
                      if any(w in str(li.get("description") or "").lower() for w in _CHARGE_WORDS)]
    out, records = dict(payable), []
    for field in _CHARGE_FIELDS:
        value = num(payable.get(field))
        if value and any(abs(value - a) < _LINE_TOLERANCE for a in charge_amounts):
            out[field] = ""
            records.append({"field": field, "before": payable.get(field), "after": "",
                            "trigger": "header charge repeats a charge line"})
    return (out, records) if records else (payable, [])


def withholding_not_invoiced(payable: dict) -> tuple[dict, list[dict]]:
    """Withholding tax is held back from the payment for the tax authority; it does not reduce
    the invoice. A negative withholding entry in taxes[] is left out of the booking."""
    taxes = payable.get("taxes") or []
    kept, records = [], []
    for t in taxes:
        label = f"{t.get('tax_type', '')} {t.get('tax_name', '')}".lower() if isinstance(t, dict) else ""
        if isinstance(t, dict) and num(t.get("tax_amount")) < 0 and any(w in label for w in _WITHHOLDING_WORDS):
            records.append({"field": "taxes", "before": t.get("tax_amount"), "after": "",
                            "trigger": "withholding is deducted at payment, not part of the invoice"})
        else:
            kept.append(t)
    return ({**payable, "taxes": kept}, records) if records else (payable, [])


def _discount_sign_readings(payable: dict):
    """Each positive discount line read as a deduction; when the header prints the same amount
    as its discount, also with that header discount not taken a second time."""
    lines = payable.get("line_items") or []
    header_discount = abs(num(payable.get("discount_amount")))
    for i, li in enumerate(lines):
        if not (isinstance(li, dict) and _is_discount_line(li)
                and str(li.get("quantity") or "").strip() and _line_amount(li) > 0):
            continue
        flipped = [dict(x) if isinstance(x, dict) else x for x in lines]
        flipped[i]["quantity"] = _negated(li.get("quantity"))
        if str(flipped[i].get("total") or "").strip():
            flipped[i]["total"] = f"-{abs(num(flipped[i].get('total'))):.2f}"
        record = {"step": "discount_line_sign", "line_index": i, "field": "quantity",
                  "before": li.get("quantity"), "after": flipped[i]["quantity"],
                  "trigger": "discount line read as a deduction"}
        yield {**payable, "line_items": flipped}, [record]
        if header_discount and abs(header_discount - _line_amount(li)) < _LINE_TOLERANCE:
            yield ({**payable, "line_items": flipped, "discount_amount": ""},
                   [record, {"step": "discount_line_sign", "field": "discount_amount",
                             "before": payable.get("discount_amount"), "after": "",
                             "trigger": "same deduction printed as a line"}])


_SECOND_PASS_STEPS = (
    ("drop_uncharged_components", lambda p, t: drop_uncharged_components(p)),
    ("sign_from_printed_total", lambda p, t: sign_from_printed_total(p)),
    ("price_from_single_unit_total", lambda p, t: price_from_single_unit_total(p)),
    ("price_from_total_on_row", price_from_total_on_row),
    ("fill_missing_line_amount", fill_missing_line_amount),
    ("charge_repeated_as_line", lambda p, t: charge_repeated_as_line(p)),
    ("withholding_not_invoiced", lambda p, t: withholding_not_invoiced(p)),
)
_MAX_REPAIRS = 3


def reconcile_after_grounding(payable: dict, ocr_text: str = "") -> tuple[dict, list[dict]]:
    """Second pass on the grounded payable, for payables that do not book their printed gross.

    Grounding blanks every number the page does not print, which can leave a line without the
    price or total the first pass relied on. This pass works only with what grounding kept
    and the OCR text. Its repairs: drop priced parts of a package, take credit-line signs from
    printed totals, take a one-unit price from its printed total, take a price printed on its
    row, fill the single line whose amount is printed on its row, charge a fee printed as a
    line and a header charge once, leave withholding out of the invoice, and read a positive
    discount line as a deduction. The smallest combination of repairs (at most three) that
    makes the payable book its printed gross is kept; otherwise nothing changes. A payable
    that already books is never touched. No number that is not printed is introduced, and the
    caller flags every repaired payable for review.
    """
    from itertools import combinations

    if _books_printed_gross(payable) or not str(payable.get("gross_total") or "").strip():
        return payable, []

    def apply(names):
        trial, records = payable, []
        for name, step in _SECOND_PASS_STEPS:
            if name in names:
                trial, recs = step(trial, ocr_text)
                if not recs:
                    return None, None
                records += [{"step": name, **r} for r in recs]
        return trial, records

    names = [n for n, _ in _SECOND_PASS_STEPS]
    for cost in range(1, _MAX_REPAIRS + 1):
        for combo in combinations(names, cost):
            trial, records = apply(set(combo))
            if trial is not None and _books_printed_gross(trial):
                return trial, records
        for combo in combinations(names, cost - 1):
            trial, records = apply(set(combo))
            if trial is None:
                continue
            for reading, recs in _discount_sign_readings(trial):
                if _books_printed_gross(reading):
                    return reading, records + recs
    return payable, []


def reconcile_payable(payable: dict, ocr_text: str = "") -> tuple[dict, dict[str, Any]]:
    """Run all reconciliation/detection steps in order. Returns (payable, audit) where audit
    carries every change made and every gap detected, for the pipeline trace."""
    audit: dict[str, Any] = {}

    # Runs first: it removes lines, and later steps record line indices for grounding.
    payable, components = drop_uncharged_components(payable)
    if components:
        audit["uncharged_components"] = components

    payable, discount_records = fix_discount_lines(payable)
    if discount_records:
        audit["discount_lines"] = discount_records

    payable, filled = fill_missing_line_amount(payable, ocr_text)

    payable, line_records = reconcile_line_items(payable)
    line_records = filled + line_records
    if line_records:
        audit["line_reconciliations"] = line_records

    payable, charge_warnings = dedupe_charges_against_header_tax(payable)
    if charge_warnings:
        audit["charge_dedup_warnings"] = charge_warnings

    payable, unbilled = drop_unbilled_charges(payable)
    if unbilled:
        audit["unbilled_charges"] = unbilled

    payable, inclusive = drop_tax_inside_prices(payable)
    if inclusive:
        audit["tax_inclusive_prices"] = inclusive

    gap = detect_self_consistency_gap(payable)
    if gap:
        audit["self_consistency_gap"] = gap

    return payable, audit
