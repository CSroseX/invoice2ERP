import base64
import mimetypes
import os

import boto3

import api

s3 = boto3.client("s3")
BUCKET = os.environ["SITE_BUCKET"]


def handler(event, context):
    """Serve a file from the private site bucket for a Function URL request."""
    path = event.get("rawPath", "/").lstrip("/")
    if path.startswith("api/"):
        return api.handle(path[len("api/"):])
    if path == "" or path.endswith("/"):
        path += "index.html"
    try:
        obj = s3.get_object(Bucket=BUCKET, Key=path)
    except s3.exceptions.NoSuchKey:
        return {"statusCode": 404, "body": "Not found"}
    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    body = obj["Body"].read()
    is_text = ctype.startswith("text/") or ctype in ("application/json", "application/javascript")
    return {
        "statusCode": 200,
        "headers": {"Content-Type": ctype},
        "body": body.decode() if is_text else base64.b64encode(body).decode(),
        "isBase64Encoded": not is_text,
    }
