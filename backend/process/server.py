"""Demo processing server, run inside a container Lambda by the AWS Lambda Web Adapter.

POST /   the PDF as the raw request body, the Cloudflare Turnstile token in `x-turnstile-token`.
         The answer is streamed as newline-delimited JSON (one event per line, see src/demo.py),
         so the page can draw each step as it happens.
GET /healthz   readiness check for the adapter.

Nothing is stored: the PDF is processed in memory, this function's role has no write access
to any storage, and the only log line per request is metadata (sizes, counts, outcome,
timings). Everything the pipeline prints or logs while a document is processed is discarded,
because provider errors can echo document text.

Environment:
    OPENROUTER_KEY_PARAM     SSM parameter (SecureString) holding the OpenRouter API key
    TURNSTILE_SECRET_PARAM   SSM parameter (SecureString) holding the Turnstile secret key
    TURNSTILE_SECRET         local testing only: the secret itself (e.g. Cloudflare's test secret)
    LOCAL_CORS_ORIGIN        local testing only: answer CORS for this origin (on AWS the
                             Function URL handles CORS, and duplicate headers would break it)
    PORT                     listen port (default 8080)
"""
import contextlib
import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 4 * 1024 * 1024 + 1024
_lock = threading.Lock()  # one document at a time per container
_turnstile_secret = os.environ.get("TURNSTILE_SECRET", "")


def _load_secrets():
    global _turnstile_secret
    names = {k: os.environ.get(k, "") for k in ("OPENROUTER_KEY_PARAM", "TURNSTILE_SECRET_PARAM")}
    if not any(names.values()):
        return
    import boto3

    ssm = boto3.client("ssm")
    if names["OPENROUTER_KEY_PARAM"]:
        os.environ["OPENROUTER_API_KEY"] = ssm.get_parameter(
            Name=names["OPENROUTER_KEY_PARAM"], WithDecryption=True)["Parameter"]["Value"]
    if names["TURNSTILE_SECRET_PARAM"]:
        _turnstile_secret = ssm.get_parameter(
            Name=names["TURNSTILE_SECRET_PARAM"], WithDecryption=True)["Parameter"]["Value"]


def _warm_up():
    """Load the pipeline and the OCR model in the background, so the first upload waits less."""
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        try:
            import src.demo  # noqa: F401
            from src.ocr_engine import _get_ocr

            _get_ocr()
        except Exception:
            pass


def _turnstile_ok(token: str, ip: str) -> bool:
    if not _turnstile_secret or not token:
        return False
    data = urllib.parse.urlencode({"secret": _turnstile_secret, "response": token, "remoteip": ip}).encode()
    try:
        with urllib.request.urlopen("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                                    data=data, timeout=10) as r:
            return bool(json.load(r).get("success"))
    except Exception:
        return False


def _log(**fields):
    print(json.dumps({"event": "demo_request", **fields}), flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # no request lines in the logs
        pass

    def _cors(self):
        origin = os.environ.get("LOCAL_CORS_ORIGIN")
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "POST")
            self.send_header("Access-Control-Allow-Headers", "content-type, x-turnstile-token")

    def _json(self, status: int, payload: dict):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            self._json(200, {"ok": True})
        else:
            self._json(404, {"ok": False})

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self._cors()
        self.end_headers()

    def do_POST(self):
        started = time.monotonic()
        length = int(self.headers.get("Content-Length") or 0)
        ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()
        if length > MAX_BODY:
            self.close_connection = True
            _log(outcome="rejected_file", reason="too_large", bytes=length)
            return self._json(413, {"type": "result", "ok": False, "stage": "file",
                                    "reason": "The file is larger than 4 MB."})
        data = self.rfile.read(length) if length else b""
        if not _turnstile_ok(self.headers.get("x-turnstile-token", ""), ip):
            _log(outcome="bot_check_failed")
            return self._json(403, {"type": "result", "ok": False, "stage": "bot",
                                    "reason": "The bot check failed. Please complete it again and retry."})
        if not _lock.acquire(blocking=False):
            _log(outcome="busy")
            return self._json(503, {"type": "result", "ok": False, "stage": "busy",
                                    "reason": "The demo is busy with another invoice. Please try again in a minute."})
        try:
            self._stream(data, started)
        finally:
            _lock.release()

    def _stream(self, data: bytes, started: float):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Transfer-Encoding", "chunked")
        self._cors()
        self.end_headers()

        def emit(event: dict):
            line = (json.dumps(event) + "\n").encode()
            self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
            self.wfile.flush()

        meta: dict = {}
        with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            logging.disable(logging.CRITICAL)
            try:
                from src.demo import stream_pdf

                for event in stream_pdf(data, "upload.pdf", meta):
                    emit(event)
            except (BrokenPipeError, ConnectionResetError):
                meta["outcome"] = "client_gone"
            except Exception as e:  # never log the message: it can carry document text
                meta.update(outcome="error", error_type=type(e).__name__)
                with contextlib.suppress(Exception):
                    emit({"type": "result", "ok": False, "stage": "error",
                          "reason": "Something went wrong while reading the PDF. Please try again."})
            finally:
                logging.disable(logging.NOTSET)
        with contextlib.suppress(Exception):
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        meta.setdefault("duration_s", round(time.monotonic() - started, 2))
        _log(**meta)


def main():
    _load_secrets()
    threading.Thread(target=_warm_up, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()


if __name__ == "__main__":
    main()
