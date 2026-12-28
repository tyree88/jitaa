"""Regression cases for the Python integration guide."""
import asyncio
from contextvars import ContextVar, copy_context
from pathlib import Path
import re
import unittest

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Authority


class ReadBindingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0
        self.ea = Authority({("owner", "agent", "item")}, lambda: self.now)
        self.slot = ContextVar("guard")
        self.request = ContextVar("request", default=None)
        self.channels = {"channel": "agent"}
        self.handle = self.approve("first")

    def approve(self, key):
        return self.ea.approve_read("owner", worker="agent", resource="item", duration=60, request_key=key)

    def bind(self, handle):
        return self.ea.bind_read(self.slot, handle, self.channels.get, resource="item", request_slot=self.request)

    # principle P06.1 P06.2 P06.3
    async def test_parallel_cancellation_and_trace(self):
        self.assertEqual(self.approve("first"), self.handle)
        other = self.approve("second")
        gate = asyncio.Barrier(3)
        release = asyncio.Event()
        calls = []

        async def read(handle):
            with self.bind(handle):
                with self.slot.get()("channel") as rid:
                    calls.append(rid)
                    await gate.wait()
                    await release.wait()
                    self.assertEqual(self.request.get(), rid)
                    return "allowed"

        first, second = (asyncio.create_task(read(h)) for h in (self.handle, other))
        await asyncio.wait_for(gate.wait(), 3)
        self.ea.close("owner", self.handle, "cancelled")
        release.set()
        with self.assertRaises(PermissionError):
            await first
        self.assertEqual(await second, "allowed")
        with self.assertRaises(PermissionError):
            await asyncio.wait_for(read(self.handle), 1)
        self.assertEqual(len(calls), 2)
        self.assertIsNone(self.request.get())
        with self.assertRaises(LookupError):
            self.slot.get()
        trace = self.ea.read_trace()
        self.assertEqual(len(trace), 5)
        self.assertEqual(trace[-1]["reason"], "cancelled")
        self.assertNotIn(self.handle, str(trace))
        for rid in calls:
            rows = self.ea.read_trace(request_id=rid)
            self.assertEqual([r["phase"] for r in rows], ["invoke", "release"])
            self.assertEqual(set(rows[0]), {"assignment", "request_id", "phase", "decision", "reason"})
            rows[0].clear()
            self.assertEqual(self.ea.read_trace(request_id=rid)[0]["decision"], "allow")

    # principle P06.1 P06.3
    def test_context_lifetime_and_reverification(self):
        with self.bind(self.handle):
            saved = copy_context()
            outer = self.slot.get()
            with self.bind(self.approve("inner")):
                with self.assertRaises(PermissionError):
                    with self.slot.get()("channel", "other"):
                        self.fail("wrong target")
            self.assertIs(self.slot.get(), outer)
            # The assignment covers "item", but this binding is fixed to another target.
            with self.ea.bind_read(self.slot, self.handle, self.channels.get, resource="other"):
                with self.assertRaises(PermissionError):
                    with self.slot.get()("channel", "item"):
                        self.fail("changed target")
            with self.assertRaises(PermissionError):
                with outer("channel"):
                    self.channels.clear()
            self.channels["channel"] = "agent"
        with self.assertRaises(PermissionError):
            with saved.run(self.slot.get)("channel"):
                self.fail("expired binding")
        with self.assertRaises(PermissionError):
            with self.bind(self.handle):
                with self.slot.get()("channel"):
                    self.now = float("nan")

    # principle P06.3
    def test_bindings_closed_out_of_order_never_fall_back_to_an_outer_one(self):
        with self.bind(self.handle):
            first, second = self.bind(self.approve("first")), self.bind(self.approve("second"))
            first.__enter__()
            second.__enter__()
            inner = self.slot.get()
            first.__exit__(None, None, None)
            self.assertIs(self.slot.get(), inner)
            second.__exit__(None, None, None)
            with self.assertRaises(PermissionError):
                with self.slot.get()("channel"):
                    self.fail("expired binding")

    # principle P06.2
    async def test_interrupted_provider(self):
        with self.assertRaises(asyncio.CancelledError):
            with self.bind(self.handle):
                with self.slot.get()("channel"):
                    raise asyncio.CancelledError()
        self.assertIsNone(self.request.get())
        self.assertEqual(self.ea.read_trace()[-1]["phase"], "failed")

    async def test_documentation(self):
        root = Path(__file__).resolve().parents[1]
        examples = re.findall(r"```python\n(.*?)```", (root / "docs/python.md").read_text(), re.S)
        self.assertIn(examples[0], (root / "docs/guide.md").read_text())
        scope = {}
        exec("\n".join(examples), scope)
        handle = scope["ea"].approve_read("owner", worker="agent", resource="item", duration=60, request_key="two")

        async def fetch(channel, target, rid):
            return scope["storage"][target]

        for entry in ("read_async", "run"):
            result = await scope[entry](handle, scope["channel"], "item", fetch)
            self.assertEqual(result, {"region": "east"})
