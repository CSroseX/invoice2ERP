"""Process one uploaded PDF in memory for the public demo. Nothing is written anywhere.

    stream_pdf(data, file_name, meta) -> iterator of events (dicts, sent to the browser as they happen)
    process_pdf_bytes(data, file_name) -> (final_event, meta)   same work, without streaming

Events have a "type": "step" for progress (one per stage the visitor sees in the timeline)
and exactly one final "result" event: {"type": "result", "ok": True, "records": [...]} or
{"type": "result", "ok": False, "stage": ..., "reason": ...}. Event values come from the
visitor's own document and go only back to the visitor.

`meta` collects metadata only (sizes, counts, outcome, timings), never document values, so
it is safe to log.

Checks, in order, all before any LLM call:
1. it is a PDF, at most MAX_BYTES, opens, is not encrypted, has at most MAX_PAGES pages;
2. page 1 reads as an invoice or credit memo (see invoice_gate). Anything else is turned
   away, so random PDFs never reach the LLM.
"""
from __future__ import annotations

import re
import time
from collections.abc import Iterator

import pymupdf as fitz

from src.classifier import classify_document_text
from src.erp_export import ERPS, book_status, export
from src.extractor import process_segment
from src.ocr_engine import is_digital_vector_page, page_fragments, reconstruct_layout
from src.segmenter import segment_document_text

MAX_BYTES = 4 * 1024 * 1024
MAX_PAGES = 5
PAGE_BREAK = "\n\n--- PAGE BREAK ---\n\n"

# Billing signs on page 1, as whole words, with the label the timeline shows.
_SIGNS = [
    ("Invoice or credit note title", r"(tax\s+)?invoice|invaice|rechnung|facture|factura|fatura|faktura|arve"
                                     r"|credit\s+note|credit\s+memo|gutschrift|kreeditarve|nota\s+de\s+cr[eé]dito|avoir"),
    ("Due date or payment terms", r"due\s+date|date\s+due|payment\s+terms|terms|amount\s+due|please\s+pay|net\s+\d+"
                                  r"|f[aä]llig|vencimento|zahlungsziel"),
    ("Billed party", r"bill(ed)?\s+to|sold\s+to|prepared\s+for|customer\s+(no|number|id)|kunden-?nr|cliente|exmo"),
    ("Quantity and price columns", r"qty|quantity|unit\s+price|price|rate|menge|einzelpreis|quant|unit[aá]rio|pre[cç]o"),
    ("Tax", r"vat|gst|mwst|ust|iva|tva|tax|nif|tin|kmkr"),
    ("Bank details", r"iban|swift|bic|sort\s+code|account\s+no|bank"),
]
_SIGN_RES = [(label, re.compile(rf"\b(?:{rx})\b", re.I)) for label, rx in _SIGNS]


class Rejected(Exception):
    """The upload is refused; the message is safe to show the visitor."""


def invoice_gate(text: str) -> tuple[bool, str, list[str]]:
    """Whether page 1 reads as a supplier invoice or credit memo.

    Needs the pipeline's classifier to call it payable, and also an invoice title or at least
    two billing signs. The classifier alone also matches tables of numbers with a "total"
    (school results, reports), which a public upload box sees often.
    Returns (ok, doc_type, signs_found).
    """
    res = classify_document_text(text)
    signs = [label for label, rx in _SIGN_RES if rx.search(text)]
    titled = signs[:1] == ["Invoice or credit note title"]
    ok = res.is_payable and (titled or len(signs) >= 2)
    return ok, res.doc_type if ok else "NOT_AN_INVOICE", signs


def _open(data: bytes) -> fitz.Document:
    if not data:
        raise Rejected("The file is empty.")
    if len(data) > MAX_BYTES:
        raise Rejected(f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    if not data.lstrip()[:5] == b"%PDF-":
        raise Rejected("Only PDF files can be processed.")
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception:
        raise Rejected("The PDF could not be opened.") from None
    if doc.needs_pass:
        doc.close()
        raise Rejected("The PDF is password protected.")
    if doc.page_count == 0:
        doc.close()
        raise Rejected("The PDF has no pages.")
    if doc.page_count > MAX_PAGES:
        n = doc.page_count
        doc.close()
        raise Rejected(f"The PDF has {n} pages; the demo takes at most {MAX_PAGES}.")
    return doc


def _fields(p: dict) -> list[list[str]]:
    """The values the timeline reveals, in reading order: [label, value]."""
    out = [
        ["Supplier", (p.get("supplier") or {}).get("name", "")],
        ["Invoice number", p.get("invoice_number", "")],
        ["Invoice date", p.get("invoice_date", "")],
        ["Due date", p.get("due_date", "")],
        ["Currency", p.get("currency", "")],
        ["Subtotal", str(p.get("subtotal", "") or "")],
        ["Tax", str(p.get("total_tax_amount", "") or "")],
        ["Gross total", str(p.get("gross_total", "") or "")],
    ]
    out = [[k, str(v or "").strip()] for k, v in out]
    lines = p.get("line_items") or []
    out.append(["Line items", f"{len(lines)} line{'s' if len(lines) != 1 else ''}"])
    for li in lines[:3]:
        desc = str(li.get("description", "") or "").strip()
        if desc:
            out.append(["Line", desc[:60]])
    return out


def _record(p: dict, n: int) -> dict:
    status, booked = book_status(p)
    return {
        "id": f"upload-{n}",
        "file": "",
        "invoice_number": p.get("invoice_number", ""),
        "supplier_name": (p.get("supplier") or {}).get("name", ""),
        "invoice_date": p.get("invoice_date", ""),
        "currency": p.get("currency", ""),
        "gross_total": str(p.get("gross_total", "")),
        "status": status,
        "booked_gross": booked,
        "needs_review": bool(p.get("__review__")),
        "payable": p,
        "exports": {erp: export(p, erp) for erp in ERPS},
    }


def _fail(meta: dict, started: float, outcome: str, stage: str, reason: str, **extra) -> dict:
    meta.update(outcome=outcome, duration_s=round(time.monotonic() - started, 2), **extra)
    return {"type": "result", "ok": False, "stage": stage, "reason": reason}


def stream_pdf(data: bytes, file_name: str = "upload.pdf", meta: dict | None = None, *,
               page_texts: list[str] | None = None, segment_fn=None) -> Iterator[dict]:
    """Events for one PDF. page_texts (already read text, one per page) skips reading the pages;
    segment_fn replaces process_segment. tools/build_demo_replays.py uses both to record the
    sample invoices from their saved output without calling the LLM again."""
    started = time.monotonic()
    segment_fn = segment_fn or process_segment
    meta = meta if meta is not None else {}
    meta["bytes"] = len(data or b"")

    try:
        doc = _open(data)
    except Rejected as e:
        yield _fail(meta, started, "rejected_file", "file", str(e))
        return

    texts: list[str] = []
    try:
        n = doc.page_count
        if page_texts is not None and len(page_texts) != n:
            raise ValueError(f"page_texts has {len(page_texts)} pages, the PDF has {n}")
        meta.update(pages=n, scanned_pages=0)
        yield {"type": "step", "step": "file", "status": "done", "pages": n, "bytes": len(data)}
        for i in range(n):
            page = doc[i]
            method = "text" if is_digital_vector_page(page) else "ocr"
            meta["scanned_pages"] += method == "ocr"
            yield {"type": "step", "step": "page", "status": "active", "page": i + 1, "of": n, "method": method}
            texts.append(page_texts[i] if page_texts is not None else reconstruct_layout(page_fragments(page)))
            yield {"type": "step", "step": "page", "status": "done", "page": i + 1, "of": n, "method": method,
                   "words": len(texts[-1].split())}
            if i == 0:
                ok, doc_type, signs = invoice_gate(texts[0])
                yield {"type": "step", "step": "gate", "status": "done" if ok else "stopped",
                       "doc_type": doc_type, "signs": signs}
                if not ok:
                    yield _fail(meta, started, "rejected_not_invoice", "gate",
                                "This doesn't look like a supplier invoice or credit memo, so it stopped here "
                                "and the AI never saw it.", signs=len(signs))
                    return
    finally:
        doc.close()

    subdocs = segment_document_text(PAGE_BREAK.join(texts))
    k = len(subdocs)
    yield {"type": "step", "step": "split", "status": "done", "count": k}

    records, declined, failed, providers = [], 0, 0, []
    for idx, seg_text in enumerate(subdocs, 1):
        label = f"{file_name}#subdoc{idx}" if k > 1 else file_name
        yield {"type": "step", "step": "extract", "status": "active", "index": idx, "of": k}
        outcome, item, audit = segment_fn(seg_text, label, idx)
        if outcome == "declined":
            declined += 1
            yield {"type": "step", "step": "extract", "status": "skipped", "index": idx, "of": k,
                   "doc_type": item["doc_type"]}
            continue
        if outcome == "failed":
            failed += 1
            yield {"type": "step", "step": "extract", "status": "failed", "index": idx, "of": k}
            continue
        providers.append(audit.get("provider", ""))
        yield {"type": "step", "step": "extract", "status": "done", "index": idx, "of": k, "fields": _fields(item)}
        yield {"type": "step", "step": "verify", "status": "done", "index": idx,
               "removed": audit.get("grounding_warnings", 0), "derived": audit.get("reconciliation_changes", 0),
               **({"saved": True} if audit.get("saved") else {})}
        rec = _record(item, len(records) + 1)
        yield {"type": "step", "step": "total", "status": rec["status"], "index": idx,
               "booked": rec["booked_gross"], "printed": rec["gross_total"], "currency": rec["currency"],
               "review": rec["needs_review"]}
        yield {"type": "step", "step": "export", "status": "done", "index": idx,
               "erps": [[erp, rec["exports"][erp]["record_type"]] for erp in ERPS]}
        records.append(rec)

    meta.update(payables=len(records), declined=declined, failed=failed,
                statuses=[r["status"] for r in records], providers=providers)
    if not records:
        if failed:
            yield _fail(meta, started, "no_payable", "extract",
                        "The AI service didn't answer properly this time. Please try again in a minute.")
        else:
            yield _fail(meta, started, "no_payable", "extract", "No invoice was found in this PDF.")
        return
    meta.update(outcome="processed", duration_s=round(time.monotonic() - started, 2))
    yield {"type": "result", "ok": True, "records": records, "declined": declined}


def process_pdf_bytes(data: bytes, file_name: str = "upload.pdf") -> tuple[dict, dict]:
    """Run stream_pdf to the end; returns (final result event, meta)."""
    meta: dict = {}
    final: dict = {}
    for event in stream_pdf(data, file_name, meta):
        final = event
    return final, meta
