"""Exercise the real authorization boundary without a cluster or inference server."""
from concurrent.futures import ThreadPoolExecutor
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engine import EngineProof
import research
from workers import ENGINE


class ResearchTest(EngineProof, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.agent = a = research.Agent("a", "How does discovery work?")
        self.events = []
        a.channel = SimpleNamespace(stdin=StringIO(), poll=lambda: None)
        a.emit = lambda kind, **fields: self.events.append((kind, fields))
        a.words = ["discovery"]
        a.grant()
        a.channel.stdin.seek(0)
        a.channel.stdin.truncate()

    def test_catalog_and_grant_are_separate(self):
        self.assertEqual([kind for kind, _ in self.events], ["catalog", "granted"])
        other = self.agent.tool.discover(self.agent.channel, {"resource": "docs"})
        self.assertEqual(other["capabilities"], [])
        self.agent.cancel()
        with patch("research.source") as source, self.assertRaises(research.Stopped):
            self.agent.read("search", 0)
        source.assert_not_called()
        self.assertEqual(self.events[-1][0], "denied")

    def test_cancel_during_lookup_stops_delivery_and_publication(self):
        entered, resume = Event(), Event()
        real_source = research.source

        def provider(path):
            result = real_source(path)
            entered.set()
            self.assertTrue(resume.wait(5))
            return result

        with patch("research.source", provider), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.agent.read, "search", 0)
            try:
                self.assertTrue(entered.wait(5))
                self.agent.cancel()
            finally:
                resume.set()
            with self.assertRaises(research.Stopped):
                future.result(5)
        self.assertEqual([k for k, _ in self.events][-4:], ["opening", "revoked", "lookup", "blockedRelease"])
        self.assertEqual(self.events[-1][1]["request"], self.events[-2][1]["request"])
        self.assertEqual(self.agent.channel.stdin.getvalue(), "")
        with self.assertRaises(research.Stopped):
            self.agent.publish("late answer")

    @unittest.skipIf(ENGINE != "rust", "Python publishes by closing the assignment here (PFL-191)")
    def test_the_compiled_host_decides_the_publication(self):
        def withdraw(agent):
            agent.auth.adapters = {}

        def suspend(agent):
            steward = ("steward", "owner", agent.resource)
            agent.auth.stewards = {steward}
            agent.auth.suspend(*steward)
            agent.auth.lift(*steward)
            agent.auth.resume("owner", agent.handle)

        def leave(agent):
            agent.channel.poll = lambda: 0

        for change, reason in ((withdraw, "adapter_unapproved"), (suspend, "suspended"), (leave, "wrong_worker"),
                               (None, "approved")):
            with self.subTest(reason=reason):
                self.setUp()
                a = self.agent
                a.read("search", 0)
                if change:
                    change(a)
                a.publish("answer", [])
                ended = "completed" if reason == "approved" else "cancelled"
                self.assertEqual([(e["phase"], e["reason"]) for e in a.auth.events[-2:]],
                                 [("publish", reason), (ended, "approved")])
                self.assertEqual(self.events[-1][0], "published" if reason == "approved" else "withheld")
                self.assertEqual(sum(kind == "published" for kind, _ in self.events), reason == "approved")

    def test_scope_and_content_are_bound(self):
        a = self.agent
        for index in [-1, True, len(a.files), "README.md"]:
            with self.assertRaises(ValueError):
                a.read("search", index)
        a.read("search", 0)
        rows = self.events[-1][1]["data"]
        self.assertTrue(0 < len(rows) <= 2)
        with self.assertRaises(ValueError):
            a.read("context", 0, -1)
        with patch("research.source", return_value=(["changed"], 7, "new")):
            with self.assertRaises(ValueError):
                a.read("context", 0, rows[0]["line"])
        self.assertEqual(sum(k == "released" for k, _ in self.events), 1)

    def test_selection_can_only_reference_released_evidence(self):
        candidates = [{"path":"src/jitaa/authorization.py", "line":536, "text":"Discovery grants and reads nothing."}]
        answer, refs = research.finding(candidates, "Discovery authorizes a read.")
        self.assertEqual(answer, candidates[0]["text"])
        self.assertEqual(refs, [{"path":"src/jitaa/authorization.py", "line":536}])
        self.assertNotIn("dashboard/server/research.py", research.SCOPE["a"])

    def test_discovery_and_cancellation_find_the_implementation_and_tests(self):
        for words, path, marker in [
            ("capabilities worker discover discovery authorize read", "src/jitaa/authorization.py", "Discovery grants and reads nothing"),
            ("discovery grant read permission", "src/jitaa/authorization.py", "Discovery grants and reads nothing"),
            ("data release owner revokes access read", "tests/test_authorization.py", "cancellation_during_read_withholds"),
            ("data release owner revokes access read", "src/jitaa/authorization.py", "Cancellation may win before release"),
        ]:
            result = research.matches(research.source(path)[0], words.split())
            self.assertIn(marker, result[0]["text"])

    def test_local_files_only(self):
        for paths in research.SCOPE.values():
            for path in paths:
                research.source(path)
        with TemporaryDirectory() as directory, patch.object(research, "ROOT", Path(directory)):
            root = Path(directory)
            (root / "file").write_text("example")
            (root / "alias").symlink_to(root / "file")
            (root / "linked").symlink_to(root)
            for path in ["alias", "linked/file", "../file", "/file", "."]:
                with self.assertRaises((ValueError, OSError)):
                    research.source(path)

    def test_agents_share_one_local_model_and_live_preserves_error_reasons(self):
        from contextlib import ExitStack, contextmanager
        import hashlib
        import live

        with TemporaryDirectory() as directory:
            root = Path(directory)
            weights = root / "model.gguf"
            data = b"shared-weights"
            weights.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            spawns = []

            @contextmanager
            def fake_server(path, context=2048):
                spawns.append((path, context))
                yield 18080

            # live.start_model keeps the missing_weights, invalid_weights and model_unavailable reasons.
            with patch.dict("os.environ", EA_MODEL=str(root / "missing.gguf")), ExitStack() as cleanup:
                self.assertEqual(live.start(cleanup), (None, "missing_weights"))
            with patch.dict("os.environ", EA_MODEL=str(weights)), patch("live.WEIGHTS", "0" * 64), ExitStack() as cleanup:
                self.assertEqual(live.start(cleanup), (None, "invalid_weights"))
            with patch.dict("os.environ", EA_MODEL=str(weights)), patch("live.WEIGHTS", digest), \
                 patch("planner.model", side_effect=OSError), ExitStack() as cleanup:
                self.assertEqual(live.start_model(cleanup), (None, "model_unavailable"))
            with patch.dict("os.environ", EA_MODEL=str(weights)), patch("live.WEIGHTS", digest), \
                 patch("planner.model", fake_server), ExitStack() as cleanup:
                self.assertEqual(live.start_model(cleanup), (18080, None))
            self.assertEqual(spawns, [(str(weights), 2048)])
            spawns.clear()

            # research.main hands agents "a" and "b" one model object, and the model starts once.
            seen = {}
            plan = {"question": "q", "selection": {"name": "TestModel", "id": digest}}
            with patch("builtins.input", return_value=json.dumps(plan)), \
                 patch("research.supervise", lambda agents, decide: seen.update(agents)), \
                 patch("planner.resolve_model", return_value=(weights, digest)), \
                 patch("planner.model", fake_server):
                research.main()
                self.assertEqual(set(seen), {"a", "b"})
                self.assertIs(seen["a"].infer, seen["b"].infer)
                with ThreadPoolExecutor(2) as pool:
                    ports = list(pool.map(lambda agent: agent.infer.start(), seen.values()))
            self.assertEqual(ports, [18080, 18080])
            self.assertEqual(spawns, [(str(weights), 8192)])


if __name__ == "__main__":
    unittest.main()
