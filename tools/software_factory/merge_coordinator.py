"""Single serialized dev-only merge coordinator and trusted-workflow gate.

Enforces AGENTS.md branch rules, merge-time freshness, and trusted workflow
execution provenance:
- Only PRs targeting `dev` are eligible; agents never merge into `main`.
  Pre-PUT rereads of live `dev` and `pulls/{n}` narrow—but do NOT eliminate—
  the TOCTOU race before `PUT /pulls/{n}/merge` (which atomically guards only
  head `sha`, not `base.ref`, `base.sha`, or host-local `STOP`). Atomic
  protection against landing on `main` or a changed base remains UNRESOLVED
  until a verified platform permission or branch gate blocks the merge actor
  on `main` and on stale bases.
- A host kill-switch file (`STOP`) halts merge work before any API call, under
  the host lock, before the final rereads, and again immediately before
  recording `merging` and dispatching `PUT /merge` (cannot recall an already
  dispatched HTTP `PUT`).
- A private host lock (`0700` dir, `flock`) serializes cooperating coordinators.
- Every candidate is re-verified live at merge time: repo identity, open
  non-draft clean PR, exact head SHA, live `dev` base, strictly ahead compare,
  exact `[dev, head]` test-merge parents, exact immutable `.github/workflows/offline.yml`
  bytes at `dev`, `head`, and `merge_commit_sha` (cross-checked against Git blob
  SHA-1 and optional frozen `--trusted-snapshot` / `--approved-workflow-sha256`),
  end-to-end provenance of all 5 required checks (`check-runs` -> `actions/jobs`
  -> single `actions/runs` on `.github/workflows/offline.yml`, 5 distinct
  ephemeral local-CI runners, zero shadow-workflow collisions, optional local
  controller receipts), `agent-review=success` status from the mandatory pinned
  Reviewer App bot identity (`reviewer_bot_id` + `reviewer_bot_login`), and
  immutable Git Tree workflow-change audit.
- Writes durable `fsync`-backed state (`merging` -> `merged`/`merge-error`/
  `uncertain`). Any `merging` or `uncertain` record fences all future runs
  until an operator reconciles it; duplicate `(pr, head, dev)` retries are
  refused. Defaults to read-only `--dry-run` unless `--execute` is passed.
"""
import argparse
import base64
import binascii
import contextlib
import fcntl
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import merge_token_lifecycle as mtl
except ImportError:  # pragma: no cover - package import fallback
    from . import merge_token_lifecycle as mtl

REPO = "tyree88/ephemeral-agents"
REPO_ID = 1499025359
OWNER_ID = 24638772
ACTIONS_APP_ID = 15368
API_BASE = "https://api.github.com"
STATUS_CONTEXT = "agent-review"
REQUIRED_WORKFLOW_PATH = ".github/workflows/offline.yml"
REQUIRED_WORKFLOW_NAME = "Offline authorization"
REQUIRED_CHECKS = (
    "acceptance",
    "rust-decisions",
    "rust-python-binding",
    "postgres",
    "playground",
)
DEFAULT_STATE = Path.home() / ".local/share/ea-merge-coordinator"
MAX_PR_FILES = 3000
MAX_PRIVATE_FILE_BYTES = 1024 * 1024
MAX_ERROR_BODY_BYTES = 16384
MAX_DIAGNOSTIC_TEXT = 200
MAX_ERROR_DETAILS = 5
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
BOT_LOGIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?\[bot\]$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9:._-]{1,128}$")
SECRET_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9_.-]{8,}"),
    re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{8,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\b(?:Bearer|Basic|token)\s+\S+", re.I),
    re.compile(r"[a-z][a-z0-9+.-]*://[^/\s@]+@", re.I),
    re.compile(r"\b(?:access_token|refresh_token|client_secret|authorization|password|secret|token)[\"']?\s*[:=]\s*\S+", re.I),
    re.compile(r"-----+(?:BEGIN|END) [A-Z0-9 ]*PRIVATE KEY-----+", re.I),
)
# Strict allowlist of canonical benign GitHub REST merge refusal messages.
# Every non-allowlisted, missing, malformed, 422, 403, or uncorroborated merge
# error fails closed to fencing `uncertain`.
BENIGN_MERGE_ERROR_PATTERNS = (
    (frozenset({405, 409}), "head_sha_mismatch",
     re.compile(r"^Head branch was modified\. Review and try the merge again\.$", re.I)),
    (frozenset({405, 409}), "base_branch_modified",
     re.compile(r"^Base branch was modified\. Review and try the merge again\.$", re.I)),
    (frozenset({405}), "pr_draft",
     re.compile(r"^Pull Request is still a draft$", re.I)),
    (frozenset({405, 409}), "merge_conflict",
     re.compile(r"^Pull Request is not mergeable$", re.I)),
)
RULESET_OR_UPDATE_ERROR_RE = re.compile(
    r"(?:base branch does not allow updates|repository rule violations|protected branch|"
    r"required status check|not allowed|approving review|code owner review|review required|"
    r"changes requested|approval|rule violation|cannot be merged due to)",
    re.I,
)
MERGE_IN_PROGRESS_RE = re.compile(r"\bmerge already in progress\b", re.I)
VALID_STATES = frozenset({
    "dry-run-eligible",
    "merging",
    "merged",
    "merge-error",
    "uncertain",
    "reconciled",
})
WORKFLOW_NON_WEAKENED_RE = re.compile(
    r"\bno\s+checks?\s+(?:were\s+|became\s+)?weaken(?:ed|s|er)\b", re.I,
)
BLOCKED_COMMENT_PATTERNS = (
    re.compile(r"\bblocked\s+for\s+merge\b", re.I),
    re.compile(r"\bverdict\b[^\n]{0,40}\bblocked\b", re.I),
    re.compile(r"\bagent-review\b.*?\bnot\s+set\b", re.I | re.S),
    re.compile(r"\bdo\s+not\s+merge\b", re.I),
    re.compile(r"\bchanges\s+requested\b", re.I),
    re.compile(r"\bnot\s+ready\s+to\s+merge\b", re.I),
)


class MergeRefusedError(RuntimeError):
    """Fail-closed merge coordinator refusal; must never carry raw credentials."""


def _is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _validate_reviewer_identity(reviewer_bot_id, reviewer_bot_login):
    """Unconditionally require a complete, valid trusted Reviewer App bot identity."""
    if reviewer_bot_id is None or reviewer_bot_login is None:
        raise MergeRefusedError(
            "Both reviewer_bot_id and reviewer_bot_login are required; refusing unpinned or partial reviewer identity"
        )
    if not _is_positive_int(reviewer_bot_id) or reviewer_bot_id == OWNER_ID:
        raise MergeRefusedError("Configured reviewer_bot_id must be a positive non-owner integer")
    if not isinstance(reviewer_bot_login, str) or not BOT_LOGIN_RE.fullmatch(reviewer_bot_login):
        raise MergeRefusedError("Configured reviewer_bot_login must be a valid GitHub App [bot] login")


def _expect_dict(value, label):
    if not isinstance(value, dict):
        raise MergeRefusedError(f"Expected JSON object for {label}")
    return value


def _is_workflow_path(path):
    return isinstance(path, str) and (path == ".github/workflows" or path.startswith(".github/workflows/"))


def _contains_secret(text, *, secret_token=None):
    if not isinstance(text, str):
        return False
    if secret_token and secret_token in text:
        return True
    return any(p.search(text) for p in SECRET_PATTERNS)


def _sanitize_diagnostic_text(text, *, secret_token=None, max_len=MAX_DIAGNOSTIC_TEXT):
    """Return (sanitized_text_or_None, redacted_bool) with zero credential leakage."""
    if not isinstance(text, str):
        return None, False
    if _contains_secret(text, secret_token=secret_token):
        return "[REDACTED]", True
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()
    if _contains_secret(cleaned, secret_token=secret_token):
        return "[REDACTED]", True
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    return cleaned, False


def _extract_safe_request_id(headers, *, secret_token=None):
    if not headers:
        return None
    rid = None
    if hasattr(headers, "items"):
        for k, v in headers.items():
            if isinstance(k, str) and k.lower() == "x-github-request-id" and isinstance(v, str):
                rid = v.strip()
                break
    if not rid or not REQUEST_ID_RE.fullmatch(rid) or _contains_secret(rid, secret_token=secret_token):
        return None
    return rid


def _parse_http_error(exc, *, secret_token=None):
    """Read bounded HTTPError diagnostics, always closing exc and scrubbing credentials."""
    safe_headers = {}
    raw = None
    try:
        rid = _extract_safe_request_id(getattr(exc, "headers", None), secret_token=secret_token)
        if rid:
            safe_headers["x-github-request-id"] = rid
        raw = exc.read(MAX_ERROR_BODY_BYTES + 1)
    except (OSError, http.client.HTTPException, ValueError):
        raw = None
    finally:
        try:
            exc.close()
        except (OSError, http.client.HTTPException):
            pass

    if not raw or len(raw) > MAX_ERROR_BODY_BYTES:
        return safe_headers, None
    try:
        decoded = raw.decode("utf-8")
        obj = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return safe_headers, None
    if not isinstance(obj, dict):
        return safe_headers, None

    body_has_secret = _contains_secret(decoded, secret_token=secret_token)
    raw_msg = obj.get("message")
    if not isinstance(raw_msg, str):
        return safe_headers, ({"message": "[REDACTED]", "redacted": True, "has_errors": False} if body_has_secret else None)

    msg, msg_redacted = _sanitize_diagnostic_text(raw_msg, secret_token=secret_token)
    redacted = body_has_secret or msg_redacted
    if redacted:
        msg = "[REDACTED]"

    raw_errors = obj.get("errors")
    has_errors = False
    error_details = []
    if raw_errors is not None:
        if not isinstance(raw_errors, list):
            has_errors = True
        elif len(raw_errors) > 0:
            has_errors = True
            for item in raw_errors[:MAX_ERROR_DETAILS]:
                if isinstance(item, str):
                    s, r = _sanitize_diagnostic_text(item, secret_token=secret_token, max_len=120)
                elif isinstance(item, dict):
                    part = item.get("message") if isinstance(item.get("message"), str) else item.get("code")
                    s, r = _sanitize_diagnostic_text(part if isinstance(part, str) else "structured_error",
                                                     secret_token=secret_token, max_len=120)
                else:
                    s, r = "non_string_error_item", False
                if r or body_has_secret:
                    redacted = True
                    error_details.append("[REDACTED]")
                elif s:
                    error_details.append(s)

    parsed = {"message": msg, "redacted": redacted, "has_errors": has_errors}
    if error_details:
        parsed["error_details"] = error_details
    return safe_headers, parsed


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MergeRefusedError(f"GitHub API redirect (HTTP {code}) refused")


SYSTEM_CA_FALLBACKS = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt")


def _build_tls_context(*, ca_fallbacks=SYSTEM_CA_FALLBACKS):
    """Build a strict TLS context; fall back to OS CA bundle when Python's default cafile is missing."""
    paths = ssl.get_default_verify_paths()
    if (paths.cafile and os.path.isfile(paths.cafile)) or (paths.capath and os.path.isdir(paths.capath)):
        ctx = ssl.create_default_context()
    else:
        chosen = next((p for p in ca_fallbacks if os.path.isfile(p)), None)
        ctx = ssl.create_default_context(cafile=chosen) if chosen else ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


class GitHubHttpsClient:
    """Minimal pinned-origin HTTPS client: no proxies, no redirects, no token logs."""

    def __init__(self, *, token, api_base=API_BASE, timeout=30, opener=None):
        if not isinstance(token, str) or not token.strip():
            raise MergeRefusedError("Bearer token is required for HTTPS GitHub client")
        if len(token) > mtl.MAX_TOKEN_CHARS:
            raise MergeRefusedError("Bearer token exceeds maximum allowed length")
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) >= 0x7f for ch in token):
            raise MergeRefusedError("Bearer token must not contain whitespace, control, or non-ASCII characters")
        parsed = urllib.parse.urlsplit(api_base.rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc:
            raise MergeRefusedError("API base must be an https:// origin")
        self._token = token
        self.api_base = f"https://{parsed.netloc}{parsed.path}".rstrip("/")
        self._netloc = parsed.netloc
        self.timeout = timeout
        self._opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirectHandler(),
            urllib.request.HTTPSHandler(context=_build_tls_context()),
        )

    def _resolve_url(self, path):
        if path.startswith(("http://", "https://")):
            parsed = urllib.parse.urlsplit(path)
            if parsed.scheme != "https" or parsed.netloc != self._netloc:
                raise MergeRefusedError("Refused request to unapproved URL origin")
            return path
        url = f"{self.api_base}/{path.lstrip('/')}"
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != self._netloc:
            raise MergeRefusedError("Refused request to unapproved URL origin")
        return url

    def request(self, method, path, *, body=None):
        url = self._resolve_url(path)
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ea-merge-coordinator/1",
        }
        data = None
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read()
                parsed = json.loads(raw.decode("utf-8")) if raw else None
                return resp.status, dict(resp.headers.items()), parsed
        except MergeRefusedError:
            raise
        except urllib.error.HTTPError as exc:
            code = exc.code
            safe_headers, safe_error = _parse_http_error(exc, secret_token=self._token)
            return code, safe_headers, safe_error
        except (urllib.error.URLError, http.client.HTTPException, OSError, json.JSONDecodeError, UnicodeDecodeError):
            raise MergeRefusedError(f"GitHub API {method} request failed") from None

    def get_json(self, path):
        code, _, data = self.request("GET", path)
        if code != 200:
            raise MergeRefusedError(f"GitHub API GET failed with HTTP {code}")
        return data

    def get_pages(self, path, *, items_key=None):
        items = []
        next_url = path
        for _ in range(50):
            code, headers, page = self.request("GET", next_url)
            if code != 200:
                raise MergeRefusedError(f"GitHub API paginated GET failed with HTTP {code}")
            if items_key is not None:
                chunk = _expect_dict(page, f"page.{items_key}").get(items_key)
            else:
                chunk = page
            if not isinstance(chunk, list):
                raise MergeRefusedError("Expected list payload from paginated GitHub API")
            items.extend(chunk)
            link = headers.get("Link") or headers.get("link") or ""
            match = re.search(r'<([^>]+)>;\s*rel="next"', link)
            if not match:
                return items
            next_url = match.group(1)
            if not next_url.startswith(self.api_base + "/"):
                raise MergeRefusedError("Unexpected pagination host")
        raise MergeRefusedError("Exceeded pagination page bound")


class ReadOnlyGhClient:
    """Read-only `gh api` transport for `--dry-run` verification; refuses all writes."""

    def __init__(self, *, gh_bin=None):
        self._gh_bin = gh_bin or shutil.which("gh")

    def _require_gh(self):
        if not self._gh_bin:
            raise MergeRefusedError("gh CLI binary not found for read-only dry-run")
        return self._gh_bin

    def request(self, method, path, *, body=None):
        if method != "GET":
            raise MergeRefusedError("ReadOnlyGhClient refuses non-GET methods")
        gh_bin = self._require_gh()
        try:
            out = subprocess.check_output(
                [gh_bin, "api", "--method", "GET", "--", path.lstrip("/")],
                stderr=subprocess.DEVNULL, timeout=30,
            )
            return 200, {}, json.loads(out.decode("utf-8"))
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError, UnicodeDecodeError):
            raise MergeRefusedError("Read-only gh api lookup failed") from None

    def get_json(self, path):
        _, _, data = self.request("GET", path)
        return data

    def get_pages(self, path, *, items_key=None):
        gh_bin = self._require_gh()
        try:
            out = subprocess.check_output(
                [gh_bin, "api", "--method", "GET", "--paginate", "--slurp", "--", path.lstrip("/")],
                stderr=subprocess.DEVNULL, timeout=60,
            )
            pages = json.loads(out.decode("utf-8"))
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError, UnicodeDecodeError):
            raise MergeRefusedError("Read-only gh api paginated lookup failed") from None
        if not isinstance(pages, list):
            raise MergeRefusedError("Expected JSON array of pages from gh api --slurp")
        items = []
        for page in pages:
            chunk = _expect_dict(page, f"page.{items_key}").get(items_key) if items_key else page
            if not isinstance(chunk, list):
                raise MergeRefusedError("Expected list payload from gh api paginated response")
            items.extend(chunk)
        return items


def _validate_timestamp(now):
    ts = time.time() if now is None else now
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        raise MergeRefusedError("Trusted clock timestamp is invalid")
    try:
        finite = math.isfinite(ts)
    except OverflowError:
        finite = False
    if not finite or ts < 0 or ts > 2**53:
        raise MergeRefusedError("Trusted clock timestamp is out of bounds")
    return int(ts)


def _write_all(fd, data):
    view = memoryview(data)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise MergeRefusedError("Short write to coordinator state log")
        written += n


def _check_kill_switch(state_dir, kill_switch=None, *, dir_fd=None):
    if dir_fd is not None:
        try:
            os.lstat("STOP", dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        except OSError:
            raise MergeRefusedError("Unable to verify kill-switch absence; failing closed") from None
        else:
            raise MergeRefusedError("Merge coordinator halted by kill switch: STOP")
        targets = [Path(kill_switch)] if kill_switch is not None else []
    else:
        targets = [Path(state_dir) / "STOP"]
        if kill_switch is not None:
            targets.append(Path(kill_switch))
    for target in targets:
        try:
            os.lstat(target)
        except FileNotFoundError:
            continue
        except OSError:
            raise MergeRefusedError("Unable to verify kill-switch absence; failing closed") from None
        raise MergeRefusedError(f"Merge coordinator halted by kill switch: {target.name}")


def _open_private_dir_fd(state_dir):
    state_path = Path(state_dir)
    if not state_path.is_absolute() or ".." in state_path.parts:
        raise MergeRefusedError("Coordinator state directory must be a canonical absolute path")
    if any(p.is_symlink() for p in (state_path, *state_path.parents)):
        raise MergeRefusedError("Coordinator state directory and ancestors must not be symlinks")
    if not state_path.exists():
        try:
            state_path.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(state_path, 0o700)
        except OSError:
            raise MergeRefusedError("Unable to create private coordinator state directory") from None
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise MergeRefusedError("Platform lacks required O_NOFOLLOW/O_DIRECTORY support")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        dir_fd = os.open(state_path, flags)
    except OSError:
        raise MergeRefusedError("Unable to open coordinator state directory safely") from None
    try:
        info = os.fstat(dir_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
            raise MergeRefusedError("Coordinator state directory must be private (0700) and owned by this user")
    except BaseException:
        os.close(dir_fd)
        raise
    return dir_fd


@contextlib.contextmanager
def _coordinator_lock(state_dir):
    dir_fd = _open_private_dir_fd(state_dir)
    lock_fd = None
    try:
        flags = (
            os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
            | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        )
        try:
            lock_fd = os.open("lock", flags, 0o600, dir_fd=dir_fd)
        except OSError:
            raise MergeRefusedError("Unable to open coordinator lock safely") from None
        info = os.fstat(lock_fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or (info.st_mode & 0o077)):
            raise MergeRefusedError("Coordinator lock must be a single-link private regular file")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MergeRefusedError("Another merge coordinator already holds the host lock") from None
        yield dir_fd
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(dir_fd)


def _load_records_locked(dir_fd):
    flags = (
        os.O_RDONLY | os.O_NOFOLLOW
        | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open("merges.jsonl", flags, dir_fd=dir_fd)
    except FileNotFoundError:
        return []
    except OSError:
        raise MergeRefusedError("Unable to read coordinator state log safely") from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or (info.st_mode & 0o077)):
            raise MergeRefusedError("Coordinator state log must be a single-link private (0600) regular file")
        fh = os.fdopen(fd, "r", encoding="utf-8")
        fd = None
        try:
            with fh:
                raw = fh.read()
        except (OSError, UnicodeDecodeError):
            raise MergeRefusedError("Unable to decode coordinator state log safely") from None
    finally:
        if fd is not None:
            os.close(fd)
    records = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            raise MergeRefusedError("Corrupted coordinator state log; reconcile before continuing") from None
        if not isinstance(row, dict):
            raise MergeRefusedError("Malformed coordinator state record")
        records.append(row)
    return records


def _append_record_locked(dir_fd, entry):
    flags = (
        os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
        | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open("merges.jsonl", flags, 0o600, dir_fd=dir_fd)
    except OSError:
        raise MergeRefusedError("Unable to open coordinator state log safely") from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or (info.st_mode & 0o077)):
            raise MergeRefusedError("Coordinator state log must be a single-link private (0600) regular file")
        _write_all(fd, (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _check_prior_records(records, *, pr_number=None, head_sha=None, dev_sha=None):
    # Track latest validated state per (pr, head, dev) attempt key; unknown states fail closed.
    latest_by_key = {}
    for row in records:
        state = row.get("state")
        row_pr = row.get("pr_number")
        row_head = row.get("head_sha")
        row_dev = row.get("dev_sha")
        if (state not in VALID_STATES
                or not _is_positive_int(row_pr)
                or not isinstance(row_head, str) or not HEX40.fullmatch(row_head)
                or not isinstance(row_dev, str) or not HEX40.fullmatch(row_dev)):
            raise MergeRefusedError("Invalid or unknown state record in coordinator log; reconcile before continuing")
        latest_by_key[(row_pr, row_head, row_dev)] = state
    for key, state in latest_by_key.items():
        if state in ("merging", "uncertain"):
            raise MergeRefusedError(f"Unreconciled {state} merge record blocks coordinator: {key}")
    if pr_number is not None and head_sha is not None and dev_sha is not None:
        prior = latest_by_key.get((pr_number, head_sha, dev_sha))
        if prior in ("merged", "merge-error"):
            raise MergeRefusedError(f"Refusing duplicate or blind retry for prior {prior} attempt")


def _workflow_tree_entries(client, commit_sha):
    tree = _expect_dict(
        client.get_json(f"repos/{REPO}/git/trees/{commit_sha}?recursive=1"),
        f"git tree {commit_sha}",
    )
    if tree.get("truncated") is not False:
        raise MergeRefusedError("Git tree response was truncated; cannot verify workflow changes")
    entries = tree.get("tree")
    if not isinstance(entries, list):
        raise MergeRefusedError("Git tree entries missing")
    result = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") == "tree":
            continue
        path = entry.get("path")
        if _is_workflow_path(path):
            result[path] = (entry.get("mode"), entry.get("type"), entry.get("sha"))
    return result


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _git_blob_sha1(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()


def _read_private_regular_bytes(path, *, dir_fd=None, exact_mode=None, max_mode_mask=0o077):
    flags = (
        os.O_RDONLY | os.O_NOFOLLOW
        | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open(path, flags, dir_fd=dir_fd)
    except OSError:
        raise MergeRefusedError(f"Unable to open private file safely: {Path(path).name}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise MergeRefusedError("Private file must be a single-link regular file owned by this user")
        if info.st_size > MAX_PRIVATE_FILE_BYTES:
            raise MergeRefusedError("Private file exceeds size bound")
        if exact_mode is not None:
            if stat.S_IMODE(info.st_mode) != exact_mode:
                raise MergeRefusedError(f"Snapshot file must have exact mode {oct(exact_mode)}")
        elif info.st_mode & max_mode_mask:
            raise MergeRefusedError("Private file permissions are too permissive")
        fh = os.fdopen(fd, "rb")
        fd = None
        try:
            with fh:
                raw = fh.read(MAX_PRIVATE_FILE_BYTES + 1)
                if len(raw) > MAX_PRIVATE_FILE_BYTES:
                    raise MergeRefusedError("Private file exceeds size bound")
                return raw
        except OSError:
            raise MergeRefusedError("Unable to read private file safely") from None
    finally:
        if fd is not None:
            os.close(fd)


def _open_strict_0500_dir(name, *, dir_fd=None):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError:
        raise MergeRefusedError("Unable to open trusted snapshot directory safely") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o500:
            raise MergeRefusedError("Trusted snapshot directories must be 0500 owned by this user")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _load_trusted_snapshot_offline_sha256(snapshot_dir):
    """Verify frozen snapshot root, MANIFEST.json, and offline.yml via dir_fd; return exact SHA-256."""
    root = Path(snapshot_dir)
    if not root.is_absolute() or ".." in root.parts:
        raise MergeRefusedError("Trusted snapshot path must be a canonical absolute path")
    if any(p.is_symlink() for p in (root, *root.parents)):
        raise MergeRefusedError("Trusted snapshot path and ancestors must not be symlinks")
    root_fd = _open_strict_0500_dir(root)
    gh_fd = wf_fd = None
    try:
        raw_manifest = _read_private_regular_bytes("MANIFEST.json", dir_fd=root_fd, exact_mode=0o400)
        try:
            manifest = json.loads(raw_manifest.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise MergeRefusedError("Corrupted MANIFEST.json in trusted snapshot") from None
        if (not isinstance(manifest, dict)
                or manifest.get("repo") != REPO
                or type(manifest.get("repo_id")) is not int
                or manifest.get("repo_id") != REPO_ID
                or not isinstance(manifest.get("commit_sha"), str)
                or not HEX40.fullmatch(manifest["commit_sha"])
                or not isinstance(manifest.get("files"), dict)):
            raise MergeRefusedError("Invalid MANIFEST.json in trusted snapshot")
        expected_sha256 = manifest["files"].get(REQUIRED_WORKFLOW_PATH)
        if not isinstance(expected_sha256, str) or not HEX64.fullmatch(expected_sha256):
            raise MergeRefusedError("Trusted snapshot MANIFEST.json missing offline.yml SHA-256")
        gh_fd = _open_strict_0500_dir(".github", dir_fd=root_fd)
        wf_fd = _open_strict_0500_dir("workflows", dir_fd=gh_fd)
        wf_bytes = _read_private_regular_bytes("offline.yml", dir_fd=wf_fd, exact_mode=0o400)
        if _sha256_bytes(wf_bytes) != expected_sha256:
            raise MergeRefusedError("Trusted snapshot offline.yml SHA-256 does not match MANIFEST.json")
        return expected_sha256
    finally:
        for fd in (wf_fd, gh_fd, root_fd):
            if fd is not None:
                os.close(fd)


def _fetch_workflow_blob_sha256(client, commit_sha, tree_entries, path=REQUIRED_WORKFLOW_PATH):
    """Fetch exact immutable workflow file bytes at commit_sha and verify Git Tree blob SHA-1."""
    entry = tree_entries.get(path)
    if not isinstance(entry, tuple) or len(entry) != 3:
        raise MergeRefusedError(f"Required workflow {path} is missing at {commit_sha}")
    mode, obj_type, blob_sha = entry
    if obj_type != "blob" or mode not in ("100644", "100755") or not isinstance(blob_sha, str) or not HEX40.fullmatch(blob_sha):
        raise MergeRefusedError(f"Required workflow {path} is not a regular blob at {commit_sha}")
    resp = _expect_dict(
        client.get_json(f"repos/{REPO}/contents/{path}?ref={commit_sha}"),
        f"workflow contents {path}@{commit_sha}",
    )
    if (resp.get("type") != "file" or resp.get("path") != path
            or resp.get("sha") != blob_sha or resp.get("encoding") != "base64"
            or not isinstance(resp.get("content"), str)):
        raise MergeRefusedError(f"Workflow content payload for {path}@{commit_sha} failed verification")
    try:
        raw = base64.b64decode("".join(resp["content"].splitlines()), validate=True)
    except (binascii.Error, ValueError):
        raise MergeRefusedError(f"Invalid base64 encoding for {path}@{commit_sha}") from None
    if _git_blob_sha1(raw) != blob_sha:
        raise MergeRefusedError(f"Decoded bytes for {path}@{commit_sha} do not match Git blob SHA-1")
    return _sha256_bytes(raw)


def _verify_local_ci_receipts(local_ci_state, *, run_id, run_attempt, head_sha, verified_jobs):
    """Optional cross-check against local controller receipt JSON files via dir_fd (read-only)."""
    root = Path(local_ci_state)
    if not root.is_absolute() or ".." in root.parts or any(p.is_symlink() for p in (root, *root.parents)):
        raise MergeRefusedError("local_ci_state must be a canonical symlink-free absolute path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        dir_fd = os.open(root, flags)
    except OSError:
        raise MergeRefusedError("Unable to open local_ci_state directory safely") from None
    try:
        info = os.fstat(dir_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
            raise MergeRefusedError("local_ci_state must be a private (0700) directory owned by this user")
        for name, job in verified_jobs.items():
            raw = _read_private_regular_bytes(f"{run_id}-{run_attempt}-{job['id']}.json", dir_fd=dir_fd)
            try:
                rec = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise MergeRefusedError(f"Corrupted local CI receipt for {name}") from None
            if (not isinstance(rec, dict)
                    or rec.get("state") != "success"
                    or type(rec.get("run")) is not int or rec.get("run") != run_id
                    or type(rec.get("attempt")) is not int or rec.get("attempt") != run_attempt
                    or type(rec.get("job")) is not int or rec.get("job") != job["id"]
                    or rec.get("head") != head_sha
                    or rec.get("name") != name
                    or rec.get("vm") != job["runner_name"]
                    or type(rec.get("runner_id")) is not int or rec.get("runner_id") != job["runner_id"]):
                raise MergeRefusedError(f"Local CI receipt mismatch for required check {name!r}")
    finally:
        os.close(dir_fd)


def _verify_required_workflow_provenance(
    client, *, pr_number, pr, head_sha, dev_sha, merge_sha,
    dev_wf, head_wf, merge_wf, trusted_snapshot=None,
    approved_workflow_sha256=None, local_ci_state=None,
):
    """Fail closed unless all 5 required checks ran on one trusted offline.yml PR run & ephemeral runners."""
    if approved_workflow_sha256 is not None:
        if not isinstance(approved_workflow_sha256, str) or not HEX64.fullmatch(approved_workflow_sha256):
            raise MergeRefusedError("approved_workflow_sha256 must be a 64-char lowercase hex digest")

    # 1. Verify exact immutable offline.yml bytes at dev, PR head, and test-merge commit.
    dev_wf_hash = _fetch_workflow_blob_sha256(client, dev_sha, dev_wf)
    head_wf_hash = _fetch_workflow_blob_sha256(client, head_sha, head_wf)
    merge_wf_hash = _fetch_workflow_blob_sha256(client, merge_sha, merge_wf)
    if head_wf_hash != merge_wf_hash:
        raise MergeRefusedError("Test-merge offline.yml digest differs from PR head")

    snap_wf_hash = _load_trusted_snapshot_offline_sha256(trusted_snapshot) if trusted_snapshot is not None else None
    if snap_wf_hash is not None and (head_wf_hash != snap_wf_hash or merge_wf_hash != snap_wf_hash):
        raise MergeRefusedError("Executed offline.yml does not match frozen trusted snapshot")
    if approved_workflow_sha256 is not None and (head_wf_hash != approved_workflow_sha256 or merge_wf_hash != approved_workflow_sha256):
        raise MergeRefusedError("Executed offline.yml does not match approved_workflow_sha256")
    if head_wf_hash != dev_wf_hash or merge_wf_hash != dev_wf_hash:
        if snap_wf_hash is None and approved_workflow_sha256 is None:
            raise MergeRefusedError(
                "PR modified .github/workflows/offline.yml; explicit --trusted-snapshot or --approved-workflow-sha256 required"
            )

    # 2. Verify all 5 required GitHub Actions check runs and reject shadow-workflow context collisions.
    check_runs = client.get_pages(f"repos/{REPO}/commits/{head_sha}/check-runs?per_page=100", items_key="check_runs")
    latest_by_name = {}
    all_required_check_runs = []
    for run in check_runs:
        if not isinstance(run, dict):
            continue
        name = run.get("name")
        if name not in REQUIRED_CHECKS:
            continue
        all_required_check_runs.append(run)
        app = run.get("app") if isinstance(run.get("app"), dict) else {}
        if app.get("id") != ACTIONS_APP_ID or run.get("head_sha") != head_sha:
            continue
        rid = run.get("id")
        if _is_positive_int(rid):
            prev = latest_by_name.get(name)
            if prev is None or rid > prev["id"]:
                latest_by_name[name] = run

    suite_ids = set()
    for name in REQUIRED_CHECKS:
        run = latest_by_name.get(name)
        if not run or run.get("status") != "completed" or run.get("conclusion") != "success":
            raise MergeRefusedError(f"Required GitHub Actions check {name!r} has not passed on {head_sha}")
        suite = run.get("check_suite") if isinstance(run.get("check_suite"), dict) else {}
        sid = suite.get("id")
        if not _is_positive_int(sid):
            raise MergeRefusedError(f"Required check {name!r} missing valid check_suite.id")
        suite_ids.add(sid)
    if len(suite_ids) != 1:
        raise MergeRefusedError("Required checks did not come from a single workflow check_suite")
    trusted_suite_id = next(iter(suite_ids))

    # Any other workflow or non-Actions app emitting a required check name fails closed.
    for run in all_required_check_runs:
        app = run.get("app") if isinstance(run.get("app"), dict) else {}
        suite = run.get("check_suite") if isinstance(run.get("check_suite"), dict) else {}
        if app.get("id") != ACTIONS_APP_ID or suite.get("id") != trusted_suite_id:
            raise MergeRefusedError(
                f"Shadow or competing workflow/app emitted required check context {run.get('name')!r}"
            )

    # 3. Trace every check run to its authoritative Actions job & verify ephemeral runner binding.
    verified_jobs = {}
    run_keys = set()
    for name in REQUIRED_CHECKS:
        cid = latest_by_name[name]["id"]
        job = _expect_dict(client.get_json(f"repos/{REPO}/actions/jobs/{cid}"), f"actions job {name}")
        run_id = job.get("run_id")
        run_attempt = job.get("run_attempt")
        if (job.get("id") != cid or job.get("name") != name
                or job.get("head_sha") != head_sha
                or job.get("status") != "completed" or job.get("conclusion") != "success"
                or job.get("workflow_name") != REQUIRED_WORKFLOW_NAME
                or not _is_positive_int(run_id) or not _is_positive_int(run_attempt)):
            raise MergeRefusedError(f"Actions job provenance verification failed for {name!r}")
        expected_label = f"ea-dev-{run_id}-{run_attempt}-{name}"
        runner_name = job.get("runner_name")
        if (job.get("labels") != [expected_label]
                or not _is_positive_int(job.get("runner_id"))
                or not isinstance(runner_name, str)
                or not re.fullmatch(rf"ea-dev-{run_id}-{run_attempt}-[0-9a-f]{{8}}", runner_name)):
            raise MergeRefusedError(f"Required check {name!r} did not run on an ephemeral local-CI runner")
        run_keys.add((run_id, run_attempt))
        verified_jobs[name] = job
    if len(run_keys) != 1:
        raise MergeRefusedError("Required checks did not belong to a single offline.yml workflow run/attempt")
    if (len({j["runner_id"] for j in verified_jobs.values()}) != len(REQUIRED_CHECKS)
            or len({j["runner_name"] for j in verified_jobs.values()}) != len(REQUIRED_CHECKS)):
        raise MergeRefusedError("Required checks did not execute on distinct disposable runners")
    run_id, run_attempt = next(iter(run_keys))

    # 4. Verify the parent Actions workflow run executed .github/workflows/offline.yml on this PR & live dev base.
    wf_run = _expect_dict(client.get_json(f"repos/{REPO}/actions/runs/{run_id}"), "actions workflow run")
    head_branch = _expect_dict(pr.get("head"), "pr head").get("ref")
    prs = wf_run.get("pull_requests")
    assoc = prs[0] if isinstance(prs, list) and len(prs) == 1 and isinstance(prs[0], dict) else None
    assoc_base = _expect_dict(assoc.get("base"), "run assoc base") if assoc else {}
    assoc_head = _expect_dict(assoc.get("head"), "run assoc head") if assoc else {}
    if (wf_run.get("id") != run_id or wf_run.get("run_attempt") != run_attempt
            or wf_run.get("check_suite_id") != trusted_suite_id
            or wf_run.get("path") != REQUIRED_WORKFLOW_PATH
            or wf_run.get("event") != "pull_request"
            or wf_run.get("status") != "completed" or wf_run.get("conclusion") != "success"
            or wf_run.get("head_sha") != head_sha or wf_run.get("head_branch") != head_branch
            or _expect_dict(wf_run.get("repository"), "run repo").get("id") != REPO_ID
            or _expect_dict(wf_run.get("head_repository"), "run head_repo").get("id") != REPO_ID
            or _expect_dict(wf_run.get("actor"), "run actor").get("id") != OWNER_ID
            or _expect_dict(wf_run.get("triggering_actor"), "run triggering_actor").get("id") != OWNER_ID
            or assoc is None or assoc.get("number") != pr_number
            or assoc_base.get("ref") != "dev" or assoc_base.get("sha") != dev_sha
            or _expect_dict(assoc_base.get("repo"), "assoc base repo").get("id") != REPO_ID
            or assoc_head.get("ref") != head_branch or assoc_head.get("sha") != head_sha
            or _expect_dict(assoc_head.get("repo"), "assoc head repo").get("id") != REPO_ID):
        raise MergeRefusedError("Actions workflow run provenance did not match trusted offline.yml PR run")

    # 5. Cross-verify authoritative attempt jobs list has exact 5 required jobs (no duplicates/failures).
    attempt_jobs = client.get_pages(
        f"repos/{REPO}/actions/runs/{run_id}/attempts/{run_attempt}/jobs?per_page=100",
        items_key="jobs",
    )
    attempt_required = {}
    for aj in attempt_jobs:
        if not isinstance(aj, dict):
            continue
        aname = aj.get("name")
        if aname not in REQUIRED_CHECKS:
            continue
        if aname in attempt_required:
            raise MergeRefusedError(f"Duplicate required job {aname!r} in workflow run attempt")
        if aj.get("status") != "completed" or aj.get("conclusion") != "success":
            raise MergeRefusedError(f"Required job {aname!r} failed or incomplete in workflow run attempt")
        attempt_required[aname] = aj.get("id")
    if attempt_required != {name: verified_jobs[name]["id"] for name in REQUIRED_CHECKS}:
        raise MergeRefusedError("Authoritative workflow run attempt jobs did not match verified check runs")

    if local_ci_state is not None:
        _verify_local_ci_receipts(
            local_ci_state, run_id=run_id, run_attempt=run_attempt,
            head_sha=head_sha, verified_jobs=verified_jobs,
        )

    return {
        "workflow_run_id": run_id,
        "workflow_run_attempt": run_attempt,
        "offline_workflow_sha256": head_wf_hash,
        "required_checks": {name: verified_jobs[name]["id"] for name in REQUIRED_CHECKS},
    }


def verify_merge_candidate(client, *, pr_number, head_sha, reviewer_bot_id=None,
                           reviewer_bot_login=None, workflow_review_comment_id=None,
                           trusted_snapshot=None, approved_workflow_sha256=None,
                           local_ci_state=None):
    """Independently verify every merge-time precondition for a dev-targeting PR."""
    if not _is_positive_int(pr_number):
        raise MergeRefusedError("PR number must be a positive integer")
    if not isinstance(head_sha, str) or not HEX40.fullmatch(head_sha):
        raise MergeRefusedError("Expected head SHA must be a 40-char lowercase hex digest")
    _validate_reviewer_identity(reviewer_bot_id, reviewer_bot_login)

    repo = _expect_dict(client.get_json(f"repos/{REPO}"), "repository")
    if (repo.get("id") != REPO_ID or repo.get("private") is not True
            or _expect_dict(repo.get("owner"), "repo owner").get("id") != OWNER_ID):
        raise MergeRefusedError("Repository identity or visibility changed")

    pr = _expect_dict(client.get_json(f"repos/{REPO}/pulls/{pr_number}"), "pull request")
    base = _expect_dict(pr.get("base"), "pr base")
    head = _expect_dict(pr.get("head"), "pr head")
    if base.get("ref") != "dev":
        raise MergeRefusedError("Coordinator only merges into dev; main releases require maintainer merge")
    if (not _is_positive_int(pr.get("number")) or pr.get("number") != pr_number
            or pr.get("state") != "open" or pr.get("draft") is not False
            or pr.get("mergeable") is not True or pr.get("mergeable_state") != "clean"
            or _expect_dict(pr.get("user"), "pr user").get("id") != OWNER_ID
            or _expect_dict(base.get("repo"), "base repo").get("id") != REPO_ID
            or _expect_dict(head.get("repo"), "head repo").get("id") != REPO_ID
            or head.get("sha") != head_sha):
        raise MergeRefusedError("PR is not open, ready, clean, owner-authored, and matching head_sha")

    changed_files = pr.get("changed_files")
    if (not isinstance(changed_files, int) or isinstance(changed_files, bool)
            or changed_files < 0 or changed_files >= MAX_PR_FILES):
        raise MergeRefusedError("PR changed_files count missing or exceeds safe audit bound")

    dev_ref = _expect_dict(client.get_json(f"repos/{REPO}/git/ref/heads/dev"), "dev ref")
    dev_obj = _expect_dict(dev_ref.get("object"), "dev ref object")
    dev_sha = dev_obj.get("sha")
    if dev_obj.get("type") != "commit" or not isinstance(dev_sha, str) or not HEX40.fullmatch(dev_sha):
        raise MergeRefusedError("Invalid live dev ref")
    if base.get("sha") != dev_sha or head_sha == dev_sha:
        raise MergeRefusedError("PR base SHA is stale relative to live dev or has zero diff")

    comp = _expect_dict(client.get_json(f"repos/{REPO}/compare/{dev_sha}...{head_sha}"), "compare")
    if (comp.get("status") != "ahead"
            or _expect_dict(comp.get("base_commit"), "compare base").get("sha") != dev_sha
            or _expect_dict(comp.get("merge_base_commit"), "compare merge_base").get("sha") != dev_sha):
        raise MergeRefusedError("PR head is not strictly ahead of live dev")

    merge_sha = pr.get("merge_commit_sha")
    if not isinstance(merge_sha, str) or not HEX40.fullmatch(merge_sha):
        raise MergeRefusedError("PR missing valid merge_commit_sha")
    merge_commit = _expect_dict(client.get_json(f"repos/{REPO}/git/commits/{merge_sha}"), "merge commit")
    parents = [(p or {}).get("sha") for p in (merge_commit.get("parents") or []) if isinstance(p, dict)]
    if merge_commit.get("sha") != merge_sha or parents != [dev_sha, head_sha]:
        raise MergeRefusedError("PR test-merge commit parents do not match live dev and head")

    # Dual workflow-change audit: pulls/files (exact count + head/base/state recheck) and immutable Git Trees.
    files = client.get_pages(f"repos/{REPO}/pulls/{pr_number}/files?per_page=100")
    if len(files) != changed_files:
        raise MergeRefusedError("PR files listing count did not match PR changed_files")
    pr_after = _expect_dict(client.get_json(f"repos/{REPO}/pulls/{pr_number}"), "pull request recheck")
    base_after = _expect_dict(pr_after.get("base"), "pr recheck base")
    if (pr_after.get("state") != "open" or pr_after.get("draft") is not False
            or base_after.get("ref") != "dev" or base_after.get("sha") != dev_sha
            or _expect_dict(pr_after.get("head"), "pr recheck head").get("sha") != head_sha
            or pr_after.get("merge_commit_sha") != merge_sha):
        raise MergeRefusedError("PR state, base, or head moved during merge verification")

    dev_wf = _workflow_tree_entries(client, dev_sha)
    head_wf = _workflow_tree_entries(client, head_sha)
    merge_wf = _workflow_tree_entries(client, merge_sha)

    # Verify trusted workflow content & end-to-end check-run -> Actions job -> offline.yml run provenance.
    wf_provenance = _verify_required_workflow_provenance(
        client, pr_number=pr_number, pr=pr, head_sha=head_sha,
        dev_sha=dev_sha, merge_sha=merge_sha,
        dev_wf=dev_wf, head_wf=head_wf, merge_wf=merge_wf,
        trusted_snapshot=trusted_snapshot,
        approved_workflow_sha256=approved_workflow_sha256,
        local_ci_state=local_ci_state,
    )

    # Verify agent-review commit status on exact head_sha via /statuses (includes creator).
    statuses = client.get_pages(f"repos/{REPO}/commits/{head_sha}/statuses?per_page=100")
    review_status = None
    for status in statuses:
        if not isinstance(status, dict) or status.get("context") != STATUS_CONTEXT:
            continue
        sid = status.get("id")
        if not _is_positive_int(sid):
            continue
        if review_status is None or sid > review_status["id"]:
            review_status = status
    if (not review_status or review_status.get("state") != "success"
            or not isinstance(review_status.get("description"), str)
            or not review_status["description"].strip()):
        raise MergeRefusedError("Required agent-review status is missing or not success on head_sha")
    # Unconditionally verify agent-review status was published by the pinned Reviewer App bot.
    creator = _expect_dict(review_status.get("creator"), "agent-review status creator")
    if creator.get("type") != "Bot":
        raise MergeRefusedError("agent-review status was not published by a GitHub App bot")
    if type(creator.get("id")) is not int or creator.get("id") != reviewer_bot_id:
        raise MergeRefusedError("agent-review status was not published by the pinned Reviewer App bot ID")
    if creator.get("login") != reviewer_bot_login:
        raise MergeRefusedError("agent-review status was not published by the pinned Reviewer App bot login")

    tree_changed_wf = {
        p for p in (set(dev_wf) | set(head_wf) | set(merge_wf))
        if dev_wf.get(p) != head_wf.get(p) or dev_wf.get(p) != merge_wf.get(p)
    }
    pr_changed_wf = {
        p for entry in files if isinstance(entry, dict)
        for p in (entry.get("filename"), entry.get("previous_filename"))
        if _is_workflow_path(p)
    }
    changed_workflows = sorted(tree_changed_wf | pr_changed_wf)
    if changed_workflows:
        if not _is_positive_int(workflow_review_comment_id):
            raise MergeRefusedError("Workflow files changed; explicit workflow_review_comment_id required")
        comment = _expect_dict(
            client.get_json(f"repos/{REPO}/issues/comments/{workflow_review_comment_id}"),
            "workflow review comment",
        )
        body = comment.get("body")
        expected_html_url = f"https://github.com/{REPO}/pull/{pr_number}#issuecomment-{workflow_review_comment_id}"
        target_url = review_status.get("target_url")
        pr_comment_prefix = f"https://github.com/{REPO}/pull/{pr_number}#issuecomment-"
        sha_pat = re.compile(rf"(?<![0-9a-fA-F]){re.escape(head_sha)}(?![0-9a-fA-F])")
        if (comment.get("id") != workflow_review_comment_id
                or _expect_dict(comment.get("user"), "comment user").get("id") != OWNER_ID
                or comment.get("issue_url") != f"{API_BASE}/repos/{REPO}/issues/{pr_number}"
                or comment.get("html_url") != expected_html_url
                or (isinstance(target_url, str) and target_url.startswith(pr_comment_prefix)
                    and target_url != expected_html_url)
                or not isinstance(body, str)
                or not sha_pat.search(body)
                or not all(wf_path in body for wf_path in changed_workflows)
                or not WORKFLOW_NON_WEAKENED_RE.search(body)
                or any(p.search(body) for p in BLOCKED_COMMENT_PATTERNS)):
            raise MergeRefusedError("Workflow review comment failed verification")

    return {
        "pr_number": pr_number,
        "head_sha": head_sha,
        "dev_sha": dev_sha,
        "merge_commit_sha": merge_sha,
        "changed_workflows": changed_workflows,
        "workflow_run_id": wf_provenance["workflow_run_id"],
        "workflow_run_attempt": wf_provenance["workflow_run_attempt"],
        "offline_workflow_sha256": wf_provenance["offline_workflow_sha256"],
        "required_checks": wf_provenance["required_checks"],
        "reviewer_bot_id": reviewer_bot_id,
        "reviewer_bot_login": reviewer_bot_login,
        "review_description": review_status["description"],
    }


def _normalize_merge_error_payload(headers, resp, *, secret_token=None):
    """Sanitize a non-200 PUT /merge response from any client transport (HTTPS or test double)."""
    request_id = _extract_safe_request_id(headers, secret_token=secret_token)
    if not isinstance(resp, dict):
        return {"valid": False, "message": None, "redacted": False, "has_errors": False,
                "error_details": [], "request_id": request_id}
    raw_msg = resp.get("message")
    redacted = bool(resp.get("redacted") is True)
    if not isinstance(raw_msg, str):
        return {"valid": False, "message": "[REDACTED]" if redacted else None, "redacted": redacted,
                "has_errors": False, "error_details": [], "request_id": request_id}
    msg, msg_redacted = _sanitize_diagnostic_text(raw_msg, secret_token=secret_token)
    if redacted or msg_redacted:
        redacted = True
        msg = "[REDACTED]"

    has_errors = bool(resp.get("has_errors") is True)
    details = []
    raw_details = resp.get("error_details") if "error_details" in resp else resp.get("errors")
    if raw_details is not None:
        if not isinstance(raw_details, list):
            has_errors = True
        elif len(raw_details) > 0:
            has_errors = True
            for item in raw_details[:MAX_ERROR_DETAILS]:
                if isinstance(item, str):
                    s, r = _sanitize_diagnostic_text(item, secret_token=secret_token, max_len=120)
                elif isinstance(item, dict):
                    part = item.get("message") if isinstance(item.get("message"), str) else item.get("code")
                    s, r = _sanitize_diagnostic_text(
                        part if isinstance(part, str) else "structured_error",
                        secret_token=secret_token, max_len=120,
                    )
                else:
                    s, r = "non_string_error_item", False
                if r or redacted:
                    redacted = True
                    details.append("[REDACTED]")
                elif s:
                    details.append(s)

    if redacted:
        msg = "[REDACTED]"
        details = ["[REDACTED]"] * len(details)

    valid = bool(msg) and not redacted
    return {
        "valid": valid,
        "message": msg if msg else None,
        "redacted": redacted,
        "has_errors": has_errors,
        "error_details": details,
        "request_id": request_id,
    }


def _match_benign_merge_error(code, err_info):
    """Return allowlisted benign error_class ONLY for unambiguous 405/409 PR/dev drift or conflict."""
    if code not in (405, 409) or not err_info["valid"] or err_info["redacted"] or err_info["has_errors"]:
        return None
    msg = err_info["message"] or ""
    for codes, error_class, pattern in BENIGN_MERGE_ERROR_PATTERNS:
        if code in codes and pattern.fullmatch(msg):
            return error_class
    return None


def _classify_uncertain_merge_error(code, err_info):
    """Return structured (error_class, uncertainty_reason) for fail-closed fencing records."""
    if err_info["redacted"]:
        return "redacted_error_body", "merge_error_body_redacted"
    if code == 403:
        return "authorization_or_forbidden", "http_403_permission_or_ruleset_denial"
    if code == 422:
        msg = err_info["message"] or ""
        combined = " ".join([msg, *err_info["error_details"]])
        if RULESET_OR_UPDATE_ERROR_RE.search(combined):
            return "ruleset_or_branch_update_denied", "http_422_ruleset_or_branch_update_denial"
        return "unprocessable_merge_error", "http_422_unexpected_merge_rejection"
    if code in (405, 409):
        if not err_info["valid"]:
            return "malformed_or_missing_error_body", "merge_error_missing_or_malformed_body"
        msg = err_info["message"] or ""
        combined = " ".join([msg, *err_info["error_details"]])
        if MERGE_IN_PROGRESS_RE.search(combined):
            return "merge_in_progress", "merge_already_in_progress"
        if RULESET_OR_UPDATE_ERROR_RE.search(combined):
            return "ruleset_or_branch_update_denied", "merge_error_indicates_ruleset_or_branch_restriction"
        if err_info["has_errors"]:
            return "ambiguous_merge_error_details", "merge_error_has_unclassified_details"
        return "ambiguous_merge_error", "non_allowlisted_merge_error_message"
    return "unexpected_http_status", f"unexpected_http_{code}"


def _corroborate_benign_merge_error(client, *, pr_number, head_sha, dev_sha, benign_class, secret_token=None):
    """Read-only post-error corroboration before permitting non-fencing merge-error.

    Returns (ok_bool, uncertainty_reason_or_None, safe_diag_dict).
    Any retarget away from `dev`, merged/closed PR, read failure, malformed response,
    or contradiction with `benign_class` fails closed to fencing `uncertain`.
    """
    diag = {}
    try:
        pr_post = _expect_dict(client.get_json(f"repos/{REPO}/pulls/{pr_number}"), "post-error pull request")
        dev_ref = _expect_dict(client.get_json(f"repos/{REPO}/git/ref/heads/dev"), "post-error dev ref")
    except Exception:
        return False, "post_error_corroboration_read_failed", diag

    base_post = pr_post.get("base") if isinstance(pr_post.get("base"), dict) else {}
    head_post = pr_post.get("head") if isinstance(pr_post.get("head"), dict) else {}
    user_post = pr_post.get("user") if isinstance(pr_post.get("user"), dict) else {}
    base_ref_raw = base_post.get("ref")
    if isinstance(base_ref_raw, str):
        safe_ref, _ = _sanitize_diagnostic_text(base_ref_raw, secret_token=secret_token, max_len=128)
        if safe_ref:
            diag["post_error_base_ref"] = safe_ref
    state_raw = pr_post.get("state")
    if isinstance(state_raw, str):
        safe_state, _ = _sanitize_diagnostic_text(state_raw, secret_token=secret_token, max_len=32)
        if safe_state:
            diag["post_error_state"] = safe_state

    if pr_post.get("merged") is not False or pr_post.get("merged_at") is not None:
        return False, "post_error_pr_merged_or_unknown", diag
    if not _is_positive_int(pr_post.get("number")) or pr_post.get("number") != pr_number or pr_post.get("state") != "open":
        return False, "post_error_pr_not_open", diag
    base_repo = base_post.get("repo") if isinstance(base_post.get("repo"), dict) else {}
    head_repo = head_post.get("repo") if isinstance(head_post.get("repo"), dict) else {}
    if (base_ref_raw != "dev" or base_repo.get("id") != REPO_ID
            or head_repo.get("id") != REPO_ID or user_post.get("id") != OWNER_ID):
        return False, "post_error_pr_retargeted_or_wrong_repo", diag

    dev_obj = dev_ref.get("object") if isinstance(dev_ref.get("object"), dict) else {}
    dev_post_sha = dev_obj.get("sha")
    if dev_obj.get("type") != "commit" or not isinstance(dev_post_sha, str) or not HEX40.fullmatch(dev_post_sha):
        return False, "post_error_invalid_dev_ref", diag

    head_post_sha = head_post.get("sha")
    if not isinstance(head_post_sha, str) or not HEX40.fullmatch(head_post_sha):
        return False, "post_error_invalid_head_sha", diag

    if benign_class == "head_sha_mismatch":
        if head_post_sha != head_sha:
            return True, None, diag
        return False, "post_error_head_sha_unchanged", diag
    if benign_class == "base_branch_modified":
        if dev_post_sha != dev_sha:
            return True, None, diag
        return False, "post_error_dev_sha_unchanged", diag
    if benign_class == "pr_draft":
        if pr_post.get("draft") is True:
            return True, None, diag
        return False, "post_error_pr_not_draft", diag
    if benign_class == "merge_conflict":
        if (pr_post.get("draft") is False and pr_post.get("mergeable") is False
                and pr_post.get("mergeable_state") == "dirty"):
            return True, None, diag
        return False, "post_error_not_dirty_merge_conflict", diag
    return False, "unknown_benign_class", diag


def _build_merge_error_diag(code, err_info, *, error_class, uncertainty_reason=None, extra_diag=None):
    fields = {"http_status": code, "error_class": error_class}
    if uncertainty_reason is not None:
        fields["uncertainty_reason"] = uncertainty_reason
    if err_info["message"] is not None:
        fields["error_message"] = err_info["message"]
    if err_info["request_id"] is not None:
        fields["github_request_id"] = err_info["request_id"]
    if err_info["error_details"]:
        fields["error_details"] = err_info["error_details"]
    if extra_diag:
        fields.update(extra_diag)
    return fields


def _execute_pre_put_and_merge(
    client, *, dir_fd, verified, pr_number, head_sha, ts,
    state_dir, kill_switch, exec_state=None, defer_terminal_record=False,
):
    """Run pre-PUT rereads, record `merging`, call PUT /merge, and classify result.

    When `defer_terminal_record=True` (used under the U9 ephemeral Phase 2 write token),
    the caller writes the terminal record (`merged` / `merge-error` / `uncertain`)
    ONLY AFTER `DELETE /installation/token` completes so revocation failures fence.
    """
    # Pre-PUT kill-switch, dev-ref, and PR target/draft/state rereads.
    # These rereads reduce—but do NOT eliminate—the TOCTOU race window.
    _check_kill_switch(state_dir, kill_switch=kill_switch, dir_fd=dir_fd)
    live_dev = _expect_dict(
        _expect_dict(client.get_json(f"repos/{REPO}/git/ref/heads/dev"), "final dev ref").get("object"),
        "final dev ref object",
    ).get("sha")
    if live_dev != verified["dev_sha"]:
        raise MergeRefusedError("dev advanced before merge request; aborting safely")
    pr_final = _expect_dict(client.get_json(f"repos/{REPO}/pulls/{pr_number}"), "final pull request recheck")
    base_final = _expect_dict(pr_final.get("base"), "final pr base")
    head_final = _expect_dict(pr_final.get("head"), "final pr head")
    if (not _is_positive_int(pr_final.get("number")) or pr_final.get("number") != pr_number
            or pr_final.get("state") != "open"
            or pr_final.get("draft") is not False or pr_final.get("mergeable") is not True
            or pr_final.get("mergeable_state") != "clean"
            or _expect_dict(pr_final.get("user"), "final pr user").get("id") != OWNER_ID
            or base_final.get("ref") != "dev" or base_final.get("sha") != verified["dev_sha"]
            or _expect_dict(base_final.get("repo"), "final base repo").get("id") != REPO_ID
            or head_final.get("sha") != head_sha
            or _expect_dict(head_final.get("repo"), "final head repo").get("id") != REPO_ID
            or pr_final.get("merge_commit_sha") != verified["merge_commit_sha"]):
        raise MergeRefusedError("PR target, state, or head changed before merge request; aborting safely")

    # Final local kill-switch check after all pre-PUT network reads, right before dispatch.
    # UNRESOLVED TOCTOU BOUNDARY: GitHub's PUT /pulls/{n}/merge atomically checks only
    # head `sha`, NOT `base.ref`, `base.sha`, or host-local `STOP`. Atomic prevention of
    # landing on `main` or a changed base requires a verified platform permission or
    # branch gate blocking the merge actor on `main` and stale bases.
    _check_kill_switch(state_dir, kill_switch=kill_switch, dir_fd=dir_fd)
    _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "merging", "merged_sha": None})
    if exec_state is not None:
        exec_state["put_attempted"] = True
    try:
        code, resp_headers, resp = client.request(
            "PUT", f"repos/{REPO}/pulls/{pr_number}/merge",
            body={"sha": head_sha, "merge_method": "merge"},
        )
    except BaseException:
        if exec_state is not None:
            exec_state["interrupted_diag"] = {
                "error_class": "transport_or_runtime_error",
                "uncertainty_reason": "put_merge_raised_exception",
            }
        if not defer_terminal_record:
            _append_record_locked(dir_fd, {
                **verified, "timestamp": ts, "state": "uncertain", "merged_sha": None,
                "error_class": "transport_or_runtime_error",
                "uncertainty_reason": "put_merge_raised_exception",
            })
        raise

    if (code == 200 and isinstance(resp, dict) and resp.get("merged") is True
            and isinstance(resp.get("sha"), str) and HEX40.fullmatch(resp["sha"])):
        if defer_terminal_record:
            return ("merged", resp["sha"], {})
        done = {**verified, "timestamp": ts, "state": "merged", "merged_sha": resp["sha"]}
        _append_record_locked(dir_fd, done)
        return done

    secret_token = getattr(client, "_token", None)
    if code == 200:
        err_info = _normalize_merge_error_payload(resp_headers, resp, secret_token=secret_token)
        diag = _build_merge_error_diag(
            code, err_info,
            error_class="malformed_merge_success_response",
            uncertainty_reason="merge_200_missing_verified_sha_or_merged_flag",
        )
        if defer_terminal_record:
            return ("uncertain", "malformed_merge_success_response", diag)
        _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "uncertain", "merged_sha": None, **diag})
        raise MergeRefusedError("Uncertain merge outcome (malformed HTTP 200 merge response); coordinator fenced until reconciled")

    err_info = _normalize_merge_error_payload(resp_headers, resp, secret_token=secret_token)
    benign_class = _match_benign_merge_error(code, err_info)
    if benign_class is not None:
        try:
            ok, reason, extra_diag = _corroborate_benign_merge_error(
                client, pr_number=pr_number, head_sha=head_sha,
                dev_sha=verified["dev_sha"], benign_class=benign_class,
                secret_token=secret_token,
            )
        except BaseException:
            diag = _build_merge_error_diag(
                code, err_info,
                error_class=benign_class,
                uncertainty_reason="post_error_corroboration_interrupted",
            )
            if exec_state is not None:
                exec_state["interrupted_diag"] = diag
            if not defer_terminal_record:
                _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "uncertain", "merged_sha": None, **diag})
            raise
        if ok:
            diag = _build_merge_error_diag(code, err_info, error_class=benign_class, extra_diag=extra_diag)
            if defer_terminal_record:
                return ("merge-error", benign_class, diag)
            _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "merge-error", "merged_sha": None, **diag})
            raise MergeRefusedError(f"GitHub refused merge cleanly ({benign_class}, HTTP {code})")
        diag = _build_merge_error_diag(
            code, err_info, error_class=benign_class, uncertainty_reason=reason, extra_diag=extra_diag,
        )
        if defer_terminal_record:
            return ("uncertain", reason, diag)
        _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "uncertain", "merged_sha": None, **diag})
        raise MergeRefusedError(f"Uncertain merge outcome ({reason}, HTTP {code}); coordinator fenced until reconciled")

    error_class, uncertainty_reason = _classify_uncertain_merge_error(code, err_info)
    diag = _build_merge_error_diag(
        code, err_info, error_class=error_class, uncertainty_reason=uncertainty_reason,
    )
    if defer_terminal_record:
        return ("uncertain", uncertainty_reason, diag)
    _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "uncertain", "merged_sha": None, **diag})
    raise MergeRefusedError(f"Uncertain merge outcome ({uncertainty_reason}, HTTP {code}); coordinator fenced until reconciled")


def coordinate_merge(*, pr_number, head_sha, execute=False, client=None,
                     token_provider=None, state_dir=DEFAULT_STATE, kill_switch=None,
                     reviewer_bot_id=None, reviewer_bot_login=None,
                     workflow_review_comment_id=None, trusted_snapshot=None,
                     approved_workflow_sha256=None, local_ci_state=None, now=None):
    """Run serialized merge verification and (only if execute=True) merge PR into dev.

    When `token_provider` is supplied (required by CLI `--execute`), enforces the U9
    two-phase short-lived single-repo token lifecycle:
    1. Phase 1 (`read_client`): read-only verification token, unconditionally revoked
       before Phase 2 can start (`--dry-run` never mints a write token).
    2. Phase 2 (`write_client`): narrow single-repo write token minted only after
       verification and pre-mint `STOP` checks pass; terminal `"merged"` or
       `"merge-error"` is written ONLY after `DELETE /installation/token` returns 204
       (any write-token revocation failure fences the coordinator as `"uncertain"`).
    """
    ts = _validate_timestamp(now)
    if not _is_positive_int(pr_number):
        raise MergeRefusedError("pr_number must be a positive integer")
    if not isinstance(head_sha, str) or not HEX40.fullmatch(head_sha):
        raise MergeRefusedError("head_sha must be a 40-character lowercase hex commit SHA")
    _check_kill_switch(state_dir, kill_switch=kill_switch)
    _validate_reviewer_identity(reviewer_bot_id, reviewer_bot_login)
    if client is not None and token_provider is not None:
        raise MergeRefusedError("Specify either client or token_provider, not both")
    if client is None and token_provider is None:
        if execute:
            raise MergeRefusedError("An ephemeral token_provider or explicit HTTPS client is required for --execute")
        client = ReadOnlyGhClient()

    with _coordinator_lock(state_dir) as dir_fd:
        _check_kill_switch(state_dir, kill_switch=kill_switch, dir_fd=dir_fd)
        prior_records = _load_records_locked(dir_fd)
        _check_prior_records(prior_records)

        if token_provider is None:
            verified = verify_merge_candidate(
                client, pr_number=pr_number, head_sha=head_sha,
                reviewer_bot_id=reviewer_bot_id,
                reviewer_bot_login=reviewer_bot_login,
                workflow_review_comment_id=workflow_review_comment_id,
                trusted_snapshot=trusted_snapshot,
                approved_workflow_sha256=approved_workflow_sha256,
                local_ci_state=local_ci_state,
            )
            _check_prior_records(
                prior_records, pr_number=pr_number, head_sha=head_sha, dev_sha=verified["dev_sha"],
            )
            if not execute:
                record = {**verified, "timestamp": ts, "state": "dry-run-eligible", "merged_sha": None}
                _append_record_locked(dir_fd, record)
                return record
            return _execute_pre_put_and_merge(
                client, dir_fd=dir_fd, verified=verified, pr_number=pr_number,
                head_sha=head_sha, ts=ts, state_dir=state_dir, kill_switch=kill_switch,
            )

        # U9 Phase 1: strictly read-only single-repo installation token, revoked before Phase 2.
        read_rev = {}
        try:
            with token_provider.read_client(now=now, revocation_state=read_rev) as read_client:
                verified = verify_merge_candidate(
                    read_client, pr_number=pr_number, head_sha=head_sha,
                    reviewer_bot_id=reviewer_bot_id,
                    reviewer_bot_login=reviewer_bot_login,
                    workflow_review_comment_id=workflow_review_comment_id,
                    trusted_snapshot=trusted_snapshot,
                    approved_workflow_sha256=approved_workflow_sha256,
                    local_ci_state=local_ci_state,
                )
                _check_prior_records(
                    prior_records, pr_number=pr_number, head_sha=head_sha, dev_sha=verified["dev_sha"],
                )
        except BaseException as exc:
            if (read_rev.get("minted") and not read_rev.get("scope_verified")
                    and read_rev.get("revoked") is not True):
                _append_record_locked(dir_fd, {
                    "pr_number": pr_number, "head_sha": head_sha, "dev_sha": "0" * 40,
                    "timestamp": ts, "state": "uncertain", "merged_sha": None,
                    "error_class": "unverified_read_token_revocation_failed",
                    "uncertainty_reason": "phase1_unverified_scope_token_revocation_failed",
                    "read_token_revoked": False, "write_token_minted": False,
                })
                raise MergeRefusedError(
                    "Unverified Phase 1 installation token revocation failed; coordinator fenced until reconciled"
                ) from None
            if isinstance(exc, mtl.TokenLifecycleError):
                raise MergeRefusedError(str(exc)) from None
            raise
        if read_rev.get("revoked") is not True:
            raise MergeRefusedError("Phase 1 read token revocation was not confirmed")

        if not execute:
            record = {
                **verified, "timestamp": ts, "state": "dry-run-eligible", "merged_sha": None,
                "read_token_revoked": True, "write_token_minted": False,
            }
            _append_record_locked(dir_fd, record)
            return record

        # Re-check kill switch before minting any Phase 2 write token.
        _check_kill_switch(state_dir, kill_switch=kill_switch, dir_fd=dir_fd)

        # U9 Phase 2: short-lived single-repo write token, unconditionally revoked before terminal log.
        write_rev = {}
        exec_state = {"put_attempted": False, "entered_write_scope": False, "interrupted_diag": None}
        outcome = None
        phase2_exc = None
        try:
            with token_provider.write_client(now=now, revocation_state=write_rev) as write_client:
                exec_state["entered_write_scope"] = True
                outcome = _execute_pre_put_and_merge(
                    write_client, dir_fd=dir_fd, verified=verified, pr_number=pr_number,
                    head_sha=head_sha, ts=ts, state_dir=state_dir, kill_switch=kill_switch,
                    exec_state=exec_state, defer_terminal_record=True,
                )
        except BaseException as exc:
            phase2_exc = exc

        revoked_ok = (write_rev.get("revoked") is True)
        token_was_issued = (
            bool(write_rev.get("minted")) or ("revoked" in write_rev) or exec_state["entered_write_scope"]
        )

        if not exec_state["put_attempted"]:
            if token_was_issued and not revoked_ok:
                _append_record_locked(dir_fd, {
                    **verified, "timestamp": ts, "state": "uncertain", "merged_sha": None,
                    "error_class": "write_token_revocation_failed",
                    "uncertainty_reason": "merge_write_token_revocation_failed",
                    "read_token_revoked": True, "write_token_revoked": False,
                })
                raise MergeRefusedError("Write installation token revocation failed; coordinator fenced until reconciled") from None
            if phase2_exc is not None:
                if isinstance(phase2_exc, mtl.TokenLifecycleError):
                    raise MergeRefusedError(str(phase2_exc)) from None
                raise phase2_exc
            raise MergeRefusedError("Merge execution aborted before dispatch")

        if outcome is not None and outcome[0] == "merged":
            landed_sha = outcome[1]
            if revoked_ok:
                done = {
                    **verified, "timestamp": ts, "state": "merged", "merged_sha": landed_sha,
                    "read_token_revoked": True, "write_token_revoked": True,
                }
                _append_record_locked(dir_fd, done)
                return done
            _append_record_locked(dir_fd, {
                **verified, "timestamp": ts, "state": "uncertain", "merged_sha": landed_sha,
                "error_class": "write_token_revocation_failed",
                "uncertainty_reason": "merge_write_token_revocation_failed",
                "read_token_revoked": True, "write_token_revoked": False,
            })
            raise MergeRefusedError(
                "Merge landed but write installation token revocation failed; coordinator fenced until reconciled"
            ) from None

        if outcome is not None and outcome[0] == "merge-error":
            _, benign_class, diag = outcome
            if revoked_ok:
                _append_record_locked(dir_fd, {
                    **verified, **diag, "timestamp": ts, "state": "merge-error", "merged_sha": None,
                    "read_token_revoked": True, "write_token_revoked": True,
                })
                raise MergeRefusedError(f"GitHub refused merge cleanly ({benign_class}, HTTP {diag['http_status']})")
            _append_record_locked(dir_fd, {
                **verified, **diag, "timestamp": ts, "state": "uncertain", "merged_sha": None,
                "error_class": "write_token_revocation_failed",
                "uncertainty_reason": "merge_write_token_revocation_failed",
                "read_token_revoked": True, "write_token_revoked": False,
            })
            raise MergeRefusedError(
                "Merge refused cleanly but write installation token revocation failed; coordinator fenced until reconciled"
            ) from None

        if outcome is not None and outcome[0] == "uncertain":
            _, reason, diag = outcome
            _append_record_locked(dir_fd, {
                **verified, **diag, "timestamp": ts, "state": "uncertain", "merged_sha": None,
                "read_token_revoked": True, "write_token_revoked": revoked_ok,
            })
            if not revoked_ok:
                raise MergeRefusedError(
                    f"Uncertain merge outcome ({reason}) and write token revocation failed; coordinator fenced until reconciled"
                ) from None
            raise MergeRefusedError(
                f"Uncertain merge outcome ({reason}, HTTP {diag['http_status']}); coordinator fenced until reconciled"
            )

        # Interrupted / transport exception after 'merging' was written to disk:
        interrupted_diag = exec_state.get("interrupted_diag") or {
            "error_class": "transport_or_runtime_error",
            "uncertainty_reason": "put_merge_raised_exception",
        }
        _append_record_locked(dir_fd, {
            **verified, **interrupted_diag, "timestamp": ts, "state": "uncertain", "merged_sha": None,
            "read_token_revoked": True, "write_token_revoked": revoked_ok,
        })
        if phase2_exc is not None:
            if isinstance(phase2_exc, mtl.TokenLifecycleError):
                raise MergeRefusedError(str(phase2_exc)) from None
            raise phase2_exc
        raise MergeRefusedError("Uncertain merge outcome; coordinator fenced until reconciled")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", type=int, required=True, help="Pull request number targeting dev")
    parser.add_argument("--head-sha", required=True, help="Exact 40-char PR head commit SHA")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--kill-switch", type=Path, default=None)
    parser.add_argument("--reviewer-bot-id", type=int, required=True,
                        help="Mandatory pinned GitHub App bot creator.id on agent-review commit status")
    parser.add_argument("--reviewer-bot-login", required=True,
                        help="Mandatory pinned GitHub App bot creator.login (e.g. ephemeral-agents-reviewer[bot])")
    parser.add_argument("--reviewer-app-id", type=int, default=None,
                        help="Pinned Reviewer GitHub App ID (required whenever merge App credentials or --execute are used)")
    parser.add_argument("--merge-app-id", type=int, default=None,
                        help="Dedicated dev-merge[bot] GitHub App ID (required for --execute; replaces static EA_MERGE_TOKEN)")
    parser.add_argument("--merge-installation-id", type=int, default=None,
                        help="Single-repository installation ID for dev-merge[bot] (required for --execute)")
    parser.add_argument("--merge-key-spec", default=None,
                        help="Isolated key spec (file:<0600_path> or keychain:<service>:<account>) inside Step 0 boundary")
    parser.add_argument("--workflow-review-comment-id", type=int, default=None)
    parser.add_argument("--trusted-snapshot", type=Path, default=None,
                        help="Path to frozen 0500/0400 local-CI snapshot (MANIFEST.json + offline.yml) to pin executed workflow bytes")
    parser.add_argument("--approved-workflow-sha256", default=None,
                        help="Explicitly approved 64-hex SHA-256 of modified .github/workflows/offline.yml")
    parser.add_argument("--local-ci-state", type=Path, default=None,
                        help="Optional private 0700 local-CI state dir to cross-verify controller receipts for all 5 jobs")
    parser.add_argument("--execute", action="store_true",
                        help="Perform actual PUT /merge using short-lived scoped App tokens (BLOCKED pending Step 0 & live proofs)")
    args = parser.parse_args(argv)
    os.umask(0o077)
    if "EA_MERGE_TOKEN" in os.environ:
        raise MergeRefusedError(
            "Ambient static EA_MERGE_TOKEN environment variable is prohibited (U9); "
            "unset it and supply short-lived App credentials inside a Step 0 boundary"
        )
    if not _is_positive_int(args.pr):
        raise MergeRefusedError("--pr must be a positive integer")
    if not isinstance(args.head_sha, str) or not HEX40.fullmatch(args.head_sha):
        raise MergeRefusedError("--head-sha must be a 40-character lowercase hex commit SHA")
    _validate_reviewer_identity(args.reviewer_bot_id, args.reviewer_bot_login)

    if args.reviewer_app_id is not None:
        if not _is_positive_int(args.reviewer_app_id) or args.reviewer_app_id == OWNER_ID:
            raise MergeRefusedError("--reviewer-app-id must be a positive non-owner integer")

    app_args = (args.merge_app_id, args.merge_installation_id, args.merge_key_spec, args.reviewer_app_id)
    any_app = any(v is not None for v in app_args)
    all_app = all(v is not None for v in app_args)
    if any_app and not all_app:
        raise MergeRefusedError(
            "Partial merge App configuration refused; supply all of --merge-app-id, "
            "--merge-installation-id, --merge-key-spec, and --reviewer-app-id"
        )
    if args.execute and not all_app:
        raise MergeRefusedError(
            "--execute requires ephemeral App credentials (--merge-app-id, "
            "--merge-installation-id, --merge-key-spec, --reviewer-app-id); static EA_MERGE_TOKEN is not supported"
        )

    token_provider = None
    if all_app:
        if not _is_positive_int(args.merge_app_id) or args.merge_app_id == OWNER_ID:
            raise MergeRefusedError("--merge-app-id must be a positive non-owner integer")
        if args.merge_app_id == args.reviewer_app_id:
            raise MergeRefusedError("--merge-app-id must be distinct from --reviewer-app-id")
        if not _is_positive_int(args.merge_installation_id):
            raise MergeRefusedError("--merge-installation-id must be a positive integer")
        _check_kill_switch(args.state_dir, kill_switch=args.kill_switch)
        extra_forbidden = tuple(
            p for p in (args.state_dir, args.local_ci_state, args.trusted_snapshot) if p is not None
        )
        try:
            pem_bytes = mtl.load_merge_private_key(
                args.merge_key_spec, extra_forbidden_roots=extra_forbidden,
            )
            token_provider = mtl.GitHubAppMergeTokenProvider(
                app_id=args.merge_app_id,
                installation_id=args.merge_installation_id,
                pem_bytes=pem_bytes,
                reviewer_app_id=args.reviewer_app_id,
                client_factory=lambda tok: GitHubHttpsClient(token=tok),
            )
        except mtl.TokenLifecycleError as exc:
            raise MergeRefusedError(str(exc)) from None

    result = coordinate_merge(
        pr_number=args.pr, head_sha=args.head_sha, execute=args.execute,
        token_provider=token_provider, state_dir=args.state_dir, kill_switch=args.kill_switch,
        reviewer_bot_id=args.reviewer_bot_id,
        reviewer_bot_login=args.reviewer_bot_login,
        workflow_review_comment_id=args.workflow_review_comment_id,
        trusted_snapshot=args.trusted_snapshot,
        approved_workflow_sha256=args.approved_workflow_sha256,
        local_ci_state=args.local_ci_state,
    )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (MergeRefusedError, mtl.TokenLifecycleError, ValueError, OSError) as exc:
        safe_msg, _ = _sanitize_diagnostic_text(str(exc), max_len=500)
        print(f"Merge coordinator refused: {safe_msg or 'refused'}", file=sys.stderr)
        sys.exit(1)
