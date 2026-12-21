"""Offline tests for src/demo.py: upload checks, the invoice gate, and the response shape.
The LLM step is replaced with a stub, so no keys or network are needed."""
import json
from pathlib import Path

import pymupdf as fitz
import pytest

import src.extractor as extractor
from src import demo

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = json.loads((ROOT / "sample_autodraft.json").read_text(encoding="utf-8"))

INVOICE_TEXT = [
    "INVOICE",
    "Invoice Number: INV-1001    Invoice Date: 2026-01-15",
    "Bill To: Example Buyer Ltd    VAT: GB123456789",
    "Supplier: Example Supplier GmbH",
    "Description   Qty   Unit Price   Amount",
    "Consulting services   2   500.00   1000.00",
    "Subtotal 1000.00   VAT 20% 200.00   Total Due 1200.00 EUR",
    "Payment terms: Net 30. Please pay by bank transfer.",
]
ESSAY_TEXT = [
    "My summer holiday",
    "We went to the seaside and walked along the beach every morning.",
    "The weather was warm and the food was excellent, and we read many books.",
    "Next year we would like to visit the mountains and go hiking with friends.",
]


def make_pdf(lines, pages=1):
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page()
        for i, line in enumerate(lines):
            page.insert_text((50, 60 + i * 18), line, fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def no_llm(monkeypatch):
    calls = []

    def fake_extract(text, filename="", allow_fallback=False, audit=None):
        calls.append(text)
        if audit is not None:
            audit.update(provider="stub")
        return json.loads(json.dumps(SAMPLE))

    monkeypatch.setattr(extractor, "extract_payable_from_text", fake_extract)
    return calls


def test_invoice_is_processed_with_exports(no_llm):
    resp, meta = demo.process_pdf_bytes(make_pdf(INVOICE_TEXT))
    assert resp["ok"] is True
    rec = resp["records"][0]
    assert rec["status"] in {"balanced", "mismatch", "no_total"}
    assert set(rec["exports"]) == {"sap", "netsuite", "dynamics"}
    assert rec["payable"]["invoice_number"] == SAMPLE["invoice_number"]
    assert meta["outcome"] == "processed" and meta["pages"] == 1 and meta["scanned_pages"] == 0
    assert len(no_llm) == 1


def test_non_invoice_is_rejected_before_llm(no_llm):
    resp, meta = demo.process_pdf_bytes(make_pdf(ESSAY_TEXT))
    assert resp["ok"] is False and "invoice" in resp["reason"]
    assert meta["outcome"] == "rejected_not_invoice"
    assert no_llm == []


@pytest.mark.parametrize("data, words", [
    (b"", "empty"),
    (b"hello, not a pdf", "Only PDF"),
    (b"%PDF-1.7 broken", "could not be opened"),
    (b"%PDF-" + b"0" * (demo.MAX_BYTES), "larger than"),
], ids=["empty", "not-pdf", "broken-pdf", "too-big"])
def test_bad_files_are_rejected(no_llm, data, words):
    resp, meta = demo.process_pdf_bytes(data)
    assert resp["ok"] is False and words in resp["reason"]
    assert meta["outcome"] == "rejected_file"
    assert no_llm == []


def test_too_many_pages_rejected(no_llm):
    resp, _ = demo.process_pdf_bytes(make_pdf(INVOICE_TEXT, pages=demo.MAX_PAGES + 1))
    assert resp["ok"] is False and "pages" in resp["reason"]
    assert no_llm == []


def test_log_meta_holds_no_document_values(no_llm):
    _, meta = demo.process_pdf_bytes(make_pdf(INVOICE_TEXT))
    dumped = json.dumps(meta)
    for value in ("INV-1001", "Example", SAMPLE["invoice_number"], "1200.00"):
        assert value not in dumped


def test_nothing_is_written(no_llm, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    demo.process_pdf_bytes(make_pdf(INVOICE_TEXT))
    assert list(tmp_path.iterdir()) == []


MARK_SHEET = [
    "CENTRAL BOARD OF SECONDARY EDUCATION",
    "MARKS STATEMENT CUM CERTIFICATE",
    "Roll No 9123456   Name A STUDENT",
    "SUB CODE   SUBJECT   THEORY   PRACTICAL   TOTAL   GRADE",
    "301 ENGLISH CORE 78 20 98.00 A1",
    "041 MATHEMATICS 75 20 95.00 A1",
    "Result PASS   Total 285.00",
]


def test_gate_rejects_mark_sheet_before_llm(no_llm):
    resp, meta = demo.process_pdf_bytes(make_pdf(MARK_SHEET))
    assert resp["ok"] is False and resp["stage"] == "gate"
    assert meta["outcome"] == "rejected_not_invoice"
    assert no_llm == []


RESUME = [
    "JANE DOE  Software Engineer",
    "Experience: built Python scripts for unit testing and innovative data concepts",
    "Projects: a document reader that improved accuracy rate by 12.50 percent",
    "Education: B.Tech CGPA 8.75, Class XII 91.40",
    "Skills: Python, SQL, terms of reference writing",
]


def test_gate_rejects_resume_before_llm(no_llm):
    resp, meta = demo.process_pdf_bytes(make_pdf(RESUME))
    assert resp["ok"] is False and resp["stage"] == "gate"
    assert meta["outcome"] == "rejected_not_invoice"
    assert no_llm == []


def test_gate_passes_every_sample_invoice():
    """Page 1 of every document with a payable in output/ must pass the demo gate."""
    checked = 0
    for out in sorted((ROOT / "output").glob("*.json")):
        txt = ROOT / "parsed_files" / f"{out.stem}.txt"
        if not txt.exists() or not json.loads(out.read_text(encoding="utf-8")).get("payables"):
            continue
        page1 = txt.read_text(encoding="utf-8", errors="ignore").split("--- PAGE BREAK ---")[0]
        ok, _, signs = demo.invoice_gate(page1)
        assert ok, (out.stem, signs)
        checked += 1
    assert checked >= 30


def test_stream_events_in_order(no_llm):
    events = list(demo.stream_pdf(make_pdf(INVOICE_TEXT)))
    steps = [(e.get("step"), e.get("status")) for e in events if e["type"] == "step"]
    assert steps[:4] == [("file", "done"), ("page", "active"), ("page", "done"), ("gate", "done")]
    assert ("split", "done") in steps and ("extract", "done") in steps and ("export", "done") in steps
    extracted = next(e for e in events if e.get("step") == "extract" and e["status"] == "done")
    assert ["Invoice number", SAMPLE["invoice_number"]] in extracted["fields"]
    assert events[-1]["type"] == "result" and events[-1]["ok"] is True
    assert sum(e["type"] == "result" for e in events) == 1


def test_large_scan_is_rendered_within_cap():
    from src.ocr_engine import MAX_RENDER_SIDE, render_page_to_image
    doc = fitz.open()
    page = doc.new_page(width=2384, height=3370)  # A0, about 33 x 47 inches
    img = render_page_to_image(page)
    doc.close()
    assert max(img.shape[:2]) <= MAX_RENDER_SIDE


def test_saved_page_text_and_results_skip_reading_and_llm(monkeypatch):
    """page_texts and segment_fn (used to record the sample replays) replace OCR and the LLM."""
    monkeypatch.setattr(demo, "page_fragments", lambda *a, **k: pytest.fail("page was read"))
    monkeypatch.setattr(extractor, "extract_payable_from_text", lambda *a, **k: pytest.fail("LLM was called"))
    data = make_pdf(ESSAY_TEXT)  # the PDF's own text is ignored: the saved text is used
    saved = "\n".join(INVOICE_TEXT)
    events = list(demo.stream_pdf(data, "x.pdf", page_texts=[saved],
                                  segment_fn=lambda t, label, i: ("payable", dict(SAMPLE), {"saved": True})))
    assert events[-1]["ok"] and events[-1]["records"][0]["invoice_number"] == SAMPLE["invoice_number"]
    assert any(e.get("step") == "verify" and e.get("saved") for e in events)
    with pytest.raises(ValueError):
        list(demo.stream_pdf(data, "x.pdf", page_texts=[saved, saved]))


def test_replays_match_their_sample_pdfs():
    """site/replays/index.json maps each sample's SHA-256 to a replay that ends in a result."""
    import hashlib
    index = json.loads((ROOT / "site" / "replays" / "index.json").read_text(encoding="utf-8"))
    assert index, "run python tools/build_demo_replays.py"
    for sha, stem in index.items():
        assert hashlib.sha256((ROOT / "documents" / f"{stem}.pdf").read_bytes()).hexdigest() == sha
        events = json.loads((ROOT / "site" / "replays" / f"{stem}.json").read_text(encoding="utf-8"))["events"]
        assert events[-1]["type"] == "result" and sum(e["type"] == "result" for e in events) == 1
