"""The code and the output of docs/first-protected-tool.md (#268), and what happens without one of its parts."""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.append(str(ROOT / "src"))
EXAMPLE = ROOT / "examples/task/first_tool.py"
PAGE = (ROOT / "docs/first-protected-tool.md").read_text()
ENGINE = find_spec("_jitaa_rust")


def lines(text):
    return "\n".join(line.strip() for line in text.strip().splitlines())


class PageTests(unittest.TestCase):
    def test_the_code_on_the_page_is_the_code_of_the_file(self):
        blocks = re.findall(r"```python\n(.*?)```", PAGE, re.S)
        self.assertEqual(len(blocks), 7)
        for block in blocks:
            self.assertIn(lines(block), lines(EXAMPLE.read_text()))


@unittest.skipUnless(ENGINE, "The Rust extension is not installed")
class MixedBuildTests(unittest.TestCase):
    def docker_calls(self, build):
        """Run the example beside a Python package that names `build`, and count what it asks Docker for. The Docker here
        only counts and fails, as one that does not run."""
        with tempfile.TemporaryDirectory() as folder:
            package = Path(shutil.copytree(Path(find_spec("jitaa").origin).parent, Path(folder, "jitaa")))
            for name in ("authorization.py", "_rust_authority.py"):
                source = (package / name).read_text()
                (package / name).write_text(re.sub(r'(?m)^BUILD = ".*"$', f'BUILD = "{build}"', source))
            count = Path(folder, "count")
            docker = Path(folder, "docker")
            docker.write_text('#!/bin/sh\necho "$1" >> "${0%/*}/count"\nexit 1\n')
            docker.chmod(0o755)
            run = subprocess.run([sys.executable, "-B", EXAMPLE], capture_output=True, text=True, timeout=60,
                                 env={**os.environ, "PYTHONPATH": folder, "PATH": f"{folder}:{os.environ['PATH']}"})
            return count.read_text().split() if count.exists() else [], run.returncode, run.stderr.splitlines()[-1]

    def test_an_engine_of_another_build_starts_nothing(self):
        from _jitaa_rust import BUILD
        self.assertEqual(self.docker_calls("0" * 40), ([], 1, "ImportError: The Rust extension is from another build than "
                                                       "this package. Install both from one build."))
        # The control: with the engine's own build the same run gets as far as Docker.
        self.assertEqual(self.docker_calls(BUILD),
                         (["pull"], 1, "Kubernetes API required: Docker could not get the k3s image."))


@unittest.skipUnless(ENGINE, "The Rust extension is not installed")
class ProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(sys, "path", [*sys.path, str(ROOT)]):
            from examples.task import first_tool
        cls.example = first_tool
        try:
            found = subprocess.run(["docker", "image", "inspect", first_tool.IMAGE], capture_output=True, timeout=30)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            found = None
        if found is None or found.returncode:
            raise unittest.SkipTest(f"Docker does not run or does not have {first_tool.IMAGE}")
        cls.server = first_tool.Server()
        cls.addClassCleanup(cls.server.close)
        cls.server.start()

    def test_the_run_prints_what_the_page_shows(self):
        printed = io.StringIO()
        with redirect_stdout(printed):
            self.example.run(self.server)
        self.assertEqual(printed.getvalue(), re.search(r"```text\n(.*?)```", PAGE, re.S)[1])

    def test_nothing_is_asked_without_a_grant_in_a_task(self):
        example, before = self.example, len(self.server.requests())
        with closing(example.Host(lambda alias: example.DockerWorker(), bindings=example.Workers())) as host:
            authority, tool = example.protect(example.connect(self.server), host.verify)
            worker, task = host.start("worker-a"), authority.task("ann")

            def approve(key, **task):
                return example.approve_status(authority, "ann", tool, "worker-a", "alpha", duration=60, request_key=key,
                                              **task)

            def read(handle):
                return worker.invoke(tool, dict(handle=handle, action="metadata.read", resource="alpha"))

            with self.assertRaisesRegex(TypeError, "'task'"):
                approve("none")
            with self.assertRaisesRegex(PermissionError, "Access denied"):
                read("no-grant")  # The Task exists and nothing was approved in it.
            authority.end_task("ann", task)
            with self.assertRaisesRegex(PermissionError, "Approval denied"):
                approve("ended", task=task)
            self.assertEqual([event["reason"] for event in authority.events], ["unknown_assignment"])
            self.assertEqual(len(self.server.requests()), before)
            # The control: only the helper asks for the Task. The engine takes a Grant outside every Task, and it reads.
            self.assertEqual(read(approve("outside", task=None)), {"status": {"count": 0, "desired": 2}})
            self.assertEqual(len(self.server.requests()), before + 1)


if __name__ == "__main__":
    unittest.main()
