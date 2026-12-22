"""Opt-in protected reads. A missing native extension must fail this suite."""

import json
import unittest
from contextlib import contextmanager
from dataclasses import astuple
from inspect import isbuiltin
from itertools import product
from unittest.mock import Mock, patch

import _ephemeral_authorization
import test_authorization
import test_broken_sdk
from authorization import Authority, Capability, MetadataTool, Request
from scenario import Scenario
from test_authorization import AuthorizationCases, EXAMPLE, LocalWorkerCases, MemoryClockCases
from test_broken_sdk import BrokenSDKCases


class NativeTrace:
    @contextmanager
    def trace_native(self):
        evaluate = self.auth._native_evaluate
        self.assertIs(evaluate, _ephemeral_authorization.evaluate)
        self.assertTrue(isbuiltin(evaluate))
        trace = []

        def observe(*args):
            result = evaluate(*args)
            trace.append((args, result))
            return result

        with patch.object(self.auth, "_native_evaluate", observe):
            yield trace


class RustBrokenSDKTests(NativeTrace, BrokenSDKCases, unittest.TestCase):
    engine = "rust"

    def test_cancelled_read_withholds_canary_from_broken_sdk(self):
        with self.trace_native() as trace:
            super().test_cancelled_read_withholds_canary_from_broken_sdk()
        self.assertEqual(
            [(args[0], args[1], args[-1][3], result) for args, result in trace],
            [("invoke", self.a, "active", ("approved", False)),
             ("release", self.a, "cancelled", ("cancelled", False)),
             ("invoke", self.b, "active", ("approved", False)),
             ("release", self.b, "active", ("approved", False))],
        )


class RustAuthorizationTests(NativeTrace, LocalWorkerCases, MemoryClockCases, AuthorizationCases, unittest.TestCase):
    def open_authority(self):
        return Authority(self.permissions, self.lab.clock, engine="rust")

    def test_cancellation_during_read_withholds_result(self):
        with self.trace_native() as trace:
            super().test_cancellation_during_read_withholds_result()
        self.assertEqual(
            [(args[0], args[-1][3], result) for args, result in trace],
            [("invoke", "active", ("approved", False)),
             ("release", "cancelled", ("cancelled", False))],
        )

    def test_a_cancelled_provider_keeps_the_channel_in_step(self):
        with self.trace_native() as trace:
            super().test_a_cancelled_provider_keeps_the_channel_in_step()
        # The provider gave up, not the owner: no release is decided, and the assignment stays active.
        self.assertEqual(
            [(args[0], args[-1][3], result) for args, result in trace],
            [("invoke", "active", ("approved", False)),
             ("invoke", "active", ("approved", False)),
             ("release", "active", ("approved", False))],
        )

    def test_surrender_during_read_withholds_result(self):
        with self.trace_native() as trace:
            super().test_surrender_during_read_withholds_result()
        self.assertEqual(
            [(args[0], args[-1][3], result) for args, result in trace],
            [("invoke", "active", ("approved", False)),
             ("release", "surrendered", ("surrendered", False)),
             ("invoke", "active", ("approved", False)),
             ("release", "active", ("approved", False))],
        )

    def test_rust_checks_both_phases_with_only_decision_facts(self):
        handle = self.approval(request_key="sensitive-input")

        def provider(resource, request_id):
            self.lab.now = 1
            return self.lab.metadata(resource, request_id)

        self.tool.provider = provider
        with self.trace_native() as trace:
            self.assertEqual(self.read(handle), {"region": "east"})
        grant = (self.a, self.a, "alpha", "active", 300)
        self.assertEqual(trace, [
            (("invoke", self.a, "metadata.read", "alpha", 0, grant), ("approved", False)),
            (("release", self.a, "metadata.read", "alpha", 1, grant), ("approved", False)),
        ])
        self.assertEqual(len(self.lab.calls), 1)

    def test_deadline_trace_matches_python(self):
        def exercise(auth, lab):
            tool = MetadataTool(auth, self.host.verify, lab.metadata)
            handle = auth.approve(self.owner, **dict(EXAMPLE, duration=10))
            message = dict(handle=handle, action="metadata.read", resource="alpha")
            observations = []
            for now, caller in [(9, self.a), (10, self.b), (10, self.a), (10, self.a)]:
                lab.now = now
                try:
                    reply = self.host.worker(caller).invoke(tool, message)
                except PermissionError as error:
                    reply = str(error)
                observations.append((reply, len(lab.calls)))

            # Normalize only random IDs. Preserve correlations across both phases.
            ids = {}
            events = []
            for event in auth.events:
                self.assertEqual(event["assignment"], auth.events[0]["assignment"])
                index = ids.setdefault(event["request_id"], len(ids))
                events.append(dict(event, request_id=index, assignment="same"))
            self.assertEqual([(target, ids[key]) for target, key in lab.calls], [("alpha", 1)])
            return observations, events

        with self.trace_native() as trace:
            rust = exercise(self.auth, self.lab)
        lab = Scenario()
        self.assertEqual(rust, exercise(Authority(self.permissions, lab.clock), lab))
        self.assertEqual([(args[-1][3], result) for args, result in trace], [
            ("active", ("approved", False)), ("active", ("approved", False)),
            ("active", ("wrong_worker", False)), ("active", ("expired", True)),
            ("expired", ("expired", False)),
        ])
        self.assertEqual(rust[0], [
            ({"region": "east"}, 1), ("Access denied", 1),
            ("Access denied", 1), ("Access denied", 1),
        ])

    def test_failed_decision_never_retries_or_discloses(self):
        handle = self.approval()
        evaluate = self.auth._native_evaluate
        for phase in ("invoke", "release"):
            for bad in (
                RuntimeError("sensitive-error"), None, "approved", ("approved", 0),
                ("approved", True), ("expired", True), ("sensitive-error", False),
                ("cancelled", False), ("completed", False), ("expired", False),
                ("surrendered", False),
            ):
                with self.subTest(phase=phase, bad=bad):
                    def faulty(current, *facts):
                        if current != phase:
                            return evaluate(current, *facts)
                        if isinstance(bad, Exception):
                            raise bad
                        return bad

                    before = len(self.lab.calls)
                    with patch.object(self.auth, "_native_evaluate", side_effect=faulty) as native:
                        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                            self.read(handle)
                    self.assertEqual(len(self.lab.calls) - before, int(phase == "release"))
                    self.assertEqual(native.call_count, 1 if phase == "invoke" else 2)
                    event = self.auth.events[-1]
                    self.assertEqual(event["phase"], phase)
                    self.assertEqual(event["reason"], "authority_unavailable")
                    self.assertEqual(self.read(handle), {"region": "east"})
        self.assertNotIn("sensitive-error", json.dumps(self.auth.events))

    def test_specialist_launch_and_bind_stay_on_python(self):
        handle = self.approval()
        with self.trace_native() as trace:
            for phase in ("launch", "bind"):
                self.auth.authorize(self.a, handle, "metadata.read", "alpha", "test", phase)
                with self.assertRaises(PermissionError):
                    self.auth.authorize(self.b, handle, "metadata.read", "alpha", "test", phase)
        self.assertEqual(trace, [])

    def test_inconsistent_native_allow_cannot_widen_scope(self):
        handle = self.approval(duration=10)
        with patch.object(self.auth, "_native_evaluate", return_value=("approved", False)):
            self.denied(handle, resource="beta")
            self.denied(handle, action="write")
            self.denied(handle, caller=self.b)
            self.denied("unknown")
            self.lab.now = 10
            self.denied(handle)
        self.assertEqual([e["reason"] for e in self.auth.events[1:]],
                         ["authority_unavailable"] * 5)

    def test_stale_native_allow_cannot_read_while_suspended(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        with patch.object(self.auth, "_native_evaluate", return_value=("approved", False)):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                self.read(handle)
        self.assertEqual(self.lab.calls, [])
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")

    def test_stale_native_allow_cannot_release_after_cancellation(self):
        handle = self.approval()

        def provider(resource, request_id):
            self.auth.close(self.owner, handle, "cancelled")
            return self.lab.metadata(resource, request_id)

        self.tool.provider = provider
        with patch.object(self.auth, "_native_evaluate", return_value=("approved", False)):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                self.read(handle)
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual(self.auth.events[-1]["phase"], "release")
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")


class HostTrace:
    """Pass approvals through to the compiled host and keep what it was asked and what it answered."""

    def __init__(self, native):
        self.native, self.approvals = native, []

    def approve(self, *args):
        receipt = self.native.approve(*args)
        self.approvals.append((args, receipt))
        return receipt

    def withdraw(self, *args):
        self.native.withdraw(*args)


class RustApprovalTests(unittest.TestCase):
    """#126: Rust checks the approval, issues the handle and sets the deadline."""

    REGION = Capability("region", 1, ("region",))

    def setUp(self):
        self.lab = Scenario()
        self.owner, (self.a, _) = self.lab.owner, self.lab.workers
        # An owner is matched against policy, so its name need not be an alias.
        self.permissions = {(self.owner, self.a, "alpha"), (self.owner, self.a, "beta"), ("Alice Example", self.a, "alpha")}
        self.auth = Authority(self.permissions, self.lab.clock, engine="rust", capabilities=(self.REGION,))

    def test_the_compiled_host_alone_decides_approvals_like_python(self):
        # Two independent authorities see the same requests. The compiled host runs without the Python checks.
        python = Authority(self.permissions, lambda: self.now, capabilities=(self.REGION,))
        rust = _ephemeral_authorization.Host(self.permissions)
        rust.define([(self.REGION.reference, self.REGION.digest)])
        changes = [{}, *({field: value} for field, values in {
            "worker": ("worker-b", "*", "", "a" * 65, "Worker-a"),
            "action": ("metadata.write", "write", "*", ""),
            "resource": ("beta", "gamma", "alpha ", "../alpha", "alph\u00e4", ""),
            "recipient": ("worker-b", "*"),
            "duration": (1, 300, 0, -1, 301, True, 1.5, "5", None, 2 ** 70),
            "request_key": ("key-2", "a" * 64, "a" * 65, "", "Key"),
            "reads": (1, 1000, 0, -1, 1001, True, 1.5, "1", 2 ** 70),
            "capability": ("region@1", "region@2", "region@01", "region@0", "region@1000", "region", "@1", "region@1@1"),
        }.items() for value in values)]
        nan, inf = float("nan"), float("inf")
        seen = {"python": {}, "rust": {}}
        outcomes = []
        # Each change meets a key other changes already used, and a key of its own.
        for owner, requester, now, (index, change), shared in product(
                (self.owner, "Alice Example", "unknown"), (None, self.owner, "discovery", "Bad Name", ""),
                (nan, None, 1e20, inf, 7, 9), enumerate(changes), (True, False)):
            self.now = now
            key = "shared" if shared else f"own-{index}"
            fields = {**EXAMPLE, "worker": self.a, "recipient": self.a, "request_key": key, **change}

            def by_python():
                handle = python.approve(owner, requester=requester, **fields)
                held = python._assignments[handle]
                return handle, held.reference, held.deadline, held.definition

            def by_rust():
                request = tuple({"reads": None, "capability": None, **fields}[f] for f in Request.__dataclass_fields__)
                return rust.approve(owner, requester, request, now)

            row = []
            for engine, decide in (("python", by_python), ("rust", by_rust)):
                try:
                    handle, reference, deadline, definition = decide()
                    # Random IDs differ between the runs, so compare which approval each one belongs to.
                    issued = seen[engine].setdefault((handle, reference), len(seen[engine]))
                    row.append((issued, deadline, definition))
                except (PermissionError, ValueError) as error:
                    row.append(PermissionError if isinstance(error, PermissionError) else ValueError)
            self.assertEqual(row[0], row[1], (owner, requester, now, change))
            outcomes.append(row[0])
        # Guard against a table that never approves, retries or refuses.
        approved = [outcome for outcome in outcomes if type(outcome) is tuple]
        self.assertGreater(len(outcomes), 5000)
        self.assertGreater(len(seen["rust"]), 20)
        self.assertGreater(len(approved), len(seen["rust"]))
        self.assertLessEqual({PermissionError, ValueError}, set(outcomes) - set(approved))
        self.assertLessEqual({None, self.REGION.digest}, {definition for _, _, definition in approved})

    def test_the_authority_serves_the_compiled_hosts_handle_and_deadline(self):
        self.auth._native_host = trace = HostTrace(self.auth._native_host)
        fields = dict(EXAMPLE, action="metadata.write", reads=3, capability=self.REGION.reference)
        self.lab.now = 2
        handle = self.auth.approve(self.owner, requester="discovery", **fields)
        self.lab.now = 5
        self.assertTrue(handle == self.auth.approve(self.owner, requester="discovery", **fields), "retry changed handle")
        request = astuple(Request(**fields))
        # The retry gives Rust no reading. Both calls return the one receipt.
        self.assertEqual([args for args, _ in trace.approvals],
                         [(self.owner, "discovery", request, 2), (self.owner, "discovery", request, None)])
        first, retry = (receipt for _, receipt in trace.approvals)
        held = self.auth._assignments[handle]
        self.assertTrue(first == retry == (handle, held.reference, held.deadline, held.definition), "receipts differ")
        self.assertEqual((held.deadline, held.definition), (2 + EXAMPLE["duration"], self.REGION.digest))
        self.assertEqual(len(self.auth.events), 1)
        self.assertNotIn(handle, json.dumps(self.auth.events))

    def test_an_owner_whose_name_is_not_an_alias_can_approve_and_retry(self):
        handle = self.auth.approve("Alice Example", **EXAMPLE)
        self.assertTrue(handle == self.auth.approve("Alice Example", **EXAMPLE), "retry changed handle")
        self.assertEqual([(e["principal"], e["requester"]) for e in self.auth.events], [("Alice Example",) * 2])

    def test_a_retry_after_the_log_refused_an_approval_gets_a_fresh_deadline(self):
        # Rust stores the approval before Python records it, so a refused record must remove it from both.
        self.auth._native_host = trace = HostTrace(self.auth._native_host)
        with patch.object(self.auth, "events", Mock(append=Mock(side_effect=OSError))), \
                self.assertLogs("authorization", "ERROR"), self.assertRaises(PermissionError):
            self.auth.approve(self.owner, **EXAMPLE)
        with self.assertRaises(ValueError):  # Without a reading, Rust can only repeat an approval it still holds.
            trace.native.approve(self.owner, None, astuple(Request(**EXAMPLE)), None)
        self.lab.now = 5
        handle = self.auth.approve(self.owner, **EXAMPLE)
        self.assertTrue(handle == self.auth.approve(self.owner, **EXAMPLE), "retry changed handle")
        (refused, *_), granted, retry = (receipt for _, receipt in trace.approvals)
        self.assertTrue(refused != handle and granted == retry, "the unrecorded approval came back")
        self.assertEqual({h: a.deadline for h, a in self.auth._assignments.items()}, {handle: 5 + EXAMPLE["duration"]})
        self.assertEqual([e["phase"] for e in self.auth.events], ["approve"])

    def test_a_retry_after_any_unfinished_approval_is_a_new_decision(self):
        # Rust may hold an approval that Python never registered. It must not block the key for good.
        native = self.auth._native_host

        def interrupted(*args):
            native.approve(*args)
            raise KeyboardInterrupt

        self.lab.now = 2**53 + 1  # Rust loses the last second, so the two disagree.
        with self.assertRaises(PermissionError):
            self.auth.approve(self.owner, **EXAMPLE)
        self.lab.now = 5
        first = self.auth.approve(self.owner, **EXAMPLE)
        with patch.object(self.auth, "_native_host") as host, self.assertRaises(KeyboardInterrupt):
            host.approve.side_effect = interrupted
            self.auth.approve(self.owner, **dict(EXAMPLE, request_key="second"))
        self.lab.now = 6
        second = self.auth.approve(self.owner, **dict(EXAMPLE, request_key="second"))
        self.assertEqual([a.deadline for a in self.auth._assignments.values()],
                         [5 + EXAMPLE["duration"], 6 + EXAMPLE["duration"]])
        self.assertTrue(first == self.auth.approve(self.owner, **EXAMPLE), "retry changed handle")
        self.assertTrue(second == self.auth.approve(self.owner, **dict(EXAMPLE, request_key="second")),
                        "retry changed handle")
        self.assertEqual(len(self.auth.events), 2)

    def test_a_clock_that_approves_the_same_key_leaves_one_assignment(self):
        clock, inner = self.auth.clock, []

        def reentrant():
            self.auth.clock = clock
            inner.append(self.auth.approve(self.owner, **EXAMPLE))
            return clock()

        self.auth.clock = reentrant
        with self.assertRaises(PermissionError):
            self.auth.approve(self.owner, **EXAMPLE)
        self.assertTrue(list(self.auth._assignments) == inner, "a second assignment was issued")
        self.assertTrue(self.auth.approve(self.owner, **EXAMPLE) == inner[0], "retry changed handle")

    def test_a_faulty_or_disagreeing_host_leaves_no_usable_approval(self):
        native = self.auth._native_host
        existing = self.auth.approve(self.owner, **EXAMPLE)
        held = self.auth._assignments[existing]
        good = ("fresh", "f" * 24, EXAMPLE["duration"], None)
        for bad in (RuntimeError("sensitive-error"), PermissionError("Approval denied"), ValueError("Invalid request"),
                    None, good[:3], (existing, *good[1:]), (*good[:2], 301, None), (*good[:3], self.REGION.digest)):
            with self.subTest(bad=bad), patch.object(self.auth, "_native_host") as faulty:
                faulty.approve.side_effect = [bad]
                with self.assertRaises((PermissionError, ValueError)) as refused:
                    self.auth.approve(self.owner, **dict(EXAMPLE, request_key="second"))
                self.assertNotIn("sensitive-error", str(refused.exception))
                # A retry of the live approval is refused too: Rust must confirm the same handle.
                faulty.approve.side_effect = [good if type(bad) is tuple else bad]
                with self.assertRaises((PermissionError, ValueError)):
                    self.auth.approve(self.owner, **EXAMPLE)
            self.assertTrue(self.auth._assignments == {existing: held}, "a refused approval left an assignment")
            self.assertEqual(len(self.auth.events), 1)
        self.assertIs(self.auth._native_host, native)
        self.assertTrue(existing == self.auth.approve(self.owner, **EXAMPLE), "retry changed handle")

    def test_the_compiled_host_refuses_a_redefined_or_removed_version(self):
        host = _ephemeral_authorization.Host(self.permissions)
        host.define([("region@1", self.REGION.digest)])
        host.define([])
        request = astuple(Request(**dict(EXAMPLE, capability="region@1")))
        with self.assertRaises(ValueError):
            host.approve(self.owner, None, request, 0)
        with self.assertRaises(ValueError):
            host.define([("region@1", "sha256:" + "0" * 64)])
        # The authority registers with Rust before it changes its own registry.
        with patch.object(self.auth, "_native_host") as faulty:
            faulty.define.side_effect = ValueError("Capability definitions are immutable")
            with self.assertRaises(ValueError):
                self.auth.capabilities = ()
        self.assertEqual(self.auth.capabilities, (self.REGION,))


class ReferenceCoverageTests(unittest.TestCase):
    """PFL-177: a case defined on the Python class alone never reaches the binding, and a green run hides it."""

    def test_native_classes_collect_every_local_reference_case(self):
        # A fresh loader: -k filters the default one, which would compare two empty lists.
        names = unittest.TestLoader().getTestCaseNames
        for reference, native in (
            (test_authorization.AuthorizationTests, RustAuthorizationTests),
            (test_broken_sdk.PythonBrokenSDKTests, RustBrokenSDKTests),
        ):
            with self.subTest(native=native.__name__):
                self.assertEqual(sorted(set(names(reference)) - set(names(native))), [])
