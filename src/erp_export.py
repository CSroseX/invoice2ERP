"""Map one payable to the import shape of three ERPs.

    export(payable, erp, mapping=None) -> {"erp", "record_type", "payload", "needs_mapping", "booked_gross"}

Supported `erp` values:
- "sap":      SAP S/4HANA supplier invoice, OData service API_SUPPLIERINVOICE_PROCESS_SRV
              (entity A_SupplierInvoice with deep-insert G/L lines and tax lines).
- "netsuite": NetSuite vendor bill / vendor credit, SuiteScript record field ids.
- "dynamics": Dynamics 365 Business Central API v2.0 purchaseInvoice / purchaseCreditMemo.

Amounts are computed with the same helpers erp.py uses (imported read-only), so the
lines, charges and taxes of every export add up to the gross erp.py books.

Codes that only exist inside a customer's ERP (G/L account, tax codes, payment terms,
item numbers) cannot come from the document. Pass them in `mapping`; anything missing is
left empty and listed in `needs_mapping`, never guessed.

mapping keys (all optional):
    gl_account     str            expense G/L account for every line
    item_number    str            item / product number (NetSuite item, Business Central item)
    vendors        {supplier_id: erp vendor number}   default: the record's supplier_id
    tax_codes      {tax_type_code or tax_name: erp tax code}
    payment_terms  {payment_term_id: erp payment terms code}
"""
from __future__ import annotations

from typing import Any

from erp import _line_base, erp_book, num, round2

ERPS = ("sap", "netsuite", "dynamics")


def book_status(p: dict) -> tuple[str, str]:
    """(status, booked_gross) for a payable. status: balanced | mismatch | no_total.

    A blank printed gross is no_total, not a pass.
    """
    try:
        booked = erp_book(p)["will_book_gross"]
    except Exception:
        return "mismatch", ""
    if str(p.get("gross_total", "")).strip() == "":
        return "no_total", f"{booked:.2f}"
    ok = abs(booked - num(p.get("gross_total"))) < 0.05
    return ("balanced" if ok else "mismatch"), f"{booked:.2f}"

_CHARGES = (
    ("freight_charges", "Freight"),
    ("insurance_charges", "Insurance"),
    ("extra_charges", "Other charges"),
    ("excise_duties", "Excise duty"),
)


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _money(x: float) -> str:
    return f"{round2(x):.2f}"


def _qty(v: Any) -> str:
    q = num(v)
    return f"{q:g}" if q else "0"


class _Mapper:
    """Looks up customer-specific codes and records the ones that are missing."""

    def __init__(self, mapping: dict | None):
        self.m = mapping or {}
        self.missing: list[str] = []

    def _miss(self, what: str) -> str:
        if what not in self.missing:
            self.missing.append(what)
        return ""

    def value(self, key: str, what: str) -> str:
        return _s(self.m.get(key)) or self._miss(what)

    def lookup(self, table: str, key: str, what: str) -> str:
        if not key:
            return self._miss(what)
        return _s((self.m.get(table) or {}).get(key)) or self._miss(f"{what} for '{key}'")

    def vendor(self, supplier_id: str) -> str:
        mapped = _s((self.m.get("vendors") or {}).get(supplier_id))
        return mapped or supplier_id or self._miss("vendor number (supplier not matched)")


def _tax_amount(t: dict, base: float) -> float:
    """A tax's amount as erp.py derives it: the stated amount, else rate x base."""
    rate = num(_s(t.get("tax_rate")).replace("%", ""))
    amt = num(t.get("tax_amount"))
    if amt == 0 and rate > 0:
        amt = round2(base * rate / 100.0)
    return amt


def _tax_key(t: dict) -> str:
    return _s(t.get("tax_type_code")) or _s(t.get("tax_name")) or _s(t.get("tax_type"))


def _line_tax_list(li: dict) -> list[dict]:
    taxes = [t for t in (li.get("taxes") or []) if isinstance(t, dict)]
    if not taxes and (_s(li.get("tax_rate")) or _s(li.get("tax_amount"))):
        taxes = [{"tax_rate": li.get("tax_rate", ""), "tax_amount": li.get("tax_amount", "")}]
    return taxes


def _breakdown(p: dict) -> dict:
    """Split a payable into lines, charges, header discount and taxes, with amounts."""
    lines, taxes = [], []
    net_total = 0.0
    for li in p.get("line_items") or []:
        if not isinstance(li, dict):
            continue
        base = _line_base(li)
        net_total += base
        line_taxes = []
        for t in _line_tax_list(li):
            rate_str = _s(t.get("tax_rate")).replace("%", "")
            amt = _tax_amount(t, base)
            if rate_str == "" and amt == 0:
                continue
            line_taxes.append({"key": _tax_key(t), "rate": num(rate_str), "amount": amt, "base": base})
        taxes += line_taxes
        lines.append({
            "description": _s(li.get("description")),
            "item_type": _s(li.get("item_type")),
            "uom": _s(li.get("uom")),
            "quantity": li.get("quantity"),
            "unit_price": num(li.get("unit_price")),
            "discount": abs(num(li.get("discount"))),
            "discount_percentage": abs(num(li.get("discount_percentage"))),
            "net": base,
            "tax_key": line_taxes[0]["key"] if line_taxes else "",
        })

    discount = abs(num(p.get("discount_amount")))
    net_base = net_total - discount
    for t in p.get("taxes") or []:
        if isinstance(t, dict):
            taxes.append({"key": _tax_key(t), "rate": num(_s(t.get("tax_rate")).replace("%", "")),
                          "amount": _tax_amount(t, net_base), "base": net_base})
    header_keys = [_tax_key(t) for t in (p.get("taxes") or []) if isinstance(t, dict)]
    # A single header tax applies to every line that carries no tax of its own.
    default_key = header_keys[0] if len(header_keys) == 1 else ""
    for ln in lines:
        ln["tax_key"] = ln["tax_key"] or default_key

    charges = [{"description": label, "amount": num(p.get(field))}
               for field, label in _CHARGES if num(p.get(field))]
    return {"lines": lines, "charges": charges, "discount": discount, "taxes": taxes,
            "default_tax_key": default_key}


def _gross(p: dict) -> float:
    printed = _s(p.get("gross_total"))
    return num(printed) if printed else erp_book(p)["will_book_gross"]


def _sap(p: dict, b: dict, mp: _Mapper, credit: bool) -> tuple[str, dict]:
    def dt(d: str) -> str:
        return f"{d}T00:00:00" if d else ""

    cur = _s(p.get("currency"))
    gl = mp.value("gl_account", "G/L account")
    items = []

    def add(text: str, amount: float, tax_key: str, debit_credit: str = "S") -> None:
        items.append({
            "SupplierInvoiceItem": str(len(items) + 1),
            "GLAccount": gl,
            "DocumentCurrency": cur,
            "SupplierInvoiceItemAmount": _money(amount),
            "DebitCreditCode": debit_credit,
            "TaxCode": mp.lookup("tax_codes", tax_key, "tax code") if tax_key else "",
            "SupplierInvoiceItemText": text[:50],
        })

    for ln in b["lines"]:
        add(ln["description"], ln["net"], ln["tax_key"])
    for ch in b["charges"]:
        add(ch["description"], ch["amount"], "")
    if b["discount"]:
        add("Discount", b["discount"], b["default_tax_key"], "H")

    tax_lines = [{
        "TaxCode": mp.lookup("tax_codes", t["key"], "tax code"),
        "DocumentCurrency": cur,
        "TaxAmount": _money(t["amount"]),
        "TaxBaseAmountInTransCrcy": _money(t["base"]),
    } for t in b["taxes"]]

    term = _s(p.get("payment_term_id"))
    payload = {
        "CompanyCode": _s((p.get("buyer") or {}).get("company_code")) or mp._miss("company code"),
        "DocumentDate": dt(_s(p.get("invoice_date"))),
        "PostingDate": dt(_s(p.get("invoice_date"))),
        "SupplierInvoiceIDByInvcgParty": _s(p.get("invoice_number")),
        "InvoicingParty": mp.vendor(_s((p.get("supplier") or {}).get("supplier_id"))),
        "DocumentCurrency": cur,
        "InvoiceGrossAmount": _money(_gross(p)),
        "SupplierInvoiceIsCreditMemo": "X" if credit else "",
        "DueCalculationBaseDate": dt(_s(p.get("invoice_date"))),
        "PaymentTerms": mp.lookup("payment_terms", term, "payment terms") if term else "",
        "SupplierVATRegistration": _s((p.get("supplier") or {}).get("vat_id")),
        "TaxIsCalculatedAutomatically": False,
        "to_SupplierInvoiceItemGLAcct": {"results": items},
        "to_SupplierInvoiceTax": {"results": tax_lines},
    }
    return "A_SupplierInvoice", payload


def _netsuite(p: dict, b: dict, mp: _Mapper, credit: bool) -> tuple[str, dict]:
    item_no = mp.value("item_number", "item number")
    items = [{
        "item": item_no,
        "description": ln["description"],
        "quantity": _qty(ln["quantity"]),
        "rate": _money(ln["net"] / num(ln["quantity"])) if num(ln["quantity"]) else _money(ln["net"]),
        "amount": _money(ln["net"]),
    } for ln in b["lines"]]
    expenses = []
    if b["charges"] or b["discount"]:
        gl = mp.value("gl_account", "G/L account")
        expenses = [{"account": gl, "amount": _money(ch["amount"]), "memo": ch["description"]}
                    for ch in b["charges"]]
        if b["discount"]:
            expenses.append({"account": gl, "amount": _money(-b["discount"]), "memo": "Discount"})
    taxdetails = [{
        "taxcode": mp.lookup("tax_codes", t["key"], "tax code"),
        "taxbasis": _money(t["base"]),
        "taxrate": f"{t['rate']:g}",
        "taxamount": _money(t["amount"]),
    } for t in b["taxes"]]

    term = _s(p.get("payment_term_id"))
    payload = {
        "entity": mp.vendor(_s((p.get("supplier") or {}).get("supplier_id"))),
        "tranid": _s(p.get("invoice_number")),
        "trandate": _s(p.get("invoice_date")),
        "duedate": _s(p.get("due_date")),
        "currency": _s(p.get("currency")),
        "usertotal": _money(_gross(p)),
    }
    if not credit:
        payload["terms"] = mp.lookup("payment_terms", term, "payment terms") if term else ""
    payload["item"] = items
    if expenses:
        payload["expense"] = expenses
    payload["taxdetails"] = taxdetails
    return ("vendorcredit" if credit else "vendorbill"), payload


def _dynamics(p: dict, b: dict, mp: _Mapper, credit: bool) -> tuple[str, dict]:
    item_no = _s(mp.m.get("item_number"))
    if item_no:
        line_type, obj = "Item", item_no
    else:
        line_type, obj = "Account", mp.value("gl_account", "G/L account or item number")

    def tax(key: str) -> str:
        return mp.lookup("tax_codes", key, "tax code") if key else ""

    lines = []
    for ln in b["lines"]:
        row = {
            "lineType": line_type,
            "lineObjectNumber": obj,
            "description": ln["description"],
            "unitOfMeasureCode": ln["uom"],
            "quantity": num(ln["quantity"]),
            "unitCost": ln["unit_price"],
            "taxCode": tax(ln["tax_key"]),
        }
        if ln["discount_percentage"]:
            row["discountPercent"] = ln["discount_percentage"]
        elif ln["discount"]:
            row["discountAmount"] = ln["discount"]
        lines.append(row)
    if b["charges"]:
        gl = mp.value("gl_account", "G/L account for charges")
        for ch in b["charges"]:
            lines.append({"lineType": "Account", "lineObjectNumber": gl, "description": ch["description"],
                          "quantity": 1, "unitCost": round2(ch["amount"]), "taxCode": ""})

    vendor = mp.vendor(_s((p.get("supplier") or {}).get("supplier_id")))
    date = _s(p.get("invoice_date"))
    if credit:
        payload = {"vendorNumber": vendor, "vendorCreditMemoNumber": _s(p.get("invoice_number")),
                   "creditMemoDate": date, "postingDate": date, "dueDate": _s(p.get("due_date")),
                   "currencyCode": _s(p.get("currency"))}
    else:
        payload = {"vendorNumber": vendor, "vendorInvoiceNumber": _s(p.get("invoice_number")),
                   "invoiceDate": date, "postingDate": date, "dueDate": _s(p.get("due_date")),
                   "currencyCode": _s(p.get("currency"))}
    if b["discount"]:
        payload["discountAmount"] = round2(b["discount"])
    payload["purchaseCreditMemoLines" if credit else "purchaseInvoiceLines"] = lines
    return ("purchaseCreditMemo" if credit else "purchaseInvoice"), payload


_BUILDERS = {"sap": _sap, "netsuite": _netsuite, "dynamics": _dynamics}


def export(payable: dict, erp: str, mapping: dict | None = None) -> dict:
    """Return one payable in the import shape of `erp` ("sap", "netsuite" or "dynamics")."""
    if erp not in _BUILDERS:
        raise ValueError(f"unknown erp {erp!r}; expected one of {', '.join(ERPS)}")
    if not isinstance(payable, dict):
        raise ValueError("payable must be a JSON object")
    mp = _Mapper(mapping)
    credit = _s(payable.get("invoice_type")).upper() == "CREDIT_MEMO"
    record_type, payload = _BUILDERS[erp](payable, _breakdown(payable), mp, credit)
    return {
        "erp": erp,
        "record_type": record_type,
        "payload": payload,
        "needs_mapping": mp.missing,
        "booked_gross": _money(erp_book(payable)["will_book_gross"]),
    }
