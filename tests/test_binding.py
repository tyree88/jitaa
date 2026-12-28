"""Binding must survive neither an ambiguous proof nor a change of execution."""

import json
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Authority, MetadataTool
from scenario import Scenario

from workers import Host, StreamWorker


class Proof:
    workload = "specialist"

    def __init__(self):
        self.instance_id = object()
        self.channel = object()

    def proves(self, channel):
        return channel is self.channel

    def close(self):
        self.channel = None


class SelectionTests(unittest.TestCase):
    def test_a_python_host_stops_when_ea_host_names_another_engine(self):
        for ea_host, engine, starts in ((None, None, True), ("", None, True), ("python", None, True),
                                        ("python", "rust", True), ("rust", "rust", True),
                                        ("rust", None, False), ("rust", "python", False), ("auto", None, False)):
            with self.subTest(ea_host=ea_host, engine=engine):
                env = {"PYTHONPATH": "src", **{k: v for k, v in (("EA_HOST", ea_host), ("EPHEMERAL_ENGINE", engine)) if v is not None}}
                started = subprocess.run([sys.executable, "-B", "-c", "import workers"], env=env, capture_output=True,
                                         cwd=Path(__file__).resolve().parents[1])
                self.assertEqual(started.returncode == 0, starts, started.stderr)

    def test_the_live_walkthrough_stops_when_rust_is_selected(self):
        # It commissions in Python only, so it never goes on as if the selected engine decided (PFL-197).
        from examples.delegation import live
        with patch.object(live, "ENGINE", "rust"), patch.object(sys, "argv", ["live"]):
            with self.assertRaisesRegex(SystemExit, "no Rust engine"):
                live.main()


class WorkerStartTests(unittest.TestCase):
    def test_a_worker_process_loads_no_test_tools(self):
        # Keep the shared fixture free of test tools even for custom worker targets.
        code = "import sys, scenario; print(*sorted({'asyncio', 'unittest'} & set(sys.modules)))"
        started = subprocess.run([sys.executable, "-B", "-c", code], env={"PYTHONPATH": "../src:..:."}, capture_output=True,
                                 text=True, cwd=Path(__file__).resolve().parent)
        self.assertEqual((started.stdout, started.stderr), ("\n", ""))

    def test_default_worker_target_loads_no_host_or_test_tools(self):
        from inspect import signature
        from scenario import LocalWorker

        # Spawn imports the target's module in every child (PFL-227).
        module = signature(LocalWorker).parameters["target"].default.__module__
        code = f"import sys, {module}; print(*sorted({{'authorization', 'asyncio', 'unittest'}} & set(sys.modules)))"
        loaded = subprocess.check_output([sys.executable, "-B", "-c", code], env={"PYTHONPATH": "../src:..:."},
                                         text=True, cwd=Path(__file__).resolve().parent)
        self.assertEqual(loaded, "\n")


class BindingTests(unittest.TestCase):
    def test_ambiguous_and_replaced_instance(self):
        host = Host(lambda _: Proof())
        self.addCleanup(host.close)
        original = host.start("worker-a")
        peer = host.start("worker-b")
        self.assertEqual(original.workload, peer.workload)
        self.assertEqual(host.verify(original.channel), "worker-a")
        peer.channel = original.channel
        self.assertIsNone(host.verify(original.channel))
        host.unbind("worker-b")
        original.instance_id = object()
        self.assertIsNone(host.verify(original.channel))
        host.unbind("worker-a")
        with self.assertRaises(ValueError):
            host.start("worker-a")
        replacement = host.start("worker-c")
        self.assertEqual(host.verify(replacement.channel), "worker-c")
        self.assertIsNone(host.verify(original.channel))

    # principle P03.1 P15.2
    def test_replacement_of_same_workload_needs_its_own_approval(self):
        lab = Scenario()
        host = Host(lambda _: Proof())
        self.addCleanup(host.close)
        a, b = lab.workers
        original = host.start(a)
        auth = Authority({(lab.owner, alias, "alpha") for alias in (a, b)}, lab.clock)
        tool = MetadataTool(auth, host.verify, lab.metadata)

        def approve(alias, key):
            return auth.approve(lab.owner, worker=alias, recipient=alias,
                                action="metadata.read", resource="alpha",
                                duration=10, request_key=key)

        def read(worker, token):
            return tool.invoke(worker.channel, {
                "action": "metadata.read", "resource": "alpha", "handle": token,
            })

        key = "first-request"
        handle = approve(a, key)
        reference = auth.events[-1]["assignment"]
        self.assertTrue(reference)
        for token in (key, reference):
            with self.assertRaises(PermissionError):
                read(original, token)
        self.assertEqual(read(original, handle), {"region": "east"})
        host.retire(a)
        replacement = host.start(b)
        self.assertEqual(original.workload, replacement.workload)
        self.assertNotEqual(original.instance_id, replacement.instance_id)
        with self.assertRaises(ValueError):
            approve(b, key)
        for token in (handle, reference, key):
            with self.assertRaises(PermissionError):
                read(replacement, token)
        self.assertEqual(len(lab.calls), 1)
        fresh = approve(b, "fresh-request")
        self.assertNotEqual(reference, auth.events[-1]["assignment"])
        self.assertEqual(read(replacement, fresh), {"region": "east"})
        self.assertEqual(len(lab.calls), 2)
        for secret in (key, "fresh-request", handle, fresh):
            self.assertNotIn(secret, json.dumps(auth.events))


class _SubprocessStream(StreamWorker):
    def __init__(self, script):
        self.process = subprocess.Popen(
            [sys.executable, "-u", "-c", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self.channel = self.process.stdout

    def close(self):
        try:
            if self.process.stdin:
                self.process.stdin.close()
        except OSError:
            pass
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)
        if self.process.stdout:
            self.process.stdout.close()


class StreamWorkerFramingTests(unittest.TestCase):
    def test_pipelined_replies_are_not_lost_to_buffered_readahead(self):
        w = _SubprocessStream(
            "import sys, time\n"
            "sys.stdin.readline()\n"
            "sys.stdout.buffer.write(b'\"first\"\\n\"second\"\\n')\n"
            "sys.stdout.buffer.flush()\n"
            "time.sleep(15)\n"
        )
        self.addCleanup(w.close)
        self.assertEqual((w.exchange("one"), w.exchange("two")), ("first", "second"))

    def test_partial_line_trickle_without_newline_times_out_at_deadline(self):
        w = _SubprocessStream(
            "import sys, time\n"
            "sys.stdin.readline()\n"
            "for _ in range(8):\n"
            "    sys.stdout.buffer.write(b'x')\n"
            "    sys.stdout.buffer.flush()\n"
            "    time.sleep(0.2)\n"
        )
        w.TIMEOUT = 0.5
        self.addCleanup(w.close)
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            w.exchange("one")
        self.assertLess(time.monotonic() - start, 1.3)

    def test_default_64kib_cap_accepts_exact_65536_and_refuses_65537(self):
        w = _SubprocessStream(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    n = json.loads(line)\n"
            "    payload = '\"' + ('a' * (n - 3)) + '\"\\n'\n"
            "    sys.stdout.buffer.write(payload.encode())\n"
            "    sys.stdout.buffer.flush()\n"
        )
        self.addCleanup(w.close)
        self.assertEqual(len(w.exchange(65536)), 65533)
        with self.assertRaises(PermissionError):
            w.exchange(65537)

    def test_explicit_limit_poisons_stream_and_eof_refuses(self):
        w1 = _SubprocessStream(
            "import sys, time\n"
            "sys.stdin.readline()\n"
            "sys.stdout.buffer.write(b'\"1234567890\"\\n')\n"
            "sys.stdout.buffer.flush()\n"
            "time.sleep(15)\n"
        )
        self.addCleanup(w1.close)
        with self.assertRaises(PermissionError):
            w1.exchange("one", limit=5)
        with self.assertRaises(PermissionError):
            w1.exchange("two")

        w2 = _SubprocessStream(
            "import sys\n"
            "sys.stdin.readline()\n"
            "sys.stdout.buffer.write(b'\"partial')\n"
            "sys.stdout.buffer.flush()\n"
        )
        self.addCleanup(w2.close)
        with self.assertRaises(PermissionError):
            w2.exchange("one")


class _HookProof(Proof):
    def __init__(self, hook=None):
        super().__init__()
        self.closed = False
        self._hook = hook

    def proves(self, channel):
        return self._hook(self, channel) if self._hook else super().proves(channel)

    def close(self):
        self.closed = True
        super().close()


class HostConcurrencyTests(unittest.TestCase):
    def _join(self, thread, errors):
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_concurrent_start_during_verify_preserves_live_peer(self):
        entered, release, calls = threading.Event(), threading.Event(), [0]

        def hook(w, ch):
            calls[0] += 1
            if calls[0] == 1:
                entered.set()
                assert release.wait(2)
            return ch is w.channel

        host = Host(lambda a: _HookProof(hook if a == "live" else None))
        self.addCleanup(host.close)
        live = host.start("live")
        errors = []

        def starter():
            try:
                assert entered.wait(2)
                host.start("peer")
            except BaseException as exc:
                errors.append(exc)
            finally:
                release.set()

        t = threading.Thread(target=starter)
        t.start()
        verdict = host.verify(live.channel)
        self._join(t, errors)
        self.assertEqual(verdict, "live")

    def test_peers_starting_and_retiring_during_each_proves_keep_live_worker_verified(self):
        host, count = None, [0]

        def churn(w, ch):
            count[0] += 1
            host.start(f"peer-{count[0]}")
            if count[0] > 1:
                host.retire(f"peer-{count[0] - 1}")
            return ch is w.channel

        host = Host(lambda a: _HookProof(churn if a == "live" else None))
        self.addCleanup(host.close)
        live = host.start("live")
        for _ in range(3):
            self.assertEqual(host.verify(live.channel), "live")
        self.assertEqual(count[0], 3)

    def test_unbind_and_retirement_during_proves_never_return_stale_alias(self):
        # Case 1: unbind leaves channel open (proves still True) -> verify returns None.
        entered, release = threading.Event(), threading.Event()
        host = Host(lambda _: _HookProof(lambda w, ch: (entered.set(), release.wait(2), ch is w.channel)[2]))
        self.addCleanup(host.close)
        w = host.start("a")
        errors = []

        def unbinder():
            try:
                assert entered.wait(2)
                host.unbind("a")
            except BaseException as exc:
                errors.append(exc)
            finally:
                release.set()

        t = threading.Thread(target=unbinder)
        t.start()
        verdict = host.verify(w.channel)
        self._join(t, errors)
        self.assertIsNone(verdict)
        self.assertFalse(w.closed)

        # Case 2: retire + replacement during proves -> original returns None, replacement verifies.
        entered2, release2 = threading.Event(), threading.Event()
        host2 = Host(lambda a: _HookProof((lambda w, ch: (entered2.set(), release2.wait(2), True)[2]) if a == "a" else None))
        self.addCleanup(host2.close)
        orig = host2.start("a")
        orig_ch = orig.channel
        repl, errors2 = [], []

        def replacer():
            try:
                assert entered2.wait(2)
                host2.retire("a")
                repl.append(host2.start("b"))
            except BaseException as exc:
                errors2.append(exc)
            finally:
                release2.set()

        t2 = threading.Thread(target=replacer)
        t2.start()
        verdict2 = host2.verify(orig_ch)
        self._join(t2, errors2)
        self.assertIsNone(verdict2)
        self.assertTrue(orig.closed)
        self.assertEqual(host2.verify(repl[0].channel), "b")

    def test_duplicate_start_and_lifecycle_races_during_launch(self):
        entered, release, launches = threading.Event(), threading.Event(), []

        def launch(alias):
            launches.append(alias)
            entered.set()
            assert release.wait(2)
            return _HookProof()

        host = Host(launch)
        self.addCleanup(host.close)
        errors, started = [], []

        def run_start():
            try:
                started.append(host.start("w"))
            except BaseException as exc:
                errors.append(exc)

        t = threading.Thread(target=run_start)
        t.start()
        self.assertTrue(entered.wait(2))
        with self.assertRaises(ValueError):
            host.start("w")
        with self.assertRaises(KeyError):
            host.worker("w")
        with self.assertRaises(KeyError):
            host.retire("w")
        release.set()
        self._join(t, errors)
        self.assertEqual(len(launches), 1)
        self.assertEqual(host.verify(started[0].channel), "w")
