"""Isolated multi-process fault-injection recovery tests for controller.py.

Uses temporary state directories and isolated controller copies only; never
touches host ~/.local/share/ea-local-ci, Lima VMs, or GitHub.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import controller


def run_isolated_controller(state_dir, harness_code, *, timeout=10):
    guarded = (
        "import controller as _c\n"
        "_c.command = lambda *a, **kw: (_ for _ in ()).throw(AssertionError(f'unexpected host command: {a}'))\n"
        + harness_code
    )
    with tempfile.TemporaryDirectory() as clone:
        shutil.copy(controller.__file__, Path(clone) / "controller.py")
        return subprocess.run(
            [sys.executable, "-c", guarded, str(state_dir)],
            cwd=clone,
            env={**os.environ, "HOME": str(state_dir)},
            capture_output=True, text=True, timeout=timeout,
        )


class IsolatedProcessRecoveryTests(unittest.TestCase):
    def test_cleanup_error_halts_process_and_blocks_restart(self):
        crash_harness = (
            "import sys; from pathlib import Path; import controller; "
            "controller.STATE = Path(sys.argv[1]); sys.argv = ['controller']; "
            "controller.trusted_repo = lambda: None; "
            "controller.candidates = lambda rid: [({'id': 501, 'run_attempt': 1, 'head_sha': 'a'*40}, "
            "{'id': 601, 'name': 'acceptance'})]; "
            "controller.lifecycle = lambda vm, run, job, log: ('success', 77); "
            "controller.cleanup = lambda vm, log: (_ for _ in ()).throw(RuntimeError('vm still listed')); "
            "controller.main()"
        )
        restart_harness = (
            "import sys; from pathlib import Path; import controller; "
            "controller.STATE = Path(sys.argv[1]); sys.argv = ['controller', '--watch']; "
            "controller.trusted_repo = lambda: None; "
            "controller.candidates = lambda rid: (print('CANDIDATES_CALLED'), [])[1]; "
            "controller.main()"
        )
        with tempfile.TemporaryDirectory() as state:
            first = run_isolated_controller(state, crash_harness)
            self.assertNotEqual(first.returncode, 0)
            self.assertIn("vm still listed", first.stderr)
            rec = json.loads((Path(state) / "501-1-601.json").read_text())
            self.assertEqual(rec["state"], "cleanup-error")

            second = run_isolated_controller(state, restart_harness)
            self.assertNotEqual(second.returncode, 0)
            self.assertIn("An interrupted runner needs cleanup", second.stderr)
            self.assertNotIn("CANDIDATES_CALLED", second.stdout)

    def test_interrupted_started_record_blocks_restart(self):
        restart_harness = (
            "import sys; from pathlib import Path; import controller; "
            "controller.STATE = Path(sys.argv[1]); sys.argv = ['controller', '--watch']; "
            "controller.trusted_repo = lambda: None; "
            "controller.candidates = lambda rid: (print('CANDIDATES_CALLED'), [])[1]; "
            "controller.main()"
        )
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "502-1-602.json").write_text(json.dumps({
                "vm": "ea-dev-502-1-deadbeef", "run": 502, "attempt": 1,
                "job": 602, "head": "b" * 40, "name": "acceptance", "state": "started",
            }))
            res = run_isolated_controller(state, restart_harness)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("An interrupted runner needs cleanup", res.stderr)
            self.assertNotIn("CANDIDATES_CALLED", res.stdout)

    def test_stale_job_cleans_up_and_continues_to_next_fresh_job(self):
        watch_harness = "\n".join([
            "import sys",
            "from pathlib import Path",
            "import controller",
            "controller.STATE = Path(sys.argv[1])",
            "sys.argv = ['controller']",
            "controller.trusted_repo = lambda: None",
            "jobs = [",
            "    ({'id': 503, 'run_attempt': 1, 'head_sha': 'c' * 40}, {'id': 603, 'name': 'acceptance'}),",
            "    ({'id': 504, 'run_attempt': 1, 'head_sha': 'd' * 40}, {'id': 604, 'name': 'acceptance'}),",
            "]",
            "controller.candidates = lambda rid: list(jobs)",
            "cleaned = []",
            "def lc(vm, run, job, log):",
            "    if run['id'] == 503:",
            "        raise controller.JobStaleError('dev advanced')",
            "    return ('success', 88)",
            "controller.lifecycle = lc",
            "controller.cleanup = lambda vm, log: cleaned.append(vm)",
            "controller.main()",
            "print('CLEANED_COUNT', len(cleaned))",
        ])
        with tempfile.TemporaryDirectory() as state:
            res = run_isolated_controller(state, watch_harness)
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("CLEANED_COUNT 2", res.stdout)
            rec1 = json.loads((Path(state) / "503-1-603.json").read_text())
            rec2 = json.loads((Path(state) / "504-1-604.json").read_text())
            self.assertEqual(rec1["state"], "stale-before-run")
            self.assertEqual(rec2["state"], "success")
            self.assertEqual(rec2["runner_id"], 88)


if __name__ == "__main__":
    unittest.main()
