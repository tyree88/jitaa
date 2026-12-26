"""Unit and negative-control tests for the single dev-only merge coordinator.

Covers main-branch refusal (including pre-PUT retargeting TOCTOU), kill-switch
halting (including pre-PUT STOP creation and symlink STOP), host lock contention,
private-dir/symlink/hardlink/permission checks, stale base / diverged head /
merge-parent checks, required Actions checks (with head_sha + app.id), pinned
reviewer bot identity, immutable Git Tree workflow audit and review comment
verification, unknown-state/corrupted-log/merging/uncertain fencing, bad clock
rejection, ReadOnlyGhClient write refusal, and HTTPS client security boundaries.
"""
import copy
import fcntl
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


class FakeMergeClient:
    def __init__(self, *, pr=None, pr_after=None, pr_final=None, dev_sha=DEV,
                 final_dev_sha=None, compare=None, merge_commit=None,
                 check_runs=None, statuses=None, files=None, dev_tree=None,
                 head_tree=None, comment=None, repo=None, on_pr_read=None,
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
             "app": {"id": mc.ACTIONS_APP_ID}}
            for i, name in enumerate(mc.REQUIRED_CHECKS)
        ]
        self.statuses = statuses if statuses is not None else [
            {"id": 62571724102, "context": mc.STATUS_CONTEXT, "state": "success",
             "description": "Reviewed by Independent-Agent, not the author",
             "target_url": f"https://github.com/{mc.REPO}/pull/336#issuecomment-8001",
             "creator": {"id": 99901, "login": "ephemeral-agents-reviewer[bot]", "type": "Bot"}},
        ]
        default_wf = [
            {"path": ".github", "mode": "040000", "type": "tree", "sha": "e" * 40},
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": "f" * 40},
            {"path": ".github/workflows/offline.yml", "mode": "100644", "type": "blob", "sha": "1" * 40},
        ]
        self.dev_tree = dev_tree if dev_tree is not None else {"truncated": False, "tree": default_wf}
        self.head_tree = head_tree if head_tree is not None else {"truncated": False, "tree": default_wf}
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
        if path == f"repos/{mc.REPO}/issues/comments/8001":
            return self.comment
        raise AssertionError(f"Unexpected GET: {path}")

    def get_pages(self, path, *, items_key=None):
        self.calls.append(("GET_PAGES", path, None))
        if "check-runs" in path:
            return list(self.check_runs)
        if "/statuses" in path:
            return list(self.statuses)
        if "/files" in path:
            return list(self.files)
        raise AssertionError(f"Unexpected GET_PAGES: {path}")


class MergeCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ea-mc-test-")
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name).resolve() / "state"
        self.state.mkdir(mode=0o700)

    def test_refuses_main_target_and_pre_put_retarget_to_main(self):
        client = FakeMergeClient()
        client.pr["base"]["ref"] = "main"
        with self.assertRaisesRegex(mc.MergeRefusedError, "dev"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client, state_dir=self.state)
        self.assertFalse(any(m == "PUT" for m, _, _ in client.calls))

        # Pre-PUT TOCTOU: PR retargeted from dev -> main after verify_merge_candidate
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

        # Dangling symlink kill switch still halts fail-closed
        custom_stop = self.state.parent / "ext-stop"
        custom_stop.symlink_to("/nonexistent/stop-target")
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=FakeMergeClient(),
                                state_dir=self.state, kill_switch=custom_stop)
        custom_stop.unlink()

        # STOP created mid-verification halts immediately before PUT /merge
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

        # Symlink state dir rejected
        link_state = self.state.parent / "state-link"
        link_state.symlink_to(self.state)
        with self.assertRaisesRegex(mc.MergeRefusedError, "symlink"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=link_state)

        # Loose directory permissions rejected
        loose = self.state.parent / "loose-state"
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        with self.assertRaisesRegex(mc.MergeRefusedError, "0700"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=loose)

        # Hardlinked merges.jsonl rejected
        target = self.state.parent / "other.jsonl"
        target.write_text("", encoding="utf-8")
        os.chmod(target, 0o600)
        os.link(target, self.state / "merges.jsonl")
        with self.assertRaisesRegex(mc.MergeRefusedError, "single-link"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=self.state)

    def test_dry_run_verifies_all_gates_without_merging(self):
        client = FakeMergeClient()
        res = mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=client, state_dir=self.state, now=1_700_000_000)
        self.assertEqual(res["state"], "dry-run-eligible")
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
        # 1. Network exception -> uncertain fences subsequent runs
        client = FakeMergeClient(merge_response=mc.MergeRefusedError("network timeout"))
        with self.assertRaises(mc.MergeRefusedError):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=client, state_dir=self.state)
        client2 = FakeMergeClient()
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain"):
            mc.coordinate_merge(pr_number=337, head_sha="e" * 40, execute=False, client=client2, state_dir=self.state)
        self.assertEqual(client2.calls, [])

        # 2. Unknown/typoed state appended does NOT clear the fence; fails closed
        log = self.state / "merges.jsonl"
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"pr_number": 336, "head_sha": HEAD, "dev_sha": DEV, "state": "reconcild"}) + "\n")
        with self.assertRaisesRegex(mc.MergeRefusedError, "Invalid or unknown state"):
            mc.coordinate_merge(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient(), state_dir=self.state)

        # 3. Valid "reconciled" record lifts fence; HTTP 500 re-fences as uncertain
        log.write_text(json.dumps({"pr_number": 336, "head_sha": HEAD, "dev_sha": DEV, "state": "reconciled"}) + "\n", encoding="utf-8")
        os.chmod(log, 0o600)
        with self.assertRaisesRegex(mc.MergeRefusedError, "HTTP 500"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=True, client=FakeMergeClient(merge_response=(500, {}, None)), state_dir=self.state)
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain"):
            mc.coordinate_merge(pr_number=337, head_sha="e" * 40, execute=False, client=FakeMergeClient(), state_dir=self.state)

        # 4. Leftover "merging" crash record fences; corrupted UTF-8 fails closed with MergeRefusedError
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

    def test_rejects_bad_clocks_repo_pr_state_checks_and_review_status(self):
        for bad_now in (True, False, float("inf"), float("nan"), -1, 10**400, "now"):
            with self.assertRaisesRegex(mc.MergeRefusedError, "clock"):
                mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(), state_dir=self.state, now=bad_now)

        # Public repo rejected
        with self.assertRaisesRegex(mc.MergeRefusedError, "Repository"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(repo={"id": mc.REPO_ID, "private": False, "owner": {"id": mc.OWNER_ID}}),
                                state_dir=self.state)

        # Non-clean mergeable_state rejected
        dirty = FakeMergeClient()
        dirty.pr["mergeable_state"] = "unstable"
        with self.assertRaisesRegex(mc.MergeRefusedError, "clean"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=dirty, state_dir=self.state)

        # Check run from non-Actions app or mismatched head_sha rejected
        bad_runs = [
            {"id": 100 + i, "name": name, "head_sha": HEAD, "status": "completed", "conclusion": "success",
             "app": {"id": 99999 if name == "acceptance" else mc.ACTIONS_APP_ID}}
            for i, name in enumerate(mc.REQUIRED_CHECKS)
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "acceptance"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=bad_runs), state_dir=self.state)
        wrong_sha_runs = [
            {"id": 100 + i, "name": name, "head_sha": "0" * 40 if name == "playground" else HEAD,
             "status": "completed", "conclusion": "success", "app": {"id": mc.ACTIONS_APP_ID}}
            for i, name in enumerate(mc.REQUIRED_CHECKS)
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "playground"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=wrong_sha_runs), state_dir=self.state)

        # Newer failing check supersedes older passing check
        rerun_fail = [
            *[{"id": 100 + i, "name": name, "head_sha": HEAD, "status": "completed", "conclusion": "success", "app": {"id": mc.ACTIONS_APP_ID}}
              for i, name in enumerate(mc.REQUIRED_CHECKS)],
            {"id": 500, "name": "postgres", "head_sha": HEAD, "status": "completed", "conclusion": "failure", "app": {"id": mc.ACTIONS_APP_ID}},
        ]
        with self.assertRaisesRegex(mc.MergeRefusedError, "postgres"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False, client=FakeMergeClient(check_runs=rerun_fail), state_dir=self.state)

        # Missing, non-Bot, wrong bot ID, wrong login, or superseded agent-review status rejected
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
            {"path": ".github/workflows/offline.yml", "mode": "100644", "type": "blob", "sha": "2" * 40},
        ]}
        files = [{"filename": ".github/workflows/offline.yml"}]
        with self.assertRaisesRegex(mc.MergeRefusedError, "workflow_review_comment_id"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(files=files, head_tree=head_tree), state_dir=self.state)

        # 1. Comment with non-weakening phrase & head_sha but missing workflow path rejected
        no_path_comment = {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/336#issuecomment-8001",
            "body": f"Reviewed PR at {HEAD}. No check weakened.",
        }
        with self.assertRaisesRegex(mc.MergeRefusedError, "Workflow review comment"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(files=files, head_tree=head_tree, comment=no_path_comment),
                                state_dir=self.state, workflow_review_comment_id=8001)

        # 2. Comment with workflow path & head_sha but missing non-weakening attestation rejected
        no_attest_comment = {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/336#issuecomment-8001",
            "body": f"Touched .github/workflows/offline.yml at {HEAD}.",
        }
        with self.assertRaisesRegex(mc.MergeRefusedError, "Workflow review comment"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(files=files, head_tree=head_tree, comment=no_attest_comment),
                                state_dir=self.state, workflow_review_comment_id=8001)

        # Comment with workflow path & non-weakening attestation but mismatched html_url rejected
        bad_url_comment = {
            "id": 8001, "user": {"id": mc.OWNER_ID},
            "issue_url": f"{mc.API_BASE}/repos/{mc.REPO}/issues/336",
            "html_url": f"https://github.com/{mc.REPO}/pull/999#issuecomment-8001",
            "body": f"Reviewed .github/workflows/offline.yml at {HEAD}. No check weakened.",
        }
        with self.assertRaisesRegex(mc.MergeRefusedError, "Workflow review comment"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(files=files, head_tree=head_tree, comment=bad_url_comment),
                                state_dir=self.state, workflow_review_comment_id=8001)

        # Truncated git tree rejected fail-closed
        with self.assertRaisesRegex(mc.MergeRefusedError, "truncated"):
            mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                client=FakeMergeClient(head_tree={"truncated": True, "tree": []}),
                                state_dir=self.state)

        # Properly attested review comment passes
        res = mc.coordinate_merge(pr_number=336, head_sha=HEAD, execute=False,
                                  client=FakeMergeClient(files=files, head_tree=head_tree),
                                  state_dir=self.state, workflow_review_comment_id=8001)
        self.assertEqual(res["changed_workflows"], [".github/workflows/offline.yml"])

    def test_clients_refuse_writes_redirects_foreign_hosts_and_redact_token(self):
        # ReadOnlyGhClient refuses non-GET writes
        ro = mc.ReadOnlyGhClient(gh_bin="/usr/bin/true")
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.assertRaisesRegex(mc.MergeRefusedError, "non-GET"):
                ro.request(method, "repos/tyree88/ephemeral-agents/pulls/336/merge")

        # GitHubHttpsClient enforces https, pinned origin, no redirects, closes HTTPError, redacts token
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
