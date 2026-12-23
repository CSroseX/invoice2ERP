# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

**Install dependencies** (Python 3.12):
```bash
pip install -r requirements.txt           # offline test suite (what CI installs)
pip install -r requirements-full.txt      # full pipeline: EasyOCR + LLM clients
pip install -r requirements-benchmark.txt # extra OCR engines for tools/ocr_benchmark/ only
```

**Run the test suite:**
```bash
python -m pytest tests -v
python -m pytest tests/test_reconciler.py -v            # one file
python -m pytest tests/test_demo.py -k gate -v          # tests matching a name
python -m pytest tests -q --deselect tests/test_accuracy.py::test_golden_file_extraction  # offline only, even with keys in .env
```
Unit tests run offline. CI (`.github/workflows/tests.yml`) runs them on Python 3.12 for every pull request and push to `main`, installing only `requirements.txt` + `pytest`. The live golden-file test (`tests/test_accuracy.py::test_golden_file_extraction`) is skipped unless an LLM provider key is configured, and also needs the OCR dependencies from `requirements-full.txt`.

**Regenerate `output/*.json`** (needs an LLM key; uses `parsed_files/<stem>.txt` when present, `--reocr` forces OCR from the PDF, which needs `requirements-full.txt`):
```bash
python -m src.batch                       # every documents/*.pdf
python -m src.batch documents/DU-06.pdf   # selected documents
```
`python -m src.extractor <file>` only prints one result to stdout. Note `src/ocr_engine.extract_text()` never reads `parsed_files/`; it re-OCRs every scanned page.

**Run the ERP oracle directly on a JSON payload:**
```bash
python erp.py path/to/payable.json
```

**Environment setup:**
```bash
python -m venv .venv
.venv\Scripts\activate   # Windows
source .venv/bin/activate  # Linux/macOS
cp .env.example .env     # Add your API keys
```

## Architecture

The pipeline runs in 7 sequential phases per document:

1. **OCR & Layout** (`src/ocr_engine.py`) — PyMuPDF native extraction for digital PDFs; falls back to 300 DPI render + EasyOCR (the only supported OCR engine) for scanned documents. `_limit_detector_memory()` runs EasyOCR's text detector in overlapping strips: same output, about half the memory (a full 300 DPI page otherwise needs about 4.2 GB, more than the demo Lambda has). It replaces the forward pass of EasyOCR 1.7.2's detector, so recheck it with `tests/test_ocr_engine.py` before changing that version; CI skips those tests because it has no EasyOCR. Caches extracted text in `parsed_files/<stem>.txt`.

2. **Segmentation** (`src/segmenter.py`) — Splits multi-document PDFs into individual sub-documents.

3. **Classification** (`src/classifier.py`) — Rule-based heuristics decide if a segment is a bookable payable (INVOICE / CREDIT_MEMO) or not; declined segments never reach the LLM.

4. **AI Extraction + Grounding** (`src/extractor.py`, `src/extraction/`, `src/grounding.py`) — `src/extractor.py` orchestrates; `src/extraction/providers.py` holds the LLM API calls, `postprocessing.py` the deterministic clean-up rules, `fallback.py` the regex extractor, `prompts.py` the system prompt. Routes OCR text to an LLM provider via `src/resilience.py` (circuit-breaker cascade, cheapest model first: OpenRouter → Cloudflare → Groq → Gemini; see `DEFAULT_PROVIDER_ORDER` in `src/extraction/providers.py`). A response that only parses after JSON repair (usually truncated output) is retried on the providers not yet tried, or once more on the same provider if no other one answers; if none returns clean JSON, the first repaired payable is kept and flagged with `__review__`. After extraction, `grounding.py` verifies every extracted field appears verbatim in the source text; ungrounded fields are blanked rather than kept.

4b. **Reconciliation** (`src/reconciler.py`, called from `src/extractor.py`) — Gated line-item reconciliation: rewrites a line's `unit_price` when the document's header math is self-consistent (printed `subtotal + total_tax_amount == gross_total`) and that line's `quantity * unit_price` disagrees with its printed total. Also deduplicates charges (drops a header charge field like `excise_duties` when the same amount is stated as a header tax) and detects self-consistency gaps in payable structure. Improved OCR decimal parsing (`parse_dot_decimal`) handles ambiguous period usage (e.g. "28.031.70" as thousands+decimal separators). Grounding verification now skips reconciler-derived fields via optional `reconciliation_audit` parameter, documenting intentional derivations. A second pass, `reconcile_after_grounding`, runs after grounding on payables that do not book their printed gross: it tries the smallest combination (at most three) of repairs built only from printed values (drop package parts, credit-line sign from the printed total, price from a one-unit total or printed on the row, fill the one line whose amount is on its row, a charge printed as line and header counted once, withholding left out, discount line read as a deduction) and keeps it only if the payable then books; `src/extractor.py` records it under `__reconciliation__["after_grounding"]` and flags the payable `__review__` with `balanced_after_repair: <steps>`. `gross_total` is the invoice total before withholding tax; withholding is not booked.

5. **Master Data Resolution** (`src/master_matcher.py`) — Fuzzy-matches extracted supplier/buyer names against `master_data/*.json` reference files (exact VAT/name match first, then ≥85% similarity via `difflib.SequenceMatcher`).

6. **Payload Assembly** — Resolved payable written to `output/<stem>.json`. `process_document_file` also appends one metadata-only record per document to `logs/audit.jsonl` (provider, model, token usage, outcome per segment, grounding/reconciliation counts, ERP pass) — never document values.

7. **ERP Oracle** (`erp.py`) — Deterministic recompute of the gross total from line items, taxes, discounts, and charges. The output `will_book_gross` must match the document's stated gross within $0.05 for a PASS verdict.

**Key constraint:** `erp.py` is the fixed booking oracle — it must not be modified. All extraction work must satisfy its exact accounting formula.

**Current accuracy:** `output/*.json` was regenerated on 2026-12-21 with `python -m src.batch` (cached OCR text, every segment on Gemini `gemini-flash-lite-latest`): 36/50 payables pass the ERP oracle (`measurements/payables_baseline.csv`), all with a printed gross; 2 of them pass only after a second-pass repair and carry `__review__`. The previous output (2026-10-25, OpenRouter `meta-llama/llama-3.3-70b-instruct`) passed 25/50 with a printed gross. `tools/measure_payables.py` scores an empty `gross_total` as PASS when the oracle books 0, and prints that count separately. LLM output varies between runs (DU-06 failed in one run and passed in the next), so compare runs per payable, not by one total.

## Configuration

API keys are managed via `pydantic-settings` in `src/config.py`. Place keys in `.env`:
```
GROQ_API_KEY=...
OPENROUTER_API_KEY=...
GEMINI_API_KEY=...
CLOUDFLARE_WORKERS_AI=...
CLOUDFLARE_ACCOUNT_ID=...
```

The `primary_provider` field in `AppSettings` (env `PRIMARY_PROVIDER`, default `OpenRouter`) moves one provider to the front of the cascade; the rest follow the cheapest-first order. Quota (HTTP 429) and missing-key errors skip retries and move straight to the next provider.

## Key Data Contracts

- **Input**: PDFs in `documents/`
- **Output**: `output/<stem>.json` with `{"file": str, "payables": [...], "declined": [...], "failed": [...]}` — `declined` holds classifier decisions (not a payable), `failed` holds extraction errors (`{"segment", "doc_type", "error_type", "reason"}`, no raw error text). Older output files have no `failed` key; readers must default it to `[]`.
- **Payable schema**: Documented in `AUTODRAFT_SCHEMA.md`
- **Sample payload**: `sample_autodraft.json`
- **ERP pass condition**: `abs(erp_book(p)["will_book_gross"] - float(p["gross_total"])) < 0.05`

## Pitch site and AWS deployment

The project's front end, on AWS. The sample invoices are processed locally ahead of time and their output is loaded into AWS; only the live demo (next section) runs the pipeline on AWS.

- `site/` holds static HTML/CSS/JS (landing page with an invoice explorer in `app.js`, contact form in `contact.html`/`contact.js`). It fetches data from the same origin under `/api/`. Styles load in the order `tokens.css` (colours, sizes, timings), `base.css`, `styles.css`; all motion is skipped under `prefers-reduced-motion`.
- `backend/web/` is a single Lambda (`handler.handler`, Python 3.13). `handler.py` routes `/api/*` to `api.py` and serves every other path as a key from the private S3 bucket (`documents/<stem>.pdf` included). `api.py` serves `GET /api/invoices` (summary fields via a paged DynamoDB scan), `GET /api/invoices/<id>` (full record with the parsed `payable`) and `GET /api/invoices/<id>/export/<erp>` (see below). Config comes from the `SITE_BUCKET` and `INVOICE_TABLE` env vars. The Lambda zip is built from an explicit file list in `infra/main.tf` (`handler.py`, `api.py`, `src/erp_export.py`, `erp.py`, all at the zip root): a new module the Lambda imports must be added there.
- `src/erp_export.py` maps one payable to SAP S/4HANA (`A_SupplierInvoice` deep insert with G/L and tax lines), NetSuite (`vendorbill` / `vendorcredit`, SuiteScript field ids) and Dynamics 365 Business Central (`purchaseInvoice` / `purchaseCreditMemo`). Line amounts come from `erp.py`'s own helpers, so each export adds up to the booked gross (`tests/test_erp_export.py` checks this for every payable in `output/`). Customer-specific codes (G/L account, tax codes, payment terms, item number) come from an optional `mapping` argument; missing ones stay empty and are listed in `needs_mapping`. The site's explorer shows it under an "Export to ERP" tab.
- `infra/` is Terraform: S3 bucket (public access blocked), DynamoDB table `invoice2erp-invoices` (provisioned 5/5 capacity), the Lambda with a public Function URL, and a least-privilege IAM role. `terraform apply` zips the web Lambda and uploads every file under `site/`. Defaults: region `ap-southeast-2`, AWS profile `personal` (`infra/variables.tf`; set `TF_VAR_aws_profile=""` to use credentials from the environment). `TF_VAR_alert_email` is required. State is remote (S3 backend with a lockfile) and shared by local runs and CI.
- `tools/load_invoices.py` loads `output/*.json` into DynamoDB (one item per payable, id `<stem>-<n>`) and uploads the PDFs. It imports `erp_book` read-only to store a `status` of `balanced` / `mismatch` / `no_total`; a blank `gross_total` is `no_total`, not a pass. It only adds or overwrites items, so delete stale ids by hand if a document's payable count drops. It needs `boto3`, which no requirements file lists.
- `infra/alerts.tf`: a monthly budget, error alarms for both Lambdas and a slowness alarm for the demo Lambda, emailed through an SNS topic.

**Automatic deploys** (`.github/workflows/deploy.yml`): every push to `main` runs the tests, then `terraform apply` as the OIDC role in `infra/ci.tf`. The demo image is rebuilt only when `backend/process/`, `src/`, `erp.py` or `master_data/` change; force it with `gh workflow run Deploy -f rebuild_demo_image=true`. Two limits:
- The deploy role updates existing site files, Lambda code and alarms, but cannot change IAM, the SNS topic, the budget or the DynamoDB table. Apply those changes locally, and merge the branch before anything else reaches `main`: a deploy from code that lacks a resource already in the shared state tries to delete it and fails.
- It never loads invoice data. After regenerating `output/`, run `tools/load_invoices.py` and `tools/build_demo_replays.py` by hand.

Manual setup and data load:

```bash
terraform -chdir=infra init
terraform -chdir=infra apply
python tools/load_invoices.py --table invoice2erp-invoices --bucket "$(terraform -chdir=infra output -raw bucket_name)"
terraform -chdir=infra output -raw site_url
```

No tests cover `site/`, `backend/web/` or `infra/`.

## Live demo (upload an invoice)

`site/demo.html` + `site/demo.js` let a visitor run one PDF through the pipeline: choose → check (PDF.js preview in the browser) → read (8 step blocks fed by streamed events) → result (reuses `renderDetail` from `app.js`).

- `src/demo.py` processes one PDF in memory and writes nothing. `stream_pdf()` yields NDJSON-ready events (`{"type": "step", ...}` per stage, then one `{"type": "result", ...}`); `meta` collects metadata only for logging. Limits: 4 MB, 5 pages. `invoice_gate()` turns away anything that page 1 doesn't show as an invoice or credit memo, before any LLM call. Optional `page_texts` / `segment_fn` arguments replace page reading and `process_segment`.
- `backend/process/` is the processing Lambda as a container image: `server.py` (stdlib HTTP server, run by the AWS Lambda Web Adapter in response-streaming mode) checks a Cloudflare Turnstile token, allows one document at a time, and streams `stream_pdf` events. Secrets come from SSM parameters named by `OPENROUTER_KEY_PARAM` and `TURNSTILE_SECRET_PARAM`. Locally: `TURNSTILE_SECRET` and `LOCAL_CORS_ORIGIN` env vars, `PYTHONPATH=. python backend/process/server.py` (port 8080).
- `infra/demo.tf`: ECR repo, the image Lambda with a Function URL (`RESPONSE_STREAM`, CORS limited to the site), its IAM role, and `config.js` (API URL + Turnstile site key) written to the site bucket. `backend/process/requirements.txt` pins every package so a rebuild cannot change versions. Build and push the image with `bash tools/push_process_image.sh`, then `terraform -chdir=infra apply`.
- Sample replays: `python tools/build_demo_replays.py` writes `site/replays/<stem>.json` (the events for each sample PDF, built from `parsed_files/` and `output/` without OCR or LLM calls) and `site/replays/index.json` (SHA-256 → stem). The page replays these, paced block by block, when the chosen file is byte-identical to a sample; nothing is sent to the server. Rerun it after regenerating `output/`.
- Tests: `tests/test_demo.py` (LLM stubbed). The live golden test in `tests/test_accuracy.py` runs whenever an LLM key is configured; deselect it for a quick offline run.

## Tools & Measurements

- `tools/load_invoices.py`: see "Pitch site and AWS deployment" above.
- `tools/measure_payables.py` — replays every payable in `output/*.json` through `erp_book()` offline and writes `measurements/payables_baseline.csv`. Use it to measure accuracy changes; it needs no API keys.
- `tools/diag_five.py` — prints `erp_book()` internals for named payables, for diagnosing failures.
- `tools/ocr_benchmark/` — OCR-engine benchmark harness; results in `measurements/ocr_benchmark/`, write-up in `docs/ocr_benchmark_and_project_roadmap.md`.
- `parsed_files/<stem>.txt` — cached OCR text, usable for offline tests without an OCR engine.

## Docker

The only image is the demo processing Lambda (`backend/process/Dockerfile`), built from the repo root, so the root `.dockerignore` applies to it; `tests/test_deployment.py` checks that it keeps `.env`, logs and `.venv` out of the build context.

## Master Data

Local reference datasets in `master_data/`: `suppliers.json`, `po_master.json`, `payment_terms.json`, `tax_master.json`, `chart_of_books.json`. Used by `MasterDataMatcher` for fuzzy resolution of supplier IDs, company codes, and PO references.
