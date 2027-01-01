"""Check local PR routing and release parity without adding a YAML dependency."""
from pathlib import Path
import re
import subprocess
import unittest


GITHUB = Path(__file__).resolve().parents[1] / ".github"
WORKFLOWS = GITHUB / "workflows"


class DevIntegrationTests(unittest.TestCase):
    def test_dev_pr_only(self):
        dev = (WORKFLOWS / "dev-integration.yml").read_text()
        header, jobs = dev.split("\njobs:\n")
        self.assertEqual([line for line in header.splitlines() if line and not line.startswith("#")], [
            "name: Dev integration",
            "on:",
            "  pull_request:",
            "    branches: [dev]",
            "    types: [opened, synchronize, reopened, edited]",
            "permissions:",
            "  contents: read",
        ])
        self.assertEqual(re.findall(r"^  ([-\w]+):", jobs, re.MULTILINE), ["dev-docker", "dev-spire"])

    def test_both_release_suites_run_unconditionally(self):
        release = (WORKFLOWS / "release.yml").read_text()
        dev = (WORKFLOWS / "dev-integration.yml").read_text()
        suites = release[release.index("  release-docker:"):]
        jobs = dev.split("\njobs:\n")[1]
        self.assertNotIn("if:", jobs)
        self.assertNotIn("continue-on-error", jobs)
        guard = "bash .github/check-suite.sh "
        self.assertEqual(jobs.count(guard + "python3 -B -m unittest discover -s tests -p docker_suite.py -v\n"), 2)
        self.assertEqual(jobs.count(guard + "./lab/run.sh\n"), 2)
        self.assertEqual(jobs.count("EPHEMERAL_ENGINE: rust"), 2)
        expected = suites.replace("  release-docker:", "  dev-docker:").replace("  release-spire:", "  dev-spire:")
        for name in ("dev-docker", "dev-spire"):
            label = "ea-dev-${{ github.run_id }}-${{ github.run_attempt }}-" + name
            expected = expected.replace("runs-on: ubuntu-latest", "runs-on: " + label, 1)
        offline = (WORKFLOWS / "offline.yml").read_text()
        start = offline.index("      - name: Verify local interpreter")
        end = offline.index("      - run: ", start)
        python_check = offline[start:end].replace("        if: runner.environment == 'self-hosted'\n", "")
        checkout = """      - name: Verify local checkout
        run: |
          test "$RUNNER_OS" = Linux
          test "$RUNNER_ARCH" = ARM64
          test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
"""
        for command, check in (("python3 -B", python_check), ("./lab/run.sh", checkout)):
            step = "      - run: " + command
            expected = expected.replace(step, check + step, 1)
        self.assertEqual(jobs.replace(guard, ""), expected)

    def test_suite_must_run_and_pass_without_skips(self):
        passed = "Ran 2 tests in 0.001s\n\nOK"
        for output, status, expected in [
            (passed, 0, True),
            (passed, 1, False),
            ("", 0, False),
            (passed.replace("2 tests", "0 tests"), 0, False),
            (passed + " (skipped=1)", 0, False),
            (passed + " (skipped=2)", 0, False),
        ]:
            with self.subTest(output=output, status=status):
                fixture = ["bash", "-c", 'echo "$1" >&2; exit "$2"', "fixture", output, str(status)]
                result = subprocess.run(["bash", GITHUB / "check-suite.sh", *fixture], capture_output=True)
                self.assertEqual(result.returncode == 0, expected)
