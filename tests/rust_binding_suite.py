"""Opt-in protected reads. A missing native extension must fail this suite."""

import json
import logging
import random
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import astuple
from inspect import isbuiltin
from itertools import product
from threading import Barrier
from time import sleep
from unittest.mock import Mock, patch

import _ephemeral_authorization
import test_authorization
import test_broken_sdk
from authorization import Authority, Capability, MetadataTool, Request, binding
from rust_commission_suite import RustCommissionTests  # noqa: F401 (collected here)
from rust_requests_suite import RustRequestTests  # noqa: F401 (collected here)
from scenario import Scenario
from test_authorization import AuthorizationCases, EXAMPLE, LocalWorkerCases, MemoryClockCases
from test_broken_sdk import BrokenSDKCases


def decide(host, actor, handle, act, now=0):
    """One owner's or worker's act on a compiled host."""
    if act in ("surrender", "status"):
        return getattr(host, act)(actor, handle, "s", now)
    return host.resume(actor, handle, now) if act == "resume" else host.close(actor, handle, act, now)


class Log(list):
    """A log that can refuse records."""

    refuses = False

    def append(self, event):
        if self.refuses:
            raise OSError("private-audit-detail")
        super().append(event)


class HostTrace:
    """Pass every call through to the compiled host. Keep what it was asked to decide and what it answered."""

    def __init__(self, native, answer=None):
        self.native, self.approvals, self.uses, self.asked = native, [], [], []
        if answer:
            self.authorize = answer

    def __getattr__(self, call):
        return getattr(self.native, call)

    def approve(self, *args):
        receipt = self.native.approve(*args)
        self.approvals.append((args, receipt))
        return receipt

    def authorize(self, *args):
        phase, worker, handle, *_ = args
        before = self.native.state(handle)
        answer = self.native.authorize(*args)
        self.asked.append(args)
        self.uses.append((phase, worker, before, answer))
        return answer


class NativeTrace:
    @contextmanager
    def trace_native(self, answer=None):
        native = self.auth._native_host
        self.assertIs(type(native), _ephemeral_authorization.Host)
        self.assertTrue(isbuiltin(native.authorize))
        with patch.object(self.auth, "_native_host", HostTrace(native, answer)) as trace:
            yield trace


class RustBrokenSDKTests(NativeTrace, BrokenSDKCases, unittest.TestCase):
    engine = "rust"

    def test_cancelled_read_withholds_canary_from_broken_sdk(self):
        with self.trace_native() as trace:
            super().test_cancelled_read_withholds_canary_from_broken_sdk()
        self.assertEqual(trace.uses, [
            ("invoke", self.a, "active", "approved"), ("release", self.a, "cancelled", "cancelled"),
            ("invoke", self.b, "active", "approved"), ("release", self.b, "active", "approved")])


class RustAuthorizationTests(NativeTrace, LocalWorkerCases, MemoryClockCases, AuthorizationCases, unittest.TestCase):
    def open_authority(self):
        return Authority(self.permissions, self.lab.clock, engine="rust")

    def test_cancellation_during_read_withholds_result(self):
        with self.trace_native() as trace:
            super().test_cancellation_during_read_withholds_result()
        self.assertEqual([(phase, *rest) for phase, _, *rest in trace.uses],
                         [("invoke", "active", "approved"), ("release", "cancelled", "cancelled")])

    def test_a_cancelled_provider_keeps_the_channel_in_step(self):
        with self.trace_native() as trace:
            super().test_a_cancelled_provider_keeps_the_channel_in_step()
        # The provider gave up, not the owner: no release is decided, and the assignment stays active.
        self.assertEqual([(phase, *rest) for phase, _, *rest in trace.uses],
                         [("invoke", "active", "approved")] * 2 + [("release", "active", "approved")])

    def test_surrender_during_read_withholds_result(self):
        with self.trace_native() as trace:
            super().test_surrender_during_read_withholds_result()
        self.assertEqual([(phase, *rest) for phase, _, *rest in trace.uses],
                         [("invoke", "active", "approved"), ("release", "surrendered", "surrendered"),
                          ("invoke", "active", "approved"), ("release", "active", "approved")])

    def test_rust_decides_both_phases_from_the_request_alone(self):
        handle = self.approval(request_key="sensitive-input")

        def provider(resource, request_id):
            self.lab.now = 1
            return self.lab.metadata(resource, request_id)

        self.tool.provider = provider
        with self.trace_native() as trace:
            self.assertEqual(self.read(handle), {"region": "east"})
        # No worker, resource, state or deadline of the assignment: Rust has its own.
        request_id = self.lab.calls[0][1]
        self.assertTrue(trace.asked == [
            (phase, self.a, handle, "metadata.read", "alpha", request_id, None, now)
            for phase, now in (("invoke", 0), ("release", 1))], "Rust was told more or less than the request")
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
        self.assertEqual([(before, answer) for *_, before, answer in trace.uses], [
            ("active", "approved"), ("active", "approved"), ("active", "wrong_worker"),
            ("active", "expired"), ("expired", "expired"),
        ])
        self.assertEqual(rust[0], [
            ({"region": "east"}, 1), ("Access denied", 1),
            ("Access denied", 1), ("Access denied", 1),
        ])

    def test_a_clock_that_steps_back_cannot_revive_an_expired_assignment(self):
        with self.trace_native() as trace:
            super().test_a_clock_that_steps_back_cannot_revive_an_expired_assignment()
        # Status already committed expiry. Neither read may request a second transition.
        self.assertEqual([(phase, *rest) for phase, _, *rest in trace.uses], [("invoke", "expired", "expired")] * 2)
        self.assertEqual(len(self.lab.calls), 0)

    def test_failed_decision_never_retries_or_discloses(self):
        handle = self.approval()
        decide = self.auth._native_host.authorize
        for phase in ("invoke", "release"):
            for bad in (
                RuntimeError("sensitive-error"), None, True, ("approved", False), "Approved", "sensitive-error",
                "unknown_assignment", "expired", "cancelled", "suspended", "budget_exhausted",
            ):
                with self.subTest(phase=phase, bad=bad):
                    asked = []

                    def faulty(current, *facts):
                        asked.append(current)
                        if current != phase:
                            return decide(current, *facts)
                        if isinstance(bad, Exception):
                            raise bad
                        return bad

                    before = len(self.lab.calls)
                    with self.trace_native(faulty):
                        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                            self.read(handle)
                    self.assertEqual(len(self.lab.calls) - before, int(phase == "release"))
                    self.assertEqual(asked, ["invoke"] if phase == "invoke" else ["invoke", "release"])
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
        self.assertEqual(trace.uses, [])

    def test_inconsistent_native_allow_cannot_widen_scope(self):
        handle = self.approval(duration=10)
        with self.trace_native(lambda *_: "approved"):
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
        with self.trace_native(lambda *_: "approved"):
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
        with self.trace_native(lambda *_: "approved"):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                self.read(handle)
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual(self.auth.events[-1]["phase"], "release")
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")

    def test_a_changed_registry_entry_denies_the_pinned_assignment(self):
        # Rust keeps its own registry, so a change behind the setter shows as a disagreement. It still reads nothing.
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1")
        with patch.dict(self.auth._capabilities, {"metadata-region@1": self.BROAD}):
            self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")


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
        rust = _ephemeral_authorization.Host(self.permissions, None)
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
                         [(self.owner, "discovery", request, now, False) for now in (2, None)])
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
        host = _ephemeral_authorization.Host(self.permissions, None)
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


class RustLifecycleTests(unittest.TestCase):
    """#127, part 1: Rust keeps each assignment's state, the restrictions and who may impose them."""

    ENDINGS = ("cancelled", "completed", "surrender", "restrict", "suspend", "status")
    STEWARD = ("organization", "organization", "alpha")

    def setUp(self):
        self.lab = Scenario()
        self.owner, (self.a, self.b) = self.lab.owner, self.lab.workers
        self.permissions = {(self.owner, w, r) for w in (self.a, self.b) for r in ("alpha", "beta")}
        self.auth = self.authority("rust")

    def authority(self, engine):
        return Authority(self.permissions, self.lab.clock, engine=engine, stewards=(self.STEWARD,))

    def act(self, auth, handle, act):
        """One public call on an authority, by whoever may make it. False when it is refused."""
        try:
            if act in ("cancelled", "completed"):
                auth.close(self.owner, handle, act)
            elif act in ("surrender", "status"):
                getattr(auth, act)(self.a, handle, "request")
            elif act == "resume":
                auth.resume(self.owner, handle)
            else:
                getattr(auth, act)(*self.STEWARD)
        except (PermissionError, ValueError):
            return False
        return True

    def test_the_first_of_any_two_endings_stays(self):
        final = {"surrender": "surrendered", "restrict": "revoked", "suspend": "suspended", "status": "active"}
        for first, second in product(self.ENDINGS, repeat=2):
            with self.subTest(first=first, second=second):
                auth = self.authority("rust")
                handle = auth.approve(self.owner, **EXAMPLE)
                peer = auth.approve(self.owner, **dict(EXAMPLE, worker=self.b, recipient=self.b, resource="beta",
                                                       request_key="peer"))
                self.act(auth, handle, first)
                self.act(auth, handle, second)
                one, two = final.get(first, first), final.get(second, second)
                expected = one if one not in ("active", "suspended") else two if two != "active" else one
                self.assertEqual((auth._native_host.state(handle), auth._assignments[handle].state), (expected,) * 2)
                self.assertEqual(auth._native_host.state(peer), "active")

    def test_racing_endings_agree_on_one_terminal_state(self):
        endings = [ending for ending in self.ENDINGS if ending not in ("suspend", "status")]
        for _ in range(40):
            auth = self.authority("rust")
            handle, start = auth.approve(self.owner, **EXAMPLE), Barrier(len(endings))

            def end(ending):
                start.wait()
                self.act(auth, handle, ending)
                return auth._native_host.state(handle)

            with ThreadPoolExecutor(len(endings)) as pool:
                states = set(pool.map(end, endings))
            self.assertEqual(states, {auth._assignments[handle].state})
            self.assertNotIn("active", states)

    def test_only_the_named_caller_moves_an_assignment(self):
        host = self.auth._native_host
        handle = self.auth.approve(self.owner, **EXAMPLE)
        for actor, act in product((self.b, "backup", self.owner, self.a),
                                  ("cancelled", "completed", "surrender", "status", "resume", "suspended", "revoked", "")):
            allowed = self.a if act in ("surrender", "status") else self.owner
            if actor != allowed or act in ("suspended", "revoked", ""):
                with self.subTest(actor=actor, act=act), self.assertRaises((PermissionError, ValueError)):
                    decide(host, actor, handle, act)
        for call in ("restrict", "suspend"):
            for steward in (("owner", "organization", "alpha"), ("organization", "owner", "alpha"),
                            ("organization", "organization", "beta")):
                with self.assertRaises(PermissionError):
                    getattr(host, call)(*steward, 0)
        with self.assertRaises(PermissionError):
            host.lift("organization", "organization", "beta", 0)
        self.assertEqual(host.state(handle), "active")
        self.assertIsNone(host.state("unknown"))

    def test_a_restart_forgets_every_handle_and_a_fresh_approval_works(self):
        handle = self.auth.approve(self.owner, **EXAMPLE)
        restarted = self.authority("rust")
        self.assertIsNone(restarted._native_host.state(handle))
        with self.assertRaises(PermissionError):
            restarted.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke")
        with self.assertRaises(PermissionError):
            restarted.close(self.owner, handle, "cancelled")
        fresh = restarted.approve(self.owner, **EXAMPLE)
        restarted.authorize(self.a, fresh, "metadata.read", "alpha", "r", "invoke")

    def test_a_state_that_differs_from_rust_denies_every_use(self):
        for action, phase in product(("metadata.read", "metadata.write"), ("invoke", "release", "launch", "bind")):
            with self.subTest(action=action, phase=phase):
                auth = self.authority("rust")
                handle = auth.approve(self.owner, **dict(EXAMPLE, action=action))
                decide(auth._native_host, self.owner, handle, "cancelled")
                with self.assertRaises(PermissionError):
                    auth.authorize(self.a, handle, action, "alpha", "r", phase)
                self.assertEqual(auth.events[-1]["reason"], "authority_unavailable")
                with self.assertRaises(PermissionError):
                    auth.status(self.a, handle, "r")

    def test_an_ending_holds_and_nothing_resumes_while_rust_fails(self):
        for act in (*self.ENDINGS[:5], "resume"):
            with self.subTest(act=act):
                auth = self.authority("rust")
                handle = auth.approve(self.owner, **EXAMPLE)
                if act == "resume":
                    auth.suspend(*self.STEWARD)
                    auth.lift(*self.STEWARD)
                with patch.object(auth, "_native_host") as faulty:
                    for call in ("close", "surrender", "resume", "restrict", "suspend", "state"):
                        getattr(faulty, call).side_effect = RuntimeError("sensitive-error")
                    self.assertEqual(self.act(auth, handle, act), act != "resume")
                self.assertNotEqual(auth._assignments[handle].state, "active")
                with self.assertRaises(PermissionError):
                    auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke")
                self.assertNotIn("sensitive-error", json.dumps(auth.events))
                if act == "resume":
                    auth.resume(self.owner, handle)
                    auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke")

    def test_a_rust_fault_at_the_deadline_cannot_revive_a_read(self):
        # The refused use must still commit the expiry, or a clock that steps back opens the read again (PFL-183).
        for phase in ("invoke", "release"):
            with self.subTest(phase=phase):
                self.lab.now, auth = 0, self.authority("rust")
                handle = auth.approve(self.owner, **EXAMPLE)
                self.lab.now = EXAMPLE["duration"]
                with patch.object(auth, "_native_host", Mock(spec=[])), self.assertRaises(PermissionError):
                    auth.authorize(self.a, handle, "metadata.read", "alpha", "r", phase)
                self.assertEqual(auth.events[-1]["reason"], "authority_unavailable")
                self.lab.now = 0
                for later in ("invoke", "release"):
                    with self.assertRaises(PermissionError):
                        auth.authorize(self.a, handle, "metadata.read", "alpha", "s", later)

    def test_a_resumption_or_lift_the_log_refuses_changes_nothing_in_rust(self):
        handle = self.auth.approve(self.owner, **EXAMPLE)
        self.auth.suspend(*self.STEWARD)
        refusing = patch.object(self.auth, "events", Mock(append=Mock(side_effect=OSError)))
        with refusing, self.assertLogs("authorization", "ERROR"), self.assertRaises(PermissionError):
            self.auth.lift(*self.STEWARD)
        with self.assertRaises(PermissionError):
            self.auth._native_host.approve(self.owner, None, astuple(Request(**dict(EXAMPLE, request_key="new"))), 0)
        self.auth.lift(*self.STEWARD)
        with refusing, self.assertLogs("authorization", "ERROR"), self.assertRaises(PermissionError):
            self.auth.resume(self.owner, handle)
        self.assertEqual(self.auth._native_host.state(handle), "suspended")
        self.auth.resume(self.owner, handle)
        self.assertEqual(self.auth._native_host.state(handle), "active")

    def test_a_log_that_restricts_again_during_a_lift_keeps_the_restriction(self):
        test = self

        class Log(list):
            def append(self, event):
                super().append(event)
                if event["phase"] == "lift":
                    test.auth.restrict(*test.STEWARD)

        self.auth.restrict(*self.STEWARD)
        self.auth.events = Log()
        self.auth.lift(*self.STEWARD)
        self.assertTrue(self.auth._restrictions)
        with self.assertRaises(PermissionError):
            self.auth._native_host.approve(self.owner, None, astuple(Request(**EXAMPLE)), 0)

    def test_a_steward_removed_while_the_call_waits_changes_nothing(self):
        # The wait for a write releases the lock, so policy is checked again after it.
        for call in ("restrict", "suspend"):
            with self.subTest(call=call), ThreadPoolExecutor(1) as pool:
                auth = self.authority("rust")
                read = auth.approve(self.owner, **EXAMPLE)
                write = auth.approve(self.owner, **dict(EXAMPLE, action="metadata.write", request_key="write"))
                for phase in ("invoke", "release"):
                    auth.authorize(self.a, write, "metadata.write", "alpha", "w", phase)
                waiting = pool.submit(getattr(auth, call), *self.STEWARD)
                while not auth._commits_done._waiters:
                    sleep(0.001)
                auth.stewards = ()
                self.assertTrue(auth.committed("w"))
                with self.assertRaises(PermissionError):
                    waiting.result(5)
                self.assertEqual((auth._native_host.state(read), auth._assignments[read].state), ("active",) * 2)
                self.assertFalse(auth._restrictions)
                auth.authorize(self.a, read, "metadata.read", "alpha", "r", "invoke")

    def test_steward_policy_changes_one_at_a_time(self):
        with ThreadPoolExecutor(1) as pool:
            with self.auth._lock:
                change = pool.submit(setattr, self.auth, "stewards", ())
                with self.assertRaises(TimeoutError):
                    change.result(0.1)
                self.auth.restrict(*self.STEWARD)
            change.result(5)
        with self.assertRaises(PermissionError):
            self.auth._native_host.lift(*self.STEWARD, 0)

    def test_every_path_that_finds_an_expiry_ends_it_in_rust(self):
        def reserve(auth, handle):
            auth.approve(self.owner, **dict(EXAMPLE, reads=1, request_key="next"))

        for name, find in {
            "invoke": lambda auth, handle: auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke"),
            "bind": lambda auth, handle: auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "bind"),
            "status": lambda auth, handle: auth.status(self.a, handle, "r"),
            "surrender": lambda auth, handle: auth.surrender(self.a, handle, "r"),
            "close": lambda auth, handle: auth.close(self.owner, handle, "cancelled"),
            "restrict": lambda auth, handle: auth.restrict(*self.STEWARD),
            "pool": reserve,
        }.items():
            with self.subTest(name=name):
                self.lab.now, auth = 0, self.authority("rust")
                auth.organization_reads = 5
                handle = auth.approve(self.owner, **dict(EXAMPLE, reads=1))
                self.lab.now = EXAMPLE["duration"]
                try:
                    find(auth, handle)
                except PermissionError:
                    pass
                self.assertEqual((auth._native_host.state(handle), auth._assignments[handle].state), ("expired",) * 2)


class RustUseTests(unittest.TestCase):
    """#127 and #128: Rust decides, counts and records every read from its own state. No Python check stands behind
    these answers."""

    REGION = Capability("region", 1, ("region",))
    GOOD = binding("good", {})
    STEWARD = ("organization", "organization", "alpha")
    TIMES = (0, 1, 5, 9, 10, 11, float("nan"), float("inf"), None)

    def setUp(self):
        self.lab = Scenario()
        self.owner, (self.a, self.b) = self.lab.owner, self.lab.workers
        self.owners = (self.owner, "backup")
        self.permissions = {(o, w, r) for o in self.owners for w in (self.a, self.b) for r in ("alpha", "beta")}

    def pair(self):
        """A Python authority and a bare compiled host under the same policy, each with a log. Neither sees the other."""
        python = Authority(self.permissions, self.lab.clock, stewards=(self.STEWARD,), capabilities=(self.REGION,),
                           adapters={self.GOOD: {self.REGION.digest}})
        python.events, records = Log(), Log()
        rust = _ephemeral_authorization.Host(self.permissions, records.append)
        rust.govern({self.STEWARD})
        rust.define([(self.REGION.reference, self.REGION.digest)])
        rust.adapt({(self.GOOD, self.REGION.digest)})
        return python, rust, records

    @staticmethod
    def told(log, ids):
        """The records since the last call. Only random IDs are replaced, each by the order it first appeared in."""
        events = [dict(event, assignment=event["assignment"] and ids.setdefault(event["assignment"], len(ids)),
                       request_id=event["request_id"] if (event["request_id"] or "").startswith("call") else None)
                  for event in log]
        log.clear()
        return events

    def step(self, pick, python, rust, pairs, calls):
        """One random call, made to both. Returns what it was and the two answers."""
        now, owner, resource = self.lab.now, pick(self.owners), pick(("alpha", "alpha", "beta"))
        policy = {
            "recovery": ({"alpha": "review"}, {"alpha": "retry"}),
            "narrower": ({"alpha": "require"}, {"alpha": "recommend"}, {}),
            "adapters": ({self.GOOD: {self.REGION.digest}}, {self.GOOD: {self.REGION.digest}}, {}),
            "capabilities": ((self.REGION,), (self.REGION,), ()),
            "organization_reads": (None, 2, 4),
            "owner_reads": ({}, {self.owner: 2}),
        }
        act = pick((*("invoke",) * 12, *("release",) * 9, *("approve",) * 8, *("fail",) * 6, "review", "review",
                    "settle", "suspend", "suspend", *("lift",) * 4, *("resume",) * 6, "restrict", "cancelled", "completed",
                    "surrender", "status", "status", *policy))
        ours, theirs = pick(pairs[-3:]) if pairs else ("unknown", "unknown")  # Mostly live ones.
        held = python._assignments.get(ours)
        if held and act != "approve":
            owner = pick((held.owner,) * 7 + (owner,))
        # The host never reuses a request ID. A release or failure names a recent one, or one never used.
        used = pick((*calls[-3:], "call"))
        if act == "approve":
            worker = pick((self.a, self.a, self.b))
            request = Request(worker, pick(("metadata.read",) * 6 + ("metadata.write",)), resource, worker, 10,
                              f"k{pick(range(12))}", pick((None, 1, 2, 3)), pick((None, None, "region@1")))
            requester, preapproved = pick(((None, False), (worker, True)))
            both = (lambda: python.approve(owner, requester=requester, preapproved=preapproved, **vars(request)),
                    lambda: rust.approve(owner, requester, astuple(request), now, preapproved)[0])
        elif act in ("invoke", "release"):
            # Most calls are right, so the later rules decide them too.
            worker = pick((held.request.worker if held else self.a,) * 9 + (self.a, self.b, None))
            resource = pick((held.request.resource if held else resource,) * 9 + ("alpha", "beta", "raw message"))
            action = pick(("metadata.read",) * 11 + ("metadata.write",))
            adapter = pick((self.GOOD,) * 6 + ("other", None))
            if held and held.request.action == "metadata.write":
                action = "metadata.read"  # Rust refuses every write until #129. A write approval never reads.
            if act == "invoke":
                calls.append(f"call-{len(calls)}")
                used = calls[-1]
            both = (lambda: python.authorize(worker, ours, action, resource, used, act, adapter) and None,
                    lambda: self.allowed(rust.authorize(act, worker, theirs, action, resource, used, adapter, now)))
        elif act == "fail":
            both = lambda: python.fail(ours, used), lambda: rust.fail(theirs, used, now)
        elif act in policy:
            value = pick(policy[act])
            both = lambda: setattr(python, act, value), {
                "recovery": lambda: rust.require_review({r for r, mode in value.items() if mode == "review"}),
                "narrower": lambda: rust.require_narrower({r for r, mode in value.items() if mode == "require"}),
                "adapters": lambda: rust.adapt({(name, digest) for name in value for digest in value[name]}),
                "capabilities": lambda: rust.define([(c.reference, c.digest) for c in value]),
                "organization_reads": lambda: rust.pool(value, python.owner_reads),
                "owner_reads": lambda: rust.pool(python.organization_reads, value),
            }[act]
        elif act in ("settle", "review"):
            both = (lambda: getattr(python, act)(owner, resource if act == "settle" else ours),
                    lambda: getattr(rust, act)(owner, resource if act == "settle" else theirs, now))
        elif act in ("restrict", "suspend", "lift"):
            steward = pick((self.STEWARD,) * 9 + (("stranger", *self.STEWARD[1:]), (*self.STEWARD[:2], "raw message")))
            both = lambda: getattr(python, act)(*steward), lambda: getattr(rust, act)(*steward, now)
        else:
            by = pick((self.a, self.b)) if act in ("surrender", "status") else owner
            both = {
                "surrender": lambda: python.surrender(by, ours, "call"),
                "status": lambda: python.status(by, ours, "call")["active"],
                "resume": lambda: python.resume(by, ours),
            }.get(act, lambda: python.close(by, ours, act)), {
                "surrender": lambda: rust.surrender(by, theirs, "call", now) and None,
                "status": lambda: rust.status(by, theirs, "call", now) == "active",
                "resume": lambda: self.allowed(rust.resume(by, theirs, now)),
            }.get(act, lambda: rust.close(by, theirs, act, now))
        answers = []
        for call in both:
            try:
                answers.append(call())
            except (PermissionError, ValueError) as error:
                # Only an approval tells its owner why. Elsewhere the two hosts name an unusable time differently.
                answers.append(ValueError if act == "approve" and isinstance(error, ValueError) else PermissionError)
            except RuntimeError as error:
                self.assertRegex(str(error), "^Access ended, but its record is not written yet$")
                answers.append(RuntimeError)
        return act, answers

    @staticmethod
    def allowed(answer):
        if answer not in ("approved", "active"):
            raise PermissionError

    def test_the_compiled_host_alone_decides_and_records_like_python(self):
        choose, seen, states, lost = random.Random(127), set(), set(), set()
        logging.disable(logging.ERROR)  # Python reports each refused record to the operator.
        self.addCleanup(logging.disable, logging.NOTSET)
        for round_ in range(8000):
            self.lab.now, pairs, calls, ids = 0, [], [], ({}, {})
            python, rust, records = self.pair()
            logs = python.events, records
            for step in range(30):
                self.lab.now = choose.choice(self.TIMES[:3] * 12 + self.TIMES)
                for log in logs:
                    log.refuses = False
                python.events.refuses = records.refuses = refuses = not choose.randrange(12)
                act, answers = self.step(choose.choice, python, rust, pairs, calls)
                where = (round_, step, act, self.lab.now, refuses)
                if act == "approve" and all(type(answer) is str for answer in answers):
                    if answers not in pairs:  # A retry returns the same handle on both sides.
                        self.assertFalse({handle for pair in pairs for handle in pair} & set(answers))
                        self.assertFalse(refuses, "an approval without its record")
                        pairs.append(answers)
                    answers = ["approved"] * 2
                self.assertEqual(*answers, where)
                owed = len(python._owed)
                events, others = map(self.told, logs, ids)
                self.assertEqual(events, others, where)
                self.assertFalse(refuses and events)
                if refuses:
                    lost.add((act, answers[0], owed > 0))
                seen |= {(event["phase"], event["reason"]) for event in events}
                seen |= {(event["phase"], "untimed") for event in events if event["time"] is None}
                for ours, theirs in pairs:
                    self.assertEqual(rust.state(theirs), python._assignments[ours].state, where)
                    states.add((act, rust.state(theirs)))
        # Guard against a run that never reaches a rule.
        use = ("approved", "untimed", "unknown_assignment", "outside_assignment", "invalid_time", "clock_unavailable",
               "expired", "suspended", "revoked", "cancelled", "completed", "surrendered", "capability_unverified",
               "adapter_unapproved", "narrower_required")
        own = ("approved", "untimed", "unknown_assignment", "wrong_worker", "invalid_time", "clock_unavailable",
               "expired", "revoked", "cancelled", "completed", "surrendered")
        self.assertLessEqual({(phase, reason) for phase, reasons in {
            "approve": ("approved",),
            "invoke": (*use, "wrong_worker", "review_required", "budget_exhausted"),
            "release": (*use, "wrong_recipient"),
            "failed": ("review_required", "retry_permitted", "untimed"),
            "review": ("approved", "nothing_to_review", "untimed"),
            "settle": ("approved", "untimed"),
            "surrender": own,
            "status": (*own, "suspended"),
            "resume": ("approved", "not_resumable", "invalid_time", "restricted", "expired"),
            **dict.fromkeys(("restrict", "suspend", "lift"), ("approved", "not_steward", "invalid_time")),
            **dict.fromkeys(("cancelled", "completed", "expired", "revoked", "suspended"), ("approved",)),
        }.items() for reason in reasons}, seen)
        # What a refused record does: nothing is granted, and an ending is not confirmed.
        self.assertLessEqual({(act, PermissionError, False) for act in (
            "approve", "invoke", "release", "review", "settle", "lift", "resume", "status")}, lost)
        self.assertLessEqual({(act, RuntimeError, True) for act in ("cancelled", "completed", "restrict", "suspend")}, lost)
        self.assertGreater(len(states), 60)

    def test_an_interrupt_in_the_log_reaches_the_caller_after_the_ending(self):
        written = []

        def log(event):
            if interrupts:
                raise KeyboardInterrupt
            written.append(event)

        host = _ephemeral_authorization.Host(self.permissions, log)
        host.govern({self.STEWARD})
        request = lambda key: astuple(Request(**dict(EXAMPLE, request_key=key)))
        interrupts = True
        with self.assertRaises(KeyboardInterrupt):
            host.approve(self.owner, None, request("one"), 0)
        interrupts = False
        with self.assertRaises(ValueError):  # Without a reading, the host can only repeat an approval it holds.
            host.approve(self.owner, None, request("one"), None)
        handles = [host.approve(self.owner, None, request(key), 0)[0] for key in ("one", "two")]
        interrupts = True
        with self.assertRaises(KeyboardInterrupt):
            host.restrict(*self.STEWARD, 0)
        self.assertEqual([host.state(handle) for handle in handles], ["revoked"] * 2)
        with self.assertRaises(KeyboardInterrupt):
            host.close(self.owner, handles[0], "cancelled", 0)
        interrupts = False
        self.assertEqual(host.close(self.owner, handles[0], "cancelled", 0), "revoked")
        self.assertEqual([event["phase"] for event in written], ["approve"] * 2 + ["restrict"] + ["revoked"] * 2)

    def test_a_log_that_calls_the_deciding_host_back_is_refused(self):
        # The host is deciding, so it cannot answer. The log fails and nothing is granted.
        def log(event):
            host.state("unknown")

        host = _ephemeral_authorization.Host(self.permissions, log)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            host.approve(self.owner, None, astuple(Request(**EXAMPLE)), 0)

    def test_every_provider_call_and_released_result_has_its_record(self):
        # Reconcile the redacted records with what the provider saw and what the worker got.
        records, calls = Log(), []
        host = _ephemeral_authorization.Host(self.permissions, records.append)
        handles = {key: host.approve(self.owner, None, astuple(Request(**dict(EXAMPLE, request_key=key))), 0)[0]
                   for key in ("private-one", "private-two")}
        released = []

        def read(key, request_id, during=lambda: None):
            use = self.a, handles[key], "metadata.read", "alpha", request_id, None, 0
            if host.authorize("invoke", *use) == "approved":
                calls.append(request_id)
                result = self.lab.metadata("alpha", request_id)
                during()
                if host.authorize("release", *use) == "approved":
                    released.append((request_id, result))

        read("private-one", "r1")
        read("private-one", "r2", lambda: host.close(self.owner, handles["private-one"], "cancelled", 0))
        read("private-one", "r3")
        read("private-two", "r4")
        allowed = lambda phase: [e["request_id"] for e in records if (e["phase"], e["decision"]) == (phase, "allow")]
        self.assertEqual(allowed("invoke"), calls)
        self.assertEqual([request_id for _, request_id in self.lab.calls], calls)
        self.assertEqual((calls, allowed("release")), (["r1", "r2", "r4"], ["r1", "r4"]))
        self.assertEqual([request_id for request_id, _ in released], ["r1", "r4"])
        self.assertEqual([(e["request_id"], e["phase"], e["reason"]) for e in records if e["decision"] == "deny"],
                         [("r2", "release", "cancelled"), ("r3", "invoke", "cancelled")])
        self.assertEqual({e["assignment"] for e in records if e["request_id"] in ("r1", "r2", "r3")},
                         {records[0]["assignment"]})
        text = json.dumps(records)
        for secret in (*handles, *handles.values(), *(str(value) for _, result in released for value in result.values())):
            self.assertNotIn(secret, text)

    def test_two_requests_for_the_last_pool_reads_admit_one(self):
        for _ in range(40):
            rust, start = _ephemeral_authorization.Host(self.permissions, None), Barrier(2)
            rust.pool(3, {})

            def ask(key):
                start.wait()
                try:
                    return rust.approve(self.owner, None, astuple(Request(**dict(EXAMPLE, reads=2, request_key=key))), 0)
                except PermissionError:
                    return None

            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(map(bool, pool.map(ask, ("one", "two")))), [False, True])

    def test_a_policy_rust_refuses_changes_neither(self):
        auth = Authority(self.permissions, self.lab.clock, engine="rust")
        handle = auth.approve(self.owner, **dict(EXAMPLE, reads=1))
        for name, value in {"organization_reads": 0, "owner_reads": {self.owner: 0}, "recovery": {"alpha": "review"},
                            "narrower": {"alpha": "require"}, "adapters": {self.GOOD: {self.REGION.digest}}}.items():
            before = getattr(auth, name)
            with self.subTest(name=name), patch.object(auth, "_native_host", Mock(spec=[])):
                with self.assertRaises(AttributeError):
                    setattr(auth, name, value)
                self.assertEqual(getattr(auth, name), before)
        auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke")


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
