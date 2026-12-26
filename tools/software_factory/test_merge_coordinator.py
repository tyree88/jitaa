"""Unit and negative-control tests for the single dev-only merge coordinator
and its fail-closed trusted-workflow provenance gate.

Covers:
- main-branch refusal & retarget/draft/state/kill-switch changes across every
  pre-dispatch checkpoint (initial PR, mid-verification `pr_after`, final
  `pr_final`, and post-`pr_final` kill switch), plus explicit post-recheck
  TOCTOU race proofs (unprotected server landing on mutated target/base vs
  platform `403`/`405`/`409` rejection and post-dispatch `STOP` race),
- host lock contention and private-dir/symlink/hardlink/permission checks,
- stale base / diverged head / merge-parent checks,
- trusted workflow snapshot & Actions run/job/runner provenance gate:
  - NC-W1: PR self-weakens offline.yml while retaining all 5 context names + app.id 15368
  - NC-W2: PR deletes offline.yml and replaces with shadow workflow emitting all 5 context names
  - NC-W3: PR leaves offline.yml untouched and adds shadow workflow spoofing a required check name
  - NC-W4: PR escapes to ubuntu-latest runner instead of ephemeral local-CI runner
  - NC-W5: Workflow run came from spoofed event (`push`) or stale PR `base.sha`
  - NC-W6: Mixed workflow runs / attempts across the 5 required checks
  - NC-W7: Test-merge commit offline.yml differs from PR head
  - NC-W8: Frozen `--trusted-snapshot` mismatch / tampered snapshot & `--local-ci-state` receipt mismatch
- pinned reviewer bot identity, workflow review comment verification,
- fail-closed U10 merge error handling (corroborated benign 405/409 vs fencing
  uncertain on 422, 403, missing/malformed/oversized/ambiguous/ruleset/in-progress
  bodies, malformed 200, post-error retarget/merged/contradiction/read-failure,
  and zero credential leakage in diagnostics or merges.jsonl),
- unknown-state / corrupted-log / merging / uncertain fencing, bad clocks,
- ReadOnlyGhClient write refusal, and HTTPS client security boundaries.
"""
import base64
import contextlib
import copy
import fcntl
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error

import merge_coordinator as mc

HEAD = "b" * 40
DEV = "d" * 40
MERGE = "a" * 40
LANDED = "c" * 40
BOT_ID = 99901
BOT_LOGIN = "ephemeral-agents-reviewer[bot]"
PINNED = {"reviewer_bot_id": BOT_ID, "reviewer_bot_login": BOT_LOGIN}
RUN_ID = 51879889547
RUN_ATTEMPT = 1
SUITE_ID = 140230984499
TRUSTED_OFFLINE_BYTES = b"name: Offline authorization\n# trusted dev workflow\n"
TRUSTED_OFFLINE_SHA256 = hashlib.sha256(TRUSTED_OFFLINE_BYTES).hexdigest()
TAMPERED_OFFLINE_BYTES = b"name: Offline authorization\n# weakened: run: echo ok\n"
TAMPERED_OFFLINE_SHA256 = hashlib.sha256(TAMPERED_OFFLINE_BYTES).hexdigest()
DEV_BLOB_SHA = mc._git_blob_sha1(TRUSTED_OFFLINE_BYTES)
MOD_BLOB_SHA = mc._git_blob_sha1(TAMPERED_OFFLINE_BYTES)


def _content_payload(raw_bytes, blob_sha, path=mc.REQUIRED_WORKFLOW_PATH):
    return {
        "type": "file",
        "path": path,
        "sha": blob_sha,
        "encoding": "base64",
        "content": base64.b64encode(raw_bytes).decode("ascii") + "\n",
    }


def _make_frozen_snapshot(root: Path, wf_bytes: bytes) -> Path:
    snap = root / "trusted-snap"
    (snap / ".github/workflows").mkdir(parents=True, mode=0o700)
    wf_path = snap / mc.REQUIRED_WORKFLOW_PATH
    wf_path.write_bytes(wf_bytes)
    os.chmod(wf_path, 0o400)
    manifest = {
        "commit_sha": DEV,
        "repo": mc.REPO,
        "repo_id": mc.REPO_ID,
        "files": {mc.REQUIRED_WORKFLOW_PATH: hashlib.sha256(wf_bytes).hexdigest()},
    }
    mp = snap / "MANIFEST.json"
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    os.chmod(mp, 0o400)
    for d in (snap / ".github/workflows", snap / ".github", snap):
        os.chmod(d, 0o500)
    return snap


def _unlock_tree(root: Path):
    if not root.exists():
        return
    for dirpath, _, filenames in os.walk(root, topdown=True, followlinks=False):
        os.chmod(dirpath, 0o700)
        for fn in filenames:
            fp = Path(dirpath) / fn
            if not os.path.islink(fp):
                os.chmod(fp, 0o600)


class FakeMergeClient:
    def __init__(self, *, pr=None, pr_after=None, pr_final=None, pr_post=None,
                 dev_sha=DEV, final_dev_sha=None, post_dev_sha=None, compare=None,
                 merge_commit=None, check_runs=None, jobs_by_id=None, workflow_run=None,
                 attempt_jobs=None, statuses=None, files=None,
                 dev_tree=None, head_tree=None, merge_tree=None,
                 dev_wf_content=None, head_wf_content=None, merge_wf_content=None,
                 comment=None, repo=None, on_pr_read=None, on_dev_read=None,
                 on_merge_put=None,
                 merge_response=(200, {}, {"merged": True, "sha": LANDED})):
        self.calls = []
        self.repo = repo if repo is not None else {"id": mc.REPO_ID, "private": True, "owner": {"id": mc.OWNER_ID}}
        self.files = files if files is not None else [{"filename": "tools/local_ci/controller.py"}]
        self.pr = pr if pr is not None else {
            "number": 336, "state": "open", "draft": False,
            "merged": False, "merged_at": None,
            "mergeable": True, "mergeable_state": "clean",
            "changed_files": len(self.files),
            "user": {"id": mc.OWNER_ID},
            "base": {"ref": "dev", "sha": dev_sha, "repo": {"id": mc.REPO_ID}},
            "head": {"ref": "factory/current-base-guard", "sha": HEAD, "repo": {"id": mc.REPO_ID}},
            "merge_commit_sha": MERGE,
        }
        self.pr_after = pr_after
        self.pr_final = pr_final
        self.pr_post = pr_post
        self._pr_reads = 0
        self.on_pr_read = on_pr_read
        self.on_dev_read = on_dev_read
        self.on_merge_put = on_merge_put
        self.dev_sha = dev_sha
        self.final_dev_sha = final_dev_sha if final_dev_sha is not None else dev_sha
        self.post_dev_sha = post_dev_sha if post_dev_sha is not None else self.final_dev_sha
        self._dev_reads = 0
        self.compare = compare if compare is not None else {
            "status": "ahead",
            "base_commit": {"sha": dev_sha},
            "merge_base_commit": {"sha": dev_sha},
        }
        self.merge_commit = merge_commit if merge_commit is not None else {
            "sha": MERGE, "parents": [{"sha": dev_sha}, {"sha": HEAD}],
        }
        self.check_runs = check_runs if check_runs is not None else [
            {"id": 100 + i, "name": name, "head_sha": HEAD, "status": "completed", "conclusion": "success",
             "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": SUITE_ID}}
            for i, name in enumerate(mc.REQUIRED_CHECKS)
        ]
        default_jobs = {
            100 + i: {
                "id": 100 + i, "run_id": RUN_ID, "run_attempt": RUN_ATTEMPT,
                "name": name, "head_sha": HEAD, "status": "completed", "conclusion": "success",
                "workflow_name": mc.REQUIRED_WORKFLOW_NAME,
                "labels": [f"ea-dev-{RUN_ID}-{RUN_ATTEMPT}-{name}"],
                "runner_id": 91 + i,
                "runner_name": f"ea-dev-{RUN_ID}-{RUN_ATTEMPT}-a0b1c20{i}",
            }
            for i, name in enumerate(mc.REQUIRED_CHECKS)
        }
        self.jobs_by_id = jobs_by_id if jobs_by_id is not None else default_jobs
        self.workflow_run = workflow_run if workflow_run is not None else {
            "id": RUN_ID, "run_attempt": RUN_ATTEMPT,
            "check_suite_id": SUITE_ID,
            "path": mc.REQUIRED_WORKFLOW_PATH,
            "event": "pull_request", "status": "completed", "conclusion": "success",
            "head_sha": HEAD, "head_branch": "factory/current-base-guard",
            "repository": {"id": mc.REPO_ID}, "head_repository": {"id": mc.REPO_ID},
            "actor": {"id": mc.OWNER_ID}, "triggering_actor": {"id": mc.OWNER_ID},
            "pull_requests": [{
                "number": 336,
                "base": {"ref": "dev", "sha": dev_sha, "repo": {"id": mc.REPO_ID}},
                "head": {"ref": "factory/current-base-guard", "sha": HEAD, "repo": {"id": mc.REPO_ID}},
            }],
        }
        self.attempt_jobs = attempt_jobs if attempt_jobs is not None else list(self.jobs_by_id.values())
        self.statuses = statuses if statuses is not None else [
            {"id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success",
             "description": "Reviewed by Independent-Agent, not the author",
             "target_url": f"https://github.com/{mc.REPO}/pull/336#issuecomment-8001",
             "creator": {"id": 99901, "login": "ephemeral-agents-reviewer[bot]", "type": "Bot"}},
        ]
        default_wf = [
            {"path": ".github", "mode": "040000", "type": "tree", "sha": "e" * 40},
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": "f" * 40},
            {"path": mc.REQUIRED_WORKFLOW_PATH, "mode": "100644", "type": "blob", "sha": DEV_BLOB_SHA},
        ]
        self.dev_tree = dev_tree if dev_tree is not None else {"truncated": False, "tree": default_wf}
        self.head_tree = head_tree if head_tree is not None else {"truncated": False, "tree": default_wf}
        self.merge_tree = merge_tree if merge_tree is not None else copy.deepcopy(self.head_tree)
        self.dev_wf_content = dev_wf_content if dev_wf_content is not None else _content_payload(TRUSTED_OFFLINE_BYTES, DEV_BLOB_SHA)
        self.head_wf_content = head_wf_content if head_wf_content is not None else _content_payload(TRUSTED_OFFLINE_BYTES, DEV_BLOB_SHA)
        self.merge_wf_content = merge_wf_content if merge_wf_content is not None else copy.deepcopy(self.head_wf_content)
        self.comment = comment if comment is not None else {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/336#issuecomment-8001",
            "body": f"Reviewed .github/workflows/offline.yml at {HEAD}. No check weakened.",
        }
        self.merge_response = merge_response

    def request(self, method, path, *, body=None):
        self.calls.append((method, path, body))
        if method == "PUT" and path.endswith("/merge"):
            if self.on_merge_put is not None:
                resp = self.on_merge_put(path, body)
                if resp is not None:
                    return resp
            if isinstance(self.merge_response, BaseException):
                raise self.merge_response
            return self.merge_response
        if method == "GET":
            return 200, {}, self.get_json(path)
        raise AssertionError(f"Unexpected call: {method} {path}")

    def get_json(self, path):
        self.calls.append(("GET", path, None))
        if path == f"repos/{mc.REPO}":
            return self.repo
        if path == f"repos/{mc.REPO}/pulls/336":
            self._pr_reads += 1
            if self.on_pr_read is not None:
                self.on_pr_read(self._pr_reads)
            if self._pr_reads == 2 and self.pr_after is not None:
                return self.pr_after
            if self._pr_reads == 3 and self.pr_final is not None:
                return self.pr_final
            if self._pr_reads >= 4 and self.pr_post is not None:
                if isinstance(self.pr_post, BaseException):
                    raise self.pr_post
                return self.pr_post
            return self.pr
        if path == f"repos/{mc.REPO}/git/ref/heads/dev":
            self._dev_reads += 1
            if self.on_dev_read is not None:
                self.on_dev_read(self._dev_reads)
            if self._dev_reads >= 3:
                if isinstance(self.post_dev_sha, BaseException):
                    raise self.post_dev_sha
                sha = self.post_dev_sha
            elif self._dev_reads == 2:
                sha = self.final_dev_sha
            else:
                sha = self.dev_sha
            return {"object": {"type": "commit", "sha": sha}}
        if path.startswith(f"repos/{mc.REPO}/compare/"):
            return self.compare
        if path.startswith(f"repos/{mc.REPO}/git/commits/"):
            return self.merge_commit
        if path == f"repos/{mc.REPO}/git/trees/{self.dev_sha}?recursive=1":
            return self.dev_tree
        if path == f"repos/{mc.REPO}/git/trees/{HEAD}?recursive=1":
            return self.head_tree
        if path == f"repos/{mc.REPO}/git/trees/{MERGE}?recursive=1":
            return self.merge_tree
        if path == f"repos/{mc.REPO}/contents/{mc.REQUIRED_WORKFLOW_PATH}?ref={self.dev_sha}":
            return self.dev_wf_content
        if path == f"repos/{mc.REPO}/contents/{mc.REQUIRED_WORKFLOW_PATH}?ref={HEAD}":
            return self.head_wf_content
        if path == f"repos/{mc.REPO}/contents/{mc.REQUIRED_WORKFLOW_PATH}?ref={MERGE}":
            return self.merge_wf_content
        if path.startswith(f"repos/{mc.REPO}/actions/jobs/"):
            jid = int(path.rsplit("/", 1)[1])
            return self.jobs_by_id[jid]
        if path.startswith(f"repos/{mc.REPO}/actions/runs/"):
            return self.workflow_run
        if path == f"repos/{mc.REPO}/issues/comments/8001":
            return self.comment
        raise AssertionError(f"Unexpected GET: {path}")

    def get_pages(self, path, *, items_key=None):
        self.calls.append(("GET_PAGES", path, None))
        if "check-runs" in path:
            return list(self.check_runs)
        if "/attempts/" in path and path.endswith("/jobs?per_page=100"):
            return list(self.attempt_jobs)
        if "/statuses" in path:
            return list(self.statuses)
        if "/files" in path:
            return list(self.files)
        raise AssertionError(f"Unexpected GET_PAGES: {path}")


class MergeCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ea-mc-test-")
        self.base = Path(self._tmp.name).resolve()
        self.addCleanup(self._cleanup_tmp)
        self.state = self.base / "state"
        self.state.mkdir(mode=0o700)

    def _cleanup_tmp(self):
        for child in self.base.iterdir():
            if child.is_dir() and not child.is_symlink():
                _unlock_tree(child)
        self._tmp.cleanup()

    def _coord(self, **kwargs):
        merged = {**PINNED, "state_dir": self.state, **kwargs}
        return mc.coordinate_merge(**merged)

    def test_every_merge_path_refuses_omitted_partial_invalid_and_wrong_reviewer_identity(self):
        # 1. Omitted both, partial ID-only, partial login-only fail closed BEFORE any API call on execute=True, execute=False, and verify_merge_candidate
        for bad_pair in (
            (None, None),
            (BOT_ID, None),
            (None, BOT_LOGIN),
        ):
            for execute in (True, False):
                client = FakeMergeClient()
                with self.assertRaisesRegex(mc.MergeRefusedError, "required"):
                    mc.coordinate_merge(
                        pr_number=336, head_sha=HEAD, execute=execute, client=client,
                        state_dir=self.state, reviewer_bot_id=bad_pair[0], reviewer_bot_login=bad_pair[1],
                    )
                self.assertEqual(client.calls, [])
            client_v = FakeMergeClient()
            with self.assertRaisesRegex(mc.MergeRefusedError, "required"):
                mc.verify_merge_candidate(
                    client_v, pr_number=336, head_sha=HEAD,
                    reviewer_bot_id=bad_pair[0], reviewer_bot_login=bad_pair[1],
                )
            self.assertEqual(client_v.calls, [])

        # 2. Invalid reviewer identity configs (owner ID, zero, negative, bool, non-[bot], malformed login) refused before API calls
        for bad_id, bad_login in (
            (mc.OWNER_ID, BOT_LOGIN),
            (0, BOT_LOGIN),
            (-5, BOT_LOGIN),
            (True, BOT_LOGIN),
            (BOT_ID, ""),
            (BOT_ID, "[bot]"),
            (BOT_ID, "tyree88"),
            (BOT_ID, "UPPER[bot]"),
            (BOT_ID, "bad space[bot]"),
        ):
            client = FakeMergeClient()
            with self.assertRaises(mc.MergeRefusedError):
                mc.coordinate_merge(
                    pr_number=336, head_sha=HEAD, execute=True, client=client,
                    state_dir=self.state, reviewer_bot_id=bad_id, reviewer_bot_login=bad_login,
                )
            self.assertEqual(client.calls, [])

        # 3. CLI main() fails closed on omitted or partial --reviewer-bot-id / --reviewer-bot-login (never executes)
        for bad_argv in (
            ["--pr", "336", "--head-sha", HEAD, "--execute"],
            ["--pr", "336", "--head-sha", HEAD, "--reviewer-bot-id", str(BOT_ID), "--execute"],
            ["--pr", "336", "--head-sha", HEAD, "--reviewer-bot-login", BOT_LOGIN, "--execute"],
            ["--pr", "336", "--head-sha", HEAD],
        ):
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                with self.assertRaises(SystemExit) as cm:
                    mc.main(bad_argv)
            self.assertNotEqual(cm.exception.code, 0)
            self.assertIn("required", buf.getvalue())

        # CLI main() with invalid owner ID or non-bot login raises MergeRefusedError before opening HTTPS client
        with self.assertRaisesRegex(mc.MergeRefusedError, "non-owner"):
            mc.main(["--pr", "336", "--head-sha", HEAD,
                     "--reviewer-bot-id", str(mc.OWNER_ID), "--reviewer-bot-login", BOT_LOGIN, "--execute"])
        with self.assertRaisesRegex(mc.MergeRefusedError, r"\[bot\]"):
            mc.main(["--pr", "336", "--head-sha", HEAD,
                     "--reviewer-bot-id", str(BOT_ID), "--reviewer-bot-login", "tyree88", "--execute"])

        # Subprocess CLI entrypoint fails closed with non-zero exit on omitted, partial, and owner IDs
        script = str(Path(mc.__file__).resolve())
        for cli_args in (
            ["--pr", "336", "--head-sha", HEAD, "--execute"],
            ["--pr", "336", "--head-sha", HEAD, "--reviewer-bot-id", str(BOT_ID), "--execute"],
            ["--pr", "336", "--head-sha", HEAD, "--reviewer-bot-login", BOT_LOGIN, "--execute"],
            ["--pr", "336", "--head-sha", HEAD, "--reviewer-bot-id", str(mc.OWNER_ID), "--reviewer-bot-login", BOT_LOGIN, "--execute"],
        ):
            proc = subprocess.run(
                [sys.executable, script, *cli_args],
                env={"PATH": "/usr/bin:/bin", "EA_MERGE_TOKEN": "synthetic-never-used"},
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(proc.returncode, 0, msg=f"CLI unexpectedly exited 0 for {cli_args}")

        # 4. Status published with missing creator, bool creator.id, wrong type/ID/login refused on execute=True with 0 PUTs
        for bad_statuses, expected_re in (
            ([{"id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success", "description": "ok"}], "creator"),
            ([{"id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success", "description": "ok",
               "creator": {"id": True, "login": BOT_LOGIN, "type": "Bot"}}], "bot ID"),
            ([{"id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success", "description": "ok",
               "creator": {"id": BOT_ID, "login": "tyree88", "type": "User"}}], "GitHub App bot"),
            ([{"id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success", "description": "ok",
               "creator": {"id": 12345, "login": BOT_LOGIN, "type": "Bot"}}], "bot ID"),
            ([{"id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success", "description": "ok",
               "creator": {"id": BOT_ID, "login": "other-app[bot]", "type": "Bot"}}], "bot login"),
        ):
            client = FakeMergeClient(statuses=bad_statuses)
            with self.assertRaisesRegex(mc.MergeRefusedError, expected_re):
                mc.coordinate_merge(
                    pr_number=336, head_sha=HEAD, execute=True, client=client,
                    state_dir=self.state, reviewer_bot_id=1 if bad_statuses[0].get("creator", {}).get("id") is True else BOT_ID,
                    reviewer_bot_login=BOT_LOGIN,
                )
            self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))

    def _recorded_states(self):
        log = self.state / "merges.jsonl"
        if not log.exists():
            return []
        return [json.loads(line)["state"] for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_refuses_retarget_draft_and_state_changes_at_every_pre_put_checkpoint(self):
        # 1. Initial PR target != dev (main and arbitrary branch) & initial draft/closed
        for mutate, expected_re in (
            (lambda pr: pr["base"].__setitem__("ref", "main"), "dev"),
            (lambda pr: pr["base"].__setitem__("ref", "release/v1"), "dev"),
            (lambda pr: pr.__setitem__("draft", True), "open, ready, clean"),
            (lambda pr: pr.__setitem__("state", "closed"), "open, ready, clean"),
        ):
            client = FakeMergeClient()
            mutate(client.pr)
            with self.assertRaisesRegex(mc.MergeRefusedError, expected_re):
                self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client)
            self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))
            self.assertEqual(self._recorded_states(), [])

        # 2. Mid-verification changes (pr_after, after pulls/files pagination): retarget, draft, closed, base move
        for mutate in (
            lambda pr: pr["base"].__setitem__("ref", "main"),
            lambda pr: pr["base"].__setitem__("ref", "other-base"),
            lambda pr: pr["base"].__setitem__("sha", "9" * 40),
            lambda pr: pr.__setitem__("draft", True),
            lambda pr: pr.__setitem__("state", "closed"),
            lambda pr: pr["head"].__setitem__("sha", "e" * 40),
            lambda pr: pr.__setitem__("merge_commit_sha", "f" * 40),
        ):
            pr_after = copy.deepcopy(FakeMergeClient().pr)
            mutate(pr_after)
            client = FakeMergeClient(pr_after=pr_after)
            with self.assertRaisesRegex(mc.MergeRefusedError, "moved during merge verification"):
                self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client)
            self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))
            self.assertEqual(self._recorded_states(), [])

        # 3. Pre-PUT recheck changes (pr_final, right before PUT): retarget, draft, closed, non-clean, owner/base/head/merge_sha
        for mutate in (
            lambda pr: pr["base"].__setitem__("ref", "main"),
            lambda pr: pr["base"].__setitem__("ref", "staging"),
            lambda pr: pr["base"].__setitem__("sha", "9" * 40),
            lambda pr: pr["base"]["repo"].__setitem__("id", 777),
            lambda pr: pr.__setitem__("draft", True),
            lambda pr: pr.__setitem__("state", "closed"),
            lambda pr: pr.__setitem__("mergeable", False),
            lambda pr: pr.__setitem__("mergeable_state", "dirty"),
            lambda pr: pr.__setitem__("mergeable_state", "behind"),
            lambda pr: pr.__setitem__("mergeable_state", "unstable"),
            lambda pr: pr["user"].__setitem__("id", 12345),
            lambda pr: pr["head"].__setitem__("sha", "e" * 40),
            lambda pr: pr["head"]["repo"].__setitem__("id", 777),
            lambda pr: pr.__setitem__("merge_commit_sha", "f" * 40),
        ):
            pr_final = copy.deepcopy(FakeMergeClient().pr)
            mutate(pr_final)
            client = FakeMergeClient(pr_final=pr_final)
            with self.assertRaisesRegex(mc.MergeRefusedError, "PR target, state, or head changed"):
                self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client)
            self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))
            self.assertEqual(self._recorded_states(), [])

    def test_kill_switch_stops_at_every_pre_dispatch_checkpoint_including_after_pr_final(self):
        # 1. Pre-existing STOP halts before any API call
        stop = self.state / "STOP"
        stop.write_text("halted\n", encoding="utf-8")
        client = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client)
        self.assertEqual(client.calls, [])
        stop.unlink()

        # 2. Dangling symlink STOP and custom --kill-switch both fail closed before API calls
        stop.symlink_to("/nonexistent/state-stop-target")
        client_sym = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client_sym)
        self.assertEqual(client_sym.calls, [])
        stop.unlink()

        custom_stop = self.state.parent / "ext-stop"
        custom_stop.symlink_to("/nonexistent/stop-target")
        client_c = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client_c, kill_switch=custom_stop)
        self.assertEqual(client_c.calls, [])
        custom_stop.unlink()

        # 3. STOP created mid-verification (pr_after), during live_dev recheck, AND during pr_final read
        # (after pre-recheck kill-switch check, right before recording 'merging' and dispatching PUT)
        for label, hook_kwargs, expected_pr_reads in (
            ("mid-pr-read-2", {"on_pr_read": lambda n: (self.state / "STOP").write_text("mid\n") if n == 2 else None}, 2),
            ("during-final-dev-read", {"on_dev_read": lambda n: (self.state / "STOP").write_text("dev\n") if n == 2 else None}, 3),
            ("during-pr-final-read", {"on_pr_read": lambda n: (self.state / "STOP").write_text("late\n") if n == 3 else None}, 3),
        ):
            client_k = FakeMergeClient(**hook_kwargs)
            with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch", msg=label):
                self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client_k)
            self.assertEqual(client_k._pr_reads, expected_pr_reads, msg=label)
            self.assertFalse(any(m == "PUT" for m, _, _ in client_k.calls), msg=label)
            self.assertEqual(self._recorded_states(), [], msg=label)
            (self.state / "STOP").unlink()

        # 4. Custom --kill-switch created during pr_final read also stops before 'merging' and PUT
        client_custom = FakeMergeClient(
            on_pr_read=lambda n: custom_stop.write_text("late-custom\n") if n == 3 else None,
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client_custom, kill_switch=custom_stop)
        self.assertFalse(any(m == "PUT" for m, _, _ in client_custom.calls))
        self.assertEqual(self._recorded_states(), [])
        custom_stop.unlink()

    def test_post_recheck_toctou_race_boundary_and_platform_gate_responses(self):
        # 1. Negative control proving the UNRESOLVED TOCTOU race:
        # GitHub's PUT /pulls/{n}/merge only carries {"sha": head_sha, "merge_method": "merge"}
        # (no atomic base_ref or base_sha guard). If a PR is retargeted to main or dev advances
        # AFTER pr_final returns and BEFORE PUT lands, an unprotected server still merges it.
        for race_kind, server_state in (
            ("retarget-to-main-after-pr-final", {"base_ref": "main", "base_sha": DEV}),
            ("dev-advance-after-pr-final", {"base_ref": "dev", "base_sha": "9" * 40}),
        ):
            fresh_state = self.base / f"race-{race_kind}"
            fresh_state.mkdir(mode=0o700)
            observed = {}

            def unprotected_server_merge(path, body):
                # Mutated target/base exists on server when PUT arrives after pr_final passed.
                observed["path"] = path
                observed["body"] = dict(body)
                observed["landed_on"] = dict(server_state)
                return (200, {}, {"merged": True, "sha": LANDED})

            client_unprotected = FakeMergeClient(on_merge_put=unprotected_server_merge)
            res = mc.coordinate_merge(
                pr_number=336, head_sha=HEAD, execute=True, client=client_unprotected,
                state_dir=fresh_state, now=1_700_000_000, **PINNED,
            )
            self.assertEqual(res["state"], "merged")
            # Confirm outgoing PUT payload has no atomic base_ref or base_sha guard:
            self.assertEqual(observed["body"], {"sha": HEAD, "merge_method": "merge"})
            self.assertNotIn("base", observed["body"])
            self.assertNotIn("base_sha", observed["body"])
            self.assertEqual(observed["landed_on"], server_state)

        # 2. Corroborated benign post-pr_final draft/conflict/head-moved/base-moved (405/409):
        # records merge-error with safe diagnostics, refuses same-tuple retry, and does not fence other tuples.
        pr_draft_post = copy.deepcopy(FakeMergeClient().pr)
        pr_draft_post["draft"] = True
        pr_head_post = copy.deepcopy(FakeMergeClient().pr)
        pr_head_post["head"]["sha"] = "e" * 40
        pr_dirty_post = copy.deepcopy(FakeMergeClient().pr)
        pr_dirty_post["mergeable"] = False
        pr_dirty_post["mergeable_state"] = "dirty"
        for label, status_code, msg, extra_client_kw, expected_class in (
            ("draft-405", 405, "Pull Request is still a draft", {"pr_post": pr_draft_post}, "pr_draft"),
            ("head-409", 409, "Head branch was modified. Review and try the merge again.", {"pr_post": pr_head_post}, "head_sha_mismatch"),
            ("base-405", 405, "Base branch was modified. Review and try the merge again.", {"post_dev_sha": "9" * 40}, "base_branch_modified"),
            ("conflict-405", 405, "Pull Request is not mergeable", {"pr_post": pr_dirty_post}, "merge_conflict"),
        ):
            sdir = self.base / f"gate-{label}"
            sdir.mkdir(mode=0o700)
            client_g = FakeMergeClient(
                merge_response=(status_code, {"X-GitHub-Request-Id": f"REQ:{label}"}, {"message": msg}),
                **extra_client_kw,
            )
            with self.assertRaisesRegex(mc.MergeRefusedError, f"HTTP {status_code}", msg=label):
                mc.coordinate_merge(
                    pr_number=336, head_sha=HEAD, execute=True, client=client_g,
                    state_dir=sdir, now=1_700_000_000, **PINNED,
                )
            rows = [json.loads(line) for line in (sdir / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual([r["state"] for r in rows], ["merging", "merge-error"], msg=label)
            self.assertEqual(rows[-1]["http_status"], status_code, msg=label)
            self.assertEqual(rows[-1]["error_class"], expected_class, msg=label)
            self.assertEqual(rows[-1]["github_request_id"], f"REQ:{label}", msg=label)
            self.assertEqual(rows[-1]["post_error_base_ref"], "dev", msg=label)
            with self.assertRaisesRegex(mc.MergeRefusedError, "merge-error", msg=label):
                mc.coordinate_merge(
                    pr_number=336, head_sha=HEAD, execute=True, client=FakeMergeClient(),
                    state_dir=sdir, now=1_700_000_001, **PINNED,
                )
            # A distinct (pr, head, new_dev_sha) tuple is NOT fenced by a corroborated benign merge-error:
            other_res = mc.coordinate_merge(
                pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(dev_sha="9" * 40),
                state_dir=sdir, now=1_700_000_002, **PINNED,
            )
            self.assertEqual(other_res["state"], "dry-run-eligible", msg=label)

        # 3. When a platform branch/permission gate denies a post-recheck retarget with HTTP 403,
        # coordinator records 'uncertain' and FENCES ALL subsequent runs (even other PRs).
        sdir_403 = self.base / "gate-403"
        sdir_403.mkdir(mode=0o700)
        client_403 = FakeMergeClient(merge_response=(403, {}, None))
        with self.assertRaisesRegex(mc.MergeRefusedError, "HTTP 403"):
            mc.coordinate_merge(
                pr_number=336, head_sha=HEAD, execute=True, client=client_403,
                state_dir=sdir_403, now=1_700_000_000, **PINNED,
            )
        rows_403 = [json.loads(line) for line in (sdir_403 / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([r["state"] for r in rows_403], ["merging", "uncertain"])
        self.assertEqual(rows_403[-1]["http_status"], 403)
        next_client = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain"):
            mc.coordinate_merge(
                pr_number=337, head_sha="e" * 40, execute=False, client=next_client,
                state_dir=sdir_403, now=1_700_000_001, **PINNED,
            )
        self.assertEqual(next_client.calls, [])

        # 4. Post-dispatch kill-switch race boundary: STOP created AFTER the post-pr_final
        # check (while PUT is already in flight) cannot recall the in-flight PUT,
        # but immediately halts all subsequent invocations with 0 API calls.
        sdir_stop = self.base / "race-in-flight-stop"
        sdir_stop.mkdir(mode=0o700)

        def create_stop_during_in_flight_put(path, body):
            (sdir_stop / "STOP").write_text("in-flight-stop\n", encoding="utf-8")
            return (200, {}, {"merged": True, "sha": LANDED})

        res_in_flight = mc.coordinate_merge(
            pr_number=336, head_sha=HEAD, execute=True,
            client=FakeMergeClient(on_merge_put=create_stop_during_in_flight_put),
            state_dir=sdir_stop, now=1_700_000_000, **PINNED,
        )
        self.assertEqual(res_in_flight["state"], "merged")
        after_stop = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            mc.coordinate_merge(
                pr_number=337, head_sha="e" * 40, execute=False, client=after_stop,
                state_dir=sdir_stop, now=1_700_000_001, **PINNED,
            )
        self.assertEqual(after_stop.calls, [])

    def test_competing_host_lock_and_unsafe_state_files_refused(self):
        lock_file = self.state / "lock"
        lock_file.write_text("", encoding="utf-8")
        os.chmod(lock_file, 0o600)
        with lock_file.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            client = FakeMergeClient()
            with self.assertRaisesRegex(mc.MergeRefusedError, "lock"):
                self._coord(pr_number=336, head_sha=HEAD, execute=False, client=client)
            self.assertEqual(client.calls, [])
        lock_file.unlink()

        link_state = self.state.parent / "state-link"
        link_state.symlink_to(self.state)
        with self.assertRaisesRegex(mc.MergeRefusedError, "symlink"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=link_state)

        loose = self.state.parent / "loose-state"
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        with self.assertRaisesRegex(mc.MergeRefusedError, "0700"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=loose)

        target = self.state.parent / "other.jsonl"
        target.write_text("", encoding="utf-8")
        os.chmod(target, 0o600)
        os.link(target, self.state / "merges.jsonl")
        with self.assertRaisesRegex(mc.MergeRefusedError, "single-link"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient())

    def test_dry_run_verifies_all_gates_including_snapshot_and_local_ci_receipts(self):
        snap = _make_frozen_snapshot(self.base, TRUSTED_OFFLINE_BYTES)
        ci_state = self.base / "local-ci-state"
        ci_state.mkdir(mode=0o700)
        client = FakeMergeClient()
        for name, job in client.jobs_by_id.items():
            rec = ci_state / f"{RUN_ID}-{RUN_ATTEMPT}-{job['id']}.json"
            rec.write_text(json.dumps({
                "state": "success", "run": RUN_ID, "attempt": RUN_ATTEMPT,
                "job": job["id"], "head": HEAD, "name": job["name"],
                "vm": job["runner_name"], "runner_id": job["runner_id"],
            }), encoding="utf-8")
            os.chmod(rec, 0o600)
        res = self._coord(
            pr_number=336, head_sha=HEAD, execute=False, client=client,
            trusted_snapshot=snap, local_ci_state=ci_state, now=1_700_000_000,
        )
        self.assertEqual(res["state"], "dry-run-eligible")
        self.assertEqual(res["workflow_run_id"], RUN_ID)
        self.assertEqual(res["offline_workflow_sha256"], TRUSTED_OFFLINE_SHA256)
        self.assertEqual(res["reviewer_bot_id"], BOT_ID)
        self.assertEqual(res["reviewer_bot_login"], BOT_LOGIN)
        self.assertIsNone(res["merged_sha"])
        self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))

    def test_execute_merges_once_and_blocks_duplicate_retry(self):
        client = FakeMergeClient()
        res = self._coord(
            pr_number=336, head_sha=HEAD, execute=True, client=client,
            now=1_700_000_000,
        )
        self.assertEqual(res["state"], "merged")
        self.assertEqual(res["merged_sha"], LANDED)
        put_calls = [(p, b) for m, p, b in client.calls if m == "PUT"]
        self.assertEqual(put_calls, [(f"repos/{mc.REPO}/pulls/336/merge", {"sha": HEAD, "merge_method": "merge"})])
        client2 = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "duplicate"):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client2, now=1_700_000_001)
        self.assertFalse(any(m == "PUT" for m, _, _ in client2.calls))

    def test_dev_advancing_before_put_aborts_without_merging(self):
        client = FakeMergeClient(final_dev_sha="9" * 40)
        with self.assertRaisesRegex(mc.MergeRefusedError, "dev advanced"):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client)
        self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))

    def test_uncertain_merging_unknown_and_corrupted_records_fence_all_runs(self):
        client = FakeMergeClient(merge_response=mc.MergeRefusedError("network timeout"))
        with self.assertRaises(mc.MergeRefusedError):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client)
        client2 = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain"):
            self._coord(pr_number=337, head_sha="e" * 40, execute=False, client=client2)
        self.assertEqual(client2.calls, [])

        log = self.state / "merges.jsonl"
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"pr_number": 336, "head_sha": HEAD, "dev_sha": DEV, "state": "reconcild"}) + "\n")
        with self.assertRaisesRegex(mc.MergeRefusedError, "Invalid or unknown state"):
            self._coord(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient())

        log.write_text(json.dumps({"pr_number": 336, "head_sha": HEAD, "dev_sha": DEV, "state": "reconciled"}) + "\n", encoding="utf-8")
        os.chmod(log, 0o600)
        with self.assertRaisesRegex(mc.MergeRefusedError, "HTTP 500"):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=FakeMergeClient(merge_response=(500, {}, None)))
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain"):
            self._coord(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient())

        log.write_text(json.dumps({"pr_number": 336, "head_sha": HEAD, "dev_sha": DEV, "state": "merging"}) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled merging"):
            self._coord(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient())
        log.write_bytes(b"\xff\xfe\xfd")
        with self.assertRaisesRegex(mc.MergeRefusedError, "decode"):
            self._coord(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient())

    def test_corroborated_409_records_merge_error_while_missing_body_409_fences(self):
        pr_head_post = copy.deepcopy(FakeMergeClient().pr)
        pr_head_post["head"]["sha"] = "e" * 40
        client = FakeMergeClient(
            merge_response=(409, {}, {"message": "Head branch was modified. Review and try the merge again."}),
            pr_post=pr_head_post,
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "HTTP 409"):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client)
        client2 = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "merge-error"):
            self._coord(pr_number=336, head_sha=HEAD, execute=True, client=client2)

        # Bare 409 with missing body MUST fail closed to fencing 'uncertain' (U10):
        sdir = self.base / "bare-409"
        sdir.mkdir(mode=0o700)
        with self.assertRaisesRegex(mc.MergeRefusedError, "fenced"):
            mc.coordinate_merge(
                pr_number=336, head_sha=HEAD, execute=True,
                client=FakeMergeClient(merge_response=(409, {}, None)),
                state_dir=sdir, now=1_700_000_000, **PINNED,
            )
        down = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain"):
            mc.coordinate_merge(
                pr_number=337, head_sha="e" * 40, execute=False, client=down,
                state_dir=sdir, now=1_700_000_001, **PINNED,
            )
        self.assertEqual(down.calls, [])

    def _assert_fenced_all_subsequent_runs(self, sdir, *, label):
        for pr_num, sha, exec_flag in ((336, HEAD, True), (337, "e" * 40, False), (337, "e" * 40, True)):
            nxt = FakeMergeClient()
            with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain", msg=label):
                mc.coordinate_merge(
                    pr_number=pr_num, head_sha=sha, execute=exec_flag, client=nxt,
                    state_dir=sdir, now=1_700_000_010, **PINNED,
                )
            self.assertEqual(nxt.calls, [], msg=label)

    def test_u10_ambiguous_missing_malformed_and_retarget_merge_errors_fail_closed_and_fence(self):
        # 1. Missing, empty, malformed, ruleset/update, in-progress, ambiguous 405/409, ALL 422, and malformed 200 -> FENCE 'uncertain'
        cases = [
            ("missing-405", (405, {}, None), "malformed_or_missing_error_body"),
            ("missing-409", (409, {}, None), "malformed_or_missing_error_body"),
            ("missing-422", (422, {}, None), "unprocessable_merge_error"),
            ("empty-dict-405", (405, {}, {}), "malformed_or_missing_error_body"),
            ("empty-msg-405", (405, {}, {"message": ""}), "malformed_or_missing_error_body"),
            ("non-str-msg-409", (409, {}, {"message": 123}), "malformed_or_missing_error_body"),
            ("list-body-405", (405, {}, ["bad"]), "malformed_or_missing_error_body"),
            ("ruleset-update-405", (405, {"X-GitHub-Request-Id": "REQ:R2"}, {"message": "The base branch does not allow updates"}), "ruleset_or_branch_update_denied"),
            ("ruleset-update-422", (422, {"X-GitHub-Request-Id": "REQ:R422"}, {"message": "Repository rule violations found"}), "ruleset_or_branch_update_denied"),
            ("benign-msg-on-422", (422, {}, {"message": "Base branch was modified. Review and try the merge again."}), "unprocessable_merge_error"),
            ("required-check-405", (405, {}, {"message": 'Required status check "release-source" is expected.'}), "ruleset_or_branch_update_denied"),
            ("structured-errors-405", (405, {}, {"message": "Pull Request is not mergeable", "errors": [{"message": "The base branch does not allow updates"}]}), "ruleset_or_branch_update_denied"),
            ("unclassified-errors-405", (405, {}, {"message": "Pull Request is not mergeable", "errors": ["extra unexpected detail"]}), "ambiguous_merge_error_details"),
            ("non-list-errors-405", (405, {}, {"message": "Pull Request is not mergeable", "errors": "malformed-errors"}), "ambiguous_merge_error_details"),
            ("merge-in-progress-405", (405, {}, {"message": "Merge already in progress"}), "merge_in_progress"),
            ("ambiguous-409", (409, {}, {"message": "Temporary conflict state"}), "ambiguous_merge_error"),
            ("malformed-200-none", (200, {}, None), "malformed_merge_success_response"),
            ("malformed-200-false", (200, {}, {"merged": False, "sha": LANDED}), "malformed_merge_success_response"),
            ("malformed-200-bad-sha", (200, {}, {"merged": True, "sha": "not-a-sha"}), "malformed_merge_success_response"),
            ("malformed-200-str-bool", (200, {}, {"merged": "true", "sha": LANDED}), "malformed_merge_success_response"),
        ]
        for label, resp_tuple, expected_class in cases:
            sdir = self.base / f"u10-{label}"
            sdir.mkdir(mode=0o700)
            client = FakeMergeClient(merge_response=resp_tuple)
            with self.assertRaisesRegex(mc.MergeRefusedError, "fenced", msg=label):
                mc.coordinate_merge(
                    pr_number=336, head_sha=HEAD, execute=True, client=client,
                    state_dir=sdir, now=1_700_000_000, **PINNED,
                )
            rows = [json.loads(line) for line in (sdir / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual([r["state"] for r in rows], ["merging", "uncertain"], msg=label)
            self.assertEqual(rows[-1]["error_class"], expected_class, msg=label)
            self.assertEqual(rows[-1]["http_status"], resp_tuple[0], msg=label)
            self._assert_fenced_all_subsequent_runs(sdir, label=label)

        # 2. Post-error corroboration catches retargeting, unexpected merge, blocked state, contradictions, and read failure -> FENCE 'uncertain'
        retarget_main = copy.deepcopy(FakeMergeClient().pr)
        retarget_main["base"]["ref"] = "main"
        retarget_main["mergeable"] = False
        retarget_main["mergeable_state"] = "dirty"

        unexpected_merged = copy.deepcopy(FakeMergeClient().pr)
        unexpected_merged["merged"] = True
        unexpected_merged["merged_at"] = "2026-12-26T04:00:00Z"

        blocked_pr = copy.deepcopy(FakeMergeClient().pr)
        blocked_pr["mergeable"] = False
        blocked_pr["mergeable_state"] = "blocked"

        closed_pr = copy.deepcopy(FakeMergeClient().pr)
        closed_pr["state"] = "closed"

        wrong_owner_pr = copy.deepcopy(FakeMergeClient().pr)
        wrong_owner_pr["user"]["id"] = 99999999

        post_cases = [
            ("retarget-main-conflict", (405, {}, {"message": "Pull Request is not mergeable"}),
             {"pr_post": retarget_main}, "post_error_pr_retargeted_or_wrong_repo"),
            ("retarget-main-base-mod", (405, {}, {"message": "Base branch was modified. Review and try the merge again."}),
             {"pr_post": retarget_main, "post_dev_sha": "9" * 40}, "post_error_pr_retargeted_or_wrong_repo"),
            ("wrong-owner-post-error", (405, {}, {"message": "Pull Request is not mergeable"}),
             {"pr_post": wrong_owner_pr}, "post_error_pr_retargeted_or_wrong_repo"),
            ("unexpected-merged-409", (409, {}, {"message": "Head branch was modified. Review and try the merge again."}),
             {"pr_post": unexpected_merged}, "post_error_pr_merged_or_unknown"),
            ("blocked-not-dirty", (405, {}, {"message": "Pull Request is not mergeable"}),
             {"pr_post": blocked_pr}, "post_error_not_dirty_merge_conflict"),
            ("uncorroborated-head-409", (409, {}, {"message": "Head branch was modified. Review and try the merge again."}),
             {}, "post_error_head_sha_unchanged"),
            ("uncorroborated-base-405", (405, {}, {"message": "Base branch was modified. Review and try the merge again."}),
             {}, "post_error_dev_sha_unchanged"),
            ("uncorroborated-draft-405", (405, {}, {"message": "Pull Request is still a draft"}),
             {}, "post_error_pr_not_draft"),
            ("closed-post-error", (405, {}, {"message": "Pull Request is still a draft"}),
             {"pr_post": closed_pr}, "post_error_pr_not_open"),
            ("post-read-failed", (405, {}, {"message": "Pull Request is not mergeable"}),
             {"pr_post": mc.MergeRefusedError("read timeout")}, "post_error_corroboration_read_failed"),
            ("post-read-oserror", (405, {}, {"message": "Pull Request is not mergeable"}),
             {"pr_post": OSError("socket reset")}, "post_error_corroboration_read_failed"),
        ]
        for label, resp_tuple, kw, expected_reason in post_cases:
            sdir = self.base / f"u10-post-{label}"
            sdir.mkdir(mode=0o700)
            client = FakeMergeClient(merge_response=resp_tuple, **kw)
            with self.assertRaisesRegex(mc.MergeRefusedError, expected_reason, msg=label):
                mc.coordinate_merge(
                    pr_number=336, head_sha=HEAD, execute=True, client=client,
                    state_dir=sdir, now=1_700_000_000, **PINNED,
                )
            rows = [json.loads(line) for line in (sdir / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual([r["state"] for r in rows], ["merging", "uncertain"], msg=label)
            self.assertEqual(rows[-1]["uncertainty_reason"], expected_reason, msg=label)
            if "retarget-main" in label:
                self.assertEqual(rows[-1]["post_error_base_ref"], "main", msg=label)
            self._assert_fenced_all_subsequent_runs(sdir, label=label)

    def test_u10_https_client_parses_redacts_bounds_and_closes_http_errors(self):
        secret = "ghs_merge_u10_super_secret_token_999"
        jwt_secret = "eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiIxMjM0NSJ9.signaturepayload123"

        class TrackedBody(io.BytesIO):
            def __init__(self, data, closed_log, fail_read=False):
                super().__init__(data)
                self._closed_log = closed_log
                self._fail_read = fail_read

            def read(self, *args, **kwargs):
                if self._fail_read:
                    raise OSError("boom reading error body")
                return super().read(*args, **kwargs)

            def close(self):
                self._closed_log.append(True)
                super().close()

        # 1. Valid ruleset 405 body preserves safe message & X-GitHub-Request-Id, drops X-Secret, closes stream
        closed1 = []

        class Ruleset405Opener:
            def open(self, req, timeout=None):
                body = json.dumps({"message": "The base branch does not allow updates"}).encode("utf-8")
                raise urllib.error.HTTPError(
                    req.full_url, 405, "Method Not Allowed",
                    {"X-GitHub-Request-Id": "ABCD:1234:EF56", "X-Secret": secret},
                    TrackedBody(body, closed1),
                )

        c1 = mc.GitHubHttpsClient(token=secret, opener=Ruleset405Opener())
        code, hdrs, parsed = c1.request("PUT", f"repos/{mc.REPO}/pulls/336/merge", body={"sha": HEAD})
        self.assertEqual(code, 405)
        self.assertEqual(hdrs, {"x-github-request-id": "ABCD:1234:EF56"})
        self.assertEqual(parsed["message"], "The base branch does not allow updates")
        self.assertFalse(parsed["redacted"])
        self.assertTrue(closed1)

        # 2. Credential in error message / extra field / URL-cred / opaque token / request-id is scrubbed and forces fencing 'uncertain'
        closed2 = []
        opaque_secret = "opaque_custom_secret_token_777"
        url_cred = "https://user:superpass99@api.github.com/internal"

        class LeakingErrorOpener:
            def open(self, req, timeout=None):
                body = json.dumps({
                    "message": f"Head branch was modified. Review and try the merge again. {opaque_secret} {url_cred}",
                    "extra": jwt_secret,
                }).encode("utf-8")
                raise urllib.error.HTTPError(
                    req.full_url, 409, "Conflict",
                    {"X-GitHub-Request-Id": f"bad-{opaque_secret}"},
                    TrackedBody(body, closed2),
                )

        c2 = mc.GitHubHttpsClient(token=opaque_secret, opener=LeakingErrorOpener())
        code2, hdrs2, parsed2 = c2.request("PUT", f"repos/{mc.REPO}/pulls/336/merge", body={"sha": HEAD})
        self.assertEqual(code2, 409)
        self.assertEqual(hdrs2, {})
        self.assertTrue(parsed2["redacted"])
        self.assertEqual(parsed2["message"], "[REDACTED]")
        self.assertNotIn(opaque_secret, json.dumps(parsed2))
        self.assertNotIn("superpass99", json.dumps(parsed2))
        self.assertNotIn(jwt_secret, json.dumps(parsed2))
        self.assertTrue(closed2)

        # Feed redacted payload into coordinate_merge -> must fence 'uncertain' and write zero secrets to disk/error
        sdir_leak = self.base / "u10-leak"
        sdir_leak.mkdir(mode=0o700)
        with self.assertRaises(mc.MergeRefusedError) as ctx:
            mc.coordinate_merge(
                pr_number=336, head_sha=HEAD, execute=True,
                client=FakeMergeClient(merge_response=(code2, hdrs2, parsed2)),
                state_dir=sdir_leak, now=1_700_000_000, **PINNED,
            )
        self.assertNotIn(opaque_secret, str(ctx.exception))
        self.assertNotIn("superpass99", str(ctx.exception))
        self.assertNotIn(jwt_secret, str(ctx.exception))
        raw_log = (sdir_leak / "merges.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(opaque_secret, raw_log)
        self.assertNotIn("superpass99", raw_log)
        self.assertNotIn(jwt_secret, raw_log)
        self.assertIn("merge_error_body_redacted", raw_log)
        self._assert_fenced_all_subsequent_runs(sdir_leak, label="redacted-409")

        # 3. Exact (16 KiB + 1) valid JSON, huge (>16 KiB) JSON, non-JSON HTML, invalid UTF-8, JSON list, empty, and OSError-on-read all close deterministically & return None
        base_json = json.dumps({"message": "Pull Request is not mergeable", "pad": ""}).encode("utf-8")
        exact_over_cap_json = json.dumps({
            "message": "Pull Request is not mergeable",
            "pad": "a" * (mc.MAX_ERROR_BODY_BYTES + 1 - len(base_json)),
        }).encode("utf-8")
        self.assertEqual(len(exact_over_cap_json), mc.MAX_ERROR_BODY_BYTES + 1)
        kept_excs = []
        for payload, fail_read in (
            (exact_over_cap_json, False),
            (b'{"message":"Pull Request is not mergeable","pad":"' + b"a" * (mc.MAX_ERROR_BODY_BYTES + 200) + b'"}', False),
            (b"<html>502 Bad Gateway</html>", False),
            (b"\xff\xfe\xfd", False),
            (b'["not-an-object"]', False),
            (b"", False),
            (b"ignored", True),
        ):
            closed_i = []

            class MalformedOpener:
                def open(self, req, timeout=None, _p=payload, _f=fail_read, _c=closed_i):
                    err = urllib.error.HTTPError(req.full_url, 405, "Method Not Allowed", {}, TrackedBody(_p, _c, fail_read=_f))
                    kept_excs.append(err)
                    raise err

            ci = mc.GitHubHttpsClient(token=secret, opener=MalformedOpener())
            c_i, _, p_i = ci.request("PUT", f"repos/{mc.REPO}/pulls/336/merge", body={"sha": HEAD})
            self.assertEqual(c_i, 405)
            self.assertIsNone(p_i)
            # Assert close happened deterministically while err is still alive in kept_excs (not via GC):
            self.assertTrue(closed_i)

        # 4. U10-B1: http.client.IncompleteRead and ValueError during HTTPError.read() MUST NOT escape or chain raw HTTPError msg
        for read_exc in (http.client.IncompleteRead(b'{"message":'), ValueError("I/O operation on closed file")):
            closed_r = []

            class FailingBody(io.BytesIO):
                def __init__(self, _exc, _clog):
                    super().__init__(b"")
                    self._exc = _exc
                    self._clog = _clog

                def read(self, *args, **kwargs):
                    raise self._exc

                def close(self):
                    self._clog.append(True)
                    super().close()

            class IncompleteReadOpener:
                def open(self, req, timeout=None, _e=read_exc, _c=closed_r):
                    err = urllib.error.HTTPError(
                        req.full_url, 405, f"Forbidden {secret}",
                        {"X-GitHub-Request-Id": "REQ:INC"},
                        FailingBody(_e, _c),
                    )
                    kept_excs.append(err)
                    raise err

            cr = mc.GitHubHttpsClient(token=secret, opener=IncompleteReadOpener())
            c_r, h_r, p_r = cr.request("PUT", f"repos/{mc.REPO}/pulls/336/merge", body={"sha": HEAD})
            self.assertEqual(c_r, 405)
            self.assertEqual(h_r, {"x-github-request-id": "REQ:INC"})
            self.assertIsNone(p_r)
            self.assertTrue(closed_r)

        # IncompleteRead on a 200 response wraps cleanly into MergeRefusedError with suppressed context & zero secret
        class Incomplete200Opener:
            def open(self, req, timeout=None):
                class Resp:
                    status = 200
                    headers = {}
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                    def read(self): raise http.client.IncompleteRead(f"partial {secret}".encode())
                return Resp()

        c200 = mc.GitHubHttpsClient(token=secret, opener=Incomplete200Opener())
        with self.assertRaises(mc.MergeRefusedError) as ctx_inc:
            c200.request("GET", f"repos/{mc.REPO}")
        self.assertNotIn(secret, str(ctx_inc.exception))
        self.assertTrue(ctx_inc.exception.__suppress_context__)

        # 5. U10-B2: CR/LF/whitespace/control chars in token are rejected in __init__ without echoing token
        for bad_tok in (f"{secret}\n", f"{secret}\r\n", f" {secret}", f"{secret} ", f"bad token {secret}", f"bad\x00{secret}"):
            with self.assertRaises(mc.MergeRefusedError) as ctx_tok:
                mc.GitHubHttpsClient(token=bad_tok)
            self.assertNotIn(secret, str(ctx_tok.exception))

        # 6. U10-NB1/NB2/NB3: Malformed 200 with secret in later errors item scrubs symmetrically & fences;
        # KeyboardInterrupt during post-error corroboration still records uncertain & fences.
        sdir_200_sec = self.base / "u10-200-secret"
        sdir_200_sec.mkdir(mode=0o700)
        json_secret = '{"access_token": "opaque_secret_val_99"} ?token=query_secret_88 prefix_ghs_1234567890ab'
        malformed_200 = {
            "merged": False,
            "message": "clean outer message",
            "errors": ["clean first detail", {"message": json_secret}],
        }
        with self.assertRaises(mc.MergeRefusedError) as ctx_200:
            mc.coordinate_merge(
                pr_number=336, head_sha=HEAD, execute=True,
                client=FakeMergeClient(merge_response=(200, {}, malformed_200)),
                state_dir=sdir_200_sec, now=1_700_000_000, **PINNED,
            )
        raw_200_log = (sdir_200_sec / "merges.jsonl").read_text(encoding="utf-8")
        for leaked in ("opaque_secret_val_99", "query_secret_88", "ghs_1234567890ab"):
            self.assertNotIn(leaked, str(ctx_200.exception))
            self.assertNotIn(leaked, raw_200_log)
        last_200 = json.loads(raw_200_log.splitlines()[-1])
        self.assertEqual(last_200["state"], "uncertain")
        self.assertEqual(last_200["error_message"], "[REDACTED]")
        self.assertEqual(last_200["error_details"], ["[REDACTED]", "[REDACTED]"])
        self._assert_fenced_all_subsequent_runs(sdir_200_sec, label="malformed-200-secret")

        sdir_int = self.base / "u10-corrob-interrupt"
        sdir_int.mkdir(mode=0o700)
        with self.assertRaises(KeyboardInterrupt):
            mc.coordinate_merge(
                pr_number=336, head_sha=HEAD, execute=True,
                client=FakeMergeClient(
                    merge_response=(405, {}, {"message": "Pull Request is not mergeable"}),
                    pr_post=KeyboardInterrupt(),
                ),
                state_dir=sdir_int, now=1_700_000_000, **PINNED,
            )
        int_rows = [json.loads(line) for line in (sdir_int / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([r["state"] for r in int_rows], ["merging", "uncertain"])
        self.assertEqual(int_rows[-1]["uncertainty_reason"], "post_error_corroboration_interrupted")
        self._assert_fenced_all_subsequent_runs(sdir_int, label="corrob-interrupt")

    def test_workflow_spoofing_alteration_removal_and_runner_escape_negative_controls(self):
        mod_tree = {"truncated": False, "tree": [
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": "7" * 40},
            {"path": mc.REQUIRED_WORKFLOW_PATH, "mode": "100644", "type": "blob", "sha": MOD_BLOB_SHA},
        ]}
        mod_content = _content_payload(TAMPERED_OFFLINE_BYTES, MOD_BLOB_SHA)
        c_w1 = FakeMergeClient(
            files=[{"filename": mc.REQUIRED_WORKFLOW_PATH}],
            head_tree=mod_tree, merge_tree=mod_tree,
            head_wf_content=mod_content, merge_wf_content=mod_content,
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "explicit --trusted-snapshot or --approved-workflow-sha256"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=c_w1, workflow_review_comment_id=8001)

        deleted_tree = {"truncated": False, "tree": [
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": "6" * 40},
            {"path": ".github/workflows/spoof.yml", "mode": "100644", "type": "blob", "sha": MOD_BLOB_SHA},
        ]}
        c_w2 = FakeMergeClient(
            files=[{"filename": mc.REQUIRED_WORKFLOW_PATH}, {"filename": ".github/workflows/spoof.yml"}],
            head_tree=deleted_tree, merge_tree=deleted_tree,
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "missing"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=c_w2, workflow_review_comment_id=8001)

        spoof_run = copy.deepcopy(FakeMergeClient().workflow_run)
        spoof_run["path"] = ".github/workflows/spoof.yml"
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow run provenance"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(workflow_run=spoof_run))

        shadow_checks = list(FakeMergeClient().check_runs) + [{
            "id": 999999, "name": "acceptance", "head_sha": HEAD, "status": "completed", "conclusion": "success",
            "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": 999999999},
        }]
        with self.assertRaisesRegex(mc.MergeRefusedError, "single workflow check_suite|Shadow"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=shadow_checks))

        shadow_lower = [{
            "id": 1, "name": "acceptance", "head_sha": HEAD, "status": "completed", "conclusion": "success",
            "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": 999999999},
        }] + list(FakeMergeClient().check_runs)
        with self.assertRaisesRegex(mc.MergeRefusedError, "Shadow or competing workflow"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=shadow_lower))

        hosted_label_jobs = copy.deepcopy(FakeMergeClient().jobs_by_id)
        hosted_label_jobs[100]["labels"] = ["ubuntu-latest"]
        with self.assertRaisesRegex(mc.MergeRefusedError, "ephemeral local-CI runner"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(jobs_by_id=hosted_label_jobs))

        hosted_name_jobs = copy.deepcopy(FakeMergeClient().jobs_by_id)
        hosted_name_jobs[100]["runner_name"] = "GitHub Actions 42"
        with self.assertRaisesRegex(mc.MergeRefusedError, "ephemeral local-CI runner"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(jobs_by_id=hosted_name_jobs))

        push_run = copy.deepcopy(FakeMergeClient().workflow_run)
        push_run["event"] = "push"
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow run provenance"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(workflow_run=push_run))
        stale_base_run = copy.deepcopy(FakeMergeClient().workflow_run)
        stale_base_run["pull_requests"][0]["base"]["sha"] = "0" * 40
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow run provenance"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(workflow_run=stale_base_run))

        mixed_jobs = copy.deepcopy(FakeMergeClient().jobs_by_id)
        mixed_jobs[104]["run_id"] = RUN_ID + 1
        mixed_jobs[104]["labels"] = [f"ea-dev-{RUN_ID + 1}-{RUN_ATTEMPT}-playground"]
        mixed_jobs[104]["runner_name"] = f"ea-dev-{RUN_ID + 1}-{RUN_ATTEMPT}-a0b1c204"
        with self.assertRaisesRegex(mc.MergeRefusedError, "single offline.yml workflow run"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(jobs_by_id=mixed_jobs))

        reused_runner_jobs = copy.deepcopy(FakeMergeClient().jobs_by_id)
        reused_runner_jobs[101]["runner_id"] = reused_runner_jobs[100]["runner_id"]
        reused_runner_jobs[101]["runner_name"] = reused_runner_jobs[100]["runner_name"]
        with self.assertRaisesRegex(mc.MergeRefusedError, "distinct disposable runners"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(jobs_by_id=reused_runner_jobs))

        wrong_suite_run = copy.deepcopy(FakeMergeClient().workflow_run)
        wrong_suite_run["check_suite_id"] = SUITE_ID + 1
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow run provenance"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(workflow_run=wrong_suite_run))

        c_w7 = FakeMergeClient(merge_tree=mod_tree, merge_wf_content=mod_content)
        with self.assertRaisesRegex(mc.MergeRefusedError, "Test-merge offline.yml digest differs"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=c_w7)

        wrong_snap = _make_frozen_snapshot(self.base, TAMPERED_OFFLINE_BYTES)
        with self.assertRaisesRegex(mc.MergeRefusedError, "frozen trusted snapshot"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), trusted_snapshot=wrong_snap)
        bad_ci_state = self.base / "bad-ci-state"
        bad_ci_state.mkdir(mode=0o700)
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unable to open private file"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), local_ci_state=bad_ci_state)

        c_ok = FakeMergeClient(
            files=[{"filename": mc.REQUIRED_WORKFLOW_PATH}],
            head_tree=mod_tree, merge_tree=mod_tree,
            head_wf_content=mod_content, merge_wf_content=mod_content,
        )
        res = self._coord(
            pr_number=336, head_sha=HEAD, execute=False, client=c_ok,
            workflow_review_comment_id=8001, approved_workflow_sha256=TAMPERED_OFFLINE_SHA256,
        )
        self.assertEqual(res["offline_workflow_sha256"], TAMPERED_OFFLINE_SHA256)

    def test_rejects_bad_clocks_repo_pr_state_checks_and_review_status(self):
        for bad_now in (True, False, float("inf"), float("nan"), -1, 10**400, "now"):
            with self.assertRaisesRegex(mc.MergeRefusedError, "clock"):
                self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), now=bad_now)

        with self.assertRaisesRegex(mc.MergeRefusedError, "Repository"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False,
                        client=FakeMergeClient(repo={"id": mc.REPO_ID, "private": False, "owner": {"id": mc.OWNER_ID}}))

        dirty = FakeMergeClient()
        dirty.pr["mergeable_state"] = "unstable"
        with self.assertRaisesRegex(mc.MergeRefusedError, "clean"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=dirty)

        bad_runs = [
            {"id": 100 + i, "name": name, "head_sha": HEAD, "status": "completed", "conclusion": "success",
             "app": {"id": 99999 if name == "acceptance" else mc.ACTIONS_APP_ID}, "check_suite": {"id": SUITE_ID}}
            for i, name in enumerate(mc.REQUIRED_CHECKS)
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "acceptance"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=bad_runs))

        wrong_sha_runs = [
            {"id": 100 + i, "name": name, "head_sha": "0" * 40 if name == "playground" else HEAD,
             "status": "completed", "conclusion": "success", "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": SUITE_ID}}
            for i, name in enumerate(mc.REQUIRED_CHECKS)
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "playground"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=wrong_sha_runs))

        rerun_fail = [
            *[{"id": 100 + i, "name": name, "head_sha": HEAD, "status": "completed", "conclusion": "success",
               "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": SUITE_ID}}
              for i, name in enumerate(mc.REQUIRED_CHECKS)],
            {"id": 500, "name": "postgres", "head_sha": HEAD, "status": "completed", "conclusion": "failure",
             "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": SUITE_ID}},
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "postgres"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=rerun_fail))

        with self.assertRaisesRegex(mc.MergeRefusedError, "agent-review"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(statuses=[]))
        with self.assertRaisesRegex(mc.MergeRefusedError, "bot ID"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), reviewer_bot_id=12345)
        with self.assertRaisesRegex(mc.MergeRefusedError, "bot login"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), reviewer_bot_login="other-app[bot]")
        human_status = [{
            "id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success",
            "description": "Reviewed by human", "creator": {"id": BOT_ID, "login": "tyree88", "type": "User"},
        }]
        with self.assertRaisesRegex(mc.MergeRefusedError, "GitHub App bot"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(statuses=human_status))
        superseded_status = [
            {"id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success",
             "description": "ok", "creator": {"id": BOT_ID, "login": BOT_LOGIN, "type": "Bot"}},
            {"id": 62571724999, "context": mc.STATUS_CONTEXT, "state": "failure",
             "description": "blocked", "creator": {"id": BOT_ID, "login": BOT_LOGIN, "type": "Bot"}},
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "agent-review"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(statuses=superseded_status))

    def test_workflow_change_requires_specific_verified_review_comment(self):
        head_tree = {"truncated": False, "tree": [
            {"path": ".github", "mode": "040000", "type": "tree", "sha": "8" * 40},
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": "7" * 40},
            {"path": mc.REQUIRED_WORKFLOW_PATH, "mode": "100644", "type": "blob", "sha": MOD_BLOB_SHA},
        ]}
        mod_content = _content_payload(TAMPERED_OFFLINE_BYTES, MOD_BLOB_SHA)
        files = [{"filename": mc.REQUIRED_WORKFLOW_PATH}]
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow_review_comment_id"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False,
                        client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content),
                        approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)

        no_path_comment = {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/336#issuecomment-8001",
            "body": f"Reviewed PR at {HEAD}. No check weakened.",
        }
        with self.assertRaisesRegex(mc.MergeRefusedError, "Workflow review comment"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False,
                        client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content, comment=no_path_comment),
                        workflow_review_comment_id=8001, approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)

        no_attest_comment = {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/336#issuecomment-8001",
            "body": f"Touched .github/workflows/offline.yml at {HEAD}.",
        }
        with self.assertRaisesRegex(mc.MergeRefusedError, "Workflow review comment"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False,
                        client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content, comment=no_attest_comment),
                        workflow_review_comment_id=8001, approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)

        bad_url_comment = {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/999#issuecomment-8001",
            "body": f"Reviewed .github/workflows/offline.yml at {HEAD}. No check weakened.",
        }
        with self.assertRaisesRegex(mc.MergeRefusedError, "Workflow review comment"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False,
                        client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content, comment=bad_url_comment),
                        workflow_review_comment_id=8001, approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)

        with self.assertRaisesRegex(mc.MergeRefusedError, "truncated"):
            self._coord(pr_number=336, head_sha=HEAD, execute=False,
                        client=FakeMergeClient(head_tree={"truncated": True, "tree": []}))

        res = self._coord(pr_number=336, head_sha=HEAD, execute=False,
                          client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content),
                          workflow_review_comment_id=8001, approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)
        self.assertEqual(res["changed_workflows"], [mc.REQUIRED_WORKFLOW_PATH])

    def test_clients_refuse_writes_redirects_foreign_hosts_and_redact_token(self):
        ro = mc.ReadOnlyGhClient(gh_bin="/usr/bin/true")
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.assertRaisesRegex(mc.MergeRefusedError, "non-GET"):
                ro.request(method, "repos/tyree88/ephemeral-agents/pulls/336/merge")

        with self.assertRaises(mc.MergeRefusedError):
            mc.GitHubHttpsClient(token="t", api_base="http://api.github.com")
        secret = "ghs_merge_coordinator_secret_987654"
        closed = []

        class TrackedBytesIO(io.BytesIO):
            def close(self):
                closed.append(True)
                super().close()

        class HttpErrOpener:
            def open(self, req, timeout=None):
                assert req.get_header("Authorization") == f"Bearer {secret}"
                raise urllib.error.HTTPError(
                    req.full_url, 403, f"Forbidden {secret}", {"X-Secret": secret},
                    TrackedBytesIO(f"leaked {secret}".encode()),
                )

        c_http = mc.GitHubHttpsClient(token=secret, opener=HttpErrOpener())
        with self.assertRaises(mc.MergeRefusedError) as ctx1:
            c_http.get_json("repos/tyree88/ephemeral-agents")
        self.assertNotIn(secret, str(ctx1.exception))
        self.assertTrue(closed)

        class NetErrOpener:
            def open(self, req, timeout=None):
                raise OSError(f"boom with {secret}")

        c_net = mc.GitHubHttpsClient(token=secret, opener=NetErrOpener())
        with self.assertRaises(mc.MergeRefusedError) as ctx2:
            c_net.get_json("repos/tyree88/ephemeral-agents")
        self.assertNotIn(secret, str(ctx2.exception))
        self.assertTrue(ctx2.exception.__suppress_context__)

        with self.assertRaises(mc.MergeRefusedError):
            c_net.request("GET", "https://evil.example/repos/x")
        with self.assertRaises(mc.MergeRefusedError):
            mc._NoRedirectHandler().redirect_request(None, None, 302, "Found", {}, "https://evil.example")


if __name__ == "__main__":
    unittest.main()
