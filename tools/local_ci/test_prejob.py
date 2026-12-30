"""The pre-job hook against a real process tree. No runner or GitHub calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HOOK = (Path(__file__).resolve().parent / "prejob.sh").read_text().split("<<'PY'\n")[1].split("\nPY")[0]
# Report the kills instead of making them: this test and its shell are ancestors of the hook.
REPORT = "import os\nos.kill = lambda pid, sig: print('KILL', pid, int(sig), flush=True)\n"


@unittest.skipUnless(os.path.exists("/proc/self/status"), "the hook reads /proc, which only the Linux guest has")
class PreJobHook(unittest.TestCase):
    def run_hook(self, run_id):
        with tempfile.TemporaryDirectory() as folder:
            job = Path(folder, "job.json")
            job.write_text(json.dumps({"GITHUB_RUN_ID": "42"}))
            script = Path(folder, "hook.py")
            script.write_text(REPORT + HOOK.replace("/etc/ea-ci-job.json", str(job)))
            # The shell stands for the runner's worker. The trailing command keeps it alive as the parent.
            return subprocess.run(["bash", "-c", 'echo "WORKER $$"; "$0" -I "$1"; echo "EXIT $?"', sys.executable, script],
                                  env={"PATH": os.environ["PATH"], **run_id}, capture_output=True, text=True, timeout=30)

    def test_refused_job_kills_the_worker_after_its_parents(self):
        for run_id in ({}, {"GITHUB_RUN_ID": "43"}):
            with self.subTest(run_id=run_id):
                result = self.run_hook(run_id)
                lines = result.stdout.splitlines()
                worker = lines[0].split()[1]
                killed = [line.split()[1:] for line in lines if line.startswith("KILL")]
                self.assertEqual(killed[-2:], [[str(os.getpid()), "9"], [worker, "9"]])
                self.assertEqual(lines[-1], "EXIT 1")
                self.assertIn("mismatched GITHUB_RUN_ID", result.stderr)

    def test_approved_job_kills_nothing(self):
        result = self.run_hook({"GITHUB_RUN_ID": "42"})
        self.assertNotIn("KILL", result.stdout)
        self.assertIn("EXIT 0", result.stdout)


if __name__ == "__main__":
    unittest.main()
