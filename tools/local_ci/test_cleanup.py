import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import controller

class CleanupGate(unittest.TestCase):
    def test_cleanup_failure_is_recorded_and_stops_work(self):
        run = {"id": 10, "run_attempt": 1, "head_sha": "head"}
        job = {"id": 20, "name": "acceptance"}
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            with patch.object(controller, "STATE", state), \
                 patch.object(controller, "lifecycle", return_value=("success", 123)), \
                 patch.object(controller, "cleanup", side_effect=RuntimeError("cleanup failed")):
                with self.assertRaises(RuntimeError):
                    controller.run_job(run, job)
            record = json.loads((state / "10-1-20.json").read_text())
            self.assertEqual(record["state"], "cleanup-error")

    def test_stale_job_cleans_up_without_halting_watch(self):
        run = {"id": 11, "run_attempt": 1, "head_sha": "head"}
        job = {"id": 21, "name": "acceptance"}
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            with patch.object(controller, "STATE", state), \
                 patch.object(controller, "lifecycle", side_effect=controller.JobStaleError("stale")), \
                 patch.object(controller, "cleanup") as mock_cleanup:
                self.assertTrue(controller.run_job(run, job))
                mock_cleanup.assert_called_once()
            record = json.loads((state / "11-1-21.json").read_text())
            self.assertEqual(record["state"], "stale-before-run")

    def test_stale_job_cleanup_failure_still_halts(self):
        run = {"id": 12, "run_attempt": 1, "head_sha": "head"}
        job = {"id": 22, "name": "acceptance"}
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            with patch.object(controller, "STATE", state), \
                 patch.object(controller, "lifecycle", side_effect=controller.JobStaleError("stale")), \
                 patch.object(controller, "cleanup", side_effect=RuntimeError("cleanup failed")):
                with self.assertRaises(RuntimeError):
                    controller.run_job(run, job)
            record = json.loads((state / "12-1-22.json").read_text())
            self.assertEqual(record["state"], "cleanup-error")


class LifecycleRecheckTests(unittest.TestCase):
    def test_preregistration_stale_refuses_token(self):
        run = {"id": 10, "run_attempt": 1, "head_sha": "head"}
        job = {"id": 20, "name": "acceptance"}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "command", return_value=b"") as cmd, \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "api", side_effect=[run, job]), \
             patch.object(controller, "authorize", return_value=None):
            with self.assertRaises(controller.JobStaleError):
                controller.lifecycle("ea-test", run, job, Path(directory) / "log")
            self.assertFalse(any("registration-token" in " ".join(c.args) for c in cmd.call_args_list))

    def test_prelisten_stale_refuses_runner_start(self):
        run = {"id": 10, "run_attempt": 1, "head_sha": "head"}
        job = {"id": 20, "name": "acceptance"}
        expected = {"GITHUB_REPOSITORY_ID": str(controller.REPO_ID)}
        label = controller.label_for(run, job["name"])
        guest_calls = []

        def fake_guest(vm, *args, **kwargs):
            guest_calls.append(args)
            if args == ("sudo", "-u", "ea-ci", "env", "-i", "/usr/local/bin/ea-ci-prejob.sh"):
                raise subprocess.CalledProcessError(1, args, stderr=b"mismatched GITHUB_REPOSITORY_ID")
            return b""

        runner = {"name": "ea-test", "id": 9, "busy": False, "labels": [{"name": label}]}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "command", return_value=b"tok\n"), \
             patch.object(controller, "guest", side_effect=fake_guest), \
             patch.object(controller, "api", side_effect=[run, job, run, job]), \
             patch.object(controller, "pages", return_value=[runner]), \
             patch.object(controller, "authorize", side_effect=[expected, None]) as mock_auth:
            with self.assertRaises(controller.JobStaleError):
                controller.lifecycle("ea-test", run, job, Path(directory) / "log")
            self.assertFalse(any("ea-ci-job" in " ".join(a) and "run" in a for a in guest_calls))
            self.assertEqual(
                [call.kwargs.get("fail_on_workflow_mismatch") for call in mock_auth.call_args_list],
                [True, True],
            )

    def test_unexpected_runner_claim_halts_with_runtime_error_not_stale(self):
        run = {"id": 10, "run_attempt": 1, "head_sha": "head"}
        claimed = {"id": 20, "name": "acceptance", "runner_id": 999, "runner_name": "rogue"}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "command", return_value=b""), \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "api", side_effect=[run, claimed]):
            with self.assertRaises(RuntimeError) as cm:
                controller.lifecycle("ea-test", run, claimed, Path(directory) / "log")
            self.assertNotIsInstance(cm.exception, controller.JobStaleError)

    def test_prelisten_unexpected_runner_claim_halts_with_runtime_error_not_stale(self):
        run = {"id": 10, "run_attempt": 1, "head_sha": "head"}
        queued = {"id": 20, "name": "acceptance"}
        claimed = {"id": 20, "name": "acceptance", "runner_id": 999, "runner_name": "rogue"}
        expected = {"GITHUB_REPOSITORY_ID": str(controller.REPO_ID)}
        label = controller.label_for(run, queued["name"])
        guest_calls = []

        def fake_guest(vm, *args, **kwargs):
            guest_calls.append(args)
            if args == ("sudo", "-u", "ea-ci", "env", "-i", "/usr/local/bin/ea-ci-prejob.sh"):
                raise subprocess.CalledProcessError(1, args, stderr=b"mismatched GITHUB_REPOSITORY_ID")
            return b""

        runner = {"name": "ea-test", "id": 9, "busy": False, "labels": [{"name": label}]}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "command", return_value=b"tok\n"), \
             patch.object(controller, "guest", side_effect=fake_guest), \
             patch.object(controller, "api", side_effect=[run, queued, run, claimed]), \
             patch.object(controller, "pages", return_value=[runner]), \
             patch.object(controller, "authorize", return_value=expected):
            with self.assertRaises(RuntimeError) as cm:
                controller.lifecycle("ea-test", run, queued, Path(directory) / "log")
            self.assertNotIsInstance(cm.exception, controller.JobStaleError)
            self.assertIn("unexpected runner before listening", str(cm.exception))
            self.assertFalse(any("ea-ci-job" in " ".join(a) and "run" in a for a in guest_calls))

    def _lifecycle_to_listen(self, recheck, prelisten):
        """Run lifecycle with the two GitHub job re-reads; stop at the runner-start call."""
        run = {"id": 10, "run_attempt": 1, "head_sha": "head"}
        queued = {"id": 20, "name": "acceptance"}
        expected = {"GITHUB_REPOSITORY_ID": str(controller.REPO_ID)}
        label = controller.label_for(run, queued["name"])
        started = RuntimeError("reached runner start")

        def fake_guest(vm, *args, **kwargs):
            if args == ("sudo", "-u", "ea-ci", "env", "-i", "/usr/local/bin/ea-ci-prejob.sh"):
                raise subprocess.CalledProcessError(1, args, stderr=b"mismatched GITHUB_REPOSITORY_ID")
            if "--unit=ea-ci-job" in args:
                raise started
            return b""

        runner = {"name": "ea-test", "id": 9, "busy": False, "labels": [{"name": label}]}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "command", return_value=b"tok\n"), \
             patch.object(controller, "guest", side_effect=fake_guest), \
             patch.object(controller, "api", side_effect=[run, queued | recheck, run, queued | prelisten]), \
             patch.object(controller, "pages", return_value=[runner]), \
             patch.object(controller, "authorize", return_value=expected):
            with self.assertRaises(RuntimeError) as cm:
                controller.lifecycle("ea-test", run, queued, Path(directory) / "log")
        return cm.exception, started

    def test_unclaimed_job_with_zero_runner_fields_reaches_listen(self):
        # GitHub returns runner_id 0 and runner_name "" for a queued, unclaimed job.
        unclaimed = {"runner_id": 0, "runner_name": "", "runner_group_id": 0}
        error, started = self._lifecycle_to_listen(unclaimed, unclaimed)
        self.assertIs(error, started)

    def test_job_with_only_one_runner_field_set_halts_at_both_checks(self):
        none = {"runner_id": 0, "runner_name": ""}
        for partial in ({"runner_id": 5, "runner_name": ""}, {"runner_id": 0, "runner_name": "rogue"}):
            with self.subTest(partial=partial):
                error, _ = self._lifecycle_to_listen(partial, none)
                self.assertIn("already claimed", str(error))
                error, _ = self._lifecycle_to_listen(none, partial)
                self.assertIn("before listening", str(error))

    def test_workflow_mismatch_at_recheck_halts_not_stale(self):
        import base64
        import test_controller
        fixture = test_controller.Eligibility("test_current_owner_pr")
        fixture.setUp()
        pr = {**fixture.pr, "merge_commit_sha": "merge"}

        def api(path):
            if path.endswith("/pulls/1"):
                return pr
            if path.endswith("/git/ref/heads/dev"):
                return {"object": {"sha": "def"}}
            if path.endswith("/compare/def...abc"):
                return {"status": "ahead", "base_commit": {"sha": "def"}, "merge_base_commit": {"sha": "def"}}
            if path.endswith("/git/commits/merge"):
                return {"sha": "merge", "parents": [{"sha": "def"}, {"sha": "abc"}]}
            if "/contents/" in path:
                return {"encoding": "base64", "content": base64.b64encode(b"tampered workflow").decode()}
            raise AssertionError(path)

        with patch.object(controller, "trusted_repo"), patch.object(controller, "api", side_effect=api):
            # Discovery mode returns None cleanly
            self.assertIsNone(controller.authorize(fixture.run, fixture.job))
            # Recheck mode raises plain RuntimeError (not JobStaleError)
            with self.assertRaises(RuntimeError) as cm:
                controller.authorize(fixture.run, fixture.job, fail_on_workflow_mismatch=True)
            self.assertNotIsInstance(cm.exception, controller.JobStaleError)

    def test_stop_timeout_is_not_swallowed(self):
        def command(*args, **kwargs):
            if args[:2] == ("limactl", "list"):
                return b"ea-test\n"
            if args[:2] == ("limactl", "stop"):
                raise subprocess.TimeoutExpired(args, 120)
            return b""
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "command", side_effect=command):
            with self.assertRaises(subprocess.TimeoutExpired):
                controller.cleanup("ea-test", Path(directory) / "log")


class CleanupVerification(unittest.TestCase):
    def test_vm_still_listed_after_delete_fails_before_runner_delete(self):
        def command(*args, **kwargs):
            return b"ea-test\n" if args[:2] == ("limactl", "list") else b""
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "command", side_effect=command), \
             patch.object(controller, "pages") as pages:
            with self.assertRaises(RuntimeError):
                controller.cleanup("ea-test", Path(directory) / "log")
            pages.assert_not_called()

    def test_stopped_vm_stop_error_still_runs_force_delete(self):
        lists = iter([b"ea-test\n", b""])
        seen = []

        def command(*args, **kwargs):
            seen.append(args[:3])
            if args[:2] == ("limactl", "list"):
                return next(lists)
            if args[:2] == ("limactl", "stop"):
                raise subprocess.CalledProcessError(1, args)
            return b""

        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "command", side_effect=command), \
             patch.object(controller, "pages", return_value=[]):
            controller.cleanup("ea-test", Path(directory) / "log")
        self.assertIn(("limactl", "delete", "--force"), seen)

    def test_runner_still_listed_after_delete_fails_closed(self):
        runner = {"name": "ea-test", "id": 7, "status": "offline", "busy": False}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "command", return_value=b""), \
             patch.object(controller, "pages", return_value=[runner]):
            with self.assertRaises(RuntimeError):
                controller.cleanup("ea-test", Path(directory) / "log")

    def test_absence_is_checked_after_deletion(self):
        lists = iter([b"ea-test\n", b""])
        def command(*args, **kwargs):
            return next(lists) if args[:2] == ("limactl", "list") else b""
        runner = {"name": "ea-test", "id": 7, "status": "offline", "busy": False}
        other = {"name": "other", "id": 8, "status": "offline", "busy": False}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "command", side_effect=command) as cmd, \
             patch.object(controller, "pages", side_effect=[[runner, other], [other]]) as pages:
            controller.cleanup("ea-test", Path(directory) / "log")
            self.assertEqual(pages.call_count, 2)
            cmd.assert_any_call("gh", "api", "--method", "DELETE", controller.repo_path("actions/runners/7"))
            self.assertEqual(sum("--method" in call.args for call in cmd.call_args_list), 1)

    def test_verification_errors_are_not_success(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "command", return_value=b""), \
             patch.object(controller, "pages", side_effect=[[], RuntimeError("lookup failed")]):
            with self.assertRaises(RuntimeError):
                controller.cleanup("ea-test", Path(directory) / "log")

    def test_online_or_busy_runner_is_not_deleted(self):
        for status, busy in (("online", False), ("offline", True)):
            with self.subTest(status=status, busy=busy), tempfile.TemporaryDirectory() as directory, \
                 patch.object(controller.time, "sleep"), \
                 patch.object(controller, "guest", return_value=b""), \
                 patch.object(controller, "command", return_value=b"") as cmd, \
                 patch.object(controller, "pages", return_value=[{"name": "ea-test", "id": 7, "status": status, "busy": busy}]):
                with self.assertRaises(RuntimeError):
                    controller.cleanup("ea-test", Path(directory) / "log")
                self.assertFalse(any("--method" in call.args for call in cmd.call_args_list))

    def test_cleanup_waits_briefly_for_runner_to_go_offline(self):
        online = {"name": "ea-test", "id": 7, "status": "online", "busy": False}
        offline = {"name": "ea-test", "id": 7, "status": "offline", "busy": False}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller.time, "sleep") as sleep, \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "command", return_value=b"") as cmd, \
             patch.object(controller, "pages", side_effect=[[online], [offline], []]):
            controller.cleanup("ea-test", Path(directory) / "log")
            sleep.assert_called_once()
            cmd.assert_any_call("gh", "api", "--method", "DELETE", controller.repo_path("actions/runners/7"))


class InterruptedGate(unittest.TestCase):
    def test_stale_record_blocks_new_candidates(self):
        for status in ("started", "cleanup-error"):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                (state / "stale.json").write_text(json.dumps({"state": status}))
                with patch.object(controller, "STATE", state), \
                     patch.object(controller, "trusted_repo"), \
                     patch.object(controller, "candidates") as candidates, \
                     patch.object(controller.os, "umask"), \
                     patch.object(controller.sys, "argv", ["controller", "--watch"]):
                    with self.assertRaises(RuntimeError):
                        controller.main()
                    candidates.assert_not_called()

if __name__ == "__main__":
    unittest.main()
