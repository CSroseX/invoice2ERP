import json
import os

import boto3

from erp_export import ERPS, export

TABLE = boto3.resource("dynamodb").Table(os.environ["INVOICE_TABLE"])
SUMMARY_FIELDS = [
    "id", "file", "invoice_number", "supplier_name", "invoice_date",
    "currency", "gross_total", "status", "booked_gross", "needs_review",
]


def _json(status, payload):
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(payload),
    }


def handle(path):
    """path is the request path without the leading 'api/'."""
    parts = [p for p in path.split("/") if p]
    if parts == ["invoices"]:
        items, kwargs = [], {"ProjectionExpression": ", ".join("#" + f for f in SUMMARY_FIELDS),
                             "ExpressionAttributeNames": {"#" + f: f for f in SUMMARY_FIELDS}}
        while True:  # Scan returns pages of up to 1 MB
            page = TABLE.scan(**kwargs)
            items += page["Items"]
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        items.sort(key=lambda i: i["id"])
        return _json(200, {"invoices": items})
    if len(parts) == 2 and parts[0] == "invoices":
        item = TABLE.get_item(Key={"id": parts[1]}).get("Item")
        if not item:
            return _json(404, {"error": "invoice not found"})
        item["payable"] = json.loads(item["payable"])
        return _json(200, item)
    if len(parts) == 4 and parts[0] == "invoices" and parts[2] == "export":
        if parts[3] not in ERPS:
            return _json(404, {"error": "unknown erp", "supported": list(ERPS)})
        item = TABLE.get_item(Key={"id": parts[1]}).get("Item")
        if not item:
            return _json(404, {"error": "invoice not found"})
        return _json(200, export(json.loads(item["payable"]), parts[3]))
    return _json(404, {"error": "unknown route"})
