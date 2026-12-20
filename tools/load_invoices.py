"""Load output/*.json payables into DynamoDB and upload the PDFs to S3.

Usage: python tools/load_invoices.py --table NAME --bucket NAME [--profile personal] [--region ap-southeast-2]
Needs AWS credentials (boto3). Skips documents listed in EXCLUDE.
"""
import argparse
import json
import sys
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src.erp_export import book_status  # noqa: E402  (uses the erp.py oracle read-only)

EXCLUDE = {"INV-34", "INV-35"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--table", required=True)
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--profile", default="personal")
    ap.add_argument("--region", default="ap-southeast-2")
    a = ap.parse_args()
    sess = boto3.Session(profile_name=a.profile, region_name=a.region)
    table = sess.resource("dynamodb").Table(a.table)
    s3 = sess.client("s3")
    n = 0
    with table.batch_writer() as batch:
        for f in sorted((ROOT / "output").glob("*.json")):
            if f.stem in EXCLUDE:
                continue
            doc = json.loads(f.read_text(encoding="utf-8"))
            for i, p in enumerate(doc.get("payables", [])):
                status, booked = book_status(p)
                batch.put_item(Item={
                    "id": f"{f.stem}-{i + 1}",
                    "file": f.stem,
                    "invoice_number": p.get("invoice_number", ""),
                    "supplier_name": (p.get("supplier") or {}).get("name", ""),
                    "invoice_date": p.get("invoice_date", ""),
                    "currency": p.get("currency", ""),
                    "gross_total": str(p.get("gross_total", "")),
                    "status": status,
                    "booked_gross": booked,
                    "erp_pass": status != "mismatch",
                    "needs_review": bool(p.get("__review__")),
                    "payable": json.dumps(p),
                })
                n += 1
    print(f"loaded {n} payables")
    pdfs = [p for p in sorted((ROOT / "documents").glob("*.pdf")) if p.stem not in EXCLUDE]
    for p in pdfs:
        s3.upload_file(str(p), a.bucket, f"documents/{p.name}", ExtraArgs={"ContentType": "application/pdf"})
    print(f"uploaded {len(pdfs)} PDFs")


if __name__ == "__main__":
    main()
