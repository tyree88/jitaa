"""Opt-in protected reads. A missing native extension must fail this suite."""

import json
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

    def test_a_clock_that_steps_back_cannot_revive_an_expired_assignment(self):
        with self.trace_native() as trace:
            super().test_a_clock_that_steps_back_cannot_revive_an_expired_assignment()
        # Status already committed expiry. Neither read may request a second transition.
        self.assertEqual(
            [(args[0], args[-1][3], result) for args, result in trace],
            [("invoke", "expired", ("expired", False))] * 2,
        )
        self.assertEqual(len(self.lab.calls), 0)

    def test_failed_decision_never_retries_or_discloses(self):
        handle = self.approval()
        evaluate = self.auth._native_evaluate
        for phase in ("invoke", "release"):
            for bad in (
                RuntimeError("sensitive-error"), None, "approved", ("approved", 0),
                ("approved", True), ("expired", True), ("sensitive-error", False),
                ("cancelled", False), ("completed", False), ("expired", False),
                ("surrendered", False), ("revoked", False), ("suspended", False),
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

    def raw(self, host, handle, act, now):
        try:
            if act in ("restrict", "suspend"):
                getattr(host, act)(*self.STEWARD, now)
            elif act == "lift":
                host.lift(*self.STEWARD)
            else:
                host.act(self.a if act in ("surrender", "status") else self.owner, handle, act, now)
        except (PermissionError, ValueError):
            return

    def test_the_compiled_host_alone_moves_state_like_python(self):
        # The Python authority and the compiled host never see each other. Only the calls are shared.
        choose, seen = random.Random(127), set()
        for round_ in range(400):
            self.lab.now, python = 0, self.authority("python")
            host = _ephemeral_authorization.Host(self.permissions)
            host.govern({self.STEWARD})
            pairs = []
            for step in range(14):
                now = self.lab.now = choose.choice((0, 5, 9, 10, 11, float("nan"), float("inf")))
                act = choose.choice((*self.ENDINGS, "resume", "resume", "lift", "approve", "approve"))
                if act == "approve":
                    fields = dict(EXAMPLE, resource=choose.choice(("alpha", "beta")), duration=10, request_key=f"k{step}")
                    answers = []
                    for ask in (lambda: python.approve(self.owner, **fields),
                                lambda: host.approve(self.owner, None, astuple(Request(**fields)), now)[0]):
                        try:
                            answers.append(ask())
                        except (PermissionError, ValueError) as error:
                            answers.append(type(error))
                    if type(answers[0]) is str and type(answers[1]) is str:
                        pairs.append(answers)
                    else:
                        self.assertEqual(*answers)
                elif pairs or act in ("restrict", "suspend", "lift"):
                    ours, theirs = choose.choice(pairs) if pairs else (None, None)
                    if act == "lift" and now not in (0, 5, 9, 10, 11):
                        continue  # Python refuses an undated lift. The host calls Rust only after the record.
                    self.act(python, ours, act)
                    self.raw(host, theirs, act, now)
                for ours, theirs in pairs:
                    state = python._assignments[ours].state
                    self.assertEqual(host.state(theirs), state, (round_, step, act, now))
                    seen.add((act, state))
        self.assertGreater(len(seen), 40)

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
                    host.act(actor, handle, act, 0)
        for call in ("restrict", "suspend"):
            for steward in (("owner", "organization", "alpha"), ("organization", "owner", "alpha"),
                            ("organization", "organization", "beta")):
                with self.assertRaises(PermissionError):
                    getattr(host, call)(*steward, 0)
        with self.assertRaises(PermissionError):
            host.lift("organization", "organization", "beta")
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
                auth._native_host.act(self.owner, handle, "cancelled", 0)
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
                    for call in ("act", "restrict", "suspend", "state"):
                        getattr(faulty, call).side_effect = RuntimeError("sensitive-error")
                    self.assertEqual(self.act(auth, handle, act), act != "resume")
                self.assertNotEqual(auth._assignments[handle].state, "active")
                with self.assertRaises(PermissionError):
                    auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke")
                self.assertNotIn("sensitive-error", json.dumps(auth.events))
                if act == "resume":
                    auth.resume(self.owner, handle)
                    auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke")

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
            self.auth._native_host.lift(*self.STEWARD)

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
