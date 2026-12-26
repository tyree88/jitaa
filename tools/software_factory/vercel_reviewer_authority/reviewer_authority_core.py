"""Option A Project 2 Remote Reviewer Authority core for Vercel Python Functions (stdlib-only, fail-closed).

Implements ONLY the isolated remote `ephemeral-agents-reviewer[bot]` authority boundary:
1. Runs in its OWN separate Vercel project (`ea-reviewer-authority`), holding ONLY
   `REVIEWER_APP_PRIVATE_KEY_B64`, `REVIEW_INGEST_HMAC_SECRET`, pinned
   `REVIEW_CONTROLLER_PUBLIC_KEY_B64`, and its own durable `ReceiptStore` credentials.
   Explicitly refuses to run if ANY `ea-merge-authority` secret (`MERGE_APP_PRIVATE_KEY_B64`,
   `MERGE_APP_ID`, `GITHUB_WEBHOOK_SECRET`, `EA_MERGE_TOKEN`, `UPSTASH_REDIS_REST_*`) or the
   controller's private signing key (`REVIEW_CONTROLLER_PRIVATE_KEY_B64`) is present.
2. Consumes a cryptographically signed, single-use, time-bounded **controller-attested
   independent review receipt** (`ea-review-receipt/v2`) tying an independent reviewer
   session (`reviewer_session_id != author_session_id`, `reviewer_principal != author_principal`)
   to exact `(pr_number, head_sha, base_sha, reviewed_checkout_tree_sha, workflow_audit, comment_id)`.
   Agent-authored PR comments are verified solely as an audit/transparency link (`AGENTS.md`
   Rule 2) and are NEVER sufficient to authenticate independent review.
3. Re-verifies live repository identity, open non-draft `dev`-targeting PR, exact live `dev`
   base SHA, `head_sha` commit's actual git `tree.sha == reviewed_checkout_tree_sha`, test-merge
   parents `[base_sha, head_sha]`, immutable `.github/workflows/` trees, and review comment via
   a narrow single-repo read-only installation token (revoked `204` in `finally`).
4. Requires a separate trusted session record before any token. No issuer is connected.
   An environment flag cannot enable publication.
5. In live mode, persists a crash-safe durable global `"publishing"` fence (`SET ... NX`) BEFORE
   minting the narrow (`metadata: read` + `statuses: write`) installation token and clears it
   via atomic compare-and-delete ONLY after `POST /statuses` (`201`) + `DELETE /installation/token`
   (`204`) + durable publish audit record all succeed.
"""
import base64
import contextlib
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

_SF_DIR = Path(__file__).resolve().parent.parent
if str(_SF_DIR) not in sys.path:
    sys.path.insert(0, str(_SF_DIR))

import publish_review as pub

REPO = pub.REPO
REPO_ID = pub.REPO_ID
OWNER_ID = pub.OWNER_ID
API_BASE = pub.API_BASE
STATUS_CONTEXT = pub.STATUS_CONTEXT
SCHEMA_VERSION = "ea-review-receipt/v2"
SIGNATURE_DOMAIN_PREFIX = b"ea-review-receipt/v2\n"
MAX_REQUEST_BYTES = 65536  # 64 KiB cap on signed receipt envelopes
MAX_STORE_RESPONSE_BYTES = 65536
MAX_RECEIPT_TTL_SECONDS = 900  # 15 min max receipt lifetime (P11 freshness)
MAX_TOKEN_TTL_SECONDS = 3900  # 1h GitHub token TTL + small clock skew allowance
MAX_CLOCK_SKEW_SECONDS = 30
MIN_RSA_KEY_BITS = 2048
MIN_HMAC_SECRET_LEN = 32

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,128}$")
RECEIPT_ID_RE = re.compile(r"^[A-Za-z0-9._-]{16,128}$")
CONTROLLER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{5,127}$")
SIG256_RE = re.compile(r"^sha256=([0-9a-f]{64})$")
PUBKEY_BITS_RE = re.compile(r"Public-Key:\s*\((\d+)\s+bit\)")
TOKEN_SYNTAX_RE = re.compile(r"^[!-~]{1,2048}$")
SECRET_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9_]+"),
    re.compile(r"github_pat_[A-Za-z0-9_]+"),
    re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),
    re.compile(r"Bearer\s+\S+", re.I),
    re.compile(r"Basic\s+\S+", re.I),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)

FORBIDDEN_COHABITATION_VARS = frozenset({
    "MERGE_APP_PRIVATE_KEY_B64",
    "MERGE_APP_ID",
    "MERGE_INSTALLATION_ID",
    "GITHUB_WEBHOOK_SECRET",
    "EA_MERGE_TOKEN",
    "EA_ALLOW_LIVE_MERGE",
    "UPSTASH_REDIS_REST_URL",
    "UPSTASH_REDIS_REST_TOKEN",
    "REVIEW_CONTROLLER_PRIVATE_KEY_B64",
})

ENVELOPE_KEYS = frozenset({"receipt", "signature_alg", "signature_b64"})
RECEIPT_KEYS = frozenset({
    "schema_version",
    "receipt_id",
    "controller_id",
    "repository",
    "repository_id",
    "pr_number",
    "head_sha",
    "base_sha",
    "reviewed_checkout_tree_sha",
    "author_session_id",
    "reviewer_session_id",
    "author_principal",
    "reviewer_principal",
    "issued_at",
    "expires_at",
    "verdict",
    "blocking_findings",
    "comment_id",
    "comment_url",
    "comment_body_sha256",
    "workflow_audit",
})
VALID_PUBLISH_STATES = frozenset({"publishing", "published", "uncertain", "reconciled"})


class ReviewerAuthorityError(RuntimeError):
    """Fail-closed remote reviewer authority error; must never carry raw secrets."""

    def __init__(self, status_code, error_code, message):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class ReceiptStoreError(RuntimeError):
    """Raised when the external durable receipt/fence store fails or returns corrupt state."""


class ReceiptStore:
    """Durable external replay-dedup, serialization lock, and global fence store."""

    def check_and_record_receipt(self, receipt_id, *, ttl_seconds=86400):
        raise NotImplementedError

    def get_fence(self):
        raise NotImplementedError

    def set_fence(self, record):
        raise NotImplementedError

    def set_fence_if_absent(self, record):
        """Atomically persist initial global fence ONLY if no fence currently exists."""
        raise NotImplementedError

    def clear_fence(self, expected_owner):
        """Atomically clear global 'publishing' fence ONLY if owner matches."""
        raise NotImplementedError

    def acquire_lock(self, lock_key, owner_token, *, ttl_seconds=120):
        raise NotImplementedError

    def release_lock(self, lock_key, owner_token):
        raise NotImplementedError

    def get_publish_state(self, publish_key):
        raise NotImplementedError

    def record_publish(self, publish_key, record):
        raise NotImplementedError


def _validate_publish_record(parsed):
    if not isinstance(parsed, dict):
        raise ReceiptStoreError("Malformed durable publish record")
    state = parsed.get("state")
    if state not in VALID_PUBLISH_STATES:
        raise ReceiptStoreError("Unknown or invalid durable publish state")
    return state


class InMemoryReceiptStore(ReceiptStore):
    """Deterministic in-memory ReceiptStore strictly for offline unit & negative-control tests."""

    def __init__(self, *, fail_on=None):
        self.receipts = set()
        self.fence = None
        self.locks = {}
        self.publishes = {}
        self.history = []
        self._fail_on = set(fail_on or ())

    def _maybe_fail(self, op):
        if op in self._fail_on:
            raise ReceiptStoreError(f"Simulated receipt store failure on {op}")

    def check_and_record_receipt(self, receipt_id, *, ttl_seconds=86400):
        self._maybe_fail("receipt")
        if receipt_id in self.receipts:
            return False
        self.receipts.add(receipt_id)
        self.history.append(("receipt", receipt_id))
        return True

    def get_fence(self):
        self._maybe_fail("get_fence")
        if self.fence is None:
            return None
        if not isinstance(self.fence, dict) or self.fence.get("state") not in ("publishing", "uncertain"):
            raise ReceiptStoreError("Corrupted durable reviewer fence record")
        return dict(self.fence)

    def set_fence(self, record):
        self._maybe_fail("set_fence")
        self.fence = dict(record)
        self.history.append(("fence", dict(record)))

    def set_fence_if_absent(self, record):
        self._maybe_fail("set_fence_if_absent")
        if self.fence is not None:
            return False
        self.fence = dict(record)
        self.history.append(("fence", dict(record)))
        return True

    def clear_fence(self, expected_owner):
        self._maybe_fail("clear_fence")
        if (isinstance(self.fence, dict)
                and self.fence.get("owner") == expected_owner
                and self.fence.get("state") == "publishing"):
            self.fence = None
            self.history.append(("clear_fence", expected_owner))
            return True
        return False

    def acquire_lock(self, lock_key, owner_token, *, ttl_seconds=120):
        self._maybe_fail("acquire_lock")
        if lock_key in self.locks:
            return False
        self.locks[lock_key] = owner_token
        return True

    def release_lock(self, lock_key, owner_token):
        self._maybe_fail("release_lock")
        if self.locks.get(lock_key) == owner_token:
            del self.locks[lock_key]

    def get_publish_state(self, publish_key):
        self._maybe_fail("get_publish_state")
        if publish_key not in self.publishes:
            return None
        return _validate_publish_record(self.publishes[publish_key])

    def record_publish(self, publish_key, record):
        self._maybe_fail("record_publish")
        self.publishes[publish_key] = dict(record)
        self.history.append(("publish", publish_key, dict(record)))


class UpstashRestReceiptStore(ReceiptStore):
    """Durable fail-closed Redis REST ReceiptStore dedicated strictly to ea-reviewer-authority."""

    def __init__(self, *, rest_url, rest_token, prefix="ea:reviewer:", timeout=10, opener=None):
        parsed = urllib.parse.urlsplit((rest_url or "").rstrip("/"))
        if (parsed.scheme != "https" or not parsed.netloc
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ReceiptStoreError("Reviewer Redis REST URL must be a clean https:// origin")
        if not isinstance(rest_token, str) or not TOKEN_SYNTAX_RE.fullmatch(rest_token):
            raise ReceiptStoreError("Reviewer Redis REST token syntax is invalid")
        self._base = f"https://{parsed.netloc}{parsed.path}".rstrip("/")
        self._token = rest_token
        self._prefix = prefix
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            pub._NoRedirectHandler(),
            urllib.request.HTTPSHandler(context=pub._build_tls_context()),
        )

    def _cmd(self, *args):
        body = json.dumps(list(args), separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            self._base,
            data=body,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:
                raw = resp.read(MAX_STORE_RESPONSE_BYTES + 1)
                if len(raw) > MAX_STORE_RESPONSE_BYTES:
                    raise ReceiptStoreError("Durable receipt store response exceeded size bound")
                data = json.loads(raw.decode("utf-8"))
        except ReceiptStoreError:
            raise
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:
                pass
            raise ReceiptStoreError("Durable receipt store HTTP request failed") from None
        except Exception:
            raise ReceiptStoreError("Durable receipt store request failed") from None
        if not isinstance(data, dict) or "error" in data or "result" not in data:
            raise ReceiptStoreError("Durable receipt store returned error or malformed response")
        return data["result"]

    def check_and_record_receipt(self, receipt_id, *, ttl_seconds=86400):
        res = self._cmd("SET", f"{self._prefix}receipt:{receipt_id}", "1", "NX", "EX", str(int(ttl_seconds)))
        return res == "OK"

    def get_fence(self):
        raw = self._cmd("GET", f"{self._prefix}fence")
        if raw is None:
            return None
        try:
            parsed = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            raise ReceiptStoreError("Corrupted durable reviewer fence record") from None
        if not isinstance(parsed, dict) or parsed.get("state") not in ("publishing", "uncertain"):
            raise ReceiptStoreError("Malformed durable reviewer fence record")
        return parsed

    def set_fence(self, record):
        res = self._cmd("SET", f"{self._prefix}fence", json.dumps(record, sort_keys=True))
        if res != "OK":
            raise ReceiptStoreError("Failed to persist durable reviewer fence record")

    def set_fence_if_absent(self, record):
        res = self._cmd("SET", f"{self._prefix}fence", json.dumps(record, sort_keys=True), "NX")
        if res == "OK":
            return True
        if res is None:
            return False
        raise ReceiptStoreError("Unexpected durable reviewer fence store response on NX set")

    def clear_fence(self, expected_owner):
        script = (
            "local v = redis.call('get', KEYS[1]); "
            "if not v then return 0 end; "
            "local ok, obj = pcall(cjson.decode, v); "
            "if ok and type(obj) == 'table' and obj['state'] == 'publishing' and obj['owner'] == ARGV[1] "
            "then return redis.call('del', KEYS[1]) else return 0 end"
        )
        res = self._cmd("EVAL", script, "1", f"{self._prefix}fence", expected_owner)
        return res == 1

    def acquire_lock(self, lock_key, owner_token, *, ttl_seconds=120):
        res = self._cmd("SET", f"{self._prefix}lock:{lock_key}", owner_token, "NX", "EX", str(int(ttl_seconds)))
        return res == "OK"

    def release_lock(self, lock_key, owner_token):
        script = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
        self._cmd("EVAL", script, "1", f"{self._prefix}lock:{lock_key}", owner_token)

    def get_publish_state(self, publish_key):
        raw = self._cmd("GET", f"{self._prefix}publish:{publish_key}")
        if raw is None:
            return None
        try:
            parsed = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            raise ReceiptStoreError("Corrupted durable publish record") from None
        return _validate_publish_record(parsed)

    def record_publish(self, publish_key, record):
        res = self._cmd("SET", f"{self._prefix}publish:{publish_key}", json.dumps(record, sort_keys=True))
        if res != "OK":
            raise ReceiptStoreError("Failed to persist durable publish record")


def _extract_rsa_public_key_pem(raw_value):
    """Parse & validate an RSA >= 2048-bit PEM public key (raw or base64-encoded); reject private keys."""
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    text = raw_value.strip()
    if len(text) > pub.MAX_PEM_BYTES * 2:
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    if "-----BEGIN " not in text:
        try:
            text = base64.b64decode(text, validate=True).decode("ascii", errors="strict").strip()
        except (ValueError, UnicodeDecodeError):
            raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid") from None
    if ("PRIVATE KEY" in text
            or "-----BEGIN PUBLIC KEY-----" not in text
            or "-----END PUBLIC KEY-----" not in text):
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    try:
        pem = (text + "\n").encode("ascii")
    except UnicodeEncodeError:
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid") from None
    if len(pem) > pub.MAX_PEM_BYTES:
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    try:
        r_fd, w_fd = os.pipe()
    except OSError:
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid") from None
    try:
        try:
            pub._write_all(w_fd, pem)
        except OSError:
            raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid") from None
        os.close(w_fd)
        w_fd = None
        try:
            proc = subprocess.run(
                [pub.OPENSSL_BIN, "pkey", "-pubin", "-in", f"/dev/fd/{r_fd}", "-text", "-noout"],
                capture_output=True, check=True, timeout=10, pass_fds=(r_fd,),
            )
        except (subprocess.SubprocessError, OSError):
            raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid") from None
    finally:
        os.close(r_fd)
        if w_fd is not None:
            os.close(w_fd)
    desc = proc.stdout.decode("utf-8", errors="replace")
    match = PUBKEY_BITS_RE.search(desc)
    if not match or "Modulus:" not in desc or int(match.group(1)) < MIN_RSA_KEY_BITS:
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    return pem


def canonical_receipt_bytes(receipt):
    """Domain-separated canonical ASCII JSON encoding signed by the isolated review controller."""
    if not isinstance(receipt, dict):
        raise ReviewerAuthorityError(400, "invalid_receipt", "Receipt must be a JSON object")
    try:
        encoded = json.dumps(
            receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
        ).encode("ascii")
    except (TypeError, ValueError):
        raise ReviewerAuthorityError(400, "invalid_receipt", "Receipt cannot be canonically encoded") from None
    return SIGNATURE_DOMAIN_PREFIX + encoded


def _trusted_session_record(receipt_id):
    """No issuer is connected. Never resolve records from the request or configuration.

    A future isolated supervisor must derive the complete record from authenticated
    launch, authorship, checkout and review events under its own one-use ID.
    """
    raise ReviewerAuthorityError(503, "session_issuer_unavailable", "No trusted session issuer")


def require_session_attestation(receipt):
    """Require an exact match with an independently obtained, active issuer record."""
    record = _trusted_session_record(receipt["receipt_id"])
    if not isinstance(record, dict) or canonical_receipt_bytes(record) != canonical_receipt_bytes(receipt):
        raise ReviewerAuthorityError(403, "session_attestation_mismatch", "Review does not match issuer")
    return record


def verify_receipt_signature(receipt, signature_alg, signature_b64, controller_pub_pem):
    """Verify RS256 controller attestation over canonical_receipt_bytes via zero-disk pipes."""
    if signature_alg != "RS256" or not isinstance(signature_b64, str) or not signature_b64.strip():
        raise ReviewerAuthorityError(401, "invalid_receipt_signature", "Unsupported or missing receipt signature")
    try:
        sig_bytes = base64.b64decode(signature_b64.strip(), validate=True)
    except ValueError:
        raise ReviewerAuthorityError(401, "invalid_receipt_signature", "Malformed receipt signature encoding") from None
    if not (64 <= len(sig_bytes) <= 1024):
        raise ReviewerAuthorityError(401, "invalid_receipt_signature", "Receipt signature length out of bounds")
    msg = canonical_receipt_bytes(receipt)
    try:
        pub_r, pub_w = os.pipe()
    except OSError:
        raise ReviewerAuthorityError(500, "signature_verification_error", "Failed to verify receipt signature") from None
    try:
        sig_r, sig_w = os.pipe()
    except OSError:
        os.close(pub_r)
        os.close(pub_w)
        raise ReviewerAuthorityError(500, "signature_verification_error", "Failed to verify receipt signature") from None
    try:
        try:
            pub._write_all(pub_w, controller_pub_pem)
            os.close(pub_w)
            pub_w = None
            pub._write_all(sig_w, sig_bytes)
            os.close(sig_w)
            sig_w = None
        except OSError:
            raise ReviewerAuthorityError(500, "signature_verification_error", "Failed to verify receipt signature") from None
        try:
            proc = subprocess.run(
                [pub.OPENSSL_BIN, "dgst", "-sha256", "-verify", f"/dev/fd/{pub_r}", "-signature", f"/dev/fd/{sig_r}"],
                input=msg, capture_output=True, timeout=15, pass_fds=(pub_r, sig_r),
            )
        except (subprocess.SubprocessError, OSError):
            raise ReviewerAuthorityError(500, "signature_verification_error", "Failed to verify receipt signature") from None
    finally:
        os.close(pub_r)
        os.close(sig_r)
        if pub_w is not None:
            os.close(pub_w)
        if sig_w is not None:
            os.close(sig_w)
    if proc.returncode != 0 or proc.stdout.strip() != b"Verified OK":
        raise ReviewerAuthorityError(401, "invalid_receipt_signature", "Controller receipt signature verification failed")


def verify_ingest_hmac(raw_body, signature_header, secret):
    """Constant-time HMAC-SHA256 transport authentication before JSON/openssl/Redis/GitHub."""
    if not isinstance(raw_body, (bytes, bytearray)) or len(raw_body) == 0 or len(raw_body) > MAX_REQUEST_BYTES:
        raise ReviewerAuthorityError(413, "payload_too_large", "Request body missing or exceeds 64 KiB cap")
    if not isinstance(secret, str) or len(secret) < MIN_HMAC_SECRET_LEN:
        raise ReviewerAuthorityError(500, "misconfigured_service", "Service authentication is not configured")
    if not isinstance(signature_header, str):
        raise ReviewerAuthorityError(401, "missing_signature", "Missing X-EA-Controller-Signature-256 header")
    match = SIG256_RE.fullmatch(signature_header.strip())
    if not match:
        raise ReviewerAuthorityError(401, "invalid_signature_format", "Invalid X-EA-Controller-Signature-256 format")
    expected = hmac.new(secret.encode("utf-8"), bytes(raw_body), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, match.group(1)):
        raise ReviewerAuthorityError(401, "signature_mismatch", "Request HMAC verification failed")


def _parse_id_set(raw_csv):
    if not isinstance(raw_csv, str) or not raw_csv.strip():
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    out = set()
    for part in raw_csv.split(","):
        token = part.strip()
        if not token or not token.isascii() or not token.isdigit() or int(token) <= 0:
            raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
        out.add(int(token))
    if not out:
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    return frozenset(out)


def load_config_from_env(environ=None):
    """Fail-closed config loader enforcing strict key isolation from ea-merge-authority."""
    env = os.environ if environ is None else environ
    for forbidden in FORBIDDEN_COHABITATION_VARS:
        if forbidden in env:
            raise ReviewerAuthorityError(
                500, "misconfigured_service",
                "Forbidden merge-authority or controller-private secret detected in reviewer authority",
            )
    if env.get("REVIEW_AUTHORITY_KILL_SWITCH", "").strip() == "1":
        raise ReviewerAuthorityError(503, "kill_switch_active", "Remote reviewer authority kill switch is active")

    def _req_int(name):
        raw = env.get(name, "").strip()
        if not raw.isascii() or not raw.isdigit() or int(raw) <= 0:
            raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
        return int(raw)

    reviewer_app_id = _req_int("REVIEWER_APP_ID")
    reviewer_install_id = _req_int("REVIEWER_INSTALLATION_ID")
    if reviewer_app_id == OWNER_ID:
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    expected_controller_id = env.get("EXPECTED_CONTROLLER_ID", "").strip()
    if not CONTROLLER_ID_RE.fullmatch(expected_controller_id):
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    ingest_secret = env.get("REVIEW_INGEST_HMAC_SECRET", "")
    if len(ingest_secret) < MIN_HMAC_SECRET_LEN:
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid")
    allowed_pr_authors = _parse_id_set(env.get("ALLOWED_PR_AUTHOR_IDS", ""))
    allowed_comment_authors = _parse_id_set(env.get("ALLOWED_COMMENT_AUTHOR_IDS", ""))
    key_b64 = env.get("REVIEWER_APP_PRIVATE_KEY_B64", "").strip()
    try:
        reviewer_pem = pub._extract_pem(key_b64.encode("ascii"), allow_encoded=True)
    except (UnicodeEncodeError, pub.PublishError):
        raise ReviewerAuthorityError(500, "misconfigured_service", "Reviewer authority configuration is invalid") from None
    controller_pub_pem = _extract_rsa_public_key_pem(env.get("REVIEW_CONTROLLER_PUBLIC_KEY_B64", ""))
    allow_live_publish = (env.get("EA_ALLOW_LIVE_REVIEW_PUBLISH", "0").strip() == "1")
    return {
        "reviewer_app_id": reviewer_app_id,
        "reviewer_installation_id": reviewer_install_id,
        "expected_controller_id": expected_controller_id,
        "ingest_secret": ingest_secret,
        "allowed_pr_author_ids": allowed_pr_authors,
        "allowed_comment_author_ids": allowed_comment_authors,
        "reviewer_pem": reviewer_pem,
        "controller_pub_pem": controller_pub_pem,
        "allow_live_publish": allow_live_publish,
    }


def _trusted_now(now=None):
    ts = time.time() if now is None else (now() if callable(now) else now)
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        raise ReviewerAuthorityError(500, "invalid_clock", "Trusted clock timestamp is invalid")
    try:
        finite = math.isfinite(ts)
    except OverflowError:
        finite = False
    if not finite or ts < 30 or ts > 2**53:
        raise ReviewerAuthorityError(500, "invalid_clock", "Trusted clock timestamp is out of bounds")
    return ts


def validate_review_receipt(receipt, *, expected_controller_id, now_ts):
    """Validate the signed claims. Distinct labels alone cannot establish independence."""
    if not isinstance(receipt, dict) or set(receipt.keys()) != RECEIPT_KEYS:
        raise ReviewerAuthorityError(422, "invalid_receipt_schema", "Review receipt does not match required schema")
    if receipt["schema_version"] != SCHEMA_VERSION:
        raise ReviewerAuthorityError(422, "invalid_receipt_schema", "Unsupported review receipt schema version")
    if not isinstance(receipt["receipt_id"], str) or not RECEIPT_ID_RE.fullmatch(receipt["receipt_id"]):
        raise ReviewerAuthorityError(422, "invalid_receipt_schema", "Invalid receipt_id format")
    if receipt["controller_id"] != expected_controller_id:
        raise ReviewerAuthorityError(403, "wrong_controller", "Receipt controller_id does not match pinned controller")
    if (receipt["repository"] != REPO or not pub._is_positive_int(receipt["repository_id"])
            or receipt["repository_id"] != REPO_ID):
        raise ReviewerAuthorityError(403, "wrong_repository", "Receipt repository does not match approved repository")
    pr_number = receipt["pr_number"]
    if not pub._is_positive_int(pr_number):
        raise ReviewerAuthorityError(422, "invalid_receipt_schema", "PR number must be a positive integer")
    for sha_field in ("head_sha", "base_sha", "reviewed_checkout_tree_sha"):
        val = receipt[sha_field]
        if not isinstance(val, str) or not pub.HEX40.fullmatch(val):
            raise ReviewerAuthorityError(422, "invalid_receipt_schema", f"Invalid {sha_field}")
    if receipt["head_sha"] == receipt["base_sha"]:
        raise ReviewerAuthorityError(422, "invalid_receipt_schema", "head_sha and base_sha must differ")

    for sid_field in ("author_session_id", "reviewer_session_id"):
        val = receipt[sid_field]
        if not isinstance(val, str) or not SESSION_ID_RE.fullmatch(val):
            raise ReviewerAuthorityError(422, "invalid_receipt_schema", f"Invalid {sid_field}")
    if receipt["reviewer_session_id"].lower() == receipt["author_session_id"].lower():
        raise ReviewerAuthorityError(422, "self_review_rejected", "Reviewer session must be distinct from author session")

    for p_field in ("author_principal", "reviewer_principal"):
        val = receipt[p_field]
        if not isinstance(val, str) or val != val.strip() or not pub.IDENT_RE.fullmatch(val):
            raise ReviewerAuthorityError(422, "invalid_receipt_schema", f"Invalid {p_field}")
    if receipt["reviewer_principal"].lower() == receipt["author_principal"].lower():
        raise ReviewerAuthorityError(422, "self_review_rejected", "Reviewer principal must be distinct from author principal")

    issued_at = receipt["issued_at"]
    expires_at = receipt["expires_at"]
    if not pub._is_positive_int(issued_at) or not pub._is_positive_int(expires_at):
        raise ReviewerAuthorityError(422, "invalid_receipt_timestamps", "Receipt timestamps must be positive integers")
    if expires_at <= issued_at or (expires_at - issued_at) > MAX_RECEIPT_TTL_SECONDS:
        raise ReviewerAuthorityError(422, "invalid_receipt_ttl", "Receipt TTL is non-positive or exceeds 900s bound")
    if issued_at > int(now_ts) + MAX_CLOCK_SKEW_SECONDS:
        raise ReviewerAuthorityError(422, "receipt_not_yet_valid", "Receipt issued_at is in the future")
    if int(now_ts) >= expires_at:
        raise ReviewerAuthorityError(422, "receipt_expired", "Review receipt has expired")

    if receipt["verdict"] != "pass":
        raise ReviewerAuthorityError(422, "non_passing_verdict", "Only a passing review receipt may publish success")
    if receipt["blocking_findings"] != []:
        raise ReviewerAuthorityError(422, "blocking_findings_present", "Blocking findings must be empty")

    digest = receipt["comment_body_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ReviewerAuthorityError(422, "invalid_receipt_schema", "Invalid review body digest")
    comment_id = receipt["comment_id"]
    if not pub._is_positive_int(comment_id):
        raise ReviewerAuthorityError(422, "invalid_receipt_schema", "comment_id must be a positive integer")
    expected_url = f"https://github.com/{REPO}/pull/{pr_number}#issuecomment-{comment_id}"
    if receipt["comment_url"] != expected_url:
        raise ReviewerAuthorityError(422, "invalid_receipt_schema", "comment_url does not match PR and comment_id")

    wf = receipt["workflow_audit"]
    if wf is not None:
        if (not isinstance(wf, dict)
                or set(wf.keys()) != {"reviewed", "no_check_weakened", "files"}
                or wf["reviewed"] is not True or wf["no_check_weakened"] is not True
                or not isinstance(wf["files"], list)
                or not all(isinstance(p, str) and (p == ".github/workflows" or p.startswith(".github/workflows/"))
                           for p in wf["files"])
                or len(set(wf["files"])) != len(wf["files"])):
            raise ReviewerAuthorityError(422, "invalid_workflow_audit", "Malformed workflow_audit attestation")
    return receipt


def _verify_reviewer_token_scope(resp, expected_permissions, *, now_ts):
    pub._verify_token_scope(resp, expected_permissions)
    exp_raw = resp.get("expires_at")
    if exp_raw is not None:
        if not isinstance(exp_raw, str) or not exp_raw.endswith("Z"):
            raise pub.PublishError("Installation token expires_at format is invalid")
        try:
            exp_dt = datetime.fromisoformat(exp_raw[:-1] + "+00:00").astimezone(timezone.utc)
        except ValueError:
            raise pub.PublishError("Installation token expires_at format is invalid") from None
        ttl = exp_dt.timestamp() - float(now_ts)
        if ttl <= 0 or ttl > MAX_TOKEN_TTL_SECONDS:
            raise pub.PublishError("Installation token TTL is expired or exceeds safe bound")


@contextlib.contextmanager
def _scoped_reviewer_token(client, *, app_id, installation_id, pem_bytes, permissions,
                           now=None, revocation_state=None):
    """Mint a single-repo Reviewer App token with explicit minted/scope/revoked tracking."""
    if revocation_state is not None:
        revocation_state["minted"] = False
        revocation_state["scope_verified"] = False
        revocation_state["revoked"] = False
    ts = _trusted_now(now)
    app_jwt = pub.build_app_jwt(app_id, pem_bytes, now=ts)
    status, _, resp = client.request(
        "POST", f"app/installations/{installation_id}/access_tokens",
        token=app_jwt,
        body={"repository_ids": [REPO_ID], "permissions": permissions},
    )
    del app_jwt
    token = resp.get("token") if isinstance(resp, dict) else None
    if status == 201 and revocation_state is not None:
        # RA-B1: HTTP 201 means GitHub minted a live installation token server-side even if
        # the response body is corrupt or the token fails local syntax validation.
        revocation_state["minted"] = True
    if status != 201 or not isinstance(token, str) or not TOKEN_SYNTAX_RE.fullmatch(token):
        raise pub.PublishError("Failed to mint scoped installation token")
    primary_exc = None
    revoked = False
    try:
        _verify_reviewer_token_scope(resp, permissions, now_ts=ts)
        if revocation_state is not None:
            revocation_state["scope_verified"] = True
        yield token
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        revoke_err = None
        try:
            rev_status, _, _ = client.request("DELETE", "installation/token", token=token)
            revoked = (rev_status == 204)
            if not revoked:
                revoke_err = pub.PublishError("Failed to revoke scoped installation token")
        except BaseException as exc:
            revoke_err = exc
        finally:
            del token
            if revocation_state is not None:
                revocation_state["revoked"] = revoked
        if revoke_err is not None:
            if primary_exc is not None:
                raise pub.PublishError("Scoped token operation and token revocation failed") from None
            if isinstance(revoke_err, pub.PublishError):
                raise revoke_err
            raise pub.PublishError("Failed to revoke scoped installation token") from None


def verify_live_pr_for_receipt(client, read_token, receipt, *, allowed_pr_author_ids, allowed_comment_author_ids):
    """Independently verify live GitHub PR, dev base, reviewed checkout git tree, workflows, and comment."""
    repo = pub._expect_dict(client.get_json(f"repos/{REPO}", token=read_token), "repository")
    repo_owner_id = pub._expect_dict(repo.get("owner"), "repo owner").get("id")
    if (not pub._is_positive_int(repo.get("id")) or repo.get("id") != REPO_ID
            or repo.get("private") is not True
            or not pub._is_positive_int(repo_owner_id) or repo_owner_id != OWNER_ID):
        raise pub.PublishError("Repository identity or visibility changed")

    pr_num = receipt["pr_number"]
    head_sha = receipt["head_sha"]
    base_sha = receipt["base_sha"]
    pr = pub._expect_dict(client.get_json(f"repos/{REPO}/pulls/{pr_num}", token=read_token), "pull request")
    base = pub._expect_dict(pr.get("base"), "pr base")
    head = pub._expect_dict(pr.get("head"), "pr head")
    pr_user_id = pub._expect_dict(pr.get("user"), "pr user").get("id")
    base_repo_id = pub._expect_dict(base.get("repo"), "base repo").get("id")
    head_repo_id = pub._expect_dict(head.get("repo"), "head repo").get("id")
    if (not pub._is_positive_int(pr.get("number")) or pr.get("number") != pr_num
            or pr.get("state") != "open" or pr.get("draft") is not False
            or pr.get("mergeable") is False
            or not pub._is_positive_int(pr_user_id) or pr_user_id not in allowed_pr_author_ids
            or base.get("ref") != "dev"
            or base.get("sha") != base_sha
            or not pub._is_positive_int(base_repo_id) or base_repo_id != REPO_ID
            or not pub._is_positive_int(head_repo_id) or head_repo_id != REPO_ID
            or head.get("sha") != head_sha):
        raise pub.PublishError("Pull request is closed, draft, unmergeable, unauthorized author, or mismatched")

    changed_files_count = pr.get("changed_files")
    if (not isinstance(changed_files_count, int) or isinstance(changed_files_count, bool)
            or changed_files_count < 0 or changed_files_count >= pub.MAX_PR_FILES):
        raise pub.PublishError("Pull request changed_files count missing or exceeds safe audit bound")

    dev_ref = pub._expect_dict(client.get_json(f"repos/{REPO}/git/ref/heads/dev", token=read_token), "dev ref")
    dev_obj = pub._expect_dict(dev_ref.get("object"), "dev ref object")
    dev_sha = dev_obj.get("sha")
    if dev_obj.get("type") != "commit" or not isinstance(dev_sha, str) or not pub.HEX40.fullmatch(dev_sha):
        raise pub.PublishError("Invalid live dev ref")
    if dev_sha != base_sha or head_sha == dev_sha:
        raise pub.PublishError("Receipt base_sha does not match live dev or has zero diff")

    # Verify exact reviewed checkout tree SHA against GitHub's immutable commit object for head_sha!
    head_commit = pub._expect_dict(
        client.get_json(f"repos/{REPO}/git/commits/{head_sha}", token=read_token),
        "head commit",
    )
    head_tree_sha = pub._expect_dict(head_commit.get("tree"), "head commit tree").get("sha")
    if (head_commit.get("sha") != head_sha
            or not isinstance(head_tree_sha, str)
            or not pub.HEX40.fullmatch(head_tree_sha)
            or head_tree_sha != receipt["reviewed_checkout_tree_sha"]):
        raise pub.PublishError("Receipt reviewed_checkout_tree_sha does not match head commit tree")

    comp = pub._expect_dict(
        client.get_json(f"repos/{REPO}/compare/{dev_sha}...{head_sha}", token=read_token),
        "compare",
    )
    if (comp.get("status") != "ahead"
            or pub._expect_dict(comp.get("base_commit"), "compare base_commit").get("sha") != dev_sha
            or pub._expect_dict(comp.get("merge_base_commit"), "compare merge_base_commit").get("sha") != dev_sha):
        raise pub.PublishError("Pull request head is not strictly ahead of live dev")

    merge_sha = pr.get("merge_commit_sha")
    if not isinstance(merge_sha, str) or not pub.HEX40.fullmatch(merge_sha):
        raise pub.PublishError("Pull request has no valid merge_commit_sha")
    merge_commit = pub._expect_dict(
        client.get_json(f"repos/{REPO}/git/commits/{merge_sha}", token=read_token),
        "merge commit",
    )
    parents = [pub._expect_dict(p, "merge parent").get("sha") for p in (merge_commit.get("parents") or [])]
    if merge_commit.get("sha") != merge_sha or parents != [dev_sha, head_sha]:
        raise pub.PublishError("Pull request test-merge parents do not match live dev and head")

    # Verify workflow changes against BOTH pulls/{n}/files (exact count) AND immutable git trees.
    files = client.get_pages(f"repos/{REPO}/pulls/{pr_num}/files?per_page=100", token=read_token)
    if len(files) != changed_files_count:
        raise pub.PublishError("Pull request files listing count did not match PR changed_files")
    pr_after = pub._expect_dict(client.get_json(f"repos/{REPO}/pulls/{pr_num}", token=read_token), "pull request recheck")
    if (pr_after.get("number") != pr_num or pr_after.get("state") != "open"
            or pr_after.get("draft") is not False or pr_after.get("mergeable") is False
            or pub._expect_dict(pr_after.get("head"), "pr recheck head").get("sha") != head_sha
            or pub._expect_dict(pr_after.get("base"), "pr recheck base").get("sha") != dev_sha
            or pr_after.get("merge_commit_sha") != merge_sha):
        raise pub.PublishError("Pull request moved during workflow file verification")

    dev_wf = pub._workflow_tree_entries(client, read_token, dev_sha)
    head_wf = pub._workflow_tree_entries(client, read_token, head_sha)
    tree_changed_wf = {
        path for path in (set(dev_wf) | set(head_wf))
        if dev_wf.get(path) != head_wf.get(path)
    }
    pr_changed_wf = {
        path for entry in files if isinstance(entry, dict)
        for path in (entry.get("filename"), entry.get("previous_filename"))
        if pub._is_workflow_path(path)
    }
    changed_workflows = sorted(tree_changed_wf | pr_changed_wf)
    wf_audit = receipt["workflow_audit"]
    if changed_workflows:
        if wf_audit is None or sorted(wf_audit["files"]) != changed_workflows:
            raise pub.PublishError("Workflow files changed without matching workflow_audit attestation")
    elif wf_audit is not None and wf_audit["files"]:
        raise pub.PublishError("workflow_audit lists workflow files that were not changed by the PR")

    # Verify PR comment strictly as transparency/audit link (AGENTS.md Rule 2).
    comment = pub._expect_dict(
        client.get_json(f"repos/{REPO}/issues/comments/{receipt['comment_id']}", token=read_token),
        "review comment",
    )
    expected_issue_url = f"{API_BASE}/repos/{REPO}/issues/{pr_num}"
    body = comment.get("body")
    comment_user_id = pub._expect_dict(comment.get("user"), "comment user").get("id")
    sha_pat = re.compile(rf"(?<![0-9a-fA-F]){re.escape(head_sha)}(?![0-9a-fA-F])")
    rev_pat = re.compile(rf"(?<!\w){re.escape(receipt['reviewer_principal'])}(?!\w)")
    if (not pub._is_positive_int(comment.get("id")) or comment.get("id") != receipt["comment_id"]
            or not pub._is_positive_int(comment_user_id) or comment_user_id not in allowed_comment_author_ids
            or comment.get("issue_url") != expected_issue_url
            or comment.get("html_url") != receipt["comment_url"]
            or not isinstance(body, str)
            or hashlib.sha256(body.encode("utf-8")).hexdigest() != receipt["comment_body_sha256"]
            or not sha_pat.search(body)
            or not rev_pat.search(body)):
        raise pub.PublishError("Review comment does not match PR, allowed author, exact head SHA, and reviewer")
    if any(pattern.search(body) for pattern in pub.BLOCKED_COMMENT_PATTERNS):
        raise pub.PublishError("Review comment indicates blocked/do-not-merge status")

    return {
        "dev_sha": dev_sha,
        "merge_commit_sha": merge_sha,
        "head_tree_sha": head_tree_sha,
        "changed_workflows": changed_workflows,
    }


def _safe_error_message(msg):
    """Strip any accidental bearer/JWT/PEM/URL-credential markers from error diagnostics (RA-NB4)."""
    text = str(msg or "")
    for pat in SECRET_PATTERNS:
        if pat.search(text):
            return "Verification refused"
    return text[:240]


def handle_review_publish(
    *,
    method,
    headers,
    raw_body,
    receipt_store,
    environ=None,
    client=None,
    now=None,
):
    """Fail-closed serverless review-publish entrypoint backed by durable ReceiptStore.

    Returns (http_status, safe_json_dict) with zero secret echo.
    """
    if method != "POST":
        return 405, {"ok": False, "error": "method_not_allowed"}
    if not isinstance(receipt_store, ReceiptStore):
        return 500, {"ok": False, "error": "missing_durable_receipt_store"}

    hdrs = {k.lower(): v for k, v in (headers or {}).items()}
    req_id = hdrs.get("x-ea-request-id", "").strip()
    sig256 = hdrs.get("x-ea-controller-signature-256")
    env = os.environ if environ is None else environ

    if not REQUEST_ID_RE.fullmatch(req_id):
        return 400, {"ok": False, "error": "invalid_request_id"}

    # 1. Verify transport HMAC-SHA256 BEFORE JSON parsing, openssl, Redis, or GitHub calls.
    try:
        verify_ingest_hmac(raw_body, sig256, env.get("REVIEW_INGEST_HMAC_SECRET", ""))
    except ReviewerAuthorityError as exc:
        return exc.status_code, {"ok": False, "error": exc.error_code}

    # 2. Load isolated config (enforces zero cohabitation with merge-authority or controller private key).
    try:
        cfg = load_config_from_env(env)
        now_ts = _trusted_now(now)
    except ReviewerAuthorityError as exc:
        return exc.status_code, {"ok": False, "error": exc.error_code}

    # 3. Strict JSON parse (no duplicate keys, no NaN/Infinity) & envelope validation.
    try:
        envelope = pub._strict_json_loads(bytes(raw_body).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, pub.PublishError):
        return 400, {"ok": False, "error": "malformed_json"}
    if not isinstance(envelope, dict) or set(envelope.keys()) != ENVELOPE_KEYS:
        return 400, {"ok": False, "error": "invalid_envelope_schema"}

    # 4. Verify asymmetric RS256 controller signature BEFORE receipt field validation (P14),
    # then validate schema, independent sessions/principals, verdict, and freshness.
    try:
        verify_receipt_signature(
            envelope["receipt"],
            envelope["signature_alg"],
            envelope["signature_b64"],
            cfg["controller_pub_pem"],
        )
        receipt = validate_review_receipt(
            envelope["receipt"],
            expected_controller_id=cfg["expected_controller_id"],
            now_ts=now_ts,
        )
    except ReviewerAuthorityError as exc:
        return exc.status_code, {"ok": False, "error": exc.error_code}

    # A valid controller signature authenticates only the assertion. Resolve by ID
    # alone so no caller-supplied names or fields become the source of identity.
    try:
        receipt = require_session_attestation(receipt)
    except ReviewerAuthorityError as exc:
        return exc.status_code, {"ok": False, "error": exc.error_code}

    receipt_id = receipt["receipt_id"]
    publish_key = f"{receipt['pr_number']}:{receipt['head_sha']}:{receipt['base_sha']}"
    lock_key = f"pr:{receipt['pr_number']}"
    lock_owner = f"{req_id}:{receipt_id}:{int(now_ts)}"

    # 5. Durable global fence, single-use receipt nonce, and per-PR lock BEFORE minting any token.
    try:
        existing_fence = receipt_store.get_fence()
        if existing_fence is not None:
            return 423, {
                "ok": False,
                "error": "reviewer_authority_fenced",
                "fence_state": existing_fence.get("state", "uncertain"),
            }
        if not receipt_store.check_and_record_receipt(receipt_id):
            return 409, {"ok": False, "error": "duplicate_receipt"}
        if not receipt_store.acquire_lock(lock_key, lock_owner):
            return 409, {"ok": False, "error": "concurrent_review_publish"}
    except ReceiptStoreError:
        return 503, {"ok": False, "error": "receipt_store_unavailable"}

    try:
        try:
            prior_state = receipt_store.get_publish_state(publish_key)
        except ReceiptStoreError:
            return 503, {"ok": False, "error": "receipt_store_unavailable"}
        if prior_state in ("publishing", "uncertain"):
            return 423, {"ok": False, "error": "publish_fenced", "prior_state": prior_state}
        if prior_state == "published":
            return 409, {"ok": False, "error": "duplicate_publish", "prior_state": prior_state}
        if prior_state not in (None, "reconciled"):
            return 503, {"ok": False, "error": "invalid_publish_state"}

        gh = client or pub.GitHubClient()

        # Phase 1: strictly read-only token; independently verify live PR, dev base, git tree, workflows, comment.
        read_rev = {}
        try:
            with _scoped_reviewer_token(
                gh,
                app_id=cfg["reviewer_app_id"],
                installation_id=cfg["reviewer_installation_id"],
                pem_bytes=cfg["reviewer_pem"],
                permissions=pub.READ_PERMISSIONS,
                now=now_ts,
                revocation_state=read_rev,
            ) as read_token:
                live = verify_live_pr_for_receipt(
                    gh, read_token, receipt,
                    allowed_pr_author_ids=cfg["allowed_pr_author_ids"],
                    allowed_comment_author_ids=cfg["allowed_comment_author_ids"],
                )
        except BaseException as exc:
            if (read_rev.get("minted") and not read_rev.get("scope_verified")
                    and read_rev.get("revoked") is not True):
                try:
                    receipt_store.set_fence({
                        "state": "uncertain",
                        "receipt_id": receipt_id,
                        "head_sha": receipt["head_sha"],
                        "error_class": "unverified_read_token_revocation_failed",
                    })
                except ReceiptStoreError:
                    pass
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                return 503, {"ok": False, "error": "unverified_read_token_revocation_failed"}
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            safe_msg = _safe_error_message(exc) if isinstance(exc, pub.PublishError) else "Verification failed"
            return 422, {"ok": False, "error": "verification_refused", "message": safe_msg}

        if read_rev.get("revoked") is not True:
            return 503, {"ok": False, "error": "read_token_revocation_unconfirmed"}

        # Recheck issuer revocation after the live read. No trusted issuer ships here.
        try:
            require_session_attestation(receipt)
        except ReviewerAuthorityError as exc:
            return exc.status_code, {"ok": False, "error": exc.error_code}
        # Re-check receipt freshness before Phase 2 (P06 / P11).
        try:
            now_phase2 = _trusted_now(now)
        except ReviewerAuthorityError as exc:
            return exc.status_code, {"ok": False, "error": exc.error_code}
        if int(now_phase2) >= receipt["expires_at"]:
            return 422, {"ok": False, "error": "receipt_expired"}

        if not cfg["allow_live_publish"]:
            return 200, {
                "ok": True,
                "mode": "dry-run",
                "state": "dry-run-verified",
                "receipt_id": receipt_id,
                "pr_number": receipt["pr_number"],
                "head_sha": receipt["head_sha"],
                "base_sha": live["dev_sha"],
                "reviewed_checkout_tree_sha": live["head_tree_sha"],
                "read_token_revoked": True,
                "write_token_minted": False,
            }

        # Crash-safe atomic global 'publishing' fence (SET ... NX) BEFORE minting Phase 2 write token!
        try:
            if not receipt_store.set_fence_if_absent({
                "state": "publishing",
                "owner": lock_owner,
                "receipt_id": receipt_id,
                "pr_number": receipt["pr_number"],
                "head_sha": receipt["head_sha"],
                "base_sha": live["dev_sha"],
            }):
                existing_now = receipt_store.get_fence()
                f_state = existing_now.get("state", "uncertain") if isinstance(existing_now, dict) else "uncertain"
                return 423, {"ok": False, "error": "reviewer_authority_fenced", "fence_state": f_state}
            receipt_store.record_publish(publish_key, {
                "state": "publishing",
                "receipt_id": receipt_id,
                "pr_number": receipt["pr_number"],
                "head_sha": receipt["head_sha"],
                "base_sha": live["dev_sha"],
                "reviewer_session_id": receipt["reviewer_session_id"],
                "reviewer_principal": receipt["reviewer_principal"],
            })
        except ReceiptStoreError:
            # Attempt clean rollback of our own pre-mint 'publishing' fence if set_fence succeeded
            # before record_publish failed; if rollback also fails, global fence remains safely active!
            try:
                receipt_store.clear_fence(lock_owner)
            except ReceiptStoreError:
                pass
            return 503, {"ok": False, "error": "receipt_store_unavailable"}

        # Phase 2: narrowest single-repo statuses:write token ONLY, unconditionally revoked in finally.
        description = (
            f"Reviewed by {receipt['reviewer_principal']} "
            f"(session {receipt['reviewer_session_id'][:12]}), not the author"
        )[:140]
        write_rev = {}
        status_id = None
        post_attempted = False
        phase2_err = None
        try:
            with _scoped_reviewer_token(
                gh,
                app_id=cfg["reviewer_app_id"],
                installation_id=cfg["reviewer_installation_id"],
                pem_bytes=cfg["reviewer_pem"],
                permissions=pub.WRITE_PERMISSIONS,
                now=now_phase2,
                revocation_state=write_rev,
            ) as write_token:
                post_attempted = True
                code, _, created = gh.request(
                    "POST",
                    f"repos/{REPO}/statuses/{receipt['head_sha']}",
                    token=write_token,
                    body={
                        "state": "success",
                        "context": STATUS_CONTEXT,
                        "description": description,
                        "target_url": receipt["comment_url"],
                    },
                )
                if (code == 201 and isinstance(created, dict)
                        and created.get("context") == STATUS_CONTEXT
                        and created.get("state") == "success"
                        and pub._is_positive_int(created.get("id"))):
                    status_id = created["id"]
                else:
                    phase2_err = "unexpected_status_publish_response"
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                # Global 'publishing' fence remains durably persisted!
                raise
            phase2_err = "status_publish_failed"

        revoked_ok = (write_rev.get("revoked") is True)
        token_issued = bool(write_rev.get("minted"))

        if status_id is not None and phase2_err is None and revoked_ok:
            try:
                receipt_store.record_publish(publish_key, {
                    "state": "published",
                    "receipt_id": receipt_id,
                    "pr_number": receipt["pr_number"],
                    "head_sha": receipt["head_sha"],
                    "base_sha": live["dev_sha"],
                    "reviewed_checkout_tree_sha": live["head_tree_sha"],
                    "reviewer_session_id": receipt["reviewer_session_id"],
                    "reviewer_principal": receipt["reviewer_principal"],
                    "author_session_id": receipt["author_session_id"],
                    "author_principal": receipt["author_principal"],
                    "comment_id": receipt["comment_id"],
                    "comment_body_sha256": receipt["comment_body_sha256"],
                    "status_id": status_id,
                    "write_token_revoked": True,
                })
                if not receipt_store.clear_fence(lock_owner):
                    raise ReceiptStoreError("Global publishing fence owner mismatch on clear")
            except ReceiptStoreError:
                return 503, {
                    "ok": False,
                    "state": "uncertain",
                    "error": "post_publish_store_failed",
                    "status_id": status_id,
                    "write_token_revoked": True,
                }
            return 200, {
                "ok": True,
                "mode": "execute",
                "state": "published",
                "receipt_id": receipt_id,
                "pr_number": receipt["pr_number"],
                "head_sha": receipt["head_sha"],
                "status_id": status_id,
                "read_token_revoked": True,
                "write_token_revoked": True,
            }

        # Pre-POST abort with confirmed revocation (or no token minted): safely clear global publishing fence.
        if not post_attempted and (not token_issued or revoked_ok):
            try:
                if not receipt_store.clear_fence(lock_owner):
                    return 503, {"ok": False, "state": "uncertain", "error": "fence_clear_failed"}
                receipt_store.record_publish(publish_key, {
                    "state": "reconciled",
                    "receipt_id": receipt_id,
                    "error_class": phase2_err or "pre_post_aborted",
                    "write_token_revoked": revoked_ok,
                })
            except ReceiptStoreError:
                return 503, {"ok": False, "state": "uncertain", "error": "receipt_store_unavailable"}
            return 503, {"ok": False, "error": phase2_err or "pre_post_aborted", "write_token_revoked": revoked_ok}

        # Any POST failure/ambiguity or failed revocation upgrades global fence to durable 'uncertain'.
        fence_rec = {
            "state": "uncertain",
            "receipt_id": receipt_id,
            "pr_number": receipt["pr_number"],
            "head_sha": receipt["head_sha"],
            "base_sha": live["dev_sha"],
            "status_id": status_id,
            "error_class": "write_token_revocation_failed" if not revoked_ok else (phase2_err or "ambiguous_publish_outcome"),
            "write_token_revoked": revoked_ok,
        }
        try:
            receipt_store.set_fence(fence_rec)
            receipt_store.record_publish(publish_key, fence_rec)
        except ReceiptStoreError:
            pass
        return 503, {
            "ok": False,
            "state": "uncertain",
            "error": fence_rec["error_class"],
            "status_id": status_id,
            "write_token_revoked": revoked_ok,
        }
    finally:
        try:
            receipt_store.release_lock(lock_key, lock_owner)
        except ReceiptStoreError:
            pass
