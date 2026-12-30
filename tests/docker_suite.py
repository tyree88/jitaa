import unittest

from engine import EngineCases
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from workers import DockerWorker, docker


class DockerAuthorizationTests(EngineCases, unittest.TestCase):
    def launch(self, alias):
        return DockerWorker()

    def test_worker_exit_during_read_preserves_denial(self):
        self.assert_exit_denied(lambda worker: docker("kill", worker.instance_id))
