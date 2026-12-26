"""Publisher-only credential boundary for the Ephemeral Agents Reviewer GitHub App.

Reviewers never hold the GitHub App private key or mint installation tokens.
They produce a structured review JSON artifact and post a review comment naming
themselves and the exact head commit. This host-owned, deterministic publisher
independently verifies the artifact, key boundary, live PR freshness, workflow
audit attestation, and PR comment before minting a single-repository,
statuses-write-only installation token, posting `agent-review`, and revoking
the token in `finally`.
"""
import argparse
import base64
import contextlib
import fcntl
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

REPO = "tyree88/ephemeral-agents"
REPO_ID = 1499025359
OWNER_ID = 24638772
API_BASE = "https://api.github.com"
STATUS_CONTEXT = "agent-review"
DEFAULT_STATE = Path.home() / ".local/share/ea-reviewer-publisher"
LOCAL_CI_STATE = Path.home() / ".local/share/ea-local-ci"
JWT_TTL_SECONDS = 60
MAX_PEM_BYTES = 16384
READ_PERMISSIONS = {"contents": "read", "issues": "read", "pull_requests": "read"}
WRITE_PERMISSIONS = {"statuses": "write"}
HEX40 = re.compile(r"^[0-9a-f]{40}$")
SAFE_KEYCHAIN_TOKEN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
BLOCKED_COMMENT_PATTERNS = (
    re.compile(r"\bblocked\s+for\s+merge\b", re.I),
    re.compile(r"\bagent-review\b.*\bnot\s+set\b", re.I),
    re.compile(r"\bdo\s+not\s+merge\b", re.I),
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


def _extract_pem(raw):
    text = raw.decode("utf-8", errors="strict").strip()
    if not text:
        raise PublishError("Private key material is empty")
    if "-----BEGIN " not in text:
        # macOS Keychain stores multi-line PEM safely when single-line base64-encoded.
        try:
            decoded = base64.b64decode(text, validate=True).decode("utf-8", errors="strict").strip()
        except Exception as exc:
            raise PublishError("Private key material is neither PEM nor valid base64 PEM") from exc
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


def validate_key_file_path(raw_path, *, local_ci_state=None):
    """Reject relative, symlinked, temp, CI-shared, git-repo, or non-private key paths."""
    if not raw_path or not isinstance(raw_path, str):
        raise PublishError("Key file path is required")
    path = Path(raw_path)
    if not path.is_absolute():
        raise PublishError("Key file path must be absolute")
    if path.is_symlink() or path.parent.is_symlink():
        raise PublishError("Key file and its parent directory must not be symlinks")
    resolved_parent = path.parent.resolve(strict=True)
    resolved = resolved_parent / path.name
    for forbidden in _forbidden_roots(local_ci_state):
        if _is_within(resolved, forbidden):
            raise PublishError("Key file path lies inside a forbidden temporary or CI directory")
    for ancestor in (resolved_parent, *resolved_parent.parents):
        if (ancestor / ".git").exists():
            raise PublishError("Key file path must not lie inside any git repository")
    parent_stat = os.lstat(path.parent)
    if not stat.S_ISDIR(parent_stat.st_mode):
        raise PublishError("Key parent is not a directory")
    if parent_stat.st_uid != os.getuid() or (parent_stat.st_mode & 0o077):
        raise PublishError("Key parent directory must be private (0700) and owned by this user")
    return path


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
                ["security", "find-generic-password", "-w", "-s", service, "-a", account],
                capture_output=True, check=True, timeout=15,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise PublishError("Failed to read private key from macOS Keychain") from None
        return _extract_pem(proc.stdout)
    if scheme == "file":
        path = validate_key_file_path(rest, local_ci_state=local_ci_state)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags)
        except OSError:
            raise PublishError("Unable to open private key file safely") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise PublishError("Private key path is not a regular file")
            if info.st_uid != os.getuid() or (info.st_mode & 0o077):
                raise PublishError("Private key file must be private (0600/0400) and owned by this user")
            if info.st_size == 0 or info.st_size > MAX_PEM_BYTES:
                raise PublishError("Private key file size is out of bounds")
            raw = os.read(fd, MAX_PEM_BYTES + 1)
        finally:
            os.close(fd)
        return _extract_pem(raw)
    raise PublishError("Unsupported key spec scheme; use keychain: or file:")


def build_app_jwt(app_id, pem_bytes, *, now=None):
    """Sign a short-lived RS256 GitHub App JWT without writing the key to disk."""
    if not _is_positive_int(app_id):
        raise PublishError("App ID must be a positive integer")
    ts = time.time() if now is None else now
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts) or ts <= 0:
        raise PublishError("Trusted clock timestamp is invalid")
    if not isinstance(pem_bytes, (bytes, bytearray)) or not (0 < len(pem_bytes) <= MAX_PEM_BYTES):
        raise PublishError("Private key bytes are out of bounds")
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("ascii"))
    payload = _b64url(json.dumps(
        {"iat": int(ts) - 30, "exp": int(ts) + JWT_TTL_SECONDS, "iss": str(app_id)},
        separators=(",", ":"),
    ).encode("ascii"))
    signing_input = f"{header}.{payload}".encode("ascii")
    r_fd, w_fd = os.pipe()
    os.set_inheritable(r_fd, True)
    try:
        os.write(w_fd, pem_bytes)
        os.close(w_fd)
        w_fd = None
        try:
            proc = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", f"/dev/fd/{r_fd}"],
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
        if (not isinstance(val, str) or not val.strip() or val != val.strip()
                or len(val) > 80 or any(ord(ch) < 32 for ch in val)):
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
                or not all(isinstance(p, str) and p.startswith(".github/workflows/") for p in wf["files"])
                or len(set(wf["files"])) != len(wf["files"])):
            raise PublishError("Malformed workflow_audit attestation")
    return artifact


class GitHubClient:
    """Minimal stdlib HTTPS client for GitHub REST API; never logs bearer tokens."""

    def __init__(self, api_base=API_BASE, timeout=30):
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout

    def request(self, method, path, *, token, body=None):
        url = path if path.startswith("https://") else f"{self.api_base}/{path.lstrip('/')}"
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
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                parsed = json.loads(raw.decode("utf-8")) if raw else None
                return resp.status, dict(resp.headers.items()), parsed
        except urllib.error.HTTPError as exc:
            raise PublishError(f"GitHub API {method} {path} failed with HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, json.JSONDecodeError):
            raise PublishError(f"GitHub API {method} {path} failed") from None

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
    actual_perms = resp.get("permissions")
    if actual_perms != expected_permissions:
        raise PublishError("Installation token permissions did not match requested narrow scope")
    repos = resp.get("repositories")
    if not isinstance(repos, list) or [r.get("id") for r in repos if isinstance(r, dict)] != [REPO_ID]:
        raise PublishError("Installation token was not restricted to the single approved repository")


@contextlib.contextmanager
def scoped_installation_token(client, *, app_id, installation_id, pem_bytes, permissions, now=None):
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
    if status != 201 or not token:
        raise PublishError("Failed to mint scoped installation token")
    revoked = False
    try:
        _verify_token_scope(resp, permissions)
        yield token
    finally:
        try:
            rev_status, _, _ = client.request("DELETE", "installation/token", token=token)
            revoked = (rev_status == 204)
        finally:
            del token
        if not revoked:
            raise PublishError("Failed to revoke scoped installation token")


def verify_live_pr(client, read_token, artifact):
    """Independently verify repo, PR state, live dev base, merge parents, workflows, and comment."""
    repo = client.get_json(f"repos/{REPO}", token=read_token)
    if (repo.get("id") != REPO_ID or repo.get("private") is not True
            or (repo.get("owner") or {}).get("id") != OWNER_ID):
        raise PublishError("Repository identity or visibility changed")

    pr_num = artifact["pr_number"]
    head_sha = artifact["head_sha"]
    pr = client.get_json(f"repos/{REPO}/pulls/{pr_num}", token=read_token)
    if (pr.get("number") != pr_num or pr.get("state") != "open" or pr.get("draft") is not False
            or (pr.get("user") or {}).get("id") != OWNER_ID
            or (pr.get("base") or {}).get("ref") != "dev"
            or ((pr.get("base") or {}).get("repo") or {}).get("id") != REPO_ID
            or ((pr.get("head") or {}).get("repo") or {}).get("id") != REPO_ID
            or (pr.get("head") or {}).get("sha") != head_sha):
        raise PublishError("Pull request is closed, draft, mismatched, or not targeting dev")

    dev_ref = client.get_json(f"repos/{REPO}/git/ref/heads/dev", token=read_token)
    dev_obj = dev_ref.get("object") or {}
    dev_sha = dev_obj.get("sha")
    if dev_obj.get("type") != "commit" or not isinstance(dev_sha, str) or not HEX40.fullmatch(dev_sha):
        raise PublishError("Invalid live dev ref")
    if (pr.get("base") or {}).get("sha") != dev_sha:
        raise PublishError("Pull request base SHA does not match live dev")

    comp = client.get_json(f"repos/{REPO}/compare/{dev_sha}...{head_sha}", token=read_token)
    if (comp.get("status") not in ("ahead", "identical")
            or (comp.get("base_commit") or {}).get("sha") != dev_sha
            or (comp.get("merge_base_commit") or {}).get("sha") != dev_sha):
        raise PublishError("Pull request head does not contain live dev")

    merge_sha = pr.get("merge_commit_sha")
    if not isinstance(merge_sha, str) or not HEX40.fullmatch(merge_sha):
        raise PublishError("Pull request has no valid merge_commit_sha")
    merge_commit = client.get_json(f"repos/{REPO}/git/commits/{merge_sha}", token=read_token)
    parents = [p.get("sha") for p in (merge_commit.get("parents") or []) if isinstance(p, dict)]
    if merge_commit.get("sha") != merge_sha or parents != [dev_sha, head_sha]:
        raise PublishError("Pull request test-merge parents do not match live dev and head")

    files = client.get_pages(f"repos/{REPO}/pulls/{pr_num}/files?per_page=100", token=read_token)
    changed_workflows = sorted({
        path for entry in files if isinstance(entry, dict)
        for path in (entry.get("filename"), entry.get("previous_filename"))
        if isinstance(path, str) and path.startswith(".github/workflows/")
    })
    wf_audit = artifact["workflow_audit"]
    if changed_workflows:
        if wf_audit is None or sorted(wf_audit["files"]) != changed_workflows:
            raise PublishError("Workflow files changed without matching workflow_audit attestation")
    elif wf_audit is not None and wf_audit["files"]:
        raise PublishError("workflow_audit lists workflow files that were not changed by the PR")

    comment = client.get_json(
        f"repos/{REPO}/issues/comments/{artifact['comment_id']}", token=read_token,
    )
    expected_issue_url = f"{API_BASE}/repos/{REPO}/issues/{pr_num}"
    body = comment.get("body") or ""
    if (comment.get("issue_url") != expected_issue_url
            or comment.get("html_url") != artifact["comment_url"]
            or head_sha not in body
            or artifact["reviewer"] not in body):
        raise PublishError("Review comment does not match PR, exact head SHA, and named reviewer")
    if any(pattern.search(body) for pattern in BLOCKED_COMMENT_PATTERNS):
        raise PublishError("Review comment indicates blocked/do-not-merge status")

    return {
        "dev_sha": dev_sha,
        "merge_commit_sha": merge_sha,
        "changed_workflows": changed_workflows,
    }


def _append_audit(state_dir, entry):
    os.umask(0o077)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if state_dir.stat().st_mode & 0o077:
        raise PublishError("Publisher state directory must be private (0700)")
    lock_path = state_dir / "lock"
    audit_path = state_dir / "audit.jsonl"
    with lock_path.open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with audit_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry, sort_keys=True) + "\n")
            log.flush()


def publish_review(artifact, *, app_id, installation_id, key_spec, dry_run=False,
                   state_dir=DEFAULT_STATE, client=None, local_ci_state=None, now=None):
    """Validate artifact & live PR, then publish exact-head `agent-review` status."""
    validate_artifact(artifact)
    pem_bytes = load_private_key(key_spec, local_ci_state=local_ci_state)
    gh = client or GitHubClient()
    with scoped_installation_token(
        gh, app_id=app_id, installation_id=installation_id,
        pem_bytes=pem_bytes, permissions=READ_PERMISSIONS, now=now,
    ) as read_token:
        live = verify_live_pr(gh, read_token, artifact)

    description = f"Reviewed by {artifact['reviewer']}, not the author"[:140]
    status_id = None
    if not dry_run:
        with scoped_installation_token(
            gh, app_id=app_id, installation_id=installation_id,
            pem_bytes=pem_bytes, permissions=WRITE_PERMISSIONS, now=now,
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
            if code != 201 or not isinstance(created, dict) or created.get("context") != STATUS_CONTEXT:
                raise PublishError("Unexpected response while publishing commit status")
            status_id = created.get("id")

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
        "token_revoked": True,
    }
    _append_audit(Path(state_dir), record)
    return record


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
    artifact = json.loads(args.artifact.read_text(encoding="utf-8"))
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
