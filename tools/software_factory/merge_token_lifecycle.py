"""Short-lived, single-repo, two-phase GitHub App token lifecycle for `dev-merge[bot]` (U9).

Replaces ambient static `EA_MERGE_TOKEN` credentials with ephemeral, least-privilege
GitHub App installation tokens:
- Phase 1 (read-only verification): mints a single-repository (`REPO_ID`) token with
  exact read-only permissions (`MERGE_READ_PERMISSIONS`), verifies narrow scope and
  expiry, and unconditionally revokes it via `DELETE /installation/token` (`204`)
  before Phase 2 can begin. `--dry-run` never mints a write token.
- Phase 2 (single merge execution): minted ONLY after verification, lock, kill-switch,
  and prior-fence checks pass; requests the narrowest write scope
  (`MERGE_WRITE_PERMISSIONS`: `contents: write`, `pull_requests: read`, `metadata: read`,
  with zero `statuses: write`, `workflows: write`, `pull_requests: write`, or
  `administration`), verifies exact scope/repo/expiry, and unconditionally revokes it
  via `DELETE /installation/token` (`204`) in `finally`. Revocation failure fails closed
  so the coordinator fences as `uncertain`.

SECURITY BOUNDARY (Step 0): On a single shared OS user, local `file:` or macOS
`keychain:` key storage does NOT isolate private keys from same-UID builders. Live
key generation and `--execute` remain BLOCKED until an external isolation boundary
(remote OIDC/KMS broker or isolated builder VMs + dedicated separate principal) and
live disposable-sandbox proofs pass (see `U9-TOKEN-LIFECYCLE.md`).
"""
import base64
import contextlib
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

REPO = "tyree88/ephemeral-agents"
REPO_ID = 1499025359
OWNER_ID = 24638772
JWT_TTL_SECONDS = 60
JWT_IAT_SKEW_SECONDS = 30
MAX_INSTALLATION_TOKEN_TTL_SECONDS = 3900  # GitHub 1h fixed TTL + 5m clock skew ceiling.
MAX_TOKEN_CHARS = 2048  # Accommodates classic 40-char and 2026 ~520-char stateless ghs_ tokens.
MAX_PEM_BYTES = 8192  # Below macOS 16 KiB pipe buffer to prevent pipe write deadlock.
SECURITY_BIN = "/usr/bin/security"
OPENSSL_BIN = "/usr/bin/openssl"
SAFE_KEYCHAIN_TOKEN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$")
FORBIDDEN_KEY_ROOTS = (
    Path("/tmp"),
    Path("/private/tmp"),
    Path("/var/tmp"),
    Path("/private/var/tmp"),
    Path("/var/folders"),
    Path("/private/var/folders"),
)
DEFAULT_FORBIDDEN_STATE_DIRS = (
    Path.home() / ".local/share/ea-local-ci",
    Path.home() / ".local/share/ea-merge-coordinator",
    Path.home() / ".local/share/ea-reviewer-publisher",
)

# Phase 1: strictly read-only permissions covering every GET in verify_merge_candidate().
MERGE_READ_PERMISSIONS = {
    "metadata": "read",
    "contents": "read",
    "pull_requests": "read",
    "issues": "read",
    "statuses": "read",
    "checks": "read",
    "actions": "read",
}

# Phase 2: narrowest documented write scope for PUT /pulls/{n}/merge + pre-PUT/post-error GETs.
# Explicitly omits pull_requests:write, statuses:write, workflows:write, administration, issues:write.
# Platform hypothesis U9-H1 (whether GitHub App PUT /merge succeeds with pull_requests:read)
# MUST be live-verified in a disposable sandbox repo before production App setup.
MERGE_WRITE_PERMISSIONS = {
    "metadata": "read",
    "contents": "write",
    "pull_requests": "read",
}


class TokenLifecycleError(RuntimeError):
    """Fail-closed token lifecycle error; must never carry raw keys, JWTs, or tokens."""


class TokenRevocationError(TokenLifecycleError):
    """Raised when DELETE /installation/token fails (token may remain live up to 1h)."""


def _is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _validate_clock(now):
    ts = time.time() if now is None else now
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        raise TokenLifecycleError("Trusted clock timestamp is invalid")
    try:
        finite = math.isfinite(ts)
    except OverflowError:
        finite = False
    if not finite or ts < JWT_IAT_SKEW_SECONDS or ts > 2**53:
        raise TokenLifecycleError("Trusted clock timestamp is out of bounds")
    return int(ts)


def validate_bearer_token_syntax(token, *, label="Bearer token"):
    """Reject empty, oversized, whitespace, or control-character tokens without echoing them."""
    if not isinstance(token, str) or not token.strip():
        raise TokenLifecycleError(f"{label} is missing or empty")
    if len(token) > MAX_TOKEN_CHARS:
        raise TokenLifecycleError(f"{label} exceeds maximum length")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) >= 0x7f for ch in token):
        raise TokenLifecycleError(f"{label} contains forbidden whitespace, control, or non-ASCII characters")
    return token


def _extract_pem(raw, *, allow_encoded=False):
    if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) > MAX_PEM_BYTES * 2:
        raise TokenLifecycleError("Private key material size is out of bounds")
    try:
        text = bytes(raw).decode("utf-8", errors="strict").strip()
    except UnicodeDecodeError:
        raise TokenLifecycleError("Private key material is not valid UTF-8") from None
    if not text:
        raise TokenLifecycleError("Private key material is empty")
    if "-----BEGIN " not in text:
        if not allow_encoded:
            raise TokenLifecycleError("Private key file must contain raw PEM markers")
        decoded = None
        if len(text) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", text):
            try:
                decoded = bytes.fromhex(text).decode("utf-8", errors="strict").strip()
            except (ValueError, UnicodeDecodeError):
                decoded = None
        if decoded is None:
            try:
                decoded = base64.b64decode(text, validate=True).decode("utf-8", errors="strict").strip()
            except (ValueError, UnicodeDecodeError):
                raise TokenLifecycleError("Private key material is neither PEM, hex PEM, nor base64 PEM") from None
        text = decoded
    if ("-----BEGIN " not in text or "PRIVATE KEY-----" not in text
            or "-----END " not in text):
        raise TokenLifecycleError("Private key material is missing PEM private key markers")
    pem = (text + "\n").encode("utf-8")
    if len(pem) > MAX_PEM_BYTES:
        raise TokenLifecycleError("Private key material exceeds size bound")
    return pem


def _is_within(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _reject_path_symlinks(path):
    cur = Path(path.anchor)
    for part in path.parts[1:]:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except (OSError, ValueError):
            raise TokenLifecycleError("Private key path or ancestor does not exist") from None
        if stat.S_ISLNK(st.st_mode):
            raise TokenLifecycleError("Private key path and all ancestors must not be symlinks")


def _open_private_dir_fd(directory, label):
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise TokenLifecycleError("Platform lacks required O_NOFOLLOW/O_DIRECTORY support")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        dir_fd = os.open(directory, flags)
    except OSError:
        raise TokenLifecycleError(f"Unable to open {label} directory safely") from None
    try:
        info = os.fstat(dir_fd)
        if not stat.S_ISDIR(info.st_mode):
            raise TokenLifecycleError(f"{label} is not a directory")
        if info.st_uid != os.getuid() or (info.st_mode & 0o077):
            raise TokenLifecycleError(f"{label} directory must be private (0700) and owned by this user")
    except BaseException:
        os.close(dir_fd)
        raise
    return dir_fd


def validate_key_file_path(raw_path, *, extra_forbidden_roots=()):
    """Reject relative, '..'-containing, symlinked, temp, shared-state, or git-repo key paths."""
    if not raw_path or not isinstance(raw_path, str) or "\x00" in raw_path:
        raise TokenLifecycleError("Key file path is required and must not contain NUL bytes")
    path = Path(raw_path)
    if not path.is_absolute() or ".." in path.parts:
        raise TokenLifecycleError("Key file path must be canonical absolute without '..'")
    _reject_path_symlinks(path)
    try:
        resolved_parent = path.parent.resolve(strict=True)
    except (OSError, ValueError):
        raise TokenLifecycleError("Key parent directory cannot be resolved") from None
    resolved = resolved_parent / path.name
    sys_tmp = Path(tempfile.gettempdir()).resolve(strict=False)
    forbidden = {
        Path(p).resolve(strict=False)
        for p in (*FORBIDDEN_KEY_ROOTS, sys_tmp, *DEFAULT_FORBIDDEN_STATE_DIRS, *extra_forbidden_roots)
    }
    for root in forbidden:
        if _is_within(resolved, root):
            raise TokenLifecycleError("Key file path lies inside a forbidden temporary or shared state directory")
    for ancestor in (resolved_parent, *resolved_parent.parents):
        if os.path.lexists(ancestor / ".git"):
            raise TokenLifecycleError("Key file path must not lie inside any git repository")
    return resolved


def load_merge_private_key(spec, *, extra_forbidden_roots=()):
    """Load merge App PEM strictly from isolated private 0600/0400 file or macOS Keychain.

    Note: on a single shared OS user, neither `file:` nor `keychain:` isolates keys
    from same-UID builders; both require an external Step 0 isolation boundary.
    """
    if not isinstance(spec, str) or ":" not in spec:
        raise TokenLifecycleError("Key spec must be keychain:<service>:<account> or file:<absolute_path>")
    scheme, rest = spec.split(":", 1)
    if scheme == "keychain":
        parts = rest.split(":")
        if len(parts) != 2 or not all(SAFE_KEYCHAIN_TOKEN.fullmatch(part) for part in parts):
            raise TokenLifecycleError("Invalid keychain spec; expected keychain:<service>:<account>")
        service, account = parts
        try:
            proc = subprocess.run(
                [SECURITY_BIN, "find-generic-password", "-w", "-s", service, "-a", account],
                capture_output=True, check=True, timeout=15,
            )
        except (subprocess.SubprocessError, OSError):
            raise TokenLifecycleError("Failed to read private key from macOS Keychain") from None
        return _extract_pem(proc.stdout, allow_encoded=True)
    if scheme == "file":
        resolved = validate_key_file_path(rest, extra_forbidden_roots=extra_forbidden_roots)
        dir_fd = _open_private_dir_fd(resolved.parent, "Key parent")
        fd = None
        try:
            leaf_flags = (
                os.O_RDONLY | os.O_NOFOLLOW
                | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
            )
            try:
                fd = os.open(resolved.name, leaf_flags, dir_fd=dir_fd)
                info = os.fstat(fd)
            except OSError:
                raise TokenLifecycleError("Unable to open private key file safely") from None
            if not stat.S_ISREG(info.st_mode):
                raise TokenLifecycleError("Private key path is not a regular file")
            if info.st_nlink != 1:
                raise TokenLifecycleError("Private key file must not have hard links")
            if info.st_uid != os.getuid() or (info.st_mode & 0o077):
                raise TokenLifecycleError("Private key file must be private (0600/0400) and owned by this user")
            if info.st_size == 0 or info.st_size > MAX_PEM_BYTES:
                raise TokenLifecycleError("Private key file size is out of bounds")
            chunks = []
            total = 0
            try:
                while True:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_PEM_BYTES:
                        raise TokenLifecycleError("Private key file exceeds size bound while reading")
                    chunks.append(chunk)
            except OSError:
                raise TokenLifecycleError("Unable to read private key file safely") from None
        finally:
            if fd is not None:
                os.close(fd)
            os.close(dir_fd)
        return _extract_pem(b"".join(chunks), allow_encoded=False)
    raise TokenLifecycleError("Unsupported key spec scheme; use keychain: or file:")


def _write_all(fd, data):
    view = memoryview(data)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise TokenLifecycleError("Short write to signing pipe")
        written += n


def build_app_jwt(app_id, pem_bytes, *, now=None):
    """Sign a 60-second RS256 GitHub App JWT via anonymous pipe (zero key files on disk)."""
    if not _is_positive_int(app_id) or app_id == OWNER_ID:
        raise TokenLifecycleError("Merge App ID must be a positive non-owner integer")
    ts = _validate_clock(now)
    if not isinstance(pem_bytes, (bytes, bytearray)) or not (0 < len(pem_bytes) <= MAX_PEM_BYTES):
        raise TokenLifecycleError("Private key bytes are out of bounds")
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("ascii"))
    payload = _b64url(json.dumps(
        {"iat": ts - JWT_IAT_SKEW_SECONDS, "exp": ts + JWT_TTL_SECONDS, "iss": str(app_id)},
        separators=(",", ":"),
    ).encode("ascii"))
    signing_input = f"{header}.{payload}".encode("ascii")
    try:
        r_fd, w_fd = os.pipe()
    except OSError:
        raise TokenLifecycleError("Failed to create signing pipe") from None
    try:
        try:
            _write_all(w_fd, pem_bytes)
        except OSError:
            raise TokenLifecycleError("Failed to write key to signing pipe") from None
        os.close(w_fd)
        w_fd = None
        try:
            proc = subprocess.run(
                [OPENSSL_BIN, "dgst", "-sha256", "-sign", f"/dev/fd/{r_fd}"],
                input=signing_input, capture_output=True, check=True, timeout=15,
                pass_fds=(r_fd,),
            )
        except (subprocess.SubprocessError, OSError):
            raise TokenLifecycleError("Failed to sign GitHub App JWT with openssl") from None
    finally:
        os.close(r_fd)
        if w_fd is not None:
            os.close(w_fd)
    if not proc.stdout:
        raise TokenLifecycleError("Empty JWT signature")
    return f"{header}.{payload}.{_b64url(proc.stdout)}"


def verify_installation_token_response(resp, expected_permissions, *, now=None):
    """Fail closed unless minted installation token matches exact single-repo narrow scope & TTL."""
    ts = _validate_clock(now)
    if not isinstance(resp, dict):
        raise TokenLifecycleError("Installation token response must be a JSON object")
    token = validate_bearer_token_syntax(resp.get("token"), label="Installation token")
    if resp.get("repository_selection") != "selected":
        raise TokenLifecycleError("Installation token repository_selection must be 'selected'")
    if resp.get("permissions") != expected_permissions:
        raise TokenLifecycleError("Installation token permissions did not match requested narrow scope")
    repos = resp.get("repositories")
    if not isinstance(repos, list) or len(repos) != 1 or not isinstance(repos[0], dict):
        raise TokenLifecycleError("Installation token must be restricted to the single approved repository")
    rid = repos[0].get("id")
    if not _is_positive_int(rid) or rid != REPO_ID:
        raise TokenLifecycleError("Installation token repository ID did not match approved repository")
    if "full_name" in repos[0] and repos[0].get("full_name") != REPO:
        raise TokenLifecycleError("Installation token repository full_name did not match approved repository")
    expires_at = resp.get("expires_at")
    if not isinstance(expires_at, str) or not ISO_UTC_RE.fullmatch(expires_at):
        raise TokenLifecycleError("Installation token missing valid ISO-8601 UTC expires_at")
    try:
        exp_dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        raise TokenLifecycleError("Installation token expires_at could not be parsed") from None
    exp_ts = exp_dt.timestamp()
    if exp_ts <= ts or exp_ts > ts + MAX_INSTALLATION_TOKEN_TTL_SECONDS:
        raise TokenLifecycleError("Installation token expires_at is expired or exceeds safe TTL ceiling")
    return token, expires_at


class GitHubAppMergeTokenProvider:
    """Two-phase ephemeral installation-token provider for `dev-merge[bot]`.

    Abstracts token minting/verification/revocation behind `read_client()` and
    `write_client()` context managers so a future Step 0 Option A remote OIDC/KMS
    broker can implement the identical interface without holding local private keys.
    """

    def __init__(self, *, app_id, installation_id, pem_bytes, client_factory, reviewer_app_id):
        if not _is_positive_int(app_id) or app_id == OWNER_ID:
            raise TokenLifecycleError("Merge App ID must be a positive non-owner integer")
        if not _is_positive_int(reviewer_app_id) or reviewer_app_id == OWNER_ID:
            raise TokenLifecycleError("Reviewer App ID is required and must be a positive non-owner integer")
        if app_id == reviewer_app_id:
            raise TokenLifecycleError("Merge App ID must be distinct from Reviewer App ID")
        if not _is_positive_int(installation_id):
            raise TokenLifecycleError("Merge Installation ID must be a positive integer")
        if not isinstance(pem_bytes, (bytes, bytearray)) or not (0 < len(pem_bytes) <= MAX_PEM_BYTES):
            raise TokenLifecycleError("Private key bytes are out of bounds")
        if not callable(client_factory):
            raise TokenLifecycleError("client_factory must be callable")
        self.app_id = app_id
        self.installation_id = installation_id
        self.reviewer_app_id = reviewer_app_id
        self._pem_bytes = bytes(pem_bytes)
        self._client_factory = client_factory

    @contextlib.contextmanager
    def _scoped_client(self, *, permissions, now=None, revocation_state=None):
        ts = _validate_clock(now)
        app_jwt = build_app_jwt(self.app_id, self._pem_bytes, now=ts)
        jwt_client = self._client_factory(app_jwt)
        try:
            status, _, resp = jwt_client.request(
                "POST",
                f"app/installations/{self.installation_id}/access_tokens",
                body={"repository_ids": [REPO_ID], "permissions": dict(permissions)},
            )
        except Exception as exc:
            if isinstance(exc, TokenLifecycleError):
                raise
            raise TokenLifecycleError("Failed to mint scoped installation token") from None
        finally:
            app_jwt = None
            jwt_client = None

        # Track minted immediately on HTTP 201 (even if token field is missing/corrupt) so Phase 2 fences.
        if status == 201 and revocation_state is not None:
            revocation_state["minted"] = True
        raw_token = resp.get("token") if isinstance(resp, dict) else None
        if status != 201 or not isinstance(raw_token, str) or not raw_token:
            resp = None
            raw_token = None
            raise TokenLifecycleError(f"Failed to mint scoped installation token (HTTP {status})")

        token = validate_bearer_token_syntax(raw_token, label="Installation token")
        raw_token = None
        token_client = self._client_factory(token)
        primary_exc = None
        revoked = False
        rev_status = None
        try:
            _, expires_at = verify_installation_token_response(resp, permissions, now=ts)
            resp = None
            if revocation_state is not None:
                revocation_state["scope_verified"] = True
                revocation_state["expires_at"] = expires_at
            yield token_client
        except BaseException as exc:
            primary_exc = exc
            raise
        finally:
            resp = None
            revoke_err = None
            try:
                rev_status, _, _ = token_client.request("DELETE", "installation/token")
                revoked = (rev_status == 204)
                if not revoked:
                    revoke_err = TokenRevocationError(f"Failed to revoke installation token (HTTP {rev_status})")
            except BaseException as exc:
                revoke_err = TokenRevocationError("Failed to revoke installation token")
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    revoke_err = exc
            finally:
                token = None
                token_client = None
                if revocation_state is not None:
                    revocation_state["revoked"] = revoked
                    revocation_state["revoke_http_status"] = rev_status
            if revoke_err is not None:
                if primary_exc is not None:
                    if isinstance(revoke_err, (KeyboardInterrupt, SystemExit)):
                        raise revoke_err
                    raise TokenRevocationError("Operation failed and installation token revocation also failed") from None
                raise revoke_err

    @contextlib.contextmanager
    def read_client(self, *, now=None, revocation_state=None):
        with self._scoped_client(
            permissions=MERGE_READ_PERMISSIONS, now=now, revocation_state=revocation_state,
        ) as client:
            yield client

    @contextlib.contextmanager
    def write_client(self, *, now=None, revocation_state=None):
        with self._scoped_client(
            permissions=MERGE_WRITE_PERMISSIONS, now=now, revocation_state=revocation_state,
        ) as client:
            yield client
