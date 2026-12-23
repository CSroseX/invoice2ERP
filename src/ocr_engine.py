"""
ocr_engine.py — Phase 1: PDF → Raw OCR Text with bounding boxes.

Renders each PDF page to a 300 DPI image via PyMuPDF, then runs OCR (EasyOCR)
or native text extraction to obtain text fragments with spatial coordinates and confidence scores.

Usage:
    from src.ocr_engine import extract_pages, reconstruct_layout

    pages = extract_pages("documents/INV-01.pdf")
    for i, page in enumerate(pages):
        print(f"--- Page {i+1} ---")
        for frag in page:
            print(f"  [{frag['confidence']:.2f}] {frag['text']}")
"""
from __future__ import annotations

import os
from typing import Any

import numpy as np
from PIL import Image
import pymupdf as fitz  # PyMuPDF


# ---------------------------------------------------------------------------
# Lazy OCR Reader initialization
# EasyOCR is the supported engine: it installs from pip wheels on Linux, macOS and
# Windows and runs on CPU. Other engines are benchmark-only (tools/ocr_benchmark/).
# ---------------------------------------------------------------------------
_ocr_instance = None
_ocr_type = None


def _get_ocr():
    """Lazy-init a single OCR reader instance (reused across calls)."""
    global _ocr_instance, _ocr_type
    if _ocr_instance is None:
        try:
            import easyocr
        except ImportError as e:
            raise ImportError(
                "Scanned pages need EasyOCR. Install the full pipeline dependencies: "
                "pip install -r requirements-full.txt"
            ) from e
        _ocr_instance = easyocr.Reader(["en"], gpu=False, verbose=False)
        _limit_detector_memory(_ocr_instance.detector)
        _ocr_type = "easyocr"
    return _ocr_instance, _ocr_type


# ---------------------------------------------------------------------------
# Detector memory
# EasyOCR's text detector (CRAFT) needs several GB for a 300 DPI page, nearly all of it in the
# few layers that work at full and half resolution. Those layers only look at nearby pixels, so
# they are run in overlapping strips: the output is the same and the peak is a fraction.
# ---------------------------------------------------------------------------
STRIP_ROWS = 256  # input rows per strip; must be even (the first block halves the resolution)


def _in_strips(fn, inputs: list, rows: int, pad: int, shrink: int = 1):
    """fn(*inputs) computed in horizontal strips of tensors that share a height. `pad` rows of
    context must cover fn's reach; `shrink` is how much fn reduces the height. rows and pad
    must be multiples of shrink."""
    height, whole = inputs[0].shape[2], None
    for top in range(0, height, rows):
        first, last = max(0, top - pad), min(height, top + rows + pad)
        out = fn(*(x[:, :, first:last] for x in inputs))
        if whole is None:
            whole = out.new_empty((out.shape[0], out.shape[1], height // shrink, out.shape[3]))
        start, at = (top - first) // shrink, top // shrink
        keep = min(rows // shrink, whole.shape[2] - at)
        whole[:, :, at:at + keep] = out[:, :, start:start + keep]
    return whole


def _limit_detector_memory(net) -> None:
    """Replace the forward pass of EasyOCR 1.7.2's CRAFT network with an equivalent one that uses strips."""
    import torch
    import torch.nn.functional as F

    def upsample(y, like):
        return F.interpolate(y, size=like.shape[2:], mode="bilinear", align_corners=False)

    def forward(x):
        base = net.basenet
        # Reach of slice1: two 3x3 convolutions, a 2x2 pool, two more 3x3 convolutions (6 rows).
        half = _in_strips(base.slice1, [x], rows=STRIP_ROWS, pad=8, shrink=2)
        # Reach of slice2: a pool and two 3x3 convolutions (4 rows). It starts with an in-place ReLU,
        # so `half` is rectified too, as in the original network.
        quarter = _in_strips(base.slice2, [half], rows=STRIP_ROWS // 2, pad=8, shrink=2)
        # Reach of slice3: a 3x3 convolution, a pool and two 3x3 convolutions (6 rows).
        eighth = _in_strips(base.slice3, [quarter], rows=STRIP_ROWS // 2, pad=8, shrink=2)
        sixteenth = base.slice4(eighth)
        y = net.upconv1(torch.cat([base.slice5(sixteenth), sixteenth], dim=1))
        # Reach of upconv2 and upconv3: one 3x3 convolution each (1 row).
        y = _in_strips(lambda up, skip: net.upconv2(torch.cat([up, skip], dim=1)),
                       [upsample(y, eighth), eighth], rows=STRIP_ROWS // 8, pad=4)
        del sixteenth, eighth
        y = _in_strips(lambda up, skip: net.upconv3(torch.cat([up, skip], dim=1)),
                       [upsample(y, quarter), quarter], rows=STRIP_ROWS // 4, pad=4)
        del quarter
        y = upsample(y, half)
        # Reach of the last block: four 3x3 convolutions (4 rows).
        y = _in_strips(lambda up, skip: net.conv_cls(net.upconv4(torch.cat([up, skip], dim=1))),
                       [y, half], rows=STRIP_ROWS // 2, pad=8)
        return y.permute(0, 2, 3, 1), None  # EasyOCR ignores the second value

    net.forward = forward


# ---------------------------------------------------------------------------
# Core: PDF → pages of OCR fragments
# ---------------------------------------------------------------------------

# Longest side of a rendered page, in pixels: an A4 page at 300 DPI. Larger pages (posters,
# photos placed on oversized pages) are rendered smaller, so OCR memory stays bounded.
MAX_RENDER_SIDE = 3508


def render_page_to_image(page: fitz.Page, dpi: int = 300, max_side: int = MAX_RENDER_SIDE) -> np.ndarray:
    """Render a single PyMuPDF page to a numpy RGB array at the given DPI, capped at max_side pixels."""
    zoom = dpi / 72.0  # PyMuPDF default is 72 DPI
    longest = max(page.rect.width, page.rect.height) * zoom
    if max_side and longest > max_side:
        zoom *= max_side / longest
    matrix = fitz.Matrix(zoom, zoom)
    pixmap = page.get_pixmap(matrix=matrix, alpha=False)

    img = Image.frombytes("RGB", [pixmap.width, pixmap.height], pixmap.samples)
    return np.array(img)


def ocr_image(img_array: np.ndarray) -> list[dict]:
    """Run OCR on a numpy RGB image array.

    Returns a list of fragment dicts:
        {
            "text": str,
            "bbox": [[x1,y1], [x2,y2], [x3,y3], [x4,y4]],  # 4 corners
            "confidence": float
        }
    """
    ocr, ocr_type = _get_ocr()
    fragments = []

    if ocr_type == "easyocr":
        # easyocr readtext returns list of (bbox, text, prob)
        # bbox is [[x1,y1], [x2,y2], [x3,y3], [x4,y4]]
        results = ocr.readtext(img_array)
        for bbox, text, prob in results:
            # Convert bbox coordinates (int/float) to standard float list
            clean_bbox = [[float(pt[0]), float(pt[1])] for pt in bbox]
            fragments.append({
                "text": text.strip(),
                "bbox": clean_bbox,
                "confidence": float(prob),
            })

    return fragments


def extract_native_text(page: fitz.Page) -> list[dict]:
    """Extract native selectable text from a PyMuPDF page if available."""
    words = page.get_text("words")  # returns (x0, y0, x1, y1, word, block_no, line_no, word_no)
    fragments = []
    for w in words:
        x0, y0, x1, y1, word = w[0], w[1], w[2], w[3], w[4]
        fragments.append({
            "text": word,
            "bbox": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
            "confidence": 1.0,
        })
    return fragments


def is_digital_vector_page(page: fitz.Page) -> bool:
    """Check if a PyMuPDF page is a digital PDF page with native vector text."""
    blocks = page.get_text("blocks")
    if not blocks:
        return False

    images = page.get_images()
    page_area = abs(page.rect.width * page.rect.height)

    # Check if page has a single full-page background image covering >80% of canvas
    has_fullpage_background = False
    if page_area > 0 and images:
        for img in images:
            xref = img[0]
            try:
                img_rects = page.get_image_rects(xref)
                for r in img_rects:
                    if (abs(r.width * r.height) / page_area) > 0.80:
                        has_fullpage_background = True
                        break
            except Exception:
                pass

    # If page has native text blocks and NO full-page raster image overlay, it is digital
    if len(blocks) >= 1 and not has_fullpage_background:
        return True

    # Fallback: if native text has 10+ words, treat as digital
    words = page.get_text("words")
    return len(words) >= 10


def extract_pages(pdf_path: str, dpi: int = 300) -> list[list[dict]]:
    """Extract text from every page of a PDF.

    Uses native vector text if present (digital PDF), otherwise runs OCR (scanned PDF).
    """
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    doc = fitz.open(pdf_path)
    try:
        return [page_fragments(doc[i], dpi=dpi) for i in range(len(doc))]
    finally:
        doc.close()


def page_fragments(page: fitz.Page, dpi: int = 300) -> list[dict]:
    """Text fragments of one page: native vector text if present, otherwise OCR."""
    if is_digital_vector_page(page):
        return extract_native_text(page)
    return ocr_image(render_page_to_image(page, dpi=dpi))


# ---------------------------------------------------------------------------
# Phase 2: Scale-Invariant Spatial Layout Reconstruction
# ---------------------------------------------------------------------------

def reconstruct_layout(fragments: list[dict], line_threshold: float | None = None) -> str:
    """Convert OCR/Text fragments into a spatially-aware layout string.

    Uses dynamic scale-invariant line heights and character width calculations
    derived from the page's bounding box statistics (DPI-independent).
    """
    if not fragments:
        return ""

    annotated = []
    heights = []
    char_widths = []

    for frag in fragments:
        x0 = frag["bbox"][0][0]
        y0 = frag["bbox"][0][1]
        x1 = frag["bbox"][1][0]
        y1 = frag["bbox"][2][1]

        h = abs(y1 - y0)
        w = abs(x1 - x0)
        text_len = max(1, len(frag["text"]))

        if h > 0:
            heights.append(h)
        if w > 0:
            char_widths.append(w / text_len)

        annotated.append({
            "text": frag["text"],
            "x": x0,
            "y": y0,
            "x_end": x1,
            "confidence": frag.get("confidence", 1.0),
        })

    # Dynamic line height & character width calculation
    median_h = float(np.median(heights)) if heights else 16.0
    median_char_w = float(np.median(char_widths)) if char_widths else 8.0

    if line_threshold is None:
        line_threshold = max(6.0, 0.5 * median_h)

    char_width_px = max(4.0, median_char_w)

    annotated.sort(key=lambda f: (f["y"], f["x"]))

    lines: list[list[dict]] = []
    current_line: list[dict] = [annotated[0]]

    for frag in annotated[1:]:
        if abs(frag["y"] - current_line[0]["y"]) <= line_threshold:
            current_line.append(frag)
        else:
            lines.append(current_line)
            current_line = [frag]
    lines.append(current_line)

    output_lines = []
    for line_frags in lines:
        line_frags.sort(key=lambda f: f["x"])
        parts = []
        for i, frag in enumerate(line_frags):
            if i > 0:
                gap_px = frag["x"] - line_frags[i - 1]["x_end"]
                num_spaces = max(1, int(gap_px / char_width_px))
                parts.append(" " * num_spaces)
            parts.append(frag["text"])
        output_lines.append("".join(parts))

    return "\n".join(output_lines)


def extract_text(pdf_path: str, dpi: int = 300) -> list[str]:
    """Extract text from a PDF with spatial layout preserved."""
    pages = extract_pages(pdf_path, dpi=dpi)
    return [reconstruct_layout(page) for page in pages]


if __name__ == "__main__":
    import sys
    from pathlib import Path

    if len(sys.argv) < 2:
        print("Usage: python -m src.ocr_engine <pdf_path_or_dir> [output_dir]", file=sys.stderr)
        sys.exit(1)

    target_path = Path(sys.argv[1])
    out_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("parsed_files")
    out_dir.mkdir(parents=True, exist_ok=True)

    if target_path.is_dir():
        pdf_files = list(target_path.glob("*.pdf"))
        print(f"Found {len(pdf_files)} PDFs in {target_path}. Processing into '{out_dir}'...\n")
        for pdf in sorted(pdf_files):
            print(f"Processing {pdf.name}...")
            text_pages = extract_text(str(pdf))
            out_file = out_dir / f"{pdf.stem}.txt"
            with open(out_file, "w", encoding="utf-8") as f:
                f.write("\n\n--- PAGE BREAK ---\n\n".join(text_pages))
            print(f"  -> Saved to {out_file}")
        print(f"\nCompleted! All text files saved in '{out_dir}/'")

    else:
        print(f"Extracting text from: {target_path}\n")
        pages = extract_pages(str(target_path))
        full_text = []
        for i, page_fragments in enumerate(pages):
            print(f"{'='*60}")
            print(f"PAGE {i + 1}  ({len(page_fragments)} fragments)")
            print(f"{'='*60}")

            layout = reconstruct_layout(page_fragments)
            print(layout)
            print()
            full_text.append(layout)

        out_file = out_dir / f"{target_path.stem}.txt"
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("\n\n--- PAGE BREAK ---\n\n".join(full_text))

        print(f"Saved extracted text to: {out_file}")
