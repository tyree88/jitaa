"""Publisher-only credential boundary for the Ephemeral Agents Reviewer GitHub App.

Narrow-scope deterministic publisher that verifies a review artifact, key
hygiene, live PR freshness, immutable workflow trees, and PR comment using a
single-repository read-only installation token, then posts `agent-review` with
a separate single-repository (`metadata: read` + `statuses: write`) token and
revokes every token in `finally`.

Trust-boundary prerequisite: isolating the App key, publisher execution, and
reviewer provenance from an untrusted builder requires an external OS-principal,
VM, or remote service boundary (see `README.md` and `ACTIVATION-PROPOSAL.md`
Step 0); on a single shared OS user or shared `@tyree88` GitHub account, local
file/Keychain controls alone do not block same-UID key theft or provenance
forgery.
"""
import argparse
import base64
import contextlib
import fcntl
import http.client
import json
import math
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

REPO = "tyree88/ephemeral-agents"
REPO_ID = 1499025359
OWNER_ID = 24638772
API_BASE = "https://api.github.com"
STATUS_CONTEXT = "agent-review"
DEFAULT_STATE = Path.home() / ".local/share/ea-reviewer-publisher"
LOCAL_CI_STATE = Path.home() / ".local/share/ea-local-ci"
JWT_TTL_SECONDS = 60
MAX_PEM_BYTES = 8192  # Well below macOS 16 KiB pipe buffer to avoid pipe write deadlock.
MAX_ARTIFACT_BYTES = 65536
MAX_PR_FILES = 3000  # GitHub REST pulls/{n}/files silently caps at 3,000 files.
SECURITY_BIN = "/usr/bin/security"
OPENSSL_BIN = "/usr/bin/openssl"
# GitHub always includes mandatory metadata:read on every repo-scoped installation token.
READ_PERMISSIONS = {
    "metadata": "read",
    "contents": "read",
    "issues": "read",
    "pull_requests": "read",
}
WRITE_PERMISSIONS = {
    "metadata": "read",
    "statuses": "write",
}
HEX40 = re.compile(r"^[0-9a-f]{40}$")
IDENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{2,79}$")
SAFE_KEYCHAIN_TOKEN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
BLOCKED_COMMENT_PATTERNS = (
    re.compile(r"\bblocked\s+for\s+merge\b", re.I),
    re.compile(r"\bverdict\b[^\n]{0,40}\bblocked\b", re.I),
    re.compile(r"\bagent-review\b.*?\bnot\s+set\b", re.I | re.S),
    re.compile(r"\bdo\s+not\s+merge\b", re.I),
    re.compile(r"\bchanges\s+requested\b", re.I),
    re.compile(r"\bnot\s+ready\s+to\s+merge\b", re.I),
)
ARTIFACT_KEYS = {
    "repository", "pr_number", "head_sha", "author", "reviewer",
    "verdict", "blocking_findings", "comment_id", "comment_url", "workflow_audit",
}
FORBIDDEN_KEY_ROOTS = (
    Path("/tmp"), Path("/private/tmp"), Path("/var/tmp"), Path("/private/var/tmp"),
)


class PublishError(RuntimeError):
    """Fail-closed publisher boundary error; must never carry raw credentials."""


def _is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _expect_dict(value, label):
    if not isinstance(value, dict):
        raise PublishError(f"Expected JSON object for {label}")
    return value


def _extract_pem(raw, *, allow_encoded=False):
    if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) > MAX_PEM_BYTES * 2:
        raise PublishError("Private key material size is out of bounds")
    try:
        text = bytes(raw).decode("utf-8", errors="strict").strip()
    except UnicodeDecodeError:
        raise PublishError("Private key material is not valid UTF-8") from None
    if not text:
        raise PublishError("Private key material is empty")
    if "-----BEGIN " not in text:
        if not allow_encoded:
            raise PublishError("Private key file must contain raw PEM markers")
        # macOS `security find-generic-password -w` returns hex for multi-line values
        # and plain text for single-line base64-encoded PEM.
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
                raise PublishError("Private key material is neither PEM, hex PEM, nor base64 PEM") from None
        text = decoded
    if ("-----BEGIN " not in text or "PRIVATE KEY-----" not in text
            or "-----END " not in text):
        raise PublishError("Private key material is missing PEM private key markers")
    pem = (text + "\n").encode("utf-8")
    if len(pem) > MAX_PEM_BYTES:
        raise PublishError("Private key material exceeds size bound")
    return pem


def _is_within(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _forbidden_roots(local_ci_state=None):
    ci_state = (local_ci_state or LOCAL_CI_STATE).resolve(strict=False)
    sys_tmp = Path(tempfile.gettempdir()).resolve(strict=False)
    return tuple({p.resolve(strict=False) for p in (*FORBIDDEN_KEY_ROOTS, sys_tmp, ci_state)})


def _reject_path_symlinks(path):
    """Reject any symlink anywhere along an absolute path (zero symlinks)."""
    cur = Path(path.anchor)
    for part in path.parts[1:]:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except OSError:
            raise PublishError("Private key path or ancestor does not exist") from None
        if stat.S_ISLNK(st.st_mode):
            raise PublishError("Private key path and all ancestors must not be symlinks")


def _open_private_dir_fd(directory, label):
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise PublishError("Platform lacks required O_NOFOLLOW/O_DIRECTORY support")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        dir_fd = os.open(directory, flags)
    except OSError:
        raise PublishError(f"Unable to open {label} directory safely") from None
    try:
        info = os.fstat(dir_fd)
        if not stat.S_ISDIR(info.st_mode):
            raise PublishError(f"{label} is not a directory")
        if info.st_uid != os.getuid() or (info.st_mode & 0o077):
            raise PublishError(f"{label} directory must be private (0700) and owned by this user")
    except BaseException:
        os.close(dir_fd)
        raise
    return dir_fd


def validate_key_file_path(raw_path, *, local_ci_state=None):
    """Reject relative, '..'-containing, symlinked, temp, CI-shared, or git-repo key paths."""
    if not raw_path or not isinstance(raw_path, str):
        raise PublishError("Key file path is required")
    path = Path(raw_path)
    if not path.is_absolute() or ".." in path.parts:
        raise PublishError("Key file path must be canonical absolute without '..'")
    _reject_path_symlinks(path)
    try:
        resolved_parent = path.parent.resolve(strict=True)
    except OSError:
        raise PublishError("Key parent directory cannot be resolved") from None
    resolved = resolved_parent / path.name
    for forbidden in _forbidden_roots(local_ci_state):
        if _is_within(resolved, forbidden):
            raise PublishError("Key file path lies inside a forbidden temporary or CI directory")
    for ancestor in (resolved_parent, *resolved_parent.parents):
        if (ancestor / ".git").exists():
            raise PublishError("Key file path must not lie inside any git repository")
    return resolved


def load_private_key(spec, *, local_ci_state=None):
    """Load App PEM key strictly from macOS Keychain or an isolated private 0600 file."""
    if not isinstance(spec, str) or ":" not in spec:
        raise PublishError("Key spec must be keychain:<service>:<account> or file:<absolute_path>")
    scheme, rest = spec.split(":", 1)
    if scheme == "keychain":
        parts = rest.split(":")
        if len(parts) != 2 or not all(SAFE_KEYCHAIN_TOKEN.fullmatch(part) for part in parts):
            raise PublishError("Invalid keychain spec; expected keychain:<service>:<account>")
        service, account = parts
        try:
            proc = subprocess.run(
                [SECURITY_BIN, "find-generic-password", "-w", "-s", service, "-a", account],
                capture_output=True, check=True, timeout=15,
            )
        except (subprocess.SubprocessError, OSError):
            raise PublishError("Failed to read private key from macOS Keychain") from None
        return _extract_pem(proc.stdout, allow_encoded=True)
    if scheme == "file":
        resolved = validate_key_file_path(rest, local_ci_state=local_ci_state)
        dir_fd = _open_private_dir_fd(resolved.parent, "Key parent")
        fd = None
        try:
            leaf_flags = (
                os.O_RDONLY | os.O_NOFOLLOW
                | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
            )
            try:
                fd = os.open(resolved.name, leaf_flags, dir_fd=dir_fd)
            except OSError:
                raise PublishError("Unable to open private key file safely") from None
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise PublishError("Private key path is not a regular file")
            if info.st_nlink != 1:
                raise PublishError("Private key file must not have hard links")
            if info.st_uid != os.getuid() or (info.st_mode & 0o077):
                raise PublishError("Private key file must be private (0600/0400) and owned by this user")
            if info.st_size == 0 or info.st_size > MAX_PEM_BYTES:
                raise PublishError("Private key file size is out of bounds")
            chunks = []
            total = 0
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_PEM_BYTES:
                    raise PublishError("Private key file exceeds size bound while reading")
                chunks.append(chunk)
        finally:
            if fd is not None:
                os.close(fd)
            os.close(dir_fd)
        return _extract_pem(b"".join(chunks), allow_encoded=False)
    raise PublishError("Unsupported key spec scheme; use keychain: or file:")


def _write_all(fd, data):
    view = memoryview(data)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise PublishError("Short write to signing pipe")
        written += n


def build_app_jwt(app_id, pem_bytes, *, now=None):
    """Sign a short-lived RS256 GitHub App JWT without writing the key to disk."""
    if not _is_positive_int(app_id):
        raise PublishError("App ID must be a positive integer")
    ts = time.time() if now is None else now
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        raise PublishError("Trusted clock timestamp is invalid")
    try:
        finite = math.isfinite(ts)
    except OverflowError:
        finite = False
    if not finite or ts < 30 or ts > 2**53:
        raise PublishError("Trusted clock timestamp is out of bounds")
    if not isinstance(pem_bytes, (bytes, bytearray)) or not (0 < len(pem_bytes) <= MAX_PEM_BYTES):
        raise PublishError("Private key bytes are out of bounds")
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("ascii"))
    payload = _b64url(json.dumps(
        {"iat": int(ts) - 30, "exp": int(ts) + JWT_TTL_SECONDS, "iss": str(app_id)},
        separators=(",", ":"),
    ).encode("ascii"))
    signing_input = f"{header}.{payload}".encode("ascii")
    try:
        r_fd, w_fd = os.pipe()
    except OSError:
        raise PublishError("Failed to create signing pipe") from None
    try:
        try:
            _write_all(w_fd, pem_bytes)
        except OSError:
            raise PublishError("Failed to write key to signing pipe") from None
        os.close(w_fd)
        w_fd = None
        try:
            proc = subprocess.run(
                [OPENSSL_BIN, "dgst", "-sha256", "-sign", f"/dev/fd/{r_fd}"],
                input=signing_input, capture_output=True, check=True, timeout=15,
                pass_fds=(r_fd,),
            )
        except (subprocess.SubprocessError, OSError):
            raise PublishError("Failed to sign GitHub App JWT with openssl") from None
    finally:
        os.close(r_fd)
        if w_fd is not None:
            os.close(w_fd)
    if not proc.stdout:
        raise PublishError("Empty JWT signature")
    return f"{header}.{payload}.{_b64url(proc.stdout)}"


def validate_artifact(artifact):
    """Fail closed on malformed, self-reviewed, non-passing, or blocking artifacts."""
    if not isinstance(artifact, dict) or set(artifact.keys()) != ARTIFACT_KEYS:
        raise PublishError("Review artifact must match the exact required schema")
    if artifact["repository"] != REPO:
        raise PublishError("Review artifact repository does not match approved repo")
    pr_number = artifact["pr_number"]
    if not _is_positive_int(pr_number):
        raise PublishError("PR number must be a positive integer")
    head_sha = artifact["head_sha"]
    if not isinstance(head_sha, str) or not HEX40.fullmatch(head_sha):
        raise PublishError("Head SHA must be a 40-character lowercase hex digest")
    for field in ("author", "reviewer"):
        val = artifact[field]
        if not isinstance(val, str) or val != val.strip() or not IDENT_RE.fullmatch(val):
            raise PublishError(f"Invalid {field} identifier")
    if artifact["reviewer"].lower() == artifact["author"].lower():
        raise PublishError("Reviewer must be distinct from the author")
    if artifact["verdict"] != "pass":
        raise PublishError("Only a passing review artifact may publish agent-review=success")
    if artifact["blocking_findings"] != []:
        raise PublishError("Blocking findings must be empty before publishing success")
    comment_id = artifact["comment_id"]
    if not _is_positive_int(comment_id):
        raise PublishError("Review comment ID must be a positive integer")
    expected_url = f"https://github.com/{REPO}/pull/{pr_number}#issuecomment-{comment_id}"
    if artifact["comment_url"] != expected_url:
        raise PublishError("Review comment URL does not match PR and comment ID")
    wf = artifact["workflow_audit"]
    if wf is not None:
        if (not isinstance(wf, dict)
                or set(wf.keys()) != {"reviewed", "no_check_weakened", "files"}
                or wf["reviewed"] is not True or wf["no_check_weakened"] is not True
                or not isinstance(wf["files"], list)
                or not all(isinstance(p, str) and (p == ".github/workflows" or p.startswith(".github/workflows/"))
                           for p in wf["files"])
                or len(set(wf["files"])) != len(wf["files"])):
            raise PublishError("Malformed workflow_audit attestation")
    return artifact


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise PublishError(f"GitHub API redirect (HTTP {code}) refused")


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


class GitHubClient:
    """Minimal stdlib HTTPS client: no proxies, no redirects, pinned host, no token logs."""

    def __init__(self, api_base=API_BASE, timeout=30, *, opener=None):
        parsed = urllib.parse.urlsplit(api_base.rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc:
            raise PublishError("API base must be an https:// origin")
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
                raise PublishError("Refused request to unapproved URL origin")
            return path
        url = f"{self.api_base}/{path.lstrip('/')}"
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != self._netloc:
            raise PublishError("Refused request to unapproved URL origin")
        return url

    def request(self, method, path, *, token, body=None):
        url = self._resolve_url(path)
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ea-reviewer-publisher/1",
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
        except PublishError:
            raise
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:
                pass
            raise PublishError(f"GitHub API {method} request failed with HTTP {exc.code}") from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, json.JSONDecodeError, UnicodeDecodeError):
            raise PublishError(f"GitHub API {method} request failed") from None

    def get_json(self, path, *, token):
        _, _, data = self.request("GET", path, token=token)
        return data

    def get_pages(self, path, *, token):
        items = []
        next_url = path
        for _ in range(50):
            _, headers, page = self.request("GET", next_url, token=token)
            if not isinstance(page, list):
                raise PublishError("Expected paginated list response from GitHub API")
            items.extend(page)
            link = headers.get("Link") or headers.get("link") or ""
            match = re.search(r'<([^>]+)>;\s*rel="next"', link)
            if not match:
                return items
            next_url = match.group(1)
            if not next_url.startswith(self.api_base + "/"):
                raise PublishError("Unexpected pagination host")
        raise PublishError("Exceeded pagination page bound")


def _verify_token_scope(resp, expected_permissions):
    if not isinstance(resp, dict) or not isinstance(resp.get("token"), str) or not resp["token"]:
        raise PublishError("Installation token response missing token")
    if resp.get("repository_selection") != "selected":
        raise PublishError("Installation token repository_selection must be 'selected'")
    if resp.get("permissions") != expected_permissions:
        raise PublishError("Installation token permissions did not match requested narrow scope")
    repos = resp.get("repositories")
    if (not isinstance(repos, list) or len(repos) != 1 or not isinstance(repos[0], dict)
            or not _is_positive_int(repos[0].get("id")) or repos[0]["id"] != REPO_ID):
        raise PublishError("Installation token was not restricted to the single approved repository")
    if "full_name" in repos[0] and repos[0]["full_name"] != REPO:
        raise PublishError("Installation token repository full_name did not match approved repository")


@contextlib.contextmanager
def scoped_installation_token(client, *, app_id, installation_id, pem_bytes, permissions,
                              now=None, revocation_state=None):
    """Mint a narrow single-repo installation token and unconditionally revoke it on exit."""
    if not _is_positive_int(installation_id):
        raise PublishError("Installation ID must be a positive integer")
    app_jwt = build_app_jwt(app_id, pem_bytes, now=now)
    status, _, resp = client.request(
        "POST", f"app/installations/{installation_id}/access_tokens",
        token=app_jwt,
        body={"repository_ids": [REPO_ID], "permissions": permissions},
    )
    del app_jwt
    token = resp.get("token") if isinstance(resp, dict) else None
    if status != 201 or not isinstance(token, str) or not token:
        raise PublishError("Failed to mint scoped installation token")
    primary_exc = None
    revoked = False
    try:
        _verify_token_scope(resp, permissions)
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
                revoke_err = PublishError("Failed to revoke scoped installation token")
        except BaseException as exc:
            revoke_err = exc
        finally:
            del token
            if revocation_state is not None:
                revocation_state["revoked"] = revoked
        if revoke_err is not None:
            if primary_exc is not None:
                raise PublishError(f"{primary_exc}; token revocation also failed") from None
            if isinstance(revoke_err, PublishError):
                raise revoke_err
            raise PublishError("Failed to revoke scoped installation token") from None


def _is_workflow_path(path):
    return isinstance(path, str) and (path == ".github/workflows" or path.startswith(".github/workflows/"))


def _workflow_tree_entries(client, read_token, commit_sha):
    tree = _expect_dict(
        client.get_json(f"repos/{REPO}/git/trees/{commit_sha}?recursive=1", token=read_token),
        f"git tree {commit_sha}",
    )
    if tree.get("truncated") is not False:
        raise PublishError("Git tree response was truncated; cannot verify workflow changes safely")
    entries = tree.get("tree")
    if not isinstance(entries, list):
        raise PublishError("Git tree entries missing")
    result = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") == "tree":
            continue
        path = entry.get("path")
        if _is_workflow_path(path):
            result[path] = (entry.get("mode"), entry.get("type"), entry.get("sha"))
    return result


def verify_live_pr(client, read_token, artifact):
    """Independently verify repo, PR state, live dev base, merge parents, workflows, and comment."""
    repo = _expect_dict(client.get_json(f"repos/{REPO}", token=read_token), "repository")
    if (repo.get("id") != REPO_ID or repo.get("private") is not True
            or _expect_dict(repo.get("owner"), "repo owner").get("id") != OWNER_ID):
        raise PublishError("Repository identity or visibility changed")

    pr_num = artifact["pr_number"]
    head_sha = artifact["head_sha"]
    pr = _expect_dict(client.get_json(f"repos/{REPO}/pulls/{pr_num}", token=read_token), "pull request")
    base = _expect_dict(pr.get("base"), "pr base")
    head = _expect_dict(pr.get("head"), "pr head")
    if (pr.get("number") != pr_num or pr.get("state") != "open" or pr.get("draft") is not False
            or pr.get("mergeable") is False
            or _expect_dict(pr.get("user"), "pr user").get("id") != OWNER_ID
            or base.get("ref") != "dev"
            or _expect_dict(base.get("repo"), "base repo").get("id") != REPO_ID
            or _expect_dict(head.get("repo"), "head repo").get("id") != REPO_ID
            or head.get("sha") != head_sha):
        raise PublishError("Pull request is closed, draft, unmergeable, mismatched, or not targeting dev")

    changed_files_count = pr.get("changed_files")
    if (not isinstance(changed_files_count, int) or isinstance(changed_files_count, bool)
            or changed_files_count < 0 or changed_files_count >= MAX_PR_FILES):
        raise PublishError("Pull request changed_files count missing or exceeds safe audit bound")

    dev_ref = _expect_dict(client.get_json(f"repos/{REPO}/git/ref/heads/dev", token=read_token), "dev ref")
    dev_obj = _expect_dict(dev_ref.get("object"), "dev ref object")
    dev_sha = dev_obj.get("sha")
    if dev_obj.get("type") != "commit" or not isinstance(dev_sha, str) or not HEX40.fullmatch(dev_sha):
        raise PublishError("Invalid live dev ref")
    if base.get("sha") != dev_sha or head_sha == dev_sha:
        raise PublishError("Pull request base SHA does not match live dev or has zero diff")

    comp = _expect_dict(
        client.get_json(f"repos/{REPO}/compare/{dev_sha}...{head_sha}", token=read_token),
        "compare",
    )
    if (comp.get("status") != "ahead"
            or _expect_dict(comp.get("base_commit"), "compare base_commit").get("sha") != dev_sha
            or _expect_dict(comp.get("merge_base_commit"), "compare merge_base_commit").get("sha") != dev_sha):
        raise PublishError("Pull request head is not strictly ahead of live dev")

    merge_sha = pr.get("merge_commit_sha")
    if not isinstance(merge_sha, str) or not HEX40.fullmatch(merge_sha):
        raise PublishError("Pull request has no valid merge_commit_sha")
    merge_commit = _expect_dict(
        client.get_json(f"repos/{REPO}/git/commits/{merge_sha}", token=read_token),
        "merge commit",
    )
    parents = [p.get("sha") for p in (merge_commit.get("parents") or []) if isinstance(p, dict)]
    if merge_commit.get("sha") != merge_sha or parents != [dev_sha, head_sha]:
        raise PublishError("Pull request test-merge parents do not match live dev and head")

    # Verify workflow changes against BOTH pulls/{n}/files (exact count) AND immutable git trees.
    files = client.get_pages(f"repos/{REPO}/pulls/{pr_num}/files?per_page=100", token=read_token)
    if len(files) != changed_files_count:
        raise PublishError("Pull request files listing count did not match PR changed_files")
    pr_after = _expect_dict(client.get_json(f"repos/{REPO}/pulls/{pr_num}", token=read_token), "pull request recheck")
    if (_expect_dict(pr_after.get("head"), "pr recheck head").get("sha") != head_sha
            or pr_after.get("merge_commit_sha") != merge_sha):
        raise PublishError("Pull request head moved during workflow file verification")

    dev_wf = _workflow_tree_entries(client, read_token, dev_sha)
    head_wf = _workflow_tree_entries(client, read_token, head_sha)
    tree_changed_wf = {
        path for path in (set(dev_wf) | set(head_wf))
        if dev_wf.get(path) != head_wf.get(path)
    }
    pr_changed_wf = {
        path for entry in files if isinstance(entry, dict)
        for path in (entry.get("filename"), entry.get("previous_filename"))
        if _is_workflow_path(path)
    }
    changed_workflows = sorted(tree_changed_wf | pr_changed_wf)
    wf_audit = artifact["workflow_audit"]
    if changed_workflows:
        if wf_audit is None or sorted(wf_audit["files"]) != changed_workflows:
            raise PublishError("Workflow files changed without matching workflow_audit attestation")
    elif wf_audit is not None and wf_audit["files"]:
        raise PublishError("workflow_audit lists workflow files that were not changed by the PR")

    comment = _expect_dict(
        client.get_json(f"repos/{REPO}/issues/comments/{artifact['comment_id']}", token=read_token),
        "review comment",
    )
    expected_issue_url = f"{API_BASE}/repos/{REPO}/issues/{pr_num}"
    body = comment.get("body")
    sha_pat = re.compile(rf"(?<![0-9a-fA-F]){re.escape(head_sha)}(?![0-9a-fA-F])")
    rev_pat = re.compile(rf"(?<!\w){re.escape(artifact['reviewer'])}(?!\w)")
    if (comment.get("id") != artifact["comment_id"]
            or _expect_dict(comment.get("user"), "comment user").get("id") != OWNER_ID
            or comment.get("issue_url") != expected_issue_url
            or comment.get("html_url") != artifact["comment_url"]
            or not isinstance(body, str)
            or not sha_pat.search(body)
            or not rev_pat.search(body)):
        raise PublishError("Review comment does not match PR, owner, exact head SHA, and named reviewer")
    if any(pattern.search(body) for pattern in BLOCKED_COMMENT_PATTERNS):
        raise PublishError("Review comment indicates blocked/do-not-merge status")

    return {
        "dev_sha": dev_sha,
        "merge_commit_sha": merge_sha,
        "changed_workflows": changed_workflows,
    }


def _open_audit_dir(state_dir):
    state_path = Path(state_dir)
    if not state_path.is_absolute() or ".." in state_path.parts:
        raise PublishError("Publisher state directory must be a canonical absolute path")
    if state_path.is_symlink():
        raise PublishError("Publisher state directory must not be a symlink")
    if not state_path.exists():
        try:
            state_path.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(state_path, 0o700)
        except OSError:
            raise PublishError("Unable to create private publisher state directory") from None
    return _open_private_dir_fd(state_path, "Publisher state")


def _append_audit_locked(dir_fd, entry):
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open("audit.jsonl", flags, 0o600, dir_fd=dir_fd)
    except OSError:
        raise PublishError("Unable to open audit log safely") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
            raise PublishError("Audit log must be a private (0600) regular file owned by this user")
        line = (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8")
        _write_all(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _publisher_lock(state_dir):
    dir_fd = _open_audit_dir(state_dir)
    lock_fd = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        try:
            lock_fd = os.open("lock", flags, 0o600, dir_fd=dir_fd)
        except OSError:
            raise PublishError("Unable to open publisher lock safely") from None
        info = os.fstat(lock_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
            raise PublishError("Publisher lock must be a private regular file")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        yield dir_fd
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(dir_fd)


def publish_review(artifact, *, app_id, installation_id, key_spec, dry_run=False,
                   state_dir=DEFAULT_STATE, client=None, local_ci_state=None, now=None):
    """Validate artifact & live PR, then publish exact-head `agent-review` status."""
    validate_artifact(artifact)
    pem_bytes = load_private_key(key_spec, local_ci_state=local_ci_state)
    gh = client or GitHubClient()
    with _publisher_lock(state_dir) as dir_fd:
        with scoped_installation_token(
            gh, app_id=app_id, installation_id=installation_id,
            pem_bytes=pem_bytes, permissions=READ_PERMISSIONS, now=now,
        ) as read_token:
            live = verify_live_pr(gh, read_token, artifact)

        description = f"Reviewed by {artifact['reviewer']}, not the author"[:140]
        status_id = None
        write_revocation = {"revoked": True}
        write_error = None
        if not dry_run:
            write_revocation["revoked"] = False
            try:
                with scoped_installation_token(
                    gh, app_id=app_id, installation_id=installation_id,
                    pem_bytes=pem_bytes, permissions=WRITE_PERMISSIONS, now=now,
                    revocation_state=write_revocation,
                ) as write_token:
                    code, _, created = gh.request(
                        "POST", f"repos/{REPO}/statuses/{artifact['head_sha']}",
                        token=write_token,
                        body={
                            "state": "success",
                            "context": STATUS_CONTEXT,
                            "description": description,
                            "target_url": artifact["comment_url"],
                        },
                    )
                    if (code != 201 or not isinstance(created, dict)
                            or created.get("context") != STATUS_CONTEXT):
                        raise PublishError("Unexpected response while publishing commit status")
                    status_id = created.get("id")
            except BaseException as exc:
                write_error = exc
                if status_id is None:
                    raise

        record = {
            "timestamp": int(time.time() if now is None else now),
            "repository": REPO,
            "pr_number": artifact["pr_number"],
            "head_sha": artifact["head_sha"],
            "dev_sha": live["dev_sha"],
            "merge_commit_sha": live["merge_commit_sha"],
            "reviewer": artifact["reviewer"],
            "author": artifact["author"],
            "comment_id": artifact["comment_id"],
            "changed_workflows": live["changed_workflows"],
            "context": STATUS_CONTEXT,
            "state": "dry-run" if dry_run else "success",
            "status_id": status_id,
            "token_revoked": bool(write_revocation["revoked"]),
        }
        _append_audit_locked(dir_fd, record)
        if write_error is not None:
            raise write_error
        return record


def _strict_json_loads(raw_text):
    def no_dups(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise PublishError("Duplicate key in JSON artifact")
            obj[key] = value
        return obj

    def reject_constant(token):
        raise PublishError(f"Non-standard JSON constant {token} refused")

    return json.loads(raw_text, object_pairs_hook=no_dups, parse_constant=reject_constant)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path, help="Path to JSON review artifact")
    parser.add_argument("--app-id", type=int, required=True)
    parser.add_argument("--installation-id", type=int, required=True)
    parser.add_argument("--key-spec", required=True,
                        help="keychain:<service>:<account> or file:<isolated_abs_0600_path>")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--dry-run", action="store_true",
                        help="Verify artifact and live PR via read-only token without posting status")
    args = parser.parse_args(argv)
    os.umask(0o077)
    data = args.artifact.read_bytes()
    if len(data) > MAX_ARTIFACT_BYTES:
        raise PublishError("Review artifact exceeds size bound")
    artifact = _strict_json_loads(data.decode("utf-8"))
    record = publish_review(
        artifact, app_id=args.app_id, installation_id=args.installation_id,
        key_spec=args.key_spec, dry_run=args.dry_run, state_dir=args.state_dir,
    )
    print(json.dumps(record, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (PublishError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"Publisher refused: {exc}", file=sys.stderr)
        sys.exit(1)
