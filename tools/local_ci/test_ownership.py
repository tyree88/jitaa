"""Host-local controller lock regression; this is not distributed ownership."""
import select
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import controller


class Ownership(unittest.TestCase):
    def test_competing_controller_fails_before_work_and_lock_releases(self):
        child_code = (
            "import sys; from pathlib import Path; import controller; "
            "controller.STATE = Path(sys.argv[1]); sys.argv = ['controller']; "
            "controller.trusted_repo = lambda: (print('locked', flush=True), sys.stdin.readline()); "
            "controller.candidates = lambda run_id: (); controller.main()"
        )
        with tempfile.TemporaryDirectory() as state, tempfile.TemporaryDirectory() as clone:
            shutil.copy(controller.__file__, Path(clone) / "controller.py")
            holder = subprocess.Popen(
                [sys.executable, "-c", child_code, state],
                cwd=clone, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                ready, _, _ = select.select([holder.stdout], [], [], 5)
                self.assertTrue(ready, "holder did not acquire lock")
                self.assertEqual(holder.stdout.readline().strip(), "locked")
                with patch.object(controller, "STATE", Path(state)), \
                     patch.object(controller, "trusted_repo") as trusted, \
                     patch.object(controller, "candidates", return_value=()) as candidates, \
                     patch.object(controller.os, "umask"), \
                     patch.object(sys, "argv", ["controller"]):
                    with self.assertRaises(BlockingIOError):
                        controller.main()
                    trusted.assert_not_called()
                    candidates.assert_not_called()
                    holder.stdin.write("\n")
                    holder.stdin.flush()
                    self.assertEqual(holder.wait(timeout=5), 0)
                    controller.main()
                    trusted.assert_called_once()
                    candidates.assert_called_once_with(None)
            finally:
                if holder.poll() is None:
                    holder.kill()
                holder.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
