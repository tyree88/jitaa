"""Unit and negative-control tests for the single dev-only merge coordinator
and its fail-closed trusted-workflow provenance gate.

Covers:
- main-branch refusal (including pre-PUT retargeting TOCTOU),
- kill-switch halting (including pre-PUT STOP and symlink STOP),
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
- unknown-state / corrupted-log / merging / uncertain fencing, bad clocks,
- ReadOnlyGhClient write refusal, and HTTPS client security boundaries.
"""
import base64
import copy
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error

import merge_coordinator as mc

HEAD = "b" * 40
DEV = "d" * 40
MERGE = "a" * 40
LANDED = "c" * 40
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
    def __init__(self, *, pr=None, pr_after=None, pr_final=None, dev_sha=DEV,
                 final_dev_sha=None, compare=None, merge_commit=None,
                 check_runs=None, jobs_by_id=None, workflow_run=None,
                 attempt_jobs=None, statuses=None, files=None,
                 dev_tree=None, head_tree=None, merge_tree=None,
                 dev_wf_content=None, head_wf_content=None, merge_wf_content=None,
                 comment=None, repo=None, on_pr_read=None,
                 merge_response=(200, {}, {"merged": True, "sha": LANDED})):
        self.calls = []
        self.repo = repo if repo is not None else {"id": mc.REPO_ID, "private": True, "owner": {"id": mc.OWNER_ID}}
        self.files = files if files is not None else [{"filename": "tools/local_ci/controller.py"}]
        self.pr = pr if pr is not None else {
            "number": 336, "state": "open", "draft": False,
            "mergeable": True, "mergeable_state": "clean",
            "changed_files": len(self.files),
            "user": {"id": mc.OWNER_ID},
            "base": {"ref": "dev", "sha": dev_sha, "repo": {"id": mc.REPO_ID}},
            "head": {"ref": "factory/current-base-guard", "sha": HEAD, "repo": {"id": mc.REPO_ID}},
            "merge_commit_sha": MERGE,
        }
        self.pr_after = pr_after
        self.pr_final = pr_final
        self._pr_reads = 0
        self.on_pr_read = on_pr_read
        self.dev_sha = dev_sha
        self.final_dev_sha = final_dev_sha if final_dev_sha is not None else dev_sha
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
            if self._pr_reads >= 3 and self.pr_final is not None:
                return self.pr_final
            return self.pr
        if path == f"repos/{mc.REPO}/git/ref/heads/dev":
            self._dev_reads += 1
            sha = self.final_dev_sha if self._dev_reads > 1 else self.dev_sha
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

    def test_refuses_main_target_and_pre_put_retarget_to_main(self):
        client = FakeMergeClient()
        client.pr["base"]["ref"] = "main"
        with self.assertRaisesRegex(mc.MergeRefusedError, "dev"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client, state_dir=self.state)
        self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))

        retargeted = copy.deepcopy(FakeMergeClient().pr)
        retargeted["base"]["ref"] = "main"
        client2 = FakeMergeClient(pr_final=retargeted)
        with self.assertRaisesRegex(mc.MergeRefusedError, "PR target, state, or head changed"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client2, state_dir=self.state)
        self.assertFalse(any(m == "PUT" for m, _, _ in client2.calls))

    def test_kill_switch_stops_before_api_and_before_put_including_symlink(self):
        stop = self.state / "STOP"
        stop.write_text("halted\n", encoding="utf-8")
        client = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client, state_dir=self.state)
        self.assertEqual(client.calls, [])
        stop.unlink()

        custom_stop = self.state.parent / "ext-stop"
        custom_stop.symlink_to("/nonexistent/stop-target")
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=FakeMergeClient(),
                                state_dir=self.state, kill_switch=custom_stop)
        custom_stop.unlink()

        def create_stop_on_second_read(n):
            if n == 2:
                (self.state / "STOP").write_text("late-stop\n", encoding="utf-8")
        client3 = FakeMergeClient(on_pr_read=create_stop_on_second_read)
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client3, state_dir=self.state)
        self.assertFalse(any(m == "PUT" for m, _, _ in client3.calls))

    def test_competing_host_lock_and_unsafe_state_files_refused(self):
        lock_file = self.state / "lock"
        lock_file.write_text("", encoding="utf-8")
        os.chmod(lock_file, 0o600)
        with lock_file.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            client = FakeMergeClient()
            with self.assertRaisesRegex(mc.MergeRefusedError, "lock"):
                mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=client, state_dir=self.state)
            self.assertEqual(client.calls, [])
        lock_file.unlink()

        link_state = self.state.parent / "state-link"
        link_state.symlink_to(self.state)
        with self.assertRaisesRegex(mc.MergeRefusedError, "symlink"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=link_state)

        loose = self.state.parent / "loose-state"
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        with self.assertRaisesRegex(mc.MergeRefusedError, "0700"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=loose)

        target = self.state.parent / "other.jsonl"
        target.write_text("", encoding="utf-8")
        os.chmod(target, 0o600)
        os.link(target, self.state / "merges.jsonl")
        with self.assertRaisesRegex(mc.MergeRefusedError, "single-link"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=self.state)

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
        res = mc.coordinate_merge(
            pr_number=336, head_sha=HEAD, execute=False, client=client, state_dir=self.state,
            trusted_snapshot=snap, local_ci_state=ci_state, now=1_700_000_000,
        )
        self.assertEqual(res["state"], "dry-run-eligible")
        self.assertEqual(res["workflow_run_id"], RUN_ID)
        self.assertEqual(res["offline_workflow_sha256"], TRUSTED_OFFLINE_SHA256)
        self.assertIsNone(res["merged_sha"])
        self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))

    def test_execute_merges_once_and_blocks_duplicate_retry(self):
        client = FakeMergeClient()
        res = mc.coordinate_merge(
            pr_number=336, head_sha=HEAD, execute=True, client=client, state_dir=self.state,
            reviewer_bot_id=99901, reviewer_bot_login="ephemeral-agents-reviewer[bot]",
            now=1_700_000_000,
        )
        self.assertEqual(res["state"], "merged")
        self.assertEqual(res["merged_sha"], LANDED)
        put_calls = [(p, b) for m, p, b in client.calls if m == "PUT"]
        self.assertEqual(put_calls, [(f"repos/{mc.REPO}/pulls/336/merge", {"sha": HEAD, "merge_method": "merge"})])
        client2 = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "duplicate"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client2, state_dir=self.state, now=1_700_000_001)
        self.assertFalse(any(m == "PUT" for m, _, _ in client2.calls))

    def test_dev_advancing_before_put_aborts_without_merging(self):
        client = FakeMergeClient(final_dev_sha="9" * 40)
        with self.assertRaisesRegex(mc.MergeRefusedError, "dev advanced"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client, state_dir=self.state)
        self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))

    def test_uncertain_merging_unknown_and_corrupted_records_fence_all_runs(self):
        client = FakeMergeClient(merge_response=mc.MergeRefusedError("network timeout"))
        with self.assertRaises(mc.MergeRefusedError):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client, state_dir=self.state)
        client2 = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain"):
            mc.coordinate_merge(pr_number=337, head_sha="e" * 40, execute=False, client=client2, state_dir=self.state)
        self.assertEqual(client2.calls, [])

        log = self.state / "merges.jsonl"
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"pr_number": 336, "head_sha": HEAD, "dev_sha": DEV, "state": "reconcild"}) + "\n")
        with self.assertRaisesRegex(mc.MergeRefusedError, "Invalid or unknown state"):
            mc.coordinate_merge(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient(), state_dir=self.state)

        log.write_text(json.dumps({"pr_number": 336, "head_sha": HEAD, "dev_sha": DEV, "state": "reconciled"}) + "\n", encoding="utf-8")
        os.chmod(log, 0o600)
        with self.assertRaisesRegex(mc.MergeRefusedError, "HTTP 500"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=FakeMergeClient(merge_response=(500, {}, None)), state_dir=self.state)
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain"):
            mc.coordinate_merge(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient(), state_dir=self.state)

        log.write_text(json.dumps({"pr_number": 336, "head_sha": HEAD, "dev_sha": DEV, "state": "merging"}) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled merging"):
            mc.coordinate_merge(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient(), state_dir=self.state)
        log.write_bytes(b"\xff\xfe\xfd")
        with self.assertRaisesRegex(mc.MergeRefusedError, "decode"):
            mc.coordinate_merge(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient(), state_dir=self.state)

    def test_clean_409_refusal_records_merge_error_and_blocks_blind_retry(self):
        client = FakeMergeClient(merge_response=(409, {}, None))
        with self.assertRaisesRegex(mc.MergeRefusedError, "HTTP 409"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client, state_dir=self.state)
        client2 = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "merge-error"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client2, state_dir=self.state)

    def test_workflow_spoofing_alteration_removal_and_runner_escape_negative_controls(self):
        # NC-W1: PR alters offline.yml while retaining all 5 context names & GitHub Actions app.id 15368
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
        # Even WITH a workflow review comment, refuses without explicit pinned workflow digest / snapshot!
        with self.assertRaisesRegex(mc.MergeRefusedError, "explicit --trusted-snapshot or --approved-workflow-sha256"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=c_w1,
                                state_dir=self.state, workflow_review_comment_id=8001)

        # NC-W2: PR deletes offline.yml and replaces with shadow workflow emitting all 5 context names
        deleted_tree = {"truncated": False, "tree": [
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": "6" * 40},
            {"path": ".github/workflows/spoof.yml", "mode": "100644", "type": "blob", "sha": MOD_BLOB_SHA},
        ]}
        c_w2 = FakeMergeClient(
            files=[{"filename": mc.REQUIRED_WORKFLOW_PATH}, {"filename": ".github/workflows/spoof.yml"}],
            head_tree=deleted_tree, merge_tree=deleted_tree,
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "missing"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=c_w2,
                                state_dir=self.state, workflow_review_comment_id=8001)

        # NC-W2b: Even if offline.yml exists, workflow run executed .github/workflows/spoof.yml -> refused!
        spoof_run = copy.deepcopy(FakeMergeClient().workflow_run)
        spoof_run["path"] = ".github/workflows/spoof.yml"
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow run provenance"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(workflow_run=spoof_run), state_dir=self.state)

        # NC-W3: Unchanged offline.yml + shadow workflow adds a second `acceptance` check_run in another check_suite
        shadow_checks = list(FakeMergeClient().check_runs) + [{
            "id": 999999, "name": "acceptance", "head_sha": HEAD, "status": "completed", "conclusion": "success",
            "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": 999999999},
        }]
        with self.assertRaisesRegex(mc.MergeRefusedError, "single workflow check_suite|Shadow"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(check_runs=shadow_checks), state_dir=self.state)

        # NC-W3b: Shadow check_run with LOWER id (so latest_by_name stays in trusted suite) still refused!
        shadow_lower = [{
            "id": 1, "name": "acceptance", "head_sha": HEAD, "status": "completed", "conclusion": "success",
            "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": 999999999},
        }] + list(FakeMergeClient().check_runs)
        with self.assertRaisesRegex(mc.MergeRefusedError, "Shadow or competing workflow"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(check_runs=shadow_lower), state_dir=self.state)

        # NC-W4a: Runner label escape to ubuntu-latest (even with matching runner_name) refused!
        hosted_label_jobs = copy.deepcopy(FakeMergeClient().jobs_by_id)
        hosted_label_jobs[100]["labels"] = ["ubuntu-latest"]
        with self.assertRaisesRegex(mc.MergeRefusedError, "ephemeral local-CI runner"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(jobs_by_id=hosted_label_jobs), state_dir=self.state)

        # NC-W4b: Non-ephemeral runner_name (even with matching label) refused!
        hosted_name_jobs = copy.deepcopy(FakeMergeClient().jobs_by_id)
        hosted_name_jobs[100]["runner_name"] = "GitHub Actions 42"
        with self.assertRaisesRegex(mc.MergeRefusedError, "ephemeral local-CI runner"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(jobs_by_id=hosted_name_jobs), state_dir=self.state)

        # NC-W5: Spoofed workflow event (`push`) or stale PR `base.sha` on workflow run refused!
        push_run = copy.deepcopy(FakeMergeClient().workflow_run)
        push_run["event"] = "push"
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow run provenance"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(workflow_run=push_run), state_dir=self.state)
        stale_base_run = copy.deepcopy(FakeMergeClient().workflow_run)
        stale_base_run["pull_requests"][0]["base"]["sha"] = "0" * 40
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow run provenance"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(workflow_run=stale_base_run), state_dir=self.state)

        # NC-W6: Mixed workflow runs across the 5 checks refused!
        mixed_jobs = copy.deepcopy(FakeMergeClient().jobs_by_id)
        mixed_jobs[104]["run_id"] = RUN_ID + 1
        mixed_jobs[104]["labels"] = [f"ea-dev-{RUN_ID + 1}-{RUN_ATTEMPT}-playground"]
        mixed_jobs[104]["runner_name"] = f"ea-dev-{RUN_ID + 1}-{RUN_ATTEMPT}-a0b1c204"
        with self.assertRaisesRegex(mc.MergeRefusedError, "single offline.yml workflow run"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(jobs_by_id=mixed_jobs), state_dir=self.state)

        # NC-W6b: Runner reuse across two required jobs (must be 5 distinct disposable VMs) refused!
        reused_runner_jobs = copy.deepcopy(FakeMergeClient().jobs_by_id)
        reused_runner_jobs[101]["runner_id"] = reused_runner_jobs[100]["runner_id"]
        reused_runner_jobs[101]["runner_name"] = reused_runner_jobs[100]["runner_name"]
        with self.assertRaisesRegex(mc.MergeRefusedError, "distinct disposable runners"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(jobs_by_id=reused_runner_jobs), state_dir=self.state)

        # NC-W6c: Workflow run check_suite_id mismatch refused!
        wrong_suite_run = copy.deepcopy(FakeMergeClient().workflow_run)
        wrong_suite_run["check_suite_id"] = SUITE_ID + 1
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow run provenance"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(workflow_run=wrong_suite_run), state_dir=self.state)

        # NC-W7: Test-merge commit offline.yml differs from PR head refused!
        c_w7 = FakeMergeClient(merge_tree=mod_tree, merge_wf_content=mod_content)
        with self.assertRaisesRegex(mc.MergeRefusedError, "Test-merge offline.yml digest differs"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=c_w7, state_dir=self.state)

        # NC-W8: Frozen trusted snapshot mismatch & tampered local CI receipt refused!
        wrong_snap = _make_frozen_snapshot(self.base, TAMPERED_OFFLINE_BYTES)
        with self.assertRaisesRegex(mc.MergeRefusedError, "frozen trusted snapshot"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(), state_dir=self.state, trusted_snapshot=wrong_snap)
        bad_ci_state = self.base / "bad-ci-state"
        bad_ci_state.mkdir(mode=0o700)
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unable to open private file"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(), state_dir=self.state, local_ci_state=bad_ci_state)

        # Positive control: explicitly approved workflow digest + verified review comment passes
        c_ok = FakeMergeClient(
            files=[{"filename": mc.REQUIRED_WORKFLOW_PATH}],
            head_tree=mod_tree, merge_tree=mod_tree,
            head_wf_content=mod_content, merge_wf_content=mod_content,
        )
        res = mc.coordinate_merge(
            pr_number=336, head_sha=HEAD, execute=False, client=c_ok, state_dir=self.state,
            workflow_review_comment_id=8001, approved_workflow_sha256=TAMPERED_OFFLINE_SHA256,
        )
        self.assertEqual(res["offline_workflow_sha256"], TAMPERED_OFFLINE_SHA256)

    def test_rejects_bad_clocks_repo_pr_state_checks_and_review_status(self):
        for bad_now in (True, False, float("inf"), float("nan"), -1, 10**400, "now"):
            with self.assertRaisesRegex(mc.MergeRefusedError, "clock"):
                mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=self.state, now=bad_now)

        with self.assertRaisesRegex(mc.MergeRefusedError, "Repository"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(repo={"id": mc.REPO_ID, "private": False, "owner": {"id": mc.OWNER_ID}}),
                                state_dir=self.state)

        dirty = FakeMergeClient()
        dirty.pr["mergeable_state"] = "unstable"
        with self.assertRaisesRegex(mc.MergeRefusedError, "clean"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=dirty, state_dir=self.state)

        bad_runs = [
            {"id": 100 + i, "name": name, "head_sha": HEAD, "status": "completed", "conclusion": "success",
             "app": {"id": 99999 if name == "acceptance" else mc.ACTIONS_APP_ID}, "check_suite": {"id": SUITE_ID}}
            for i, name in enumerate(mc.REQUIRED_CHECKS)
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "acceptance"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=bad_runs), state_dir=self.state)

        wrong_sha_runs = [
            {"id": 100 + i, "name": name, "head_sha": "0" * 40 if name == "playground" else HEAD,
             "status": "completed", "conclusion": "success", "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": SUITE_ID}}
            for i, name in enumerate(mc.REQUIRED_CHECKS)
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "playground"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=wrong_sha_runs), state_dir=self.state)

        rerun_fail = [
            *[{"id": 100 + i, "name": name, "head_sha": HEAD, "status": "completed", "conclusion": "success",
               "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": SUITE_ID}}
              for i, name in enumerate(mc.REQUIRED_CHECKS)],
            {"id": 500, "name": "postgres", "head_sha": HEAD, "status": "completed", "conclusion": "failure",
             "app": {"id": mc.ACTIONS_APP_ID}, "check_suite": {"id": SUITE_ID}},
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "postgres"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=rerun_fail), state_dir=self.state)

        with self.assertRaisesRegex(mc.MergeRefusedError, "agent-review"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(statuses=[]), state_dir=self.state)
        with self.assertRaisesRegex(mc.MergeRefusedError, "bot ID"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=self.state, reviewer_bot_id=12345)
        with self.assertRaisesRegex(mc.MergeRefusedError, "bot login"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=self.state, reviewer_bot_login="other-app[bot]")
        human_status = [{
            "id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success",
            "description": "Reviewed by human", "creator": {"id": 99901, "login": "tyree88", "type": "User"},
        }]
        with self.assertRaisesRegex(mc.MergeRefusedError, "GitHub App bot"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(statuses=human_status), state_dir=self.state, reviewer_bot_id=99901)
        superseded_status = [
            {"id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success",
             "description": "ok", "creator": {"id": 99901, "login": "ephemeral-agents-reviewer[bot]", "type": "Bot"}},
            {"id": 62571724999, "context": mc.STATUS_CONTEXT, "state": "failure",
             "description": "blocked", "creator": {"id": 99901, "login": "ephemeral-agents-reviewer[bot]", "type": "Bot"}},
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "agent-review"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(statuses=superseded_status), state_dir=self.state)

    def test_workflow_change_requires_specific_verified_review_comment(self):
        head_tree = {"truncated": False, "tree": [
            {"path": ".github", "mode": "040000", "type": "tree", "sha": "8" * 40},
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": "7" * 40},
            {"path": mc.REQUIRED_WORKFLOW_PATH, "mode": "100644", "type": "blob", "sha": MOD_BLOB_SHA},
        ]}
        mod_content = _content_payload(TAMPERED_OFFLINE_BYTES, MOD_BLOB_SHA)
        files = [{"filename": mc.REQUIRED_WORKFLOW_PATH}]
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow_review_comment_id"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content),
                                state_dir=self.state, approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)

        no_path_comment = {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/336#issuecomment-8001",
            "body": f"Reviewed PR at {HEAD}. No check weakened.",
        }
        with self.assertRaisesRegex(mc.MergeRefusedError, "Workflow review comment"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content, comment=no_path_comment),
                                state_dir=self.state, workflow_review_comment_id=8001,
                                approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)

        no_attest_comment = {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/336#issuecomment-8001",
            "body": f"Touched .github/workflows/offline.yml at {HEAD}.",
        }
        with self.assertRaisesRegex(mc.MergeRefusedError, "Workflow review comment"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content, comment=no_attest_comment),
                                state_dir=self.state, workflow_review_comment_id=8001,
                                approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)

        bad_url_comment = {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/999#issuecomment-8001",
            "body": f"Reviewed .github/workflows/offline.yml at {HEAD}. No check weakened.",
        }
        with self.assertRaisesRegex(mc.MergeRefusedError, "Workflow review comment"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content, comment=bad_url_comment),
                                state_dir=self.state, workflow_review_comment_id=8001,
                                approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)

        with self.assertRaisesRegex(mc.MergeRefusedError, "truncated"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(head_tree={"truncated": True, "tree": []}),
                                state_dir=self.state)

        res = mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                  client=FakeMergeClient(files=files, head_tree=head_tree, head_wf_content=mod_content),
                                  state_dir=self.state, workflow_review_comment_id=8001,
                                  approved_workflow_sha256=TAMPERED_OFFLINE_SHA256)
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
