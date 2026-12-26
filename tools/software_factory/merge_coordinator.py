"""Single serialized dev-only merge coordinator for the ephemeral-agents factory.

Enforces AGENTS.md branch rules and merge-time freshness:
- Agents never merge into `main`; only PRs targeting `dev` are eligible.
- A host kill-switch file (`STOP`) halts all merge work before any API call.
- A private host lock (`0700` dir, `flock`) serializes cooperating coordinators.
- Every candidate is re-verified live at merge time: repo identity, open
  non-draft clean PR, exact head SHA, live `dev` base, strictly ahead compare,
  exact `[dev, head]` test-merge parents, all five GitHub Actions required
  checks (`app.id == 15368`), `agent-review=success` status (with optional
  pinned reviewer App identity), and immutable Git Tree workflow-change audit.
- Writes durable `fsync`-backed state (`merging` -> `merged`/`merge-error`/
  `uncertain`). Any `merging` or `uncertain` record fences all future runs
  until an operator reconciles it; duplicate `(pr, head, dev)` retries are
  refused. Defaults to read-only `--dry-run` unless `--execute` is passed.
"""
import argparse
import contextlib
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

REPO = "tyree88/ephemeral-agents"
REPO_ID = 1499025359
OWNER_ID = 24638772
ACTIONS_APP_ID = 15368
API_BASE = "https://api.github.com"
STATUS_CONTEXT = "agent-review"
REQUIRED_CHECKS = (
    "acceptance",
    "rust-decisions",
    "rust-python-binding",
    "postgres",
    "playground",
)
DEFAULT_STATE = Path.home() / ".local/share/ea-merge-coordinator"
MAX_PR_FILES = 3000
HEX40 = re.compile(r"^[0-9a-f]{40}$")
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


def _expect_dict(value, label):
    if not isinstance(value, dict):
        raise MergeRefusedError(f"Expected JSON object for {label}")
    return value


def _is_workflow_path(path):
    return isinstance(path, str) and (path == ".github/workflows" or path.startswith(".github/workflows/"))


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MergeRefusedError(f"GitHub API redirect (HTTP {code}) refused")


class GitHubHttpsClient:
    """Minimal pinned-origin HTTPS client: no proxies, no redirects, no token logs."""

    def __init__(self, *, token, api_base=API_BASE, timeout=30, opener=None):
        if not isinstance(token, str) or not token.strip():
            raise MergeRefusedError("Bearer token is required for HTTPS GitHub client")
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
            exc.close()
            return code, {}, None
        except (urllib.error.URLError, OSError, json.JSONDecodeError, UnicodeDecodeError):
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


def verify_merge_candidate(client, *, pr_number, head_sha, reviewer_bot_id=None,
                           reviewer_bot_login=None, workflow_review_comment_id=None):
    """Independently verify every merge-time precondition for a dev-targeting PR."""
    if not _is_positive_int(pr_number):
        raise MergeRefusedError("PR number must be a positive integer")
    if not isinstance(head_sha, str) or not HEX40.fullmatch(head_sha):
        raise MergeRefusedError("Expected head SHA must be a 40-char lowercase hex digest")

    repo = _expect_dict(client.get_json(f"repos/{REPO}"), "repository")
    if (repo.get("id") != REPO_ID or repo.get("private") is not True
            or _expect_dict(repo.get("owner"), "repo owner").get("id") != OWNER_ID):
        raise MergeRefusedError("Repository identity or visibility changed")

    pr = _expect_dict(client.get_json(f"repos/{REPO}/pulls/{pr_number}"), "pull request")
    base = _expect_dict(pr.get("base"), "pr base")
    head = _expect_dict(pr.get("head"), "pr head")
    if base.get("ref") != "dev":
        raise MergeRefusedError("Coordinator only merges into dev; main releases require maintainer merge")
    if (pr.get("number") != pr_number or pr.get("state") != "open" or pr.get("draft") is not False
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

    # Verify all 5 required GitHub Actions check runs on exact head_sha.
    runs = client.get_pages(f"repos/{REPO}/commits/{head_sha}/check-runs?per_page=100", items_key="check_runs")
    latest_by_name = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        app = run.get("app") if isinstance(run.get("app"), dict) else {}
        if app.get("id") != ACTIONS_APP_ID:
            continue
        if run.get("head_sha") != head_sha:
            continue
        name = run.get("name")
        rid = run.get("id")
        if name in REQUIRED_CHECKS and _is_positive_int(rid):
            prev = latest_by_name.get(name)
            if prev is None or rid > prev["id"]:
                latest_by_name[name] = run
    for name in REQUIRED_CHECKS:
        run = latest_by_name.get(name)
        if not run or run.get("status") != "completed" or run.get("conclusion") != "success":
            raise MergeRefusedError(f"Required GitHub Actions check {name!r} has not passed on {head_sha}")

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
    if reviewer_bot_id is not None or reviewer_bot_login is not None:
        creator = _expect_dict(review_status.get("creator"), "agent-review status creator")
        if creator.get("type") != "Bot":
            raise MergeRefusedError("agent-review status was not published by a GitHub App bot")
        if reviewer_bot_id is not None:
            if not _is_positive_int(reviewer_bot_id):
                raise MergeRefusedError("Configured reviewer_bot_id must be a positive integer")
            if creator.get("id") != reviewer_bot_id:
                raise MergeRefusedError("agent-review status was not published by the pinned Reviewer App bot ID")
        if reviewer_bot_login is not None:
            if not isinstance(reviewer_bot_login, str) or not reviewer_bot_login.endswith("[bot]"):
                raise MergeRefusedError("Configured reviewer_bot_login must be a [bot] login")
            if creator.get("login") != reviewer_bot_login:
                raise MergeRefusedError("agent-review status was not published by the pinned Reviewer App bot login")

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
    tree_changed_wf = {p for p in (set(dev_wf) | set(head_wf)) if dev_wf.get(p) != head_wf.get(p)}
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
        "required_checks": {name: latest_by_name[name]["id"] for name in REQUIRED_CHECKS},
        "review_description": review_status["description"],
    }


def coordinate_merge(*, pr_number, head_sha, execute=False, client=None,
                     state_dir=DEFAULT_STATE, kill_switch=None,
                     reviewer_bot_id=None, reviewer_bot_login=None,
                     workflow_review_comment_id=None, now=None):
    """Run serialized merge verification and (only if execute=True) merge PR into dev."""
    ts = _validate_timestamp(now)
    _check_kill_switch(state_dir, kill_switch=kill_switch)
    if client is None:
        if execute:
            raise MergeRefusedError("An explicit authenticated HTTPS client is required for --execute")
        client = ReadOnlyGhClient()

    with _coordinator_lock(state_dir) as dir_fd:
        _check_kill_switch(state_dir, kill_switch=kill_switch, dir_fd=dir_fd)
        prior_records = _load_records_locked(dir_fd)
        _check_prior_records(prior_records)

        verified = verify_merge_candidate(
            client, pr_number=pr_number, head_sha=head_sha,
            reviewer_bot_id=reviewer_bot_id,
            reviewer_bot_login=reviewer_bot_login,
            workflow_review_comment_id=workflow_review_comment_id,
        )
        _check_prior_records(
            prior_records, pr_number=pr_number, head_sha=head_sha, dev_sha=verified["dev_sha"],
        )

        if not execute:
            record = {**verified, "timestamp": ts, "state": "dry-run-eligible", "merged_sha": None}
            _append_record_locked(dir_fd, record)
            return record

        # Final kill-switch, dev-ref, and PR target/state recheck immediately before PUT /merge.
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
        if (pr_final.get("number") != pr_number or pr_final.get("state") != "open"
                or pr_final.get("draft") is not False or pr_final.get("mergeable") is not True
                or pr_final.get("mergeable_state") != "clean"
                or base_final.get("ref") != "dev" or base_final.get("sha") != verified["dev_sha"]
                or _expect_dict(base_final.get("repo"), "final base repo").get("id") != REPO_ID
                or head_final.get("sha") != head_sha
                or _expect_dict(head_final.get("repo"), "final head repo").get("id") != REPO_ID
                or pr_final.get("merge_commit_sha") != verified["merge_commit_sha"]):
            raise MergeRefusedError("PR target, state, or head changed before merge request; aborting safely")

        _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "merging", "merged_sha": None})
        try:
            code, _, resp = client.request(
                "PUT", f"repos/{REPO}/pulls/{pr_number}/merge",
                body={"sha": head_sha, "merge_method": "merge"},
            )
        except BaseException:
            _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "uncertain", "merged_sha": None})
            raise

        if code == 200 and isinstance(resp, dict) and resp.get("merged") is True and HEX40.fullmatch(str(resp.get("sha", ""))):
            done = {**verified, "timestamp": ts, "state": "merged", "merged_sha": resp["sha"]}
            _append_record_locked(dir_fd, done)
            return done
        if code in (405, 409, 422):
            _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "merge-error", "merged_sha": None, "http_status": code})
            raise MergeRefusedError(f"GitHub refused merge cleanly with HTTP {code}")
        _append_record_locked(dir_fd, {**verified, "timestamp": ts, "state": "uncertain", "merged_sha": None, "http_status": code})
        raise MergeRefusedError(f"Uncertain merge outcome (HTTP {code}); coordinator fenced until reconciled")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", type=int, required=True, help="Pull request number targeting dev")
    parser.add_argument("--head-sha", required=True, help="Exact 40-char PR head commit SHA")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--kill-switch", type=Path, default=None)
    parser.add_argument("--reviewer-bot-id", type=int, default=None,
                        help="Pin expected GitHub App bot creator.id on agent-review commit status")
    parser.add_argument("--reviewer-bot-login", default=None,
                        help="Pin expected GitHub App bot creator.login (e.g. ephemeral-agents-reviewer[bot])")
    parser.add_argument("--workflow-review-comment-id", type=int, default=None)
    parser.add_argument("--execute", action="store_true",
                        help="Perform actual PUT /merge (requires EA_MERGE_TOKEN env var; default is read-only dry-run)")
    args = parser.parse_args(argv)
    os.umask(0o077)
    client = None
    if args.execute:
        token = os.environ.get("EA_MERGE_TOKEN", "")
        if not token:
            raise MergeRefusedError("--execute requires EA_MERGE_TOKEN")
        client = GitHubHttpsClient(token=token)
    result = coordinate_merge(
        pr_number=args.pr, head_sha=args.head_sha, execute=args.execute,
        client=client, state_dir=args.state_dir, kill_switch=args.kill_switch,
        reviewer_bot_id=args.reviewer_bot_id,
        reviewer_bot_login=args.reviewer_bot_login,
        workflow_review_comment_id=args.workflow_review_comment_id,
    )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (MergeRefusedError, ValueError, OSError) as exc:
        print(f"Merge coordinator refused: {exc}", file=sys.stderr)
        sys.exit(1)
