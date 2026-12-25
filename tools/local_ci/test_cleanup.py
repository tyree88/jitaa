import json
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


class CleanupVerification(unittest.TestCase):
    def test_vm_still_listed_after_delete_fails_closed(self):
        def command(*args, **kwargs):
            return b"ea-test\n" if args[:2] == ("limactl", "list") else b""
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(controller, "guest", return_value=b""), \
             patch.object(controller, "command", side_effect=command), \
             patch.object(controller, "pages", return_value=[]):
            with self.assertRaises(RuntimeError):
                controller.cleanup("ea-test", Path(directory) / "log")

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
                 patch.object(controller, "guest", return_value=b""), \
                 patch.object(controller, "command", return_value=b"") as cmd, \
                 patch.object(controller, "pages", return_value=[{"name": "ea-test", "id": 7, "status": status, "busy": busy}]):
                with self.assertRaises(RuntimeError):
                    controller.cleanup("ea-test", Path(directory) / "log")
                self.assertFalse(any("--method" in call.args for call in cmd.call_args_list))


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
