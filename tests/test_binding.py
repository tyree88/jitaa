"""Binding must survive neither an ambiguous proof nor a change of execution."""

import json
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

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
                env = {k: v for k, v in (("EA_HOST", ea_host), ("EPHEMERAL_ENGINE", engine)) if v is not None}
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
        # Every local worker is a new process that imports scenario, so a slow import there slows every suite.
        code = "import sys, scenario; print(*sorted({'asyncio', 'unittest'} & set(sys.modules)))"
        started = subprocess.run([sys.executable, "-B", "-c", code], env={"PYTHONPATH": "..:."}, capture_output=True,
                                 text=True, cwd=Path(__file__).resolve().parent)
        self.assertEqual((started.stdout, started.stderr), ("\n", ""))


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

    def test_ambiguous_peer_and_instance_mutation_during_proves_return_none(self):
        entered, release, calls, shared = threading.Event(), threading.Event(), [0], object()

        def hook(w, ch):
            calls[0] += 1
            if calls[0] == 1:
                entered.set()
                assert release.wait(2)
            return ch is shared

        def launch(alias):
            w = _HookProof(hook if alias == "a" else None)
            w.channel = shared
            return w

        host = Host(launch)
        self.addCleanup(host.close)
        host.start("a")
        errors = []

        def add_peer():
            try:
                assert entered.wait(2)
                host.start("b")
            except BaseException as exc:
                errors.append(exc)
            finally:
                release.set()

        t = threading.Thread(target=add_peer)
        t.start()
        verdict = host.verify(shared)
        self._join(t, errors)
        self.assertIsNone(verdict)

        def mutate_id(w, ch):
            w.instance_id = object()
            return ch is w.channel

        host2 = Host(lambda _: _HookProof(mutate_id))
        self.addCleanup(host2.close)
        w2 = host2.start("a")
        self.assertIsNone(host2.verify(w2.channel))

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

        # close() during launch aborts, closes worker, and reserves alias.
        entered2, release2, created = threading.Event(), threading.Event(), []

        def launch2(alias):
            entered2.set()
            assert release2.wait(2)
            w = _HookProof()
            created.append(w)
            return w

        host2 = Host(launch2)
        outcomes = []

        def run_start2():
            try:
                host2.start("w")
            except BaseException as exc:
                outcomes.append((type(exc).__name__, str(exc)))

        t2 = threading.Thread(target=run_start2)
        t2.start()
        self.assertTrue(entered2.wait(2))
        host2.close()
        release2.set()
        t2.join(timeout=3)
        self.assertFalse(t2.is_alive())
        self.assertEqual(outcomes, [("RuntimeError", "Host closed")])
        self.assertTrue(created[0].closed)
        self.assertIsNone(host2.verify(created[0].channel))

    def test_unbind_during_launch_and_bounded_verify_retries(self):
        entered, release = threading.Event(), threading.Event()
        host = Host(lambda _: (entered.set(), release.wait(2), _HookProof())[2])
        self.addCleanup(host.close)
        started, errors = [], []

        def runner():
            try:
                started.append(host.start("w"))
            except BaseException as exc:
                errors.append(exc)

        t = threading.Thread(target=runner)
        t.start()
        self.assertTrue(entered.wait(2))
        host.unbind("w")
        release.set()
        self._join(t, errors)
        self.assertIsNone(host.verify(started[0].channel))

        calls = [0]
        host2 = None

        def churn(w, ch):
            calls[0] += 1
            host2.start(f"peer-{calls[0]}")
            return ch is w.channel

        host2 = Host(lambda a: _HookProof(churn if a == "a" else None))
        self.addCleanup(host2.close)
        w2 = host2.start("a")
        self.assertIsNone(host2.verify(w2.channel))
        self.assertEqual(calls[0], Host.MAX_VERIFY_RETRIES)

    def test_start_rollback_blocks_retry_until_cleanup_and_leaves_no_partial_state(self):
        unbind_entered, allow_unbind, launches, clients = threading.Event(), threading.Event(), [0], []

        class ControlledBindings:
            def __init__(self):
                self.live = {}

            def bind(self, alias, client):
                self.live[alias] = client

            def unbind(self, alias):
                if not unbind_entered.is_set():
                    unbind_entered.set()
                    assert allow_unbind.wait(2)
                self.live.pop(alias, None)

            def verify(self, channel):
                return next((a for a, c in self.live.items() if c.channel is channel), None)

        bindings = ControlledBindings()

        def launch(alias):
            launches[0] += 1
            w = _HookProof()
            clients.append(w)
            return w

        host = Host(launch, agents={("iss", "sub"): "agent-a"}, bindings=bindings)
        self.addCleanup(host.close)
        orig_cb, fail_once, t1_out = host._cleanup.callback, [True], []

        def flaky_cb(*args, **kwargs):
            if fail_once[0]:
                fail_once[0] = False
                raise RuntimeError("cleanup boom")
            return orig_cb(*args, **kwargs)

        def run_t1():
            try:
                host.start("x", identity=("iss", "sub"))
            except BaseException as exc:
                t1_out.append((type(exc).__name__, str(exc)))

        with patch.object(host._cleanup, "callback", side_effect=flaky_cb):
            t1 = threading.Thread(target=run_t1)
            t1.start()
            self.assertTrue(unbind_entered.wait(2))
            with self.assertRaises(KeyError):
                host.worker("x")
            with self.assertRaises(ValueError):
                host.start("x", identity=("iss", "sub"))
            self.assertEqual(launches[0], 1)
            allow_unbind.set()
            t1.join(timeout=3)
            self.assertFalse(t1.is_alive())
            self.assertEqual(t1_out, [("RuntimeError", "cleanup boom")])
            self.assertTrue(clients[0].closed)
            self.assertIsNone(host.agent("x"))
            self.assertEqual(host.executions("agent-a"), [])
            self.assertNotIn("x", bindings.live)
            c2 = host.start("x", identity=("iss", "sub"))
            self.assertEqual(launches[0], 2)
            self.assertEqual(bindings.verify(c2.channel), "x")

        # Partial bind that registers then raises still unbinds and closes.
        class PartialBind(ControlledBindings):
            def bind(self, alias, client):
                self.live[alias] = client
                raise RuntimeError("partial bind")

            def unbind(self, alias):
                self.live.pop(alias, None)

        pb, created = PartialBind(), []
        host2 = Host(lambda _: (created.append(_HookProof()), created[-1])[1], bindings=pb)
        self.addCleanup(host2.close)
        with self.assertRaisesRegex(RuntimeError, "partial bind"):
            host2.start("x")
        self.assertNotIn("x", pb.live)
        self.assertTrue(created[0].closed)
        with self.assertRaises(KeyError):
            host2.worker("x")

    def test_real_rust_bindings_lifecycle_races(self):
        try:
            import _ephemeral_authorization
        except ImportError:
            self.skipTest("Rust binding not installed")

        # 1) unbind() during launch() before Rust bind() reconciles and leaves no live binding.
        entered, release = threading.Event(), threading.Event()
        rust_b = _ephemeral_authorization.Workers()
        host = Host(lambda _: (entered.set(), release.wait(2), _HookProof())[2], bindings=rust_b)
        self.addCleanup(host.close)
        started, errors = [], []
        t = threading.Thread(target=lambda: started.append(host.start("w")))
        t.start()
        self.assertTrue(entered.wait(2))
        host.unbind("w")
        release.set()
        self._join(t, errors)
        self.assertIsNone(rust_b.verify(started[0].channel))
        self.assertIsNone(host.verify(started[0].channel))

        # 2) retire() during launch() raises KeyError without poisoning Rust binding.
        entered2, release2 = threading.Event(), threading.Event()
        rust_b2 = _ephemeral_authorization.Workers()
        host2 = Host(lambda _: (entered2.set(), release2.wait(2), _HookProof())[2], bindings=rust_b2)
        self.addCleanup(host2.close)
        started2 = []
        t2 = threading.Thread(target=lambda: started2.append(host2.start("w")))
        t2.start()
        self.assertTrue(entered2.wait(2))
        with self.assertRaises(KeyError):
            host2.retire("w")
        release2.set()
        self._join(t2, [])
        self.assertEqual(rust_b2.verify(started2[0].channel), "w")

        # 3) close() during Rust bind() aborts, unbinds, and closes worker.
        entered3, release3 = threading.Event(), threading.Event()
        rust_b3 = _ephemeral_authorization.Workers()

        class BlockingInstance(_HookProof):
            def __init__(self):
                super().__init__()
                self._iid = object()
                self._reads = 0

            @property
            def instance_id(self):
                self._reads += 1
                if self._reads == 2:
                    entered3.set()
                    assert release3.wait(2)
                return self._iid

            @instance_id.setter
            def instance_id(self, val):
                self._iid = val

        created3, outcomes3 = [], []

        def launch3(_):
            w = BlockingInstance()
            created3.append(w)
            return w

        host3 = Host(launch3, bindings=rust_b3)

        def run3():
            try:
                host3.start("w")
            except BaseException as exc:
                outcomes3.append((type(exc).__name__, str(exc)))

        t3 = threading.Thread(target=run3)
        t3.start()
        self.assertTrue(entered3.wait(2))
        host3.close()
        release3.set()
        t3.join(timeout=3)
        self.assertFalse(t3.is_alive())
        self.assertEqual(outcomes3, [("RuntimeError", "Host closed")])
        self.assertTrue(created3[0].closed)
        self.assertIsNone(rust_b3.verify(created3[0].channel))
