"""The logic of tests/adapter_matrix.py (#267), and that it certifies nothing without a real run. The rows here are
made up, so they are no evidence for any provider. What the printer says is checked and never shown."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import adapter_matrix as matrix

COMMIT = "0" * 40
COUNTS = {"served": (1, 1, 1, 1), "denied": (0, 0, 0, 0), "withheld": (1, 1, 1, 0), "refused outside": (0, 1, 0, 0),
          "around": (0, 1, 1, 0)}


def made_up(adapter):
    """The least that a run must say for every line of the contract."""
    rows = {name: dict(name=name, control=kind == "around", counts=list(COUNTS[kind]), ok=True)
            for _, _, cases in matrix.ADAPTERS[adapter]["claims"] for kind, names in cases.items() for name in names}
    return dict(adapter=adapter, engine=COMMIT, files=matrix.digests(adapter), rows=list(rows.values()),
                provider="made up", python="made up", date="made up")


class AdapterMatrixTests(unittest.TestCase):
    def unverified(self, record, commit=COMMIT):
        """The numbers of the lines without evidence, and the rows that failed."""
        words, failed = matrix.column(record["adapter"], record, commit)
        return [number for number, (word, _) in enumerate(words, 1) if word == matrix.UNVERIFIED], failed

    def printed(self, *results, first=()):
        """The real command, on the engine that is installed here."""
        path = os.pathsep.join([*map(str, first), str(matrix.ROOT), *sys.path])
        done = subprocess.run([sys.executable, "-B", str(matrix.ROOT / "tests/adapter_matrix.py"), *map(str, results)],
                              capture_output=True, text=True, env={**os.environ, "PYTHONPATH": path})
        self.assertFalse(matrix.ENFORCED in done.stdout + done.stderr, "The printer certified something")
        return done

    def test_without_a_real_run_it_certifies_nothing(self):
        done = self.printed()
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(done.stdout.count(f"| {matrix.UNVERIFIED} | {matrix.UNVERIFIED} |"), len(matrix.CONTRACT))
        with tempfile.NamedTemporaryFile() as unfinished:  # What a run that stopped early leaves.
            self.assertEqual(self.printed(unfinished.name).returncode, 1)
        with tempfile.TemporaryDirectory() as folder:  # Results that name no commit, as this checkout does not.
            results = [Path(folder, adapter) for adapter in matrix.ADAPTERS]
            for result in results:
                result.write_text(json.dumps({**made_up(result.name), "engine": "$Format:%H$"}))
            self.assertEqual(self.printed(*results).returncode, 1)
            self.assertIn("one result for each", self.printed(results[0], results[0]).stderr)

    def test_an_engine_of_another_build_is_refused(self):
        with tempfile.TemporaryDirectory() as other:
            source = (matrix.ROOT / "authorization.py").read_text()
            line = next(line for line in source.splitlines() if line.startswith("BUILD = "))
            Path(other, "authorization.py").write_text(source.replace(line, f'BUILD = "{COMMIT}"'))
            done = self.printed(first=[other])
            self.assertEqual((done.returncode, done.stdout), (1, ""))
            self.assertIn("another build", done.stderr)

    def test_each_line_needs_each_of_its_rows(self):
        for adapter, at in matrix.ADAPTERS.items():
            self.assertEqual(self.unverified(made_up(adapter)), ([], []))
            for number, (word, why, cases) in enumerate(at["claims"], 1):
                self.assertEqual(bool(why), word != matrix.ENFORCED)  # Less than enforced always says why.
                for name in (name for names in cases.values() for name in names):
                    with self.subTest(adapter, line=number, skipped=name):
                        record = made_up(adapter)
                        row = next(row for row in record["rows"] if row["name"] == name)
                        record["rows"].remove(row)
                        self.assertIn(number, self.unverified(record)[0])
                        record["rows"] += [row, row]
                        self.assertIn(number, self.unverified(record)[0])
                        record["rows"][-2:] = [{**row, "ok": False}]
                        lines, failed = self.unverified(record)
                        self.assertIn(number, lines)
                        self.assertEqual(failed, [name])
            for number, (line, kinds) in enumerate(matrix.CONTRACT.items()):
                for kind in kinds:  # An adapter that names no case for a kind gets no word for the line.
                    word, why, cases = at["claims"][number]
                    if word != matrix.UNSUPPORTED:
                        claim = word, why, {**cases, kind: []}
                        self.assertEqual(matrix.judge(kinds, claim, made_up(adapter)["rows"])[0], matrix.UNVERIFIED)

    def test_the_counts_decide_and_not_only_the_run(self):
        """Each of these rows says that it passed."""
        for adapter, name, counts, lines in (
                ("kubernetes", "task A ends while its next answer is held", (1, 1, 1, 1), [5]),  # No release check.
                ("kubernetes", "one approved read of one object", (1, 2, 2, 1), [3, 4, 8, 11]),  # The adapter retries.
                ("kubernetes", "a worker connects to the API server", (0, 1, 1, 0), [8]),
                ("kubernetes", "the same read of A without the engine", (0, 0, 0, 0), [3, 8, 11]),  # A blind count.
                ("notion", "five more attempts at the lost update", (1, 1, 1, 0), [13]),
                ("notion", "a row that no line names", (0, 1, 1, 0), [8])):
            with self.subTest(name):
                record = made_up(adapter)
                record["rows"] = [row for row in record["rows"] if row["name"] != name] + [
                    dict(name=name, control=name.startswith("the same read"), counts=list(counts), ok=True)]
                self.assertEqual(self.unverified(record), (lines, []))

    def test_a_result_of_another_engine_or_adapter_counts_for_nothing(self):
        every = list(range(1, len(matrix.CONTRACT) + 1))
        for adapter in matrix.ADAPTERS:
            record = made_up(adapter)
            self.assertEqual(self.unverified(record, "1" * 40), (every, []))
            for file in record["files"]:
                self.assertEqual(self.unverified({**record, "files": {**record["files"], file: "0" * 64}}), (every, []))

    def test_the_real_runs_have_the_rows_that_the_contract_names(self):
        for adapter, at in matrix.ADAPTERS.items():
            run = (matrix.ROOT / at["files"][-1]).read_text()
            for name in {name for _, _, cases in at["claims"] for names in cases.values() for name in names}:
                with self.subTest(adapter, name=name):
                    self.assertIn(f'"{name.removeprefix("denied: ")}"', run)

    def test_a_recorded_row_holds_no_text_of_the_provider(self):
        from examples.notion import prove  # Not at the top, because the SPIRE lab does not mount it (PFL-197).
        page = {"properties": {"Status": {"id": "s", "type": "status", "status": {"id": "private"}}}}
        relay = SimpleNamespace(sent=0, landed=0, said=[], trouble=[])
        proof = prove.Proof(lambda path: page, relay, ("target", "other"), "s")

        def fails():
            raise RuntimeError("private")

        with open(os.devnull, "w") as nowhere, patch("sys.stdout", nowhere):
            proof.row("a failing row", prove.Counts(0, 0, 0, 0), "", fails)
        self.assertEqual(proof.rows, [dict(name="a failing row", control=False, counts=(0, 0, 0, 0), ok=False)])
