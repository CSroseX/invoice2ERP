"""Offline tests for src/erp_export.py: field names, credit memos, mapping gaps, and that
every export adds up to the gross erp.py books."""
import copy
import json
from pathlib import Path

import pytest

from erp import erp_book
from src.erp_export import ERPS, export

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = json.loads((ROOT / "sample_autodraft.json").read_text(encoding="utf-8"))
MAPPING = {"gl_account": "400000", "item_number": "SERVICE-01",
           "tax_codes": {"VAT": "V0"}, "payment_terms": {"Net_10": "N010"}}


def _all_payables():
    for f in sorted((ROOT / "output").glob("*.json")):
        for i, p in enumerate(json.loads(f.read_text(encoding="utf-8")).get("payables", [])):
            yield f"{f.stem}-{i + 1}", p


PAYABLES = list(_all_payables())


def _f(x):
    return float(x or 0)


def _sap_total(payload):
    items = payload["to_SupplierInvoiceItemGLAcct"]["results"]
    net = sum(_f(i["SupplierInvoiceItemAmount"]) * (1 if i["DebitCreditCode"] == "S" else -1) for i in items)
    return net + sum(_f(t["TaxAmount"]) for t in payload["to_SupplierInvoiceTax"]["results"])


def _netsuite_total(payload):
    return (sum(_f(i["amount"]) for i in payload["item"])
            + sum(_f(e["amount"]) for e in payload.get("expense", []))
            + sum(_f(t["taxamount"]) for t in payload["taxdetails"]))


def test_sap_header_and_lines():
    out = export(SAMPLE, "sap", MAPPING)
    p = out["payload"]
    assert out["record_type"] == "A_SupplierInvoice"
    assert p["SupplierInvoiceIDByInvcgParty"] == "265345"
    assert p["DocumentDate"] == "2026-02-02T00:00:00"
    assert p["InvoicingParty"] == "2845695"
    assert p["InvoiceGrossAmount"] == "438.00"
    assert p["PaymentTerms"] == "N010"
    assert p["SupplierInvoiceIsCreditMemo"] == ""
    items = p["to_SupplierInvoiceItemGLAcct"]["results"]
    assert [i["SupplierInvoiceItemAmount"] for i in items] == ["292.00", "146.00"]
    assert all(i["GLAccount"] == "400000" and i["TaxCode"] == "V0" for i in items)
    assert out["needs_mapping"] == []


def test_netsuite_bill():
    out = export(SAMPLE, "netsuite", MAPPING)
    p = out["payload"]
    assert out["record_type"] == "vendorbill"
    assert (p["entity"], p["tranid"], p["trandate"], p["duedate"]) == ("2845695", "265345", "2026-02-02", "2026-02-12")
    assert p["item"][0] == {"item": "SERVICE-01", "description": "Projektmanagement Nachberechnung aus November",
                            "quantity": "4", "rate": "73.00", "amount": "292.00"}
    assert p["taxdetails"][0]["taxcode"] == "V0"


def test_dynamics_invoice():
    out = export(SAMPLE, "dynamics", MAPPING)
    p = out["payload"]
    assert out["record_type"] == "purchaseInvoice"
    assert (p["vendorNumber"], p["vendorInvoiceNumber"], p["invoiceDate"]) == ("2845695", "265345", "2026-02-02")
    line = p["purchaseInvoiceLines"][0]
    assert (line["lineType"], line["lineObjectNumber"], line["quantity"], line["unitCost"]) == ("Item", "SERVICE-01", 4, 73.0)


def test_credit_memo_record_types():
    credit = dict(SAMPLE, invoice_type="CREDIT_MEMO")
    assert export(credit, "sap", MAPPING)["payload"]["SupplierInvoiceIsCreditMemo"] == "X"
    ns = export(credit, "netsuite", MAPPING)
    assert ns["record_type"] == "vendorcredit" and "terms" not in ns["payload"]
    d = export(credit, "dynamics", MAPPING)
    assert d["record_type"] == "purchaseCreditMemo"
    assert d["payload"]["vendorCreditMemoNumber"] == "265345" and "purchaseCreditMemoLines" in d["payload"]


def test_missing_codes_are_listed_not_guessed():
    out = export(SAMPLE, "sap")
    assert out["payload"]["to_SupplierInvoiceItemGLAcct"]["results"][0]["GLAccount"] == ""
    assert "G/L account" in out["needs_mapping"]
    assert "tax code for 'VAT'" in out["needs_mapping"]
    assert "payment terms for 'Net_10'" in out["needs_mapping"]


def test_unmatched_supplier_is_flagged():
    p = copy.deepcopy(SAMPLE)
    p["supplier"]["supplier_id"] = ""
    assert "vendor number (supplier not matched)" in export(p, "netsuite", MAPPING)["needs_mapping"]


def test_charges_and_discount():
    p = dict(SAMPLE, freight_charges="10.00", discount_amount="38.00", taxes=[])
    sap = export(p, "sap", MAPPING)["payload"]["to_SupplierInvoiceItemGLAcct"]["results"]
    assert (sap[2]["SupplierInvoiceItemText"], sap[2]["SupplierInvoiceItemAmount"]) == ("Freight", "10.00")
    assert (sap[3]["DebitCreditCode"], sap[3]["SupplierInvoiceItemAmount"]) == ("H", "38.00")
    assert _sap_total(export(p, "sap", MAPPING)["payload"]) == pytest.approx(erp_book(p)["will_book_gross"])


def test_unknown_erp():
    with pytest.raises(ValueError):
        export(SAMPLE, "oracle")


@pytest.mark.skipif(not PAYABLES, reason="no output/*.json")
@pytest.mark.parametrize("pid,payable", PAYABLES, ids=[pid for pid, _ in PAYABLES])
def test_every_export_adds_up_to_the_booked_gross(pid, payable):
    booked = erp_book(payable)["will_book_gross"]
    for erp in ERPS:
        assert export(payable, erp, MAPPING)["booked_gross"] == f"{booked:.2f}"
    assert _sap_total(export(payable, "sap", MAPPING)["payload"]) == pytest.approx(booked, abs=0.011)
    assert _netsuite_total(export(payable, "netsuite", MAPPING)["payload"]) == pytest.approx(booked, abs=0.011)
