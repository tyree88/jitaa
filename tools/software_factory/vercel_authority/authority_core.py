"""Option A Remote Authority Service core for Vercel Python Functions (stdlib-only, fail-closed).

Implements ONLY the remote `dev-merge[bot]` merge-webhook authority boundary:
keeps `dev-merge[bot]` private key, webhook HMAC secret, and durable fence-store
credentials strictly in Vercel write-only Production Secrets (never readable via
`vercel env pull`, never stored on the builder workstation `uid=503`).

CRITICAL DEPLOYMENT BOUNDARY (`OPTION-A-VERCEL.md`):
1. Deploy ONLY from protected `main` (`AGENTS.md` Rule 4); Preview deployments MUST NOT
   receive Production Secrets.
2. Run `vercel logout` on any workstation running untrusted builder agents (`uid=503`) so a
   same-UID builder cannot deploy modified functions or mutate Vercel env vars.
3. Serverless filesystems are ephemeral: serialization and global `"merging"`/`"uncertain"`
   fencing MUST use a durable external `FenceStore` (e.g., Upstash Redis REST). A global
   `"merging"` fence is persisted BEFORE minting any Phase 2 write token and cleared via
   atomic compare-and-delete ONLY AFTER `PUT` + `DELETE /installation/token (204)` +
   durable terminal record succeed.
4. Live execution defaults strictly to DRY-RUN (`EA_ALLOW_LIVE_MERGE != "1"`).
5. This module does NOT yet isolate `ephemeral-agents-reviewer[bot]` (`B-ISO-3`); live
   `--execute` stays BLOCKED until the independent Reviewer App boundary also moves off `uid=503`.
"""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

_SF_DIR = Path(__file__).resolve().parent.parent
if str(_SF_DIR) not in sys.path:
    sys.path.insert(0, str(_SF_DIR))

import merge_coordinator as mc
import merge_token_lifecycle as mtl

REPO = mc.REPO
REPO_ID = mc.REPO_ID
OWNER_ID = mc.OWNER_ID
MAX_WEBHOOK_BYTES = 262144  # 256 KiB hard cap
MAX_STORE_RESPONSE_BYTES = 65536  # 64 KiB cap on FenceStore HTTP responses
DELIVERY_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,128}$")
SIG256_RE = re.compile(r"^sha256=([0-9a-f]{64})$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_EVENTS = frozenset({"status", "check_suite", "pull_request"})
ELIGIBLE_PR_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})
FORBIDDEN_MERGE_COHABITATION_VARS = frozenset({
    "REVIEWER_APP_PRIVATE_KEY_B64",
    "REVIEW_INGEST_HMAC_SECRET",
    "REVIEWER_REDIS_REST_URL",
    "REVIEWER_REDIS_REST_TOKEN",
    "REVIEW_CONTROLLER_PRIVATE_KEY_B64",
    "EA_ALLOW_LIVE_REVIEW_PUBLISH",
})


class AuthorityError(RuntimeError):
    """Fail-closed remote authority error; must never carry raw secrets."""

    def __init__(self, status_code, error_code, message):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class FenceStoreError(RuntimeError):
    """Raised when the external durable lock/fence store fails or returns corrupt state."""


class FenceStore:
    """Durable external lock, replay-dedup, and global fence interface for serverless."""

    def check_and_record_delivery(self, delivery_id, *, ttl_seconds=3600):
        raise NotImplementedError

    def get_fence(self):
        raise NotImplementedError

    def set_fence(self, record):
        raise NotImplementedError

    def set_fence_if_absent(self, record):
        """Atomically persist initial global fence ONLY if no fence currently exists."""
        raise NotImplementedError

    def clear_fence(self, expected_owner):
        """Atomically clear global fence ONLY if its `owner` matches `expected_owner`."""
        raise NotImplementedError

    def acquire_lock(self, owner_token, *, ttl_seconds=120):
        raise NotImplementedError

    def release_lock(self, owner_token):
        raise NotImplementedError

    def get_attempt_state(self, attempt_key):
        raise NotImplementedError

    def record_attempt(self, attempt_key, record):
        raise NotImplementedError


def _validate_attempt_record(parsed):
    if not isinstance(parsed, dict):
        raise FenceStoreError("Malformed durable attempt record")
    state = parsed.get("state")
    if state not in mc.VALID_STATES:
        raise FenceStoreError("Unknown or invalid durable attempt state")
    return state


class InMemoryFenceStore(FenceStore):
    """Deterministic in-memory FenceStore strictly for offline unit & negative-control tests."""

    def __init__(self, *, fail_on=None):
        self.deliveries = set()
        self.fence = None
        self.lock_owner = None
        self.attempts = {}
        self.history = []
        self._fail_on = set(fail_on or ())

    def _maybe_fail(self, op):
        if op in self._fail_on:
            raise FenceStoreError(f"Simulated store failure on {op}")

    def check_and_record_delivery(self, delivery_id, *, ttl_seconds=3600):
        self._maybe_fail("delivery")
        if delivery_id in self.deliveries:
            return False
        self.deliveries.add(delivery_id)
        return True

    def get_fence(self):
        self._maybe_fail("get_fence")
        if self.fence is None:
            return None
        if not isinstance(self.fence, dict) or self.fence.get("state") not in ("merging", "uncertain"):
            raise FenceStoreError("Corrupted durable fence record")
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
        if isinstance(self.fence, dict) and self.fence.get("owner") == expected_owner and self.fence.get("state") == "merging":
            self.fence = None
            self.history.append(("clear_fence", expected_owner))
            return True
        return False

    def acquire_lock(self, owner_token, *, ttl_seconds=120):
        self._maybe_fail("acquire_lock")
        if self.lock_owner is not None:
            return False
        self.lock_owner = owner_token
        return True

    def release_lock(self, owner_token):
        self._maybe_fail("release_lock")
        if self.lock_owner == owner_token:
            self.lock_owner = None

    def get_attempt_state(self, attempt_key):
        self._maybe_fail("get_attempt_state")
        if attempt_key not in self.attempts:
            return None
        return _validate_attempt_record(self.attempts[attempt_key])

    def record_attempt(self, attempt_key, record):
        self._maybe_fail("record_attempt")
        self.attempts[attempt_key] = dict(record)
        self.history.append(("attempt", attempt_key, dict(record)))


class UpstashRestFenceStore(FenceStore):
    """Durable fail-closed Redis REST FenceStore for Vercel Marketplace Upstash Redis."""

    def __init__(self, *, rest_url, rest_token, prefix="ea:merge:", timeout=10, opener=None):
        parsed = urllib.parse.urlsplit((rest_url or "").rstrip("/"))
        if (parsed.scheme != "https" or not parsed.netloc
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise FenceStoreError("Upstash REST URL must be a clean https:// origin without credentials or query")
        try:
            mtl.validate_bearer_token_syntax(rest_token, label="Upstash REST token")
        except mtl.TokenLifecycleError:
            raise FenceStoreError("Upstash REST token syntax is invalid") from None
        self._base = f"https://{parsed.netloc}{parsed.path}".rstrip("/")
        self._token = rest_token
        self._prefix = prefix
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            mc._NoRedirectHandler(),
            urllib.request.HTTPSHandler(context=mc._build_tls_context()),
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
                    raise FenceStoreError("Durable fence store response exceeded size bound")
                data = json.loads(raw.decode("utf-8"))
        except FenceStoreError:
            raise
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:
                pass
            raise FenceStoreError("Durable fence store HTTP request failed") from None
        except Exception:
            raise FenceStoreError("Durable fence store request failed") from None
        if not isinstance(data, dict) or "error" in data or "result" not in data:
            raise FenceStoreError("Durable fence store returned error or malformed response")
        return data["result"]

    def check_and_record_delivery(self, delivery_id, *, ttl_seconds=3600):
        res = self._cmd("SET", f"{self._prefix}delivery:{delivery_id}", "1", "NX", "EX", str(int(ttl_seconds)))
        return res == "OK"

    def get_fence(self):
        raw = self._cmd("GET", f"{self._prefix}fence")
        if raw is None:
            return None
        try:
            parsed = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            raise FenceStoreError("Corrupted durable fence record") from None
        if not isinstance(parsed, dict) or parsed.get("state") not in ("merging", "uncertain"):
            raise FenceStoreError("Malformed durable fence record")
        return parsed

    def set_fence(self, record):
        res = self._cmd("SET", f"{self._prefix}fence", json.dumps(record, sort_keys=True))
        if res != "OK":
            raise FenceStoreError("Failed to persist durable fence record")

    def set_fence_if_absent(self, record):
        res = self._cmd("SET", f"{self._prefix}fence", json.dumps(record, sort_keys=True), "NX")
        if res == "OK":
            return True
        if res is None:
            return False
        raise FenceStoreError("Unexpected durable fence store response on NX set")

    def clear_fence(self, expected_owner):
        # Atomic compare-and-delete: clears ONLY a matching in-flight 'merging' fence owned by this invocation.
        script = (
            "local v = redis.call('get', KEYS[1]); "
            "if not v then return 0 end; "
            "local ok, obj = pcall(cjson.decode, v); "
            "if ok and type(obj) == 'table' and obj['state'] == 'merging' and obj['owner'] == ARGV[1] "
            "then return redis.call('del', KEYS[1]) else return 0 end"
        )
        res = self._cmd("EVAL", script, "1", f"{self._prefix}fence", expected_owner)
        return res == 1

    def acquire_lock(self, owner_token, *, ttl_seconds=120):
        res = self._cmd("SET", f"{self._prefix}lock", owner_token, "NX", "EX", str(int(ttl_seconds)))
        return res == "OK"

    def release_lock(self, owner_token):
        script = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
        self._cmd("EVAL", script, "1", f"{self._prefix}lock", owner_token)

    def get_attempt_state(self, attempt_key):
        raw = self._cmd("GET", f"{self._prefix}attempt:{attempt_key}")
        if raw is None:
            return None
        try:
            parsed = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            raise FenceStoreError("Corrupted durable attempt record") from None
        return _validate_attempt_record(parsed)

    def record_attempt(self, attempt_key, record):
        res = self._cmd("SET", f"{self._prefix}attempt:{attempt_key}", json.dumps(record, sort_keys=True))
        if res != "OK":
            raise FenceStoreError("Failed to persist durable attempt record")


def verify_webhook_signature(raw_body, signature_header, secret):
    """Constant-time HMAC-SHA256 verification of GitHub X-Hub-Signature-256."""
    if not isinstance(raw_body, (bytes, bytearray)) or len(raw_body) > MAX_WEBHOOK_BYTES:
        raise AuthorityError(413, "payload_too_large", "Webhook body missing or exceeds 256 KiB cap")
    if not isinstance(secret, str) or len(secret) < 16:
        raise AuthorityError(500, "misconfigured_service", "Service authentication is not configured")
    if not isinstance(signature_header, str):
        raise AuthorityError(401, "missing_signature", "Missing X-Hub-Signature-256 header")
    match = SIG256_RE.fullmatch(signature_header.strip())
    if not match:
        raise AuthorityError(401, "invalid_signature_format", "Invalid X-Hub-Signature-256 format")
    expected = hmac.new(secret.encode("utf-8"), bytes(raw_body), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, match.group(1)):
        raise AuthorityError(401, "signature_mismatch", "Webhook signature verification failed")


def load_config_from_env(environ=None):
    """Fail-closed config loader from Vercel Production Secrets/Config (zero disk keys)."""
    env = os.environ if environ is None else environ
    if "EA_MERGE_TOKEN" in env:
        raise AuthorityError(500, "misconfigured_service", "Static EA_MERGE_TOKEN is prohibited")
    if any(var in env for var in FORBIDDEN_MERGE_COHABITATION_VARS):
        raise AuthorityError(500, "misconfigured_service", "Reviewer authority secrets are prohibited in merge authority")
    if env.get("AUTHORITY_KILL_SWITCH", "").strip() == "1":
        raise AuthorityError(503, "kill_switch_active", "Remote authority kill switch is active")

    def _req_int(name):
        raw = env.get(name, "").strip()
        if not raw.isascii() or not raw.isdigit() or int(raw) <= 0:
            raise AuthorityError(500, "misconfigured_service", "Authority configuration is incomplete or invalid")
        return int(raw)

    merge_app_id = _req_int("MERGE_APP_ID")
    merge_install_id = _req_int("MERGE_INSTALLATION_ID")
    reviewer_app_id = _req_int("REVIEWER_APP_ID")
    reviewer_bot_id = _req_int("REVIEWER_BOT_ID")
    reviewer_bot_login = env.get("REVIEWER_BOT_LOGIN", "").strip()
    webhook_secret = env.get("GITHUB_WEBHOOK_SECRET", "")
    key_b64 = env.get("MERGE_APP_PRIVATE_KEY_B64", "").strip()
    approved_wf_sha = env.get("APPROVED_WORKFLOW_SHA256", "").strip() or None

    if approved_wf_sha is not None and not HEX64_RE.fullmatch(approved_wf_sha):
        raise AuthorityError(500, "misconfigured_service", "Authority configuration is incomplete or invalid")
    if merge_app_id == OWNER_ID or reviewer_app_id == OWNER_ID or merge_app_id == reviewer_app_id:
        raise AuthorityError(500, "misconfigured_service", "Authority configuration is incomplete or invalid")
    try:
        mc._validate_reviewer_identity(reviewer_bot_id, reviewer_bot_login)
    except mc.MergeRefusedError:
        raise AuthorityError(500, "misconfigured_service", "Authority configuration is incomplete or invalid") from None
    if len(webhook_secret) < 16:
        raise AuthorityError(500, "misconfigured_service", "Authority configuration is incomplete or invalid")
    try:
        pem_bytes = mtl._extract_pem(key_b64.encode("ascii"), allow_encoded=True)
    except (UnicodeEncodeError, mtl.TokenLifecycleError):
        raise AuthorityError(500, "misconfigured_service", "Authority configuration is incomplete or invalid") from None

    allow_live_merge = (env.get("EA_ALLOW_LIVE_MERGE", "0").strip() == "1")
    return {
        "merge_app_id": merge_app_id,
        "merge_installation_id": merge_install_id,
        "reviewer_app_id": reviewer_app_id,
        "reviewer_bot_id": reviewer_bot_id,
        "reviewer_bot_login": reviewer_bot_login,
        "webhook_secret": webhook_secret,
        "pem_bytes": pem_bytes,
        "approved_workflow_sha256": approved_wf_sha,
        "allow_live_merge": allow_live_merge,
    }


def _extract_candidate_from_webhook(event, payload):
    """Extract candidate hint (pr_number, head_sha) strictly as an untrusted wake-up signal."""
    if not isinstance(payload, dict):
        raise AuthorityError(400, "invalid_json", "Webhook payload must be a JSON object")
    repo = payload.get("repository")
    if not isinstance(repo, dict) or repo.get("id") != REPO_ID or repo.get("full_name") != REPO:
        raise AuthorityError(403, "wrong_repository", "Webhook repository does not match approved repository")
    if event == "pull_request":
        if payload.get("action") not in ELIGIBLE_PR_ACTIONS:
            return None, None
        pr = payload.get("pull_request")
        if not isinstance(pr, dict):
            return None, None
        num = pr.get("number")
        head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
        sha = head.get("sha")
        if mc._is_positive_int(num) and isinstance(sha, str) and mc.HEX40.fullmatch(sha):
            return num, sha
        return None, None
    if event == "status":
        sha = payload.get("sha")
        if payload.get("context") != mc.STATUS_CONTEXT or payload.get("state") != "success":
            return None, None
        if isinstance(sha, str) and mc.HEX40.fullmatch(sha):
            return None, sha
        return None, None
    if event == "check_suite":
        cs = payload.get("check_suite")
        if not isinstance(cs, dict) or cs.get("conclusion") != "success":
            return None, None
        sha = cs.get("head_sha")
        prs = cs.get("pull_requests") if isinstance(cs.get("pull_requests"), list) else []
        num = prs[0].get("number") if len(prs) == 1 and isinstance(prs[0], dict) else None
        if isinstance(sha, str) and mc.HEX40.fullmatch(sha):
            return (num if mc._is_positive_int(num) else None), sha
        return None, None
    return None, None


def _resolve_pr_number_for_sha(read_client, head_sha):
    pulls = read_client.get_pages(f"repos/{REPO}/pulls?state=open&base=dev&per_page=100")
    matches = [
        p["number"] for p in pulls
        if isinstance(p, dict)
        and isinstance(p.get("head"), dict) and p["head"].get("sha") == head_sha
        and mc._is_positive_int(p.get("number"))
    ]
    if len(matches) != 1:
        raise AuthorityError(409, "ambiguous_or_missing_pr", f"Expected 1 open dev PR for head_sha, found {len(matches)}")
    return matches[0]


def handle_merge_webhook(
    *,
    method,
    headers,
    raw_body,
    fence_store,
    environ=None,
    client_factory=None,
    now=None,
):
    """Fail-closed serverless merge-webhook entrypoint backed by durable FenceStore.

    Returns (http_status, safe_json_dict) with zero credential echo.
    """
    if method != "POST":
        return 405, {"ok": False, "error": "method_not_allowed"}
    if not isinstance(fence_store, FenceStore):
        return 500, {"ok": False, "error": "missing_durable_fence_store"}

    hdrs = {k.lower(): v for k, v in (headers or {}).items()}
    event = hdrs.get("x-github-event", "").strip()
    delivery = hdrs.get("x-github-delivery", "").strip()
    sig256 = hdrs.get("x-hub-signature-256")
    env = os.environ if environ is None else environ

    if not DELIVERY_ID_RE.fullmatch(delivery):
        return 400, {"ok": False, "error": "invalid_delivery_id"}

    # Verify HMAC-SHA256 BEFORE unhandled-event responses or config checks (OA-NB1).
    try:
        verify_webhook_signature(raw_body, sig256, env.get("GITHUB_WEBHOOK_SECRET", ""))
    except AuthorityError as exc:
        return exc.status_code, {"ok": False, "error": exc.error_code}

    if event not in ALLOWED_EVENTS:
        return 202, {"ok": True, "ignored": True, "reason": "unhandled_event"}

    try:
        cfg = load_config_from_env(env)
    except AuthorityError as exc:
        return exc.status_code, {"ok": False, "error": exc.error_code}

    try:
        payload = json.loads(bytes(raw_body).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 400, {"ok": False, "error": "malformed_json"}

    try:
        pr_hint, head_sha = _extract_candidate_from_webhook(event, payload)
    except AuthorityError as exc:
        return exc.status_code, {"ok": False, "error": exc.error_code}

    if head_sha is None:
        return 202, {"ok": True, "ignored": True, "reason": "non_eligible_event_payload"}

    # Durable replay & global fence checks BEFORE minting any GitHub App token.
    try:
        if not fence_store.check_and_record_delivery(delivery):
            return 409, {"ok": False, "error": "duplicate_delivery"}
        existing_fence = fence_store.get_fence()
        if existing_fence is not None:
            return 423, {"ok": False, "error": "coordinator_fenced", "fence_state": existing_fence.get("state", "uncertain")}
        lock_owner = f"{delivery}:{int(time.time() if now is None else now)}"
        if not fence_store.acquire_lock(lock_owner):
            return 409, {"ok": False, "error": "concurrent_merge_locked"}
    except FenceStoreError:
        return 503, {"ok": False, "error": "fence_store_unavailable"}

    try:
        factory = client_factory or (lambda tok: mc.GitHubHttpsClient(token=tok))
        provider = mtl.GitHubAppMergeTokenProvider(
            app_id=cfg["merge_app_id"],
            installation_id=cfg["merge_installation_id"],
            pem_bytes=cfg["pem_bytes"],
            reviewer_app_id=cfg["reviewer_app_id"],
            client_factory=factory,
        )

        # Phase 1: strictly read-only token; resolve & independently re-verify live PR + workflow provenance.
        read_rev = {}
        try:
            with provider.read_client(now=now, revocation_state=read_rev) as read_client:
                pr_number = pr_hint if pr_hint is not None else _resolve_pr_number_for_sha(read_client, head_sha)
                verified = mc.verify_merge_candidate(
                    read_client,
                    pr_number=pr_number,
                    head_sha=head_sha,
                    reviewer_bot_id=cfg["reviewer_bot_id"],
                    reviewer_bot_login=cfg["reviewer_bot_login"],
                    approved_workflow_sha256=cfg["approved_workflow_sha256"],
                )
        except AuthorityError as exc:
            return exc.status_code, {"ok": False, "error": exc.error_code}
        except BaseException as exc:
            if (read_rev.get("minted") and not read_rev.get("scope_verified")
                    and read_rev.get("revoked") is not True):
                try:
                    fence_store.set_fence({
                        "state": "uncertain", "head_sha": head_sha,
                        "error_class": "unverified_read_token_revocation_failed",
                        "delivery_id": delivery,
                    })
                except FenceStoreError:
                    pass
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                return 503, {"ok": False, "error": "unverified_read_token_revocation_failed"}
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            safe_msg, _ = mc._sanitize_diagnostic_text(str(exc))
            return 422, {"ok": False, "error": "verification_refused", "message": safe_msg}

        if read_rev.get("revoked") is not True:
            return 503, {"ok": False, "error": "read_token_revocation_unconfirmed"}

        attempt_key = f"{verified['pr_number']}:{verified['head_sha']}:{verified['dev_sha']}"
        try:
            prior_state = fence_store.get_attempt_state(attempt_key)
        except FenceStoreError:
            return 503, {"ok": False, "error": "fence_store_unavailable"}
        if prior_state in ("merging", "uncertain"):
            return 423, {"ok": False, "error": "attempt_fenced", "prior_state": prior_state}
        if prior_state in ("merged", "merge-error"):
            return 409, {"ok": False, "error": "duplicate_attempt", "prior_state": prior_state}
        if prior_state not in (None, "dry-run-eligible", "reconciled"):
            return 503, {"ok": False, "error": "invalid_attempt_state"}

        # Default strictly to dry-run unless EA_ALLOW_LIVE_MERGE == "1".
        if not cfg["allow_live_merge"]:
            return 200, {
                "ok": True,
                "mode": "dry-run",
                "state": "dry-run-eligible",
                "pr_number": verified["pr_number"],
                "head_sha": verified["head_sha"],
                "dev_sha": verified["dev_sha"],
                "read_token_revoked": True,
                "write_token_minted": False,
            }

        # OA-B1 / OA-NB9 crash-safe atomic global fence: persist durable global 'merging' fence
        # via SET ... NX BEFORE minting any Phase 2 write token so SIGKILL / maxDuration timeout
        # mid-PUT or mid-revocation leaves all future invocations globally fenced, and an active
        # 'uncertain'/'merging' fence can never be overwritten.
        try:
            if not fence_store.set_fence_if_absent({
                "state": "merging",
                "owner": lock_owner,
                "pr_number": verified["pr_number"],
                "head_sha": verified["head_sha"],
                "dev_sha": verified["dev_sha"],
                "delivery_id": delivery,
            }):
                existing_now = fence_store.get_fence()
                fence_state = existing_now.get("state", "uncertain") if isinstance(existing_now, dict) else "uncertain"
                return 423, {"ok": False, "error": "coordinator_fenced", "fence_state": fence_state}
        except FenceStoreError:
            return 503, {"ok": False, "error": "fence_store_unavailable"}

        # Phase 2: narrowest write scope (`contents:write` + `pull_requests:read` + `metadata:read`;
        # see `U9-TOKEN-LIFECYCLE.md` & disposable-sandbox proof in `stage1a_live_proof_evidence.md`).
        write_rev = {}
        put_attempted = False
        entered_write = False
        landed_sha = None
        merge_http_code = None
        phase2_err = None
        store_err_pre_put = False
        try:
            with provider.write_client(now=now, revocation_state=write_rev) as write_client:
                entered_write = True
                dev_final = mc._expect_dict(write_client.get_json(f"repos/{REPO}/git/ref/heads/dev"), "final dev ref")
                if mc._expect_dict(dev_final.get("object"), "final dev obj").get("sha") != verified["dev_sha"]:
                    raise mc.MergeRefusedError("Live dev branch advanced before PUT /merge")
                pr_final = mc._expect_dict(write_client.get_json(f"repos/{REPO}/pulls/{verified['pr_number']}"), "final PR")
                base_f = mc._expect_dict(pr_final.get("base"), "final pr base")
                head_f = mc._expect_dict(pr_final.get("head"), "final pr head")
                if (not mc._is_positive_int(pr_final.get("number")) or pr_final.get("number") != verified["pr_number"]
                        or pr_final.get("state") != "open"
                        or pr_final.get("draft") is not False or pr_final.get("mergeable") is not True
                        or pr_final.get("mergeable_state") != "clean"
                        or mc._expect_dict(pr_final.get("user"), "final pr user").get("id") != OWNER_ID
                        or base_f.get("ref") != "dev" or base_f.get("sha") != verified["dev_sha"]
                        or mc._expect_dict(base_f.get("repo"), "final base repo").get("id") != REPO_ID
                        or head_f.get("sha") != verified["head_sha"]
                        or mc._expect_dict(head_f.get("repo"), "final head repo").get("id") != REPO_ID
                        or pr_final.get("merge_commit_sha") != verified["merge_commit_sha"]):
                    raise mc.MergeRefusedError("PR changed target, draft, state, head, or merge_commit_sha before PUT /merge")
                try:
                    fence_store.record_attempt(attempt_key, {
                        "state": "merging", "pr_number": verified["pr_number"],
                        "head_sha": verified["head_sha"], "dev_sha": verified["dev_sha"],
                        "delivery_id": delivery,
                    })
                except FenceStoreError:
                    store_err_pre_put = True
                    raise
                put_attempted = True
                code, hdrs_m, body_m = write_client.request(
                    "PUT",
                    f"repos/{REPO}/pulls/{verified['pr_number']}/merge",
                    body={"sha": verified["head_sha"], "merge_method": "merge"},
                )
                merge_http_code = code
                if code == 200 and isinstance(body_m, dict) and body_m.get("merged") is True:
                    sha_out = body_m.get("sha")
                    if isinstance(sha_out, str) and mc.HEX40.fullmatch(sha_out):
                        landed_sha = sha_out
                    else:
                        phase2_err = "malformed_200_merge_response"
                else:
                    err_info = mc._normalize_merge_error_payload(
                        hdrs_m, body_m, secret_token=getattr(write_client, "_token", None),
                    )
                    err_cls, _ = mc._classify_uncertain_merge_error(code, err_info)
                    phase2_err = err_cls
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                # Global 'merging' fence is already persisted; re-raise interrupt cleanly.
                raise
            phase2_err = "fence_store_unavailable" if isinstance(exc, FenceStoreError) else "phase2_exception"

        revoked_ok = (write_rev.get("revoked") is True)
        token_issued = bool(write_rev.get("minted")) or ("revoked" in write_rev) or entered_write

        if landed_sha is not None and phase2_err is None and revoked_ok:
            try:
                fence_store.record_attempt(attempt_key, {
                    "state": "merged", "merged_sha": landed_sha,
                    "pr_number": verified["pr_number"], "head_sha": verified["head_sha"],
                    "dev_sha": verified["dev_sha"], "write_token_revoked": True,
                })
                cleared = fence_store.clear_fence(lock_owner)
                if not cleared:
                    raise FenceStoreError("Global merging fence owner mismatch on clear")
            except FenceStoreError:
                # Leave global fence set so operator reconciles durable attempt record!
                return 503, {
                    "ok": False, "state": "uncertain",
                    "error": "post_merge_fence_store_failed",
                    "merged_sha": landed_sha, "write_token_revoked": True,
                }
            return 200, {
                "ok": True, "mode": "execute", "state": "merged",
                "pr_number": verified["pr_number"], "merged_sha": landed_sha,
                "read_token_revoked": True, "write_token_revoked": True,
            }

        # Clean pre-PUT abort with confirmed token revocation (or no token minted): clear global merging fence.
        if not put_attempted and (not token_issued or revoked_ok):
            try:
                if not fence_store.clear_fence(lock_owner):
                    return 503, {"ok": False, "state": "uncertain", "error": "fence_clear_failed"}
            except FenceStoreError:
                return 503, {"ok": False, "state": "uncertain", "error": "fence_store_unavailable"}
            if store_err_pre_put:
                return 503, {"ok": False, "error": "fence_store_unavailable", "write_token_revoked": revoked_ok}
            return 409, {"ok": False, "error": "pre_put_aborted", "write_token_revoked": revoked_ok}

        # Any PUT failure/ambiguity or failed write-token revocation upgrades the already-present
        # global 'merging' fence to durable 'uncertain' (if set_fence fails, 'merging' STILL fences!).
        fence_rec = {
            "state": "uncertain",
            "pr_number": verified["pr_number"],
            "head_sha": verified["head_sha"],
            "dev_sha": verified["dev_sha"],
            "merged_sha": landed_sha,
            "merge_http_status": merge_http_code,
            "error_class": "write_token_revocation_failed" if not revoked_ok else (phase2_err or "ambiguous_merge_outcome"),
            "write_token_revoked": revoked_ok,
            "delivery_id": delivery,
        }
        try:
            fence_store.set_fence(fence_rec)
            fence_store.record_attempt(attempt_key, fence_rec)
        except FenceStoreError:
            pass
        return 503, {
            "ok": False, "state": "uncertain",
            "error": fence_rec["error_class"],
            "merged_sha": landed_sha,
            "write_token_revoked": revoked_ok,
        }
    finally:
        try:
            fence_store.release_lock(lock_owner)
        except FenceStoreError:
            pass
