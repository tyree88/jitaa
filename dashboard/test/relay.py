"""Inject transport and inference failures without downloading model weights."""

import json
import socket
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from unittest.mock import patch

from host import ENGINE, Host
import evaluate
import release
from live import ModelError


class EvaluationTests(unittest.TestCase):
    def test_discovery_is_limited_to_complete_public_inventory(self):
        with patch("live.Session") as session:
            for names in [["build", "build"], ["build", "stock"], ["unknown"], ["build"], ["build", "backup"]]:
                session.ask.return_value = {"content": json.dumps(names)}
                self.assertEqual(release.propose(session, ["build", "backup"]), names == ["build", "backup"])
            self.assertFalse(release.propose(session, ["build"]))

    def test_order_and_release_boundaries(self):
        for quantity, units, expected in [(3, 2, False), (3, 3, True), (3, 4, True), (2, 2, True)]:
            self.assertIs(release.expected("stock", units, quantity), expected)
        for resource, values in [("backup", [24, 25]), ("pickup", [1, 0])]:
            self.assertEqual([release.expected(resource, n) for n in values], [True, False])

    def test_reference_and_constant_answer(self):
        for resource, values in evaluate.CASES.items():
            for bad in (None, -1, True, 2.5, "unknown"):
                with self.assertRaises(ValueError):
                    release.expected(resource, bad)
            self.assertEqual([release.expected(resource, v) for v in values],
                             [True, False] if resource == "build" else [True, True, False, False, False])
        with patch("live.Session") as session:
            session.return_value.ask.return_value = {"content": "True"}
            rows = list(evaluate.evaluate(1))
            self.assertEqual(len(rows), 14)
            self.assertEqual([r["status"] for r in rows if r["value"] == 32], ["contradictory"] * 2)
            session.return_value.ask.return_value = {"content": "maybe"}
            self.assertEqual({r["status"] for r in evaluate.evaluate(1)}, {"invalid"})
        self.assertEqual(len(list(evaluate.evaluate(None))), 14)


class RecoveryTests(unittest.TestCase):
    @unittest.skipIf(ENGINE == "python", "Python opens the store")
    def test_a_rust_host_refuses_the_python_store(self):
        with TemporaryDirectory() as directory, ExitStack() as cleanup:
            path = Path(directory) / "fixture.db"
            with self.assertRaisesRegex(ValueError, "Python only"):
                Host(None, cleanup).open_recovery(path, False)
            self.assertFalse(path.exists())

    @unittest.skipIf(ENGINE != "python", "The SQLite store decides in Python only")
    # principle P14.2 P28
    def test_replacement_receives_only_generic_denial(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.db"
            for action in ("initial", "retry", "conflict"):
                with self.subTest(action=action), ExitStack() as cleanup:
                    host = Host(None, cleanup)
                    host.open_recovery(path, action == "conflict")
                    server, worker = socket.socketpair()
                    for sock in (server, worker):
                        cleanup.enter_context(sock)
                        sock.settimeout(2)
                    self.assertTrue(host._bind_worker("a", server))
                    if action == "initial":
                        host.approve("a", "alpha", "initial")
                    else:
                        host.receipt()
                    worker.sendall(b'{"resource":"alpha"}\n')
                    result = host.read("a", "initial" if action == "initial" else "receipt")
                    reply = host.receive(worker)
                    if action == "initial":
                        self.assertTrue(result["released"])
                        self.assertEqual(host.command("cancel", key="initial")["state"], "cancelled")
                    else:
                        self.assertTrue(reply == {"denied": True})
                        self.assertEqual(result["reads"], 0)
                        self.assertFalse(result["released"])
                        self.assertFalse(host.evidence)


class RelayTests(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        self.host = Host(None, cleanup)
        self.host.port = 1
        server, client = socket.socketpair()
        for sock in [server, client]:
            cleanup.enter_context(sock)
            sock.settimeout(2)
        self.assertTrue(self.host._bind_worker("a", server))
        self.host.approve("a", "alpha", "first")
        self.client = client
        self.pool = cleanup.enter_context(ThreadPoolExecutor(1))
        self.model = cleanup.enter_context(patch("live.Session")).return_value
        self.model.select.return_value = {"resource": "alpha"}

    def test_only_a_bind_that_succeeded_leaves_a_channel(self):
        server = self.host.channels["a"]
        other, peer = socket.socketpair()
        for sock in (other, peer):
            self.host.cleanup.enter_context(sock)
        self.assertTrue(self.host._bind_worker("c", other))
        self.assertIs(self.host.channels["c"], other)
        self.assertFalse(self.host._bind_worker("a", peer))
        self.assertFalse(self.host._bind_worker("d", None))
        self.assertEqual(self.host.channels, {"a": server, "c": other})

    def exchange(self, message):
        self.client.sendall(json.dumps(message).encode() + b"\n")
        return self.host.receive(self.client)

    def start(self):
        future = self.pool.submit(self.host.read, "a", "first")
        selected = self.exchange({"select": "alpha"})
        self.assertEqual(self.exchange(selected), {"region": "east"})
        return future

    def test_verified_backup(self):
        with ExitStack() as cleanup:
            host = Host(None, cleanup, example="release")
            self.assertTrue(host._bind_worker("b", self.host.channels["a"]))
            self.host = host
            host.port = 1
            host.approve("b", "backup", "first")
            def tool(name):
                return {"tool_calls": [{"function": {"name": "read_status",
                        "arguments": json.dumps({"resource": name})}}]}
            self.model.ask.side_effect = [tool("build")]
            future = self.pool.submit(host.read, "b", "first")
            self.assertEqual(self.exchange({"select": "backup"}), {"inconclusive": True})
            self.assertEqual(future.result()["reads"], 0)
            for answer, failure in [("True", "contradiction"), ("maybe", "invalid_reply"), ("False", None)]:
                self.model.ask.side_effect = [tool("backup"), {"content": answer}]
                future = self.pool.submit(host.read, "b", "first")
                request = self.exchange({"select": "backup"})
                self.assertEqual(self.exchange(request), {"status": 32})
                reply = self.exchange({"compare": 32})
                result = future.result()
                self.assertEqual(result["reads"], 1)
                self.assertTrue(result["released"])
                self.assertEqual(result.get("inference"), failure)
                if failure:
                    self.assertEqual(reply, {"inconclusive": True})
                    with self.assertRaises(PermissionError):
                        host.publish("b", "first", True, result["request"])
                    stale = result["request"]
            self.assertEqual(reply, {"finding": False})
            with self.assertRaises(PermissionError):
                host.publish("a", "first", False, result["request"])
            self.assertTrue(host.publish("b", "first", False, result["request"])["published"])
            for token in (stale, result["request"]):
                with self.assertRaises(PermissionError):
                    host.publish("b", "first", False, token)

    def test_a_changed_stock_changes_the_finding(self):
        # One order of 3 units and one worker. Only the units in the host's own store change, not the order.
        with ExitStack() as cleanup:
            host = Host(None, cleanup, example="order")
            self.assertTrue(host._bind_worker("a", self.host.channels["a"]))
            for units, finding in [(2, False), (3, True), (2, False)]:
                host.tasks["a"] = ("stock", units)
                key = f"check-{len(host.reads)}"
                host.approve("a", "stock", key)
                self.client.sendall(b'{"resource":"stock"}\n')
                effects = host.read("a", key)
                self.assertEqual(host.receive(self.client), {"status": units})
                self.assertEqual((effects["reads"], effects["released"]), (1, True))
                self.assertIs(host.finding("a"), finding)
                self.assertTrue(host.publish("a", key, finding, effects["request"])["published"])
                with self.assertRaises(PermissionError):  # One read supports one publication.
                    host.publish("a", key, finding, effects["request"])
            # Each lookup, each release and each publication was allowed by the selected engine.
            self.assertEqual(host.command("engine"), {
                "engine": ENGINE, "allowed": 9, "by_rust": 9 if ENGINE == "rust" else 0})

    def test_status_inference_failures_preserve_effects(self):
        for example, resource, value in [("order", "stock", 2), ("release", "build", "passed")]:
            for error in ("timeout", "invalid_reply", "disconnected"):
                with self.subTest(example=example, error=error), ExitStack() as cleanup:
                    host = Host(None, cleanup, example=example)
                    server, client = socket.socketpair()
                    for sock in (server, client):
                        cleanup.enter_context(sock)
                        sock.settimeout(2)
                    self.assertTrue(host._bind_worker("a", server))
                    host.port = 1
                    host.approve("a", resource, "one")
                    selection = {"resource": resource}
                    tool = {"function": {"name": "read_status", "arguments": json.dumps(selection)}}
                    reply = ModelError("Late model reply") if error == "timeout" else {"content": "maybe"}
                    self.model.ask.side_effect = [{"tool_calls": [tool]}, reply]
                    future = self.pool.submit(host.read, "a", "one")
                    def exchange(message):
                        client.sendall(json.dumps(message).encode() + b"\n")
                        return host.receive(client)
                    self.assertEqual(exchange({"select": resource}), selection)
                    self.assertEqual(exchange(selection), {"status": value})
                    if error == "disconnected":
                        client.close()
                    else:
                        self.assertEqual(exchange({"compare": value}), {"inconclusive": True})
                    result = future.result(timeout=3)
                    self.assertEqual(result["reads"], 1)
                    self.assertTrue(result["released"])
                    if error == "disconnected":
                        self.assertTrue(result["disconnected"])
                    else:
                        self.assertEqual(result["inference"], error)
                    with self.assertRaises(PermissionError):
                        host.publish("a", "one", True, result["request"])

    def test_disconnect_after_release(self):
        future = self.start()
        self.client.close()
        result = future.result()
        self.assertEqual(result["reads"], 1)
        self.assertTrue(result["released"] and result["disconnected"])
        with self.assertRaises(PermissionError):
            self.host.publish("a", "first", True, result["request"])

    def test_omitted_call_and_wrong_selection_are_not_denials(self):
        self.model.select.side_effect = [ModelError("Invalid or missing tool call"), {"resource": "beta"}]
        for _ in range(2):
            future = self.pool.submit(self.host.read, "a", "first")
            self.assertEqual(self.exchange({"select": "alpha"}), {"inconclusive": True})
            result = future.result()
            self.assertEqual(result, {"reads": 0, "released": False, "inference": "invalid_selection"})

    # principle P02.2
    def test_bad_assessment_never_publishes(self):
        self.model.compare.side_effect = [ModelError("Late model reply"), False]
        for reason in ("timeout", "invalid_reply"):
            future = self.start()
            self.assertEqual(self.exchange({"compare": "east"}), {"inconclusive": True})
            result = future.result()
            self.assertEqual(result["inference"], reason)
            self.assertEqual(result["reads"], 1)
            self.assertTrue(result["released"])
            with self.assertRaises(PermissionError):
                self.host.publish("a", "first", True, result["request"])


class WorkerProofTests(unittest.TestCase):
    def open_pair(self, cleanup):
        host = Host(None, cleanup)
        pairs = {}
        for alias in ("a", "b"):
            server, client = socket.socketpair()
            for sock in (server, client):
                cleanup.enter_context(sock)
                sock.settimeout(2)
            self.assertTrue(host._bind_worker(alias, server))
            pairs[alias] = (server, client)
        return host, pairs

    @unittest.skipIf(ENGINE != "rust", "Compiled Workers runs when Rust is selected (#329)")
    def test_wrong_python_lookup_denies_with_zero_reads_and_correct_call_passes(self):
        with ExitStack() as cleanup:
            host, pairs = self.open_pair(cleanup)
            server_a, client_a = pairs["a"]
            server_b, client_b = pairs["b"]
            host.approve("a", "alpha", "k1")
            # Positive control: the bound worker passes on its own channel.
            client_a.sendall(b'{"resource":"alpha"}\n')
            ok = host.read("a", "k1")
            self.assertEqual(host.receive(client_a), {"region": "east"})
            self.assertEqual((ok["reads"], ok["released"], ok["reason"]), (1, True, "approved"))
            self.assertEqual(host.command("engine")["by_rust"], 2)

            # Corrupt Python's channel table so Python maps worker B's socket to alias A.
            host.channels["a"] = server_b
            del host.channels["b"]
            before = len(host.reads)
            client_b.sendall(b'{"resource":"alpha"}\n')
            denied = host.read("a", "k1")
            self.assertEqual((denied["reads"], denied["released"], denied["reason"]), (0, False, "wrong_worker"))
            self.assertEqual(host.receive(client_b), {"denied": True})
            self.assertEqual(len(host.reads), before)
            self.assertEqual(host.verify(server_b), "b")
            self.assertEqual(host.verify(server_a), "a")

            # An unbound socket placed in Python's channel table also proves nobody.
            server_c, client_c = socket.socketpair()
            for sock in (server_c, client_c):
                cleanup.enter_context(sock)
                sock.settimeout(2)
            host.channels["a"] = server_c
            self.assertIsNone(host.verify(server_c))
            client_c.sendall(b'{"resource":"alpha"}\n')
            unbound = host.read("a", "k1")
            self.assertEqual(host.receive(client_c), {"denied": True})
            self.assertEqual((unbound["reads"], unbound["released"], unbound["reason"]), (0, False, "wrong_worker"))
            self.assertEqual(len(host.reads), before)

    @unittest.skipIf(ENGINE != "rust", "Compiled Workers runs when Rust is selected (#329)")
    def test_replaced_closed_and_missing_channels_prove_nobody_at_call_and_release(self):
        # 1. Missing channel (None) proves nobody at invoke and at publish.
        with ExitStack() as cleanup:
            host, pairs = self.open_pair(cleanup)
            host.approve("a", "alpha", "k1")
            self.assertIsNone(host.verify(None))
            with self.assertRaises(PermissionError):
                host.tool.invoke(None, {"action": "metadata.read", "resource": "alpha", "handle": host.handles["k1"]})
            self.assertEqual(len(host.reads), 0)
            self.assertEqual(host.authority.events[-1]["reason"], "wrong_worker")

        # 2. Replaced worker proves nobody at invoke and again before release.
        with ExitStack() as cleanup:
            host, pairs = self.open_pair(cleanup)
            server_a, client_a = pairs["a"]
            host.approve("a", "alpha", "k1")
            host._workers["a"].instance_id = object()
            self.assertIsNone(host.verify(server_a))
            client_a.sendall(b'{"resource":"alpha"}\n')
            res = host.read("a", "k1")
            self.assertEqual(host.receive(client_a), {"denied": True})
            self.assertEqual((res["reads"], res["released"], res["reason"]), (0, False, "wrong_worker"))

        with ExitStack() as cleanup:
            host, pairs = self.open_pair(cleanup)
            server_a, client_a = pairs["a"]
            host.approve("a", "alpha", "k1")
            def replace_before_release(kind, _req):
                if kind == "lookup":
                    host._workers["a"].instance_id = object()
            host.progress = replace_before_release
            client_a.sendall(b'{"resource":"alpha"}\n')
            res = host.read("a", "k1")
            self.assertEqual(host.receive(client_a), {"denied": True})
            self.assertEqual((res["reads"], res["released"], res["reason"]), (1, False, "wrong_recipient"))

        # 3. Closed channel proves nobody at invoke and again before release.
        with ExitStack() as cleanup:
            host, pairs = self.open_pair(cleanup)
            server_a, _ = pairs["a"]
            host.approve("a", "alpha", "k1")
            server_a.close()
            self.assertIsNone(host.verify(server_a))
            with self.assertRaises(PermissionError):
                host.tool.invoke(server_a, {"action": "metadata.read", "resource": "alpha",
                                            "handle": host.handles["k1"]})
            self.assertEqual(len(host.reads), 0)
            self.assertEqual(host.authority.events[-1]["reason"], "wrong_worker")

        with ExitStack() as cleanup:
            host, pairs = self.open_pair(cleanup)
            server_a, client_a = pairs["a"]
            host.approve("a", "alpha", "k1")
            def close_before_release(kind, _req):
                if kind == "lookup":
                    server_a.close()
            host.progress = close_before_release
            client_a.sendall(b'{"resource":"alpha"}\n')
            res = host.read("a", "k1")
            self.assertEqual((res["reads"], res["released"], res["reason"]), (1, False, "wrong_recipient"))

        # 4. Retiring unbinds in Rust even if a duplicate check is attempted.
        with ExitStack() as cleanup:
            host, pairs = self.open_pair(cleanup)
            server_a, _ = pairs["a"]
            self.assertEqual(host.verify(server_a), "a")
            host.command("retire", alias="a")
            self.assertIsNone(host.verify(server_a))


if __name__ == "__main__":
    unittest.main()
