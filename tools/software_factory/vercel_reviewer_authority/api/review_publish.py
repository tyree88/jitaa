"""Vercel Python Function entrypoint for Option A Project 2 remote `ephemeral-agents-reviewer[bot]` authority.

Runs ONLY in its own separate Vercel Production project (`ea-reviewer-authority`,
deployed strictly from maintainer-protected `main` with locked deployment permissions).
Zero `dev-merge[bot]` keys, zero controller private signing keys, defaults strictly to
DRY-RUN (`EA_ALLOW_LIVE_REVIEW_PUBLISH != "1"`).
"""
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import sys

_HERE = Path(__file__).resolve().parent.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import reviewer_authority_core as core


def _make_store_from_env(environ=None):
    env = os.environ if environ is None else environ
    url = env.get("REVIEWER_REDIS_REST_URL", "").strip()
    token = env.get("REVIEWER_REDIS_REST_TOKEN", "").strip()
    if not url or not token:
        raise core.ReceiptStoreError("Durable reviewer receipt store credentials are not configured")
    return core.UpstashRestReceiptStore(rest_url=url, rest_token=token)


def _parse_content_length(headers):
    """Require exactly one ASCII-digit Content-Length header within 1..MAX_REQUEST_BYTES."""
    if hasattr(headers, "get_all"):
        values = headers.get_all("Content-Length") or []
    else:
        val = headers.get("Content-Length")
        values = [val] if val is not None else []
    if len(values) != 1:
        return None, 411, "content_length_required"
    cl_raw = str(values[0]).strip()
    if not cl_raw or not cl_raw.isascii() or not cl_raw.isdigit():
        return None, 400, "invalid_content_length"
    cl = int(cl_raw)
    if cl <= 0 or cl > core.MAX_REQUEST_BYTES:
        return None, 413, "payload_too_large"
    return cl, None, None


class handler(BaseHTTPRequestHandler):
    def _send_json(self, status, payload):
        raw = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        # Minimal unauthenticated liveness only — discloses zero config, repo_id, mode, or kill-switch state.
        self._send_json(200, {"ok": True, "service": "ea-remote-reviewer-authority"})

    def do_POST(self):
        try:
            cl, err_status, err_code = _parse_content_length(self.headers)
            if err_status is not None:
                self._send_json(err_status, {"ok": False, "error": err_code})
                return
            try:
                raw_body = self.rfile.read(cl)
            except OSError:
                self._send_json(400, {"ok": False, "error": "body_read_failed"})
                return
            if not isinstance(raw_body, (bytes, bytearray)) or len(raw_body) != cl:
                self._send_json(400, {"ok": False, "error": "truncated_request_body"})
                return
            try:
                store = _make_store_from_env()
            except core.ReceiptStoreError:
                self._send_json(503, {"ok": False, "error": "receipt_store_unavailable"})
                return
            status, payload = core.handle_review_publish(
                method="POST",
                headers=dict(self.headers.items()),
                raw_body=raw_body,
                receipt_store=store,
            )
            self._send_json(status, payload)
        except Exception:
            self._send_json(500, {"ok": False, "error": "internal_authority_error"})

    def log_message(self, format, *args):  # noqa: A002 - suppress raw header/query logs
        return
