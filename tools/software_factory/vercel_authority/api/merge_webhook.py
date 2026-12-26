"""Vercel Python Function entrypoint for Option A remote dev-merge[bot] authority.

Runs ONLY in isolated Vercel Production (deployed from maintainer-only `main`).
Defaults strictly to dry-run (`EA_ALLOW_LIVE_MERGE != "1"`). Zero local private keys.
"""
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import sys

_HERE = Path(__file__).resolve().parent.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import authority_core as core


def _make_store_from_env():
    url = os.environ.get("UPSTASH_REDIS_REST_URL", "").strip()
    token = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "").strip()
    if not url or not token:
        raise core.FenceStoreError("Durable fence store credentials are not configured")
    return core.UpstashRestFenceStore(rest_url=url, rest_token=token)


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
        # Minimal liveness metadata only — never echoes secrets or App IDs.
        self._send_json(200, {
            "ok": True,
            "service": "ea-remote-merge-authority",
            "repo_id": core.REPO_ID,
            "mode": "execute" if os.environ.get("EA_ALLOW_LIVE_MERGE", "0").strip() == "1" else "dry-run",
            "kill_switch_active": os.environ.get("AUTHORITY_KILL_SWITCH", "").strip() == "1",
        })

    def do_POST(self):
        cl_raw = self.headers.get("Content-Length", "")
        if not cl_raw.isdigit():
            self._send_json(411, {"ok": False, "error": "content_length_required"})
            return
        cl = int(cl_raw)
        if cl <= 0 or cl > core.MAX_WEBHOOK_BYTES:
            self._send_json(413, {"ok": False, "error": "payload_too_large"})
            return
        raw_body = self.rfile.read(cl)
        try:
            store = _make_store_from_env()
        except core.FenceStoreError:
            self._send_json(503, {"ok": False, "error": "fence_store_unavailable"})
            return
        status, payload = core.handle_merge_webhook(
            method="POST",
            headers=dict(self.headers.items()),
            raw_body=raw_body,
            fence_store=store,
        )
        self._send_json(status, payload)

    def log_message(self, format, *args):  # noqa: A002 - suppress raw header/query logs
        return
