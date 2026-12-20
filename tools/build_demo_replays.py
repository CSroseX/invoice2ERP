"""Record the demo's step events for the sample invoices, from their saved output.

For each documents/<stem>.pdf that the demo accepts (size and page limits) this runs
src.demo.stream_pdf with the cached text in parsed_files/<stem>.txt and the saved payables in
output/<stem>.json, so no OCR and no LLM call happen. The events are written to
site/replays/<stem>.json, and site/replays/index.json maps each PDF's SHA-256 to its stem.
The demo page replays these when the visitor picks a file that is byte-identical to a sample.

    python tools/build_demo_replays.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.classifier import classify_document_text  # noqa: E402
from src.demo import MAX_BYTES, MAX_PAGES, stream_pdf  # noqa: E402

EXCLUDE = {"INV-34", "INV-35"}  # same set as tools/load_invoices.py: kept off the site
OUT = ROOT / "site" / "replays"


def saved_segments(saved: dict):
    """A segment_fn that returns the saved result for each segment instead of calling the LLM."""
    payables = list(saved.get("payables", []))
    failed = {f.get("segment") for f in saved.get("failed", [])}

    def segment(seg_text: str, label: str, idx: int):
        res = classify_document_text(seg_text, filename=label)
        if not res.is_payable:
            return "declined", {"doc_type": res.doc_type}, {}
        if idx in failed:
            return "failed", {"segment": idx}, {}
        if not payables:
            raise ValueError("more payable segments than saved payables")
        return "payable", payables.pop(0), {"saved": True}

    return segment, payables


def build(pdf: Path) -> tuple[str, dict] | str:
    stem = pdf.stem
    data = pdf.read_bytes()
    text_file, out_file = ROOT / "parsed_files" / f"{stem}.txt", ROOT / "output" / f"{stem}.json"
    if len(data) > MAX_BYTES:
        return "larger than the demo limit"
    if not text_file.exists() or not out_file.exists():
        return "no cached text or saved output"
    pages = text_file.read_text(encoding="utf-8").split("--- PAGE BREAK ---")
    if len(pages) > MAX_PAGES:
        return f"{len(pages)} pages, over the demo limit"
    segment, left = saved_segments(json.loads(out_file.read_text(encoding="utf-8")))
    try:
        events = list(stream_pdf(data, pdf.name, page_texts=[p.strip("\n") for p in pages], segment_fn=segment))
    except ValueError as e:
        return str(e)
    if left:
        return f"{len(left)} saved payables were not matched to a segment"
    return hashlib.sha256(data).hexdigest(), {"stem": stem, "events": events}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    index = {}
    for pdf in sorted((ROOT / "documents").glob("*.pdf")):
        if pdf.stem in EXCLUDE:
            continue
        got = build(pdf)
        if isinstance(got, str):
            print(f"skip {pdf.stem}: {got}")
            continue
        sha, replay = got
        last = replay["events"][-1]
        (OUT / f"{pdf.stem}.json").write_text(json.dumps(replay, separators=(",", ":")), encoding="utf-8")
        index[sha] = pdf.stem
        print(f"ok   {pdf.stem}: {len(replay['events'])} events, result ok={last.get('ok')}")
    (OUT / "index.json").write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
    print(f"{len(index)} replays written to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
