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


def reconcile_line_items(payable: dict) -> tuple[dict, list[dict]]:
    """Rewrite unit_price where quantity x unit_price disagrees with the document's own
    printed line total, but only on payables whose header arithmetic corroborates the gap.

    Returns (payable_with_reconciliations, reconciliation_records). Each record documents
    the line index, before/after unit_price, and the trigger, so no value changes silently.
    """
    records: list[dict] = []
    if not _document_self_consistent(payable):
        return payable, records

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
        if not printed_total or qty == 0:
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


def reconcile_payable(payable: dict) -> tuple[dict, dict[str, Any]]:
    """Run all reconciliation/detection steps in order. Returns (payable, audit) where audit
    carries every change made and every gap detected, for the pipeline trace."""
    audit: dict[str, Any] = {}

    # Runs first: it removes lines, and later steps record line indices for grounding.
    payable, components = drop_uncharged_components(payable)
    if components:
        audit["uncharged_components"] = components

    payable, line_records = reconcile_line_items(payable)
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
