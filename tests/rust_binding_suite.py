"""The Rust engine alone. A missing native extension must fail this suite."""

import json
import logging
import random
import re
import signal
import sys
import unittest
from pathlib import Path
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import astuple, replace
from inspect import isbuiltin, isfunction
from itertools import combinations, product
from threading import Barrier, Event, Lock, Thread, current_thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import _jitaa_rust
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from jitaa import authorization
import test_authorization
import test_broken_sdk
import workers
from jitaa._rust_authority import RustAuthority
from _sqlite_approval import _SQLiteApprovals
from jitaa import Authority, Capability, MetadataTool, Request, Unconfirmed, binding
from rust_conversations_suite import *  # Its cases run with this suite. The names below come after, so they win.
from rust_adapter_cases import AdapterMatrixTests  # noqa: F401 (collected here)
from rust_chain_cases import RustChainTests  # noqa: F401 (collected here)
from rust_commission_suite import RustApprovalTests, RustCommissionTests, RustLaunchTests  # noqa: F401 (collected here)
from rust_delegation_cases import RustDelegationTests  # noqa: F401 (collected here)
from rust_disclosure_cases import (  # noqa: F401 (collected here)
    RustCollaborationTests, RustDeclassificationTests, RustDisclosureTests)
from rust_nested_cases import RustNestedTaskTests  # noqa: F401 (collected here)
from rust_publication_suite import RustPublicationTests  # noqa: F401 (collected here)
from rust_kube_cases import RustKubeTests  # noqa: F401 (collected here)
from rust_requests_suite import RustRequestTests  # noqa: F401 (collected here)
from scenario import LocalWorker, Scenario
from test_authorization import AuthorizationCases, EXAMPLE, LocalWorkerCases, MemoryClockCases, RefusingLog
from test_broken_sdk import BrokenSDKCases

READ = dict(action="metadata.read", resource="alpha")


def digest_of(reference, fields):
    """The digest by the rule of `authorization.py`, also for a definition that `Capability` refuses to build."""
    name, version = reference.split("@")
    return Capability.digest.fget(SimpleNamespace(name=name, version=int(version), fields=tuple(fields)))


class Log(list):
    """A log that can refuse records."""

    refuses = False

    def append(self, event):
        if self.refuses:
            raise OSError("private-audit-detail")
        super().append(event)


class Counted:
    """Pass every call through to a compiled object, and count each kind."""

    calls = []  # Of every compiled object that one case opens, so a restart loses none. A case starts it empty.

    def __init__(self, native):
        self.native, self.decided = native, Counter()  # `decided` counts this object alone.

    def __getattr__(self, call):
        method = getattr(self.native, call)

        def counted(*args):
            reached = True
            try:
                return method(*args)
            except TypeError:
                reached = False  # Its arguments never became a call, so the host decided nothing.
                raise
            finally:
                if reached:
                    self.calls.append(call)  # Appending is atomic, so racing threads lose no count.
                    self.decided[call] += 1

        return counted


class Inspected(RustAuthority):
    """What the shared cases look at inside the Python host, read from the compiled one."""

    def __init__(self, *args, **policy):
        self.issued = []
        super().__init__(*args, **policy)
        assert type(self._host) is _jitaa_rust.Host and isbuiltin(self._host.authorize)
        self._host = Counted(self._host)

    def approve(self, *args, **fields):
        handle = super().approve(*args, **fields)
        if handle not in self.issued:
            self.issued.append(handle)
        return handle

    def held(self):
        return {handle: SimpleNamespace(state=self._host.native.state(handle)) for handle in self.issued}

    def pending(self, name):
        return self._host.native.pending()[name]

    _assignments = _requests = _handles = property(held)
    _owed = property(lambda self: [{"phase": phase} for phase in self.pending("owed")])
    _restrictions = property(lambda self: {tuple(entry.split("/")) for entry in self.pending("restrictions")})
    _asking = property(lambda self: set(self.pending("asking")))
    _ending = property(lambda self: set(self.pending("ending")))
    _commits_done = property(lambda self: self)

    def wait_for(self, check, limit):
        end = monotonic() + limit
        while not check() and monotonic() < end:
            sleep(0.001)
        return check()


for name in ("invoked", "committing", "late", "failing", "fences"):
    setattr(Inspected, f"_{name}", property(lambda self, name=name: dict.fromkeys(self.pending(name))))

# What the compiled host is asked to decide. The rest sets policy, reads back, or writes down what its caller decided
# (`refuse`, `fail`, `committed`, `commit_failed`), so a case that reaches only those proves no decision by Rust.
DECISIONS = {"approve", "read", "write", "authorize", "close", "surrender", "status", "resume", "restrict", "suspend",
             "lift", "review", "settle", "discover", "worker_status", "worker_surrender", "worker_discover",
             "request", "escalate", "offer", "decline", "take", "worker_request", "worker_escalate", "worker_take",
             "retire", "allow_delegation", "worker_delegate"}


def python_decided(*_, **__):
    raise AssertionError("Python decided")


# Construction, the one shape check `RustAuthority.approve` calls, and the two wrappers with which a developer's own
# code runs a read: there Python checks the target's shape and calls the proof, and Rust decides both boundaries.
# Every other function that `Authority` defines decides something or is a step of a decision, so one added later is
# off without a change here.
KEPT = {"__new__", "__init__", "_requester", "reading", "bind_read"}


TRIPPED = []  # Each Python function that ran while it was off. A handler can swallow its error, not this entry.


def off(host, kept):
    """Every function that a Python class defines except `kept`. Patched in, each fails the call that reaches it."""
    def tripwire(name):
        def decided(*_, **__):
            TRIPPED.append(f"{host.__name__}.{name}")
            python_decided()

        return decided

    return {name: tripwire(name) for name, value in sorted(vars(host).items()) if name not in kept and (
        isfunction(value) or isinstance(value, (staticmethod, classmethod)))}


def stopped(case, host, kept):
    """The patch that turns the Python functions of `host` off for one case. The case also fails when one ran and a
    broad handler or a compiled call swallowed its error."""
    def untripped():
        ran, TRIPPED[:] = TRIPPED[:], []
        case.assertEqual(ran, [], "a Python function ran while it was off")

    TRIPPED.clear()
    case.addCleanup(untripped)
    return patch.multiple(host, **off(host, kept))


PYTHON_DECISIONS = off(Authority, KEPT)
PYTHON = sorted(PYTHON_DECISIONS)


class RustCases:
    """Shared cases on the compiled host and worker table, with every Python decision disabled.
    A case that Rust never decides fails (PFL-177)."""

    UNDECIDED = frozenset()

    def run(self, result=None):
        Counted.calls.clear()  # Here, not in setUp: some cases call setUp again.
        with stopped(self, Authority, KEPT):
            return super().run(result)

    def bindings(self):
        return Counted(_jitaa_rust.Workers())

    def tearDown(self):
        super().tearDown()
        decided = DECISIONS & set(Counted.calls)
        name = self._testMethodName
        self.assertEqual(bool(decided), name not in self.UNDECIDED, f"{name}: Rust decided {sorted(decided)}")


class RustBrokenSDKTests(RustCases, BrokenSDKCases, unittest.TestCase):
    engine = "rust"
    # Both replace a decision of the Python host, which this engine never asks for.
    NOT_SHARED = {
        # The control: a decision on stale facts allows what the live ones deny.
        "test_control_trusting_cached_allow_discloses_canary":
            ("src/tests.rs: cancellation_between_checks_withholds_release",),
        "test_outage_after_admission_and_stale_retry":
            ("test_a_release_without_its_record_is_withheld_from_the_broken_sdk",
             "test_verifier_unavailable_at_release_withholds_result"),
    }

    def open_authority(self, permissions):
        return Inspected(permissions, self.lab.clock)

    def test_a_release_without_its_record_is_withheld_from_the_broken_sdk(self):
        # This host is the authority. It is out after admission when it cannot record the release.
        once = [True]
        self.auth.events = RefusingLog(self.auth.events,
                                       lambda event: event["phase"] == "release" and once and once.pop())
        with self.assertLogs("jitaa.authorization", "ERROR"):
            raw = self.call()
        for value in self.payloads[self.lab.calls[-1][1]].values():
            self.assertNotIn(value.encode(), raw)
        self.assertEqual(json.loads(raw), {"error": "Access denied"})
        self.assertEqual(len(self.lab.calls), 1)
        self.check_peer()


class RustAuthorizationTests(RustCases, LocalWorkerCases, MemoryClockCases, AuthorizationCases, unittest.TestCase):
    """The shared cases with Rust deciding and no Python decision behind it (#129)."""

    # Cases that steer the Python host from inside. Each names the checks of the same rule on the Rust host:
    # a test of this suite, or `<file under rust/>: <test>`.
    NOT_SHARED = {
        "test_a_log_that_approves_during_a_restriction_leaves_none_of_it_undone":
            ("test_a_log_or_clock_that_calls_the_host_back_is_refused",),
        "test_a_log_that_calls_back_into_the_host_records_an_ending_once":
            ("test_a_log_or_clock_that_calls_the_host_back_is_refused",),
        "test_a_restriction_made_while_a_grant_is_logged_still_applies":
            ("test_a_restriction_from_another_thread_waits_for_a_record_and_still_applies",),
        "test_a_grant_cannot_be_recorded_without_a_usable_time":
            ("host/src/tests.rs: an_unusable_time_leaves_no_approval",
             "test_the_compiled_host_alone_decides_approvals_like_python"),
        "test_a_changed_registry_entry_denies_the_pinned_assignment":
            ("host/src/tests.rs: a_version_never_changes_meaning_and_a_removed_one_is_refused",),
        "test_an_interrupt_anywhere_in_an_approval_leaves_no_live_assignment_without_its_record":
            ("test_an_interrupt_reaches_the_caller_after_the_decision",
             "host/src/tests.rs: an_interrupted_log_leaves_no_usable_approval_and_no_lost_ending"),
        # Rust ends every assignment of a restriction in one call, which no interrupt can split.
        "test_an_interrupt_between_the_endings_of_a_restriction_loses_no_record":
            ("test_an_interrupt_reaches_the_caller_after_the_decision",
             "host/src/tests.rs: a_restriction_ends_every_assignment_while_the_log_fails"),
        # A retirement too. Its endings stand and their records are owed while the log fails.
        "test_an_interrupt_between_the_endings_of_a_retirement_loses_no_record":
            ("test_an_interrupted_log_cannot_split_a_retirement",
             "host/src/retire.rs: a_commit_that_was_allowed_or_a_record_that_is_owed_blocks_retirement"),
        "test_an_interrupt_while_the_store_is_asked_still_keeps_the_failure":
            ("test_an_interrupted_commit_still_keeps_the_failure",),
        # Rust keeps a failed commit as late in one call, which no interrupt can split.
        "test_an_interrupt_as_a_failed_commit_is_kept_cannot_let_a_retirement_outrun_it":
            ("test_an_interrupted_commit_still_keeps_the_failure",),
        # An interrupt reaches the caller of a Rust ending after its wait, so it cannot leave a grant stopped.
        "test_an_interrupted_ending_leaves_its_grants_usable":
            ("test_an_interrupt_reaches_the_caller_after_the_decision",
             "test_a_refused_ending_leaves_its_grants_usable"),
        "test_an_ending_asks_again_when_an_older_question_fails":
            ("host/src/gate_tests.rs: an_ending_asks_again_when_an_older_question_fails",),
        "test_a_write_started_while_an_ending_waits_is_waited_for_or_quarantined":
            ("host/src/gate_tests.rs: a_write_started_while_an_ending_waits_is_waited_for_too",
             "host/src/gate_tests.rs: a_commit_that_outlasts_the_ending_gives_no_receipt"),
        "test_outage_recovery_and_restart":
            ("test_an_outage_denies_and_a_restart_forgets_every_handle",
             "host/src/gate_tests.rs: a_decision_cut_short_leaves_a_host_that_allows_nothing"),
        # It makes a Python method fail. A compiled host that cannot decide denies the worker and keeps no record.
        "test_an_unavailable_authority_denies_a_worker_without_claiming_an_end":
            ("test_a_log_or_clock_that_calls_the_host_back_is_refused",),
        "test_pools_refuse_while_an_unbudgeted_assignment_is_live": ("test_a_policy_rust_refuses_changes_neither",),
        # Four of the cases for #131. Each expects Python's second clock reading, replaces its `approve`, or reads its
        # `_references`, so on Rust it would fail or pass without the fault it is about.
        **dict.fromkeys((
            "test_a_clock_fault_after_a_grant_commits_keeps_the_handle",
            "test_request_survives_a_clock_fault_after_approval",
        ), ("test_one_reading_decides_and_dates_a_grant",)),
        "test_a_worker_cannot_flood_the_owner_queue":
            ("host/src/requests_tests.rs: a_worker_holds_at_most_32_references",),
        "test_withdrawal_waits_for_a_request_in_progress":
            ("test_a_withdrawal_waits_for_a_request_in_progress_and_stops_the_next",),
    }
    # Shared cases that end before any decision: they check a shape, a digest or the provider itself.
    UNDECIDED = frozenset({
        "test_agent_identities_are_validated", "test_bounded_request", "test_digests_cover_name_version_and_fields",
        "test_provider_itself_allows_both_buckets", "test_recovery_policy_is_validated",
        "test_recovery_policy_names_known_resources", "test_steward_policy_names_real_actors_and_resources",
    })

    def open_authority(self):
        return Inspected(self.permissions, self.lab.clock)

    def reads_around_an_ending(self, *, bound):
        """One worker reads A, B, A, A, B. Task A ends while its second read waits in the provider.
        Returns both grants and the provider calls and deliveries so far after each read."""
        a, b = self.auth.task(self.owner), self.auth.task(self.owner)
        first = self.approval(request_key="a", task=a if bound else None)
        second = self.approval(request_key="b", resource="beta", task=b)
        delivered, counts = [], []

        def attempt(handle, **target):
            with suppress(PermissionError):
                delivered.append(self.read(handle, **target))
            counts.append((len(self.lab.calls), len(delivered)))

        attempt(first)
        attempt(second, resource="beta")
        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(attempt, first)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.end_task(self.owner, a)
            finally:
                resume.set()
            pending.result()
        attempt(first)
        attempt(second, resource="beta")
        return first, second, counts

    def test_one_running_worker_loses_an_ended_task_and_keeps_the_other(self):
        client = self.host.worker(self.a)
        channel, process, pid = client.channel, client.process, client.process.pid
        with patch.object(channel, "send_bytes", wraps=channel.send_bytes) as replies:
            first, second, counts = self.reads_around_an_ending(bound=True)
        self.assertEqual(counts, [(1, 1), (2, 2), (3, 2), (3, 2), (4, 3)])
        self.assertEqual([resource for resource, _ in self.lab.calls], ["alpha", "beta", "alpha", "beta"])
        # What the process itself was sent, so a withheld result never reached it.
        east, west = {"region": "east"}, {"region": "west"}
        self.assertEqual([json.loads(call.args[0]) for call in replies.call_args_list], [east, west, None, None, west])
        # The channel was proved at both boundaries of four reads, and once for the refused retry.
        self.assertEqual(Counted.calls.count("verify"), 9)
        # A task has no public name, so its grant's reference stands for it.
        one, two = (event["assignment"] for event in self.auth.events[:2])
        self.assertNotEqual(one, two)
        self.assertEqual([(event["assignment"], event["phase"], event["reason"]) for event in self.auth.events], [
            (one, "approve", "approved"), (two, "approve", "approved"),
            (one, "invoke", "approved"), (one, "release", "approved"),
            (two, "invoke", "approved"), (two, "release", "approved"),
            (one, "invoke", "approved"), (one, "cancelled", "approved"), (one, "release", "cancelled"),
            (one, "invoke", "cancelled"),
            (two, "invoke", "approved"), (two, "release", "approved")])
        # Neither grant reaches the other's resource, and another worker cannot use the one that is left.
        for handle, target, reason in ((second, {}, "outside_assignment"), (first, {"resource": "beta"}, "cancelled"),
                                       (second, {"resource": "beta", "caller": self.b}, "wrong_worker")):
            self.denied(handle, **target)
            self.assertEqual(self.auth.events[-1]["reason"], reason)
        self.assertIs(self.host.worker(self.a), client)
        self.assertEqual((client.channel, client.process, client.instance_id), (channel, process, pid))
        self.assertTrue(process.is_alive())
        self.assertEqual(self.host.verify(channel), self.a)

    def test_the_same_reads_all_succeed_when_the_first_grant_names_no_task(self):
        # Only the task link stops the reads above: ending the same task leaves this grant alone.
        self.assertEqual(self.reads_around_an_ending(bound=False)[2], [(read, read) for read in range(1, 6)])


# Each Python reference class with the class that runs its cases on Rust.
SHARED = ((test_authorization.AuthorizationTests, RustAuthorizationTests),
          (test_broken_sdk.PythonBrokenSDKTests, RustBrokenSDKTests))
for name in RustBrokenSDKTests.NOT_SHARED:
    setattr(RustBrokenSDKTests, name, None)
for name in RustAuthorizationTests.NOT_SHARED:
    setattr(RustAuthorizationTests, name, None)


class RustHostTests(unittest.TestCase):
    """The public API with Rust deciding, and the binding without the API."""

    REGION = Capability("region", 1, ("region",))
    GOOD, OTHER = binding("good", {}), binding("good", {"endpoint": "b"})
    STEWARD = ("organization", "organization", "alpha")
    ENDINGS = ("cancelled", "completed", "surrender", "restrict", "suspend", "status")
    TIMES = (0, 1, 5, 9, 10, 11, float("nan"), float("inf"), None)

    def setUp(self):
        self.lab = Scenario()
        self.owner, (self.a, self.b) = self.lab.owner, self.lab.workers
        self.owners = (self.owner, "backup")
        # An owner is matched against policy, so its name need not be an alias.
        self.permissions = {(o, w, r) for o in (*self.owners, "Alice Example") for w in (self.a, self.b)
                            for r in ("alpha", "beta")}
        self.auth = self.authority()

    def authority(self, **policy):
        return Authority(self.permissions, self.lab.clock, engine="rust", stewards=(self.STEWARD,),
                         capabilities=(self.REGION,), **policy)

    def bare(self, log):
        return _jitaa_rust.Host(self.permissions, log, self.lab.clock)

    def test_task_end_withholds_a_pending_answer_and_leaves_the_other_task_live(self):
        rules = {(self.a, "peer-a", "order", "stock-a", "at-least", 3),
                 (self.b, "peer-b", "order", "stock-b", "at-least", 3)}
        released = []

        def release(disclosure):
            released.append(disclosure.source)
            return True

        gate = authorization.Declassifier(rules, self.lab.clock, lambda channel: channel, release, engine="rust")
        a, b = self.auth.task(self.owner), self.auth.task(self.owner)
        stock_a = gate.record("stock-a", 5, self.a, task=a)
        stock_b = gate.record("stock-b", 5, self.b, task=b)
        ask = dict(transform="at-least", purpose="order", output="true")
        first = gate.propose(self.a, dict(ask, evidence=stock_a, recipient="peer-a"))
        second = gate.propose(self.b, dict(ask, evidence=stock_b, recipient="peer-b"))
        self.auth.end_task(self.owner, a)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            gate.collect("peer-a", first)
        self.assertEqual(gate.events[-1]["reason"], "unknown_evidence")
        self.assertEqual(released, [])
        self.assertIs(gate.collect("peer-b", second)["output"], True)
        self.assertEqual(released, ["stock-b"])

    def test_a_task_that_ends_during_the_release_check_withholds_its_answer(self):
        rules = {(worker, "peer", "order", stock, "at-least", 3) for worker, stock in ((self.a, "a"), (self.b, "b"))}
        a, b = self.auth.task(self.owner), self.auth.task(self.owner)
        released = []

        def release(disclosure):
            # This call returns before the answer leaves, so the ending is confirmed first.
            self.auth.end_task(self.owner, a)
            released.append(disclosure.source)
            return True

        gate = authorization.Declassifier(rules, self.lab.clock, lambda channel: channel, release, engine="rust")
        ask = dict(transform="at-least", recipient="peer", purpose="order", output="true")
        first, second = (gate.propose(worker, dict(ask, evidence=gate.record(stock, 5, worker, task=task)))
                         for worker, stock, task in ((self.a, "a", a), (self.b, "b", b)))
        for reason in ("unknown_evidence", "withheld"):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                gate.collect("peer", first)
            self.assertEqual(gate.events[-1]["reason"], reason)
        self.assertIs(gate.collect("peer", second)["output"], True)
        self.assertEqual(released, ["a", "b"])

    def test_task_end_prevents_a_new_proposal_before_any_collection(self):
        rules = {(self.a, self.b, "order", "stock-a", "at-least", 3)}
        gate = authorization.Declassifier(rules, self.lab.clock, lambda channel: channel, engine="rust")
        task = self.auth.task(self.owner)
        stock = gate.record("stock-a", 5, self.a, task=task)
        self.auth.end_task(self.owner, task)
        ask = dict(evidence=stock, transform="at-least", recipient=self.b, purpose="order", output="true")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            gate.propose(self.a, ask)
        self.assertEqual(gate.events[-1]["reason"], "unknown_evidence")

    def test_task_end_stops_recall_of_a_delivered_finding(self):
        rules = {(self.a, self.b, "order", "stock-a", "at-least", 3)}
        gate = authorization.Declassifier(rules, self.lab.clock, lambda channel: channel, engine="rust")
        gate.reuse = {(self.b, "order", "stock-a", "at-least", 3)}
        task = self.auth.task(self.owner)
        stock = gate.record("stock-a", 5, self.a, task=task)
        ask = dict(evidence=stock, transform="at-least", recipient=self.b, purpose="order", output="true")
        self.assertIs(gate.collect(self.b, gate.propose(self.a, ask))["output"], True)
        query = dict(source="stock-a", transform="at-least", threshold="3", purpose="order")
        self.assertIs(gate.recall(self.b, query)["output"], True)
        self.auth.end_task(self.owner, task)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            gate.recall(self.b, query)
        self.assertEqual(gate.events[-1]["reason"], "not_established")

    def test_an_ended_task_cannot_receive_new_evidence(self):
        task = self.auth.task(self.owner)
        self.auth.end_task(self.owner, task)
        gate = authorization.Declassifier((), self.lab.clock, lambda channel: channel, engine="rust")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            gate.record("stock-a", 5, self.a, task=task)
        self.assertEqual(gate.events[-1]["reason"], "unknown_evidence")
        python = authorization.Declassifier((), self.lab.clock, lambda channel: channel, engine="python")
        with self.assertRaisesRegex(ValueError, "^Tasks require the Rust engine$"):
            python.record("stock-a", 5, self.a, task=task)

    def test_ending_one_task_drops_its_queue_and_refuses_new_messages(self):
        policy = {(self.owner, self.a, "peer-a"), (self.owner, self.b, "peer-b")}
        talk = authorization.Conversations(policy, self.lab.clock, lambda channel: channel, engine="rust")
        a, b = self.auth.task(self.owner), self.auth.task(self.owner)
        one = talk.permit(self.owner, self.a, "peer-a", "region-check", 60, questions=3, task=a)
        two = talk.permit(self.owner, self.b, "peer-b", "region-check", 60, task=b)
        talk.ask(self.a, dict(conversation=one, text="before"))
        self.assertEqual(talk.receive("peer-a", {})["messages"][0]["text"], "before")
        self.assertEqual(talk.ask(self.a, dict(conversation=one, text="waiting")), {"sent": True})
        self.auth.end_task(self.owner, a)
        self.assertEqual(talk.receive("peer-a", {}), {"messages": []})
        self.assertEqual((talk.events[-1]["phase"], talk.events[-1]["reason"]), ("deliver", "closed"))
        # A third question still fits the budget. Only the task ended.
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            talk.ask(self.a, dict(conversation=one, text="next"))
        self.assertEqual((talk.events[-1]["phase"], talk.events[-1]["reason"]), ("ask", "closed"))
        talk.ask(self.b, dict(conversation=two, text="other task"))
        self.assertEqual(talk.receive("peer-b", {})["messages"][0]["text"], "other task")

    def test_a_permitted_owner_cannot_attach_another_owners_task(self):
        policy = {("backup", self.a, self.b)}
        talk = authorization.Conversations(policy, self.lab.clock, lambda channel: channel, engine="rust")
        with self.assertRaisesRegex(PermissionError, "^Conversation denied$"):
            talk.permit("backup", self.a, self.b, "region-check", 60, task=self.auth.task(self.owner))
        self.assertEqual(talk.events[-1]["reason"], "not_permitted")

    def test_an_ended_task_refuses_a_new_conversation(self):
        policy = {(self.owner, self.a, self.b)}
        talk = authorization.Conversations(policy, self.lab.clock, lambda channel: channel, engine="rust")
        task = self.auth.task(self.owner)
        self.auth.end_task(self.owner, task)
        with self.assertRaisesRegex(PermissionError, "^Conversation denied$"):
            talk.permit(self.owner, self.a, self.b, "region-check", 60, task=task)
        self.assertEqual(talk.events[-1]["reason"], "closed")

    def test_ending_one_task_withholds_only_its_read(self):
        a, b = self.auth.task(self.owner), self.auth.task(self.owner)
        first = self.auth.approve_read(self.owner, worker=self.a, resource="alpha", duration=60, request_key="a", task=a)
        second = self.auth.approve_read(self.owner, worker=self.b, resource="beta", duration=60, request_key="b", task=b)

        def provider(resource, request_id):
            result = self.lab.metadata(resource, request_id)
            if len(self.lab.calls) == 3:
                self.auth.end_task(self.owner, a)
            return result

        tool = MetadataTool(self.auth, lambda channel: channel, provider)
        one, two = dict(READ, handle=first), dict(READ, resource="beta", handle=second)
        self.assertEqual(tool.invoke(self.a, one), {"region": "east"})
        self.assertEqual(tool.invoke(self.b, two), {"region": "west"})
        for phase in ("release", "invoke"):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                tool.invoke(self.a, one)
            self.assertEqual(len(self.lab.calls), 3)
            self.assertEqual(self.auth.events[-1]["phase"], phase)
        self.assertEqual(tool.invoke(self.b, two), {"region": "west"})

    def test_only_the_task_owner_can_approve_or_end(self):
        task = self.auth.task(self.owner)
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
            self.auth.approve("backup", task=task, **EXAMPLE)
        handle = self.auth.approve(self.owner, task=task, **EXAMPLE)
        with self.assertRaisesRegex(PermissionError, "^Task ending denied$"):
            self.auth.end_task("backup", task)
        tool = MetadataTool(self.auth, lambda channel: channel, self.lab.metadata)
        self.assertEqual(tool.invoke(self.a, dict(READ, handle=handle)), {"region": "east"})

    def test_an_ended_task_refuses_approval(self):
        task = self.auth.task(self.owner)
        self.auth.end_task(self.owner, task)
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
            self.auth.approve(self.owner, task=task, **EXAMPLE)

    def test_a_request_key_cannot_change_tasks(self):
        a, b = self.auth.task(self.owner), self.auth.task(self.owner)
        handle = self.auth.approve(self.owner, task=a, **EXAMPLE)
        with self.assertRaisesRegex(ValueError, "^Request key already used with different inputs$"):
            self.auth.approve(self.owner, task=b, **EXAMPLE)
        self.assertEqual(self.auth.approve(self.owner, task=a, **EXAMPLE), handle)
        self.assertEqual([e["phase"] for e in self.auth.events], ["approve"])

    def test_a_failed_clock_leaves_the_task_stopped_before_cleanup(self):
        task = self.auth.task(self.owner)
        handle = self.auth.approve(self.owner, task=task, **EXAMPLE)
        self.lab.now = None
        with self.assertRaisesRegex(ValueError, "^Invalid authority time$"):
            self.auth.end_task(self.owner, task)
        self.lab.now = 1
        self.assertEqual(self.auth._host.state(handle), "active")
        tool = MetadataTool(self.auth, lambda channel: channel, self.lab.metadata)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            tool.invoke(self.a, dict(READ, handle=handle))
        self.assertEqual(self.lab.calls, [])
        self.auth.end_task(self.owner, task)
        self.assertEqual(self.auth._host.state(handle), "cancelled")

    def test_a_worker_learns_that_its_task_stopped_before_cleanup(self):
        task = self.auth.task(self.owner)
        ended = self.auth.approve(self.owner, task=task, **EXAMPLE)
        kept = self.auth.approve(self.owner, **dict(EXAMPLE, request_key="kept"))
        tool = MetadataTool(self.auth, lambda channel: channel, self.lab.metadata)
        self.lab.now = None
        with self.assertRaisesRegex(ValueError, "^Invalid authority time$"):
            self.auth.end_task(self.owner, task)
        self.lab.now = 1
        self.assertEqual(tool.status(self.a, {"handle": ended}), {"active": False})
        self.assertEqual([self.auth.events[-1][field] for field in ("phase", "reason", "decision")],
                         ["status", "cancelled", "deny"])
        self.assertEqual(tool.status(self.a, {"handle": kept}), {"active": True})
        # The answer stored nothing, so the repeated ending still records the cancellation.
        self.auth.end_task(self.owner, task)
        self.assertEqual([self.auth.events[-1][field] for field in ("phase", "principal", "decision")],
                         ["cancelled", self.owner, "allow"])

    def test_a_suspended_grant_of_a_stopped_task_does_not_resume(self):
        one, two = self.auth.task(self.owner), self.auth.task(self.owner)
        ended, peer, alone = (
            self.auth.approve(self.owner, task=task, **dict(EXAMPLE, request_key=key))
            for key, task in (("ended", one), ("peer", two), ("alone", None)))
        self.auth.suspend(*self.STEWARD)
        self.lab.now = None
        with self.assertRaisesRegex(ValueError, "^Invalid authority time$"):
            self.auth.end_task(self.owner, one)
        self.lab.now = 1
        self.auth.lift(*self.STEWARD)
        with self.assertRaisesRegex(PermissionError, "^Resumption denied$"):
            self.auth.resume(self.owner, ended)
        self.assertEqual([self.auth.events[-1][field] for field in ("phase", "reason", "decision")],
                         ["resume", "not_resumable", "deny"])
        for handle in (peer, alone):
            self.auth.resume(self.owner, handle)
            self.assertEqual(self.auth._host.state(handle), "active")
        # The refusal stored nothing, so the repeated ending still records the cancellation.
        self.auth.end_task(self.owner, one)
        self.assertEqual([self.auth.events[-1][field] for field in ("phase", "principal", "decision")],
                         ["cancelled", self.owner, "allow"])

    def test_task_stops_before_waiting_for_an_admitted_commit(self):
        task = self.auth.task(self.owner)
        read = self.auth.approve(self.owner, task=task, **EXAMPLE)
        write = self.auth.approve(self.owner, task=task, **dict(EXAMPLE, action="metadata.write", request_key="write"))
        entered, asked, resume = Event(), Event(), Event()
        commit = self.lab.commit

        def pause(staged):
            entered.set()
            self.assertTrue(resume.wait(15))
            commit(staged)

        # The drain asks the store only after the task has stopped. Leave the outcome pending.
        def revoke(request_id):
            asked.set()

        tool = MetadataTool(self.auth, lambda channel: channel, self.lab.metadata, store=self.lab)
        with patch.object(self.lab, "commit", pause), patch.object(self.lab, "revoke", revoke, create=True), \
                patch("jitaa.authorization.COMMIT_WAIT", 10), ThreadPoolExecutor(2) as pool:
            try:
                call = pool.submit(tool.write, self.a, dict(handle=write, resource="alpha", value="held"))
                self.assertTrue(entered.wait(5))
                ending = pool.submit(self.auth.end_task, self.owner, task)
                self.assertTrue(asked.wait(5))
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    tool.invoke(self.a, dict(READ, handle=read))
                self.assertEqual(self.lab.calls, [])
                self.assertEqual(self.auth._host.state(read), "active")
                self.assertFalse(ending.done())
            finally:
                resume.set()
            self.assertEqual(call.result(5), {"committed": True})
            ending.result(5)
        self.assertEqual([step for step, _, _ in self.lab.writes], ["prepare", "commit"])
        self.assertEqual([self.auth._host.state(h) for h in (read, write)], ["cancelled", "cancelled"])

    def test_a_task_ending_called_from_the_log_or_the_clock_stops_nothing(self):
        auth, permits = self.auth, {(self.owner, self.a, "peer")}
        task, other = auth.task(self.owner), auth.task(self.owner)
        handle = auth.approve(self.owner, task=task, **EXAMPLE)
        auth.approve(self.owner, task=other, **dict(EXAMPLE, request_key="other"))
        talk = authorization.Conversations(permits, self.lab.clock, lambda channel: channel, engine="rust")
        chat = talk.permit(self.owner, self.a, "peer", "region-check", 60, task=task)
        gate = authorization.Declassifier({(self.a, "peer", "order", "stock", "at-least", 3)}, self.lab.clock,
                                          lambda channel: channel, engine="rust")
        evidence = gate.record("stock", 5, self.a, task=task)
        tool, heard = MetadataTool(auth, lambda channel: channel, self.lab.metadata), []

        def end():
            try:
                auth.end_task(self.owner, task)
                heard.append("ended")
            except ConnectionError as error:
                heard.append(str(error))

        class Calling(list):
            def append(self, event):
                super().append(event)
                end()

        def read():
            self.assertEqual(tool.invoke(self.a, dict(READ, handle=handle)), {"region": "east"})

        auth.events = Calling()
        read()
        self.assertEqual(heard, ["The host cannot decide"] * 2)
        auth.events, auth.clock = [], lambda: end() or 0
        read()
        self.assertEqual(heard, ["The host cannot decide"] * 4)
        auth.events, auth.clock = Calling(), self.lab.clock
        auth.end_task(self.owner, other)  # The record of another task's ending calls too.
        self.assertEqual(heard, ["The host cannot decide"] * 5)
        auth.events = []
        # The task still gives its grant, its conversation and its evidence.
        read()
        self.assertEqual(talk.ask(self.a, dict(conversation=chat, text="still")), {"sent": True})
        ask = dict(evidence=evidence, transform="at-least", recipient="peer", purpose="order", output="true")
        self.assertIs(gate.collect("peer", gate.propose(self.a, ask))["output"], True)
        self.assertEqual(len(self.lab.calls), 3)

    def test_the_engine_is_chosen_once_and_never_falls_back(self):
        self.assertIs(type(self.auth), RustAuthority)
        self.assertIs(type(Authority(self.permissions, self.lab.clock)), Authority)
        with self.assertRaisesRegex(ValueError, "^Unknown authorization engine$"):
            Authority(self.permissions, self.lab.clock, engine="other")

        class Custom(Authority):
            """Its own decisions would be skipped, so it is not quietly replaced."""

        with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
            Custom(self.permissions, self.lab.clock, engine="rust")
        with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
            _SQLiteApprovals(engine="rust")  # SQLite keeps its own Python checks until #139.

        class Passing(Authority):
            """It asks for an engine in its own constructor, where `__new__` never sees the choice."""

            def __init__(self, permissions, clock, engine):
                super().__init__(permissions, clock, engine=engine)

        for engine, refusal in (("rust", "This authority has no Rust engine"), ("auto", "Unknown authorization engine")):
            with self.subTest(engine=engine), self.assertRaisesRegex(ValueError, f"^{refusal}$"):
                Passing(self.permissions, self.lab.clock, engine)
        with self.assertRaisesRegex(ValueError, "^This authority has only the Rust engine$"):
            RustAuthority(self.permissions, self.lab.clock, engine="python")

    def test_a_subclass_cannot_replace_a_decision_that_rust_never_asks_for(self):
        # Rust runs the whole read, so an `authorize` or `mediate_*` of a subclass would skip or replace Rust silently.
        for name in ("authorize", "status", "surrender", "discover", "request", "escalate", "take",
                     "mediate_read", "mediate_write", "mediate_status", "mediate_surrender",
                     "mediate_discover", "mediate_request", "mediate_escalate", "mediate_take", "mediate_delegate"):
            with self.subTest(name=name), self.assertRaisesRegex(TypeError, f"^Rust decides {name}, "):
                type("Extra", (RustAuthority,), {name: lambda self, *args: None})

        for name in ("authorize", "mediate_read"):
            mixed = type("Mixed", (), {name: lambda self, *args: (_ for _ in ()).throw(PermissionError("My own rule"))})
            with self.subTest(mixed=name), self.assertRaisesRegex(TypeError, f"^Rust decides {name}, "):
                type("Extra", (mixed, RustAuthority), {})

        late = type("Late", (RustAuthority,), {})
        late.mediate_read = lambda self, *args: None
        with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
            late(self.permissions, self.lab.clock, engine="rust")

        plain = type("Plain", (RustAuthority,), {"note": "ok"})
        self.assertIsInstance(plain(self.permissions, self.lab.clock, engine="rust"), RustAuthority)

    def test_the_permissions_rust_copied_cannot_be_replaced_afterwards(self):
        # Rust took its copy when the host was built. A change here would decide nothing: with the permissions
        # emptied, Python refuses the next approval and Rust went on approving (PFL-226).
        authority = Authority(self.permissions, self.lab.clock, engine="rust")
        for name in ("permissions", "resources"):
            with self.subTest(name=name), self.assertRaises(AttributeError):
                setattr(authority, name, frozenset())
        self.assertEqual(authority.permissions, frozenset(self.permissions))
        self.assertIs(type(authority.resources), frozenset)  # No edit in place either.

    def test_a_read_pool_that_was_read_back_cannot_be_edited_in_place(self):
        # The read-back was the host's own dict. An edit in place reached Python's next approval and never Rust:
        # with a pool emptied this way Python refused and Rust approved (PFL-226).
        for engine in ("python", "rust"):
            with self.subTest(engine=engine):
                authority = Authority(self.permissions, self.lab.clock, engine=engine, owner_reads={self.owner: 2})
                with self.assertRaises(TypeError):
                    authority.owner_reads[self.owner] = 0
                self.assertEqual(dict(authority.owner_reads), {self.owner: 2})

    def test_a_replaced_instance_proves_nobody_whatever_its_name_looks_like(self):
        # The instance is compared as Python compares it. Its text can be the same for two instances (PFL-220).
        class Named:
            def __init__(self, number):
                self.number = number

            def __eq__(self, other):
                return self.number == other.number

            def __repr__(self):
                return "pod"

        class Client:
            def __init__(self, instance_id):
                self.instance_id = instance_id

            def proves(self, channel):
                return True

        for first, later, proven in ((Named(1), Named(2), None), (Named(1), Named(1), self.a), ("pod", "pod", self.a),
                                     (object(), object(), None), ("1", 1, None)):
            with self.subTest(first=first, later=later):
                table, client = _jitaa_rust.Workers(), Client(first)
                self.assertTrue(table.bind(self.a, client))
                self.assertEqual(table.verify(object()), self.a)
                client.instance_id = later  # The alias now runs as another instance, or as the same one.
                self.assertEqual(table.verify(object()), proven)

    def test_the_compiled_host_alone_decides_approvals_like_python(self):
        # Two independent authorities see the same requests. The compiled host runs without the Python checks.
        second = Capability("status", 1, ("status",))
        served = {self.GOOD: {self.REGION.digest, second.digest}, self.OTHER: {second.digest}}
        python = Authority(self.permissions, lambda: self.now, capabilities=(self.REGION, second), adapters=served)
        rust = _jitaa_rust.Host(self.permissions, [].append, lambda: self.now)
        rust.define([(entry.reference, entry.digest, entry.fields) for entry in (self.REGION, second)])
        rust.adapt({(adapter, digest) for adapter, digests in served.items() for digest in digests})
        changes = [{}, *({field: value} for field, values in {
            "worker": ("worker-b", "*", "", "a" * 65, "Worker-a"),
            "action": ("metadata.write", "write", "*", ""),
            "resource": ("beta", "gamma", "alpha ", "../alpha", "alph\u00e4", ""),
            "recipient": ("worker-b", "*"),
            "duration": (1, 300, 0, -1, 301, True, 1.5, "5", None, 2 ** 70),
            "request_key": ("key-2", "a" * 64, "a" * 65, "", "Key"),
            "reads": (1, 1000, 0, -1, 1001, True, 1.5, "1", 2 ** 70),
            "capability": ("region@1", "region@2", "region@01", "region@0", "region@1000", "region", "@1", "region@1@1"),
        }.items() for value in values), *({"capability": capability, "adapter": adapter} for capability, adapter in
            product((None, "region@1", "status@1"), (None, self.GOOD, self.OTHER, "good", "good@sha256:" + "0" * 64)))]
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
                request = tuple({"reads": None, "capability": None, "adapter": None, **fields}[f] for f in Request.__dataclass_fields__)
                return rust.approve(owner, requester, request)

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


    def test_a_receipt_is_kept_by_rust_alone(self):
        fields = dict(EXAMPLE, action="metadata.write", reads=3, capability=self.REGION.reference)
        self.auth.adapters = {self.GOOD: {self.REGION.digest}}
        self.lab.now = 2
        handle = self.auth.approve("Alice Example", requester="discovery", **fields)
        self.lab.now = 5
        self.assertTrue(handle == self.auth.approve("Alice Example", requester="discovery", **fields), "retry changed handle")
        _, reference, deadline, definition = self.auth._host.approve(
            "Alice Example", "discovery", astuple(Request(**fields)))
        self.assertEqual((deadline, definition), (2 + EXAMPLE["duration"], self.REGION.digest))
        event, = self.auth.events
        self.assertEqual((event["assignment"], event["time"], event["requester"]), (reference, 2, "discovery"))
        self.assertNotIn(handle, json.dumps(self.auth.events))
        self.assertNotIn(handle, repr(vars(self.auth)))
        self.assertEqual(dict(self.auth._assignments), {})

    def test_the_first_of_any_two_endings_stays(self):
        final = {"surrender": "surrendered", "restrict": "revoked", "suspend": "suspended", "status": "active"}
        for first, second in product(self.ENDINGS, repeat=2):
            with self.subTest(first=first, second=second):
                auth = self.authority()
                handle = auth.approve(self.owner, **EXAMPLE)
                peer = auth.approve(self.owner, **dict(EXAMPLE, worker=self.b, recipient=self.b, resource="beta",
                                                       request_key="peer"))
                self.act(auth, handle, first)
                self.act(auth, handle, second)
                one, two = final.get(first, first), final.get(second, second)
                expected = one if one not in ("active", "suspended") else two if two != "active" else one
                self.assertEqual((auth._host.state(handle), auth._host.state(peer)), (expected, "active"))

    def act(self, auth, handle, act):
        """One public call by whoever may make it."""
        try:
            if act in ("cancelled", "completed"):
                auth.close(self.owner, handle, act)
            elif act in ("surrender", "status"):
                getattr(auth, act)(self.a, handle, "request")
            else:
                getattr(auth, act)(*self.STEWARD)
        except (PermissionError, ValueError):
            pass

    def test_racing_endings_agree_on_one_terminal_state(self):
        endings = [ending for ending in self.ENDINGS if ending not in ("suspend", "status")]
        for _ in range(40):
            auth = self.authority()
            handle, start = auth.approve(self.owner, **EXAMPLE), Barrier(len(endings))

            def end(ending):
                start.wait()
                self.act(auth, handle, ending)
                return auth._host.state(handle)

            with ThreadPoolExecutor(len(endings)) as pool:
                states = set(pool.map(end, endings))
            self.assertEqual(states, {auth._host.state(handle)})
            self.assertNotIn("active", states)
            ended = {event["phase"] for event in auth.events if event["assignment"] and event["decision"] == "allow"}
            self.assertEqual(len(ended - {"approve"}), 1)

    def test_all_six_endings_and_every_pair_race_to_one_final_state(self):
        # The race above, with a suspension and the deadline. A use observes the deadline that the clock has reached.
        endings = ("cancelled", "completed", "surrender", "restrict", "suspend", "expire")

        def end(ending):
            start.wait()
            if ending == "expire":
                self.lab.now = EXAMPLE["duration"]
                with self.assertRaises(PermissionError):
                    auth.authorize(self.a, handle, "metadata.read", "alpha", "late", "invoke")
            else:
                self.act(auth, handle, ending)
            return auth._host.state(handle)

        def ended():
            return [event["phase"] for event in auth.events
                    if event["assignment"] and event["decision"] == "allow" and event["phase"] not in ("approve", "suspended")]

        # The last thread at the barrier runs on first. So shuffle them, and let the interpreter switch often.
        self.addCleanup(sys.setswitchinterval, sys.getswitchinterval())
        sys.setswitchinterval(1e-6)
        order = random.Random(127)
        with ThreadPoolExecutor(len(endings)) as pool:
            for racers in (endings, *combinations(endings, 2)):
                for _ in range(100):
                    racing = order.sample(racers, len(racers))
                    self.lab.now = 0
                    auth = self.authority()
                    handle, start = auth.approve(self.owner, **EXAMPLE), Barrier(len(racing))
                    seen = dict(zip(racing, pool.map(end, racing)))
                    final, records = auth._host.state(handle), ended()
                    with self.subTest(racing=racing, seen=seen, final=final):
                        self.assertIn(final, {"cancelled", "completed", "surrendered", "revoked", "expired"})
                        # A suspension ends nothing, so only its own caller may still see it.
                        self.assertLessEqual({seen.pop("suspend", final)}, {"suspended", final})
                        self.assertLessEqual(set(seen.values()), {final})
                        # An expiry that a use observed is on record as the denial of that use.
                        record = "surrender" if final == "surrendered" else final
                        self.assertIn(records, ([record], []) if final == "expired" else ([record],))
                        self.lab.now = 0  # The clock steps back, and every ending repeats.
                        for ending in endings[:-1]:
                            self.act(auth, handle, ending)
                        with self.assertRaises(PermissionError):
                            auth.resume(self.owner, handle)
                        with self.assertRaises(PermissionError):
                            auth.authorize(self.a, handle, "metadata.read", "alpha", "back", "invoke")
                        self.assertEqual((auth._host.state(handle), ended()), (final, records))

    def test_only_the_named_caller_moves_an_assignment(self):
        auth, handle = self.auth, self.auth.approve(self.owner, **EXAMPLE)
        for actor in (self.b, "backup", self.owner, self.a, "Alice Example"):
            calls = {"close": lambda: auth.close(actor, handle, "cancelled"), "resume": lambda: auth.resume(actor, handle),
                     "surrender": lambda: auth.surrender(actor, handle, "r"), "status": lambda: auth.status(actor, handle, "r"),
                     "review": lambda: auth.review(actor, handle)}
            for name, call in calls.items():
                if actor != (self.a if name in ("surrender", "status") else self.owner):
                    # A worker's caller may pass the text on, so it names no reason.
                    text = "^Access denied$" if name in ("surrender", "status") else " denied$"
                    with self.subTest(actor=actor, call=name), self.assertRaisesRegex(PermissionError, text):
                        call()
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):  # A caller that nothing proves hears no more.
            auth.discover(None, "alpha", "r")
        for steward in (("owner", "organization", "alpha"), ("organization", "owner", "alpha"),
                        ("organization", "organization", "beta")):
            for call in (auth.restrict, auth.suspend, auth.lift):
                with self.assertRaises(PermissionError):
                    call(*steward)
        self.assertEqual(auth._host.state(handle), "active")
        self.assertIsNone(auth._host.state("unknown"))

    def test_an_outage_denies_and_a_restart_forgets_every_handle(self):
        auth, proof = self.auth, [self.a]

        def verify(_):
            if not proof:
                raise ConnectionError("private-verifier-detail")
            return proof[0]

        tool = MetadataTool(auth, verify, self.lab.metadata, store=self.lab)
        handle, writer = (auth.approve(self.owner, **dict(EXAMPLE, action=f"metadata.{key}", request_key=key))
                          for key in ("read", "write"))
        proof.clear()
        for call in (lambda: tool.invoke(None, dict(READ, handle=handle)),
                     lambda: tool.write(None, dict(handle=writer, resource="alpha", value="held"))):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                call()
            self.assertEqual((auth.events[-1]["reason"], auth.events[-1]["decision"]), ("verifier_unavailable", "deny"))
        self.assertEqual((self.lab.calls, self.lab.writes), ([], []))
        proof.append(self.a)
        self.assertEqual(tool.invoke(None, dict(READ, handle=handle)), {"region": "east"})
        tool.authority = self.authority()
        with self.assertRaises(PermissionError):
            tool.invoke(None, dict(READ, handle=handle))
        fresh = tool.authority.approve(self.owner, **EXAMPLE)
        self.assertEqual(tool.invoke(None, dict(READ, handle=fresh)), {"region": "east"})

    def test_a_log_or_clock_that_calls_the_host_back_is_refused(self):
        # The host is deciding, so it cannot answer. It must neither wait for itself nor change under the decision.
        auth, handle = self.auth, self.auth.approve(self.owner, **EXAMPLE)
        own = {"status": {"handle": handle}, "surrender": {"handle": handle}, "discover": {"resource": "alpha"},
               "delegate": dict(handle=handle, worker="b", action="metadata.read", resource="alpha",
                                capability=self.REGION.reference, request_key="d", duration=5, reads=1)}
        allowed = dict(EXAMPLE, capability=self.REGION.reference, reads=1, request_key="allow")
        allowed["delegator"] = [allowed.pop(name) for name in ("recipient", "worker")][0]
        task = auth.task(self.owner)
        calls = {
            "allow": lambda: auth.allow_delegation(self.owner, recipients={"b"}, grants=1, task=task, **allowed),
            "approve": lambda: auth.approve(self.owner, **EXAMPLE),
            "close": lambda: auth.close(self.owner, handle, "cancelled"),
            "restrict": lambda: auth.restrict(*self.STEWARD),
            "lift": lambda: auth.lift(*self.STEWARD),
            "resume": lambda: auth.resume(self.owner, handle),
            "authorize": lambda: auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke"),
            "stewards": lambda: setattr(auth, "stewards", ()),
            "discover": lambda: auth.discover(self.a, "alpha", "r"),
            # A worker's own requests get the plain denial, never the host's reason.
            **{method: lambda method=method, message=message: denied(getattr(tool, method), channel, message)
               for method, message in own.items()},
        }
        tool, channel = MetadataTool(auth, lambda channel: self.a, self.lab.metadata), object()

        def denied(ask, *message):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                ask(*message)
            raise PermissionError

        class Calling(list):
            def append(self, event):
                super().append(event)
                refused.append(attempt(call))

        def attempt(call):
            try:
                return call()
            except (ConnectionError, PermissionError) as error:
                return type(error)

        for name, call in calls.items():
            refused = []
            with self.subTest(call=name):
                auth.events = Calling()
                auth.authorize(self.a, handle, "metadata.read", "alpha", name, "invoke")
                auth.events = []
                auth.clock = lambda: refused.append(attempt(call)) or 0
                auth.authorize(self.a, handle, "metadata.read", "alpha", name, "release")
                auth.clock = self.lab.clock
                self.assertEqual(len(refused), 2)
                # Only the host's own caller may hear that the host cannot decide.
                heard = {PermissionError} if name in own else {ConnectionError, PermissionError}
                self.assertLessEqual(set(refused), heard)
        self.assertEqual((auth._host.state(handle), auth.stewards), ("active", {self.STEWARD}))
        # An ending and a restriction stand whatever their log tries, and each record is written once.
        others = [auth.approve(self.owner, **dict(EXAMPLE, request_key=key)) for key in ("two", "three")]
        refused, call = [], lambda: {attempt(inner) for inner in calls.values()}
        auth.events = log = Calling()
        self.assertEqual(auth.close(self.owner, handle, "cancelled"), "cancelled")
        auth.restrict(*self.STEWARD)
        self.assertEqual([event["phase"] for event in log], ["cancelled", "restrict", "revoked", "revoked"])
        self.assertEqual([auth._host.state(each) for each in (handle, *others)], ["cancelled", "revoked", "revoked"])
        self.assertTrue(len(refused) == 4 and set().union(*refused) <= {ConnectionError, PermissionError}, refused)
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):  # The log lifted nothing.
            auth.approve(self.owner, **dict(EXAMPLE, request_key="after"))

    def test_the_compiled_host_answers_no_call_while_it_decides(self):
        # A call that could not run must not answer as if it had: nothing was set, kept or read.
        heard, calls = {}, {}

        def log(event):
            for name, call in calls.items():
                try:
                    heard[name] = call()
                except ConnectionError as error:
                    heard[name] = str(error)

        host = self.bare(log)
        handle = host.approve(self.owner, None, astuple(Request(**EXAMPLE)))[0]
        calls.update({
            "govern": lambda: host.govern({self.STEWARD}),
            "adapt": lambda: host.adapt({(self.GOOD, self.REGION.digest)}),
            "require_narrower": lambda: host.require_narrower({"alpha"}),
            "require_review": lambda: host.require_review({"alpha"}),
            "disclose": lambda: host.disclose({(self.a, "alpha", self.REGION.reference)}),
            "project": lambda: host.project("status"),
            "reveal": lambda: host.reveal({"cancelled"}),
            "fence": lambda: host.fence("call-1", None),
            "fail": lambda: host.fail(handle, "call-1"),
            "answered": lambda: host.answered("call-1", None),
            "fields": lambda: host.fields(handle),
            "state": lambda: host.state(handle),
            "pending": host.pending,
            "delegated": lambda: host.delegated(self.owner),
        })
        self.assertEqual(host.authorize("invoke", self.a, handle, "metadata.read", "alpha", "call-1"), "approved")
        self.assertEqual(heard, dict.fromkeys(calls, "The host cannot decide"))

    def test_a_restriction_from_another_thread_waits_for_a_record_and_still_applies(self):
        # The host decides one call at a time, record included. So a restriction cannot fall between a grant and
        # its record, or between a lift and its record: it waits, then it ends the grant and outlives the lift.
        auth, held, resume = self.auth, Event(), Event()
        self.addCleanup(resume.set)

        class Slow(list):
            def append(self, event):
                if event["phase"] == during:
                    held.set()
                    resume.wait(5)
                super().append(event)

        auth.events = Slow()
        for during, call in (("approve", lambda: auth.approve(self.owner, **EXAMPLE)),
                             ("lift", lambda: auth.lift(*self.STEWARD))):
            with self.subTest(during=during), ThreadPoolExecutor(2) as pool:
                held.clear()
                resume.clear()
                recorded = pool.submit(call)
                self.assertTrue(held.wait(5))
                restriction = pool.submit(auth.restrict, *self.STEWARD)
                with self.assertRaises(TimeoutError):
                    restriction.result(0.3)
                resume.set()
                handle = recorded.result(5) or handle  # A lift returns nothing, and revives nothing.
                restriction.result(5)
                self.assertEqual(auth._host.state(handle), "revoked")
                with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
                    auth.approve(self.owner, **dict(EXAMPLE, request_key=during))
        told = [event["phase"] for event in auth.events]
        self.assertEqual(told, ["approve", "restrict", "revoked", "lift", "restrict"])

    def test_an_interrupted_commit_still_keeps_the_failure(self):
        # Rust asks the store on another thread, so an interrupt reaches the caller from the commit itself.
        auth = self.auth
        tool = MetadataTool(auth, lambda channel: channel, self.lab.metadata, store=self.lab)
        handle = auth.approve(self.owner, **dict(EXAMPLE, action="metadata.write"))
        with patch.object(self.lab, "commit", side_effect=KeyboardInterrupt), \
                patch.object(self.lab, "revoke", side_effect=TimeoutError("unreachable"), create=True), \
                patch("jitaa.authorization.COMMIT_WAIT", 0.2), self.assertRaises(KeyboardInterrupt):
            tool.write(self.a, dict(handle=handle, resource="alpha", value="held"))
        self.assertEqual([event["phase"] for event in auth.events].count("failed"), 1)
        pending = auth._host.pending()
        self.assertEqual((pending["committing"], len(pending["late"])), ([], 1))

    def test_a_store_answer_that_finds_a_changed_limit_is_asked_for_again(self):
        # PFL-238: no call reaches Rust while a limit is not Rust's own. The store's answer about a write comes on a
        # thread. One that came then was dropped with its question left open, so no retirement asked again and the
        # write could never be retired (#142).
        auth, asked, asking, answer, in_commit, resume = self.auth, [], Event(), Event(), Event(), Event()
        tool = MetadataTool(auth, lambda channel: channel, self.lab.metadata, store=self.lab)
        handle = auth.approve(self.owner, **dict(EXAMPLE, action="metadata.write"))
        commit = self.lab.commit

        def held(staged):
            in_commit.set()
            resume.wait(5)
            commit(staged)

        def revoke(request_id):
            asked.append(current_thread())
            asking.set()
            if len(asked) == 1:
                answer.wait(5)
            return "revoked"

        with patch.object(self.lab, "commit", held), patch.object(self.lab, "revoke", revoke, create=True), \
                ThreadPoolExecutor(1) as pool:
            write = pool.submit(tool.write, self.a, dict(handle=handle, resource="alpha", value="held"))
            try:
                self.assertTrue(in_commit.wait(5))
                with self.assertRaisesRegex(Unconfirmed, "a write may still land"):
                    auth.retire()
                self.assertTrue(asking.wait(5))
                with patch.object(Authority, "QUESTION_LIMIT", 100):
                    for refused in (auth.retire, auth.unsettled):
                        with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
                            refused()
                    answer.set()
                    asked[0].join(5)  # The store answers while the limit is changed.
                end = monotonic() + 5  # The shipped value is back, so a retirement asks the store again.
                while True:
                    try:
                        self.assertIsNone(auth.retire())
                        break
                    except Unconfirmed:
                        self.assertLess(monotonic(), end)
                        sleep(0.01)
            finally:
                answer.set()
                resume.set()
            with self.assertRaises(PermissionError):
                write.result(timeout=5)
        self.assertEqual(len(asked), 2)
        self.assertIn(("commit", "revoked"), [(event["phase"], event["reason"]) for event in auth.events])

    def test_a_call_that_need_not_wait_keeps_the_interpreter_lock(self):
        # PFL-207: a thread that lets go of the lock while it holds the host makes every other thread wait for both.
        host = self.bare([].append)
        handle = host.approve(self.owner, None, astuple(Request(**EXAMPLE)))[0]
        self.addCleanup(sys.setswitchinterval, sys.getswitchinterval())
        sys.setswitchinterval(1000)  # From here on the other thread runs only when this one lets go.
        ran, go = [], Lock()
        go.acquire()
        other = Thread(target=lambda: go.acquire() and ran.append(True))
        other.start()
        go.release()
        for call in range(2000):
            host.authorize("invoke", self.a, handle, "metadata.read", "alpha", f"call-{call}")
        self.assertEqual(ran, [])
        other.join()
        self.assertEqual(ran, [True])

    def test_a_signal_leaves_no_waiting_thread_passed_over(self):
        # PFL-268: one thread then got almost no turn for as long as the others came.
        host = self.bare(lambda event: sleep(0.001))
        handle = host.approve(self.owner, None, astuple(Request(**EXAMPLE)))[0]
        calls, end = [0] * 10, monotonic() + 20

        def busy(n):
            while min(calls) < 50 and monotonic() < end:
                host.authorize("invoke", self.a, handle, "metadata.read", "alpha", f"call-{n}")
                calls[n] += 1

        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, lambda *_: None))
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
        signal.setitimer(signal.ITIMER_REAL, 0.03, 0.03)
        others = [Thread(target=busy, args=(n,)) for n in range(1, 10)]
        for other in others:
            other.start()
        busy(0)
        for other in others:
            other.join()
        self.assertGreaterEqual(min(calls), 50)

    def test_busy_threads_do_not_hold_up_an_ending(self):
        # PFL-268: whoever asked last could go first, so an ending waited for seconds while its reads went on.
        for busy, pause in (9, 0.001), (99, 0):
            with self.subTest(busy=busy):
                host, stop, took = self.bare(lambda event: sleep(pause)), Event(), []
                live, *ending = [host.approve(self.owner, None, astuple(Request(**dict(EXAMPLE, request_key=f"key-{n}"))))[0]
                                 for n in range(11)]

                def ask(n):
                    while not stop.is_set():
                        host.authorize("invoke", self.a, live, "metadata.read", "alpha", f"call-{n}")

                others = [Thread(target=ask, args=(n,)) for n in range(busy)]
                for other in others:
                    other.start()
                try:
                    for handle in ending:
                        started = monotonic()
                        host.close(self.owner, handle, "cancelled", 0)
                        took.append(monotonic() - started)
                        self.assertEqual(host.state(handle), "cancelled")
                finally:
                    stop.set()
                    for other in others:
                        other.join()
                self.assertLess(max(took), 1)

    def test_an_interrupt_reaches_the_caller_after_the_decision(self):
        written, interrupts = [], True

        def log(event):
            if interrupts:
                raise KeyboardInterrupt
            written.append(event)

        host = self.bare(log)
        host.govern({self.STEWARD})
        request = lambda key: astuple(Request(**dict(EXAMPLE, request_key=key)))
        with self.assertRaises(KeyboardInterrupt):
            host.approve(self.owner, None, request("one"))
        interrupts, self.lab.now = False, None
        with self.assertRaises(ValueError):  # Without a reading, the host can only repeat an approval it holds.
            host.approve(self.owner, None, request("one"))
        self.lab.now = 0
        handles = [host.approve(self.owner, None, request(key))[0] for key in ("one", "two")]
        self.assertEqual(host.authorize("invoke", self.a, handles[1], "metadata.read", "alpha", "call-1"), "approved")
        interrupts = True
        with self.assertRaises(KeyboardInterrupt):  # The failure is kept. A later call must not get this interrupt.
            host.fail(handles[1], "call-1")
        self.assertEqual(host.pending()["owed"], ["failed"])
        with self.assertRaises(KeyboardInterrupt):
            host.restrict(*self.STEWARD, 0)
        self.assertEqual([host.state(handle) for handle in handles], ["revoked"] * 2)
        with self.assertRaises(KeyboardInterrupt):
            host.close(self.owner, handles[0], "cancelled", 0)
        interrupts = False
        self.assertEqual(host.close(self.owner, handles[0], "cancelled", 0), "revoked")
        self.assertEqual([event["phase"] for event in written],
                         ["approve"] * 2 + ["invoke", "failed", "restrict"] + ["revoked"] * 2)

    def test_an_interrupted_log_cannot_split_a_retirement(self):
        written, interrupts = [], False

        def log(event):
            if interrupts:
                raise KeyboardInterrupt
            written.append(event)

        host = self.bare(log)
        handles = [host.approve(self.owner, None, astuple(Request(**dict(EXAMPLE, request_key=key))))[0]
                   for key in ("one", "two")]
        interrupts = True
        with self.assertRaises(KeyboardInterrupt):
            host.retire([])
        self.assertEqual([host.state(handle) for handle in handles], ["revoked"] * 2)  # Every ending came first.
        interrupts = False
        self.assertIsNone(host.retire([]))
        self.assertEqual([event["phase"] for event in written], ["approve"] * 2 + ["retire"] + ["revoked"] * 2)

    def test_an_interrupted_provider_or_proof_reaches_the_caller_and_releases_nothing(self):
        def stop(*_):
            raise KeyboardInterrupt

        for at in ("provider", "verify"):
            with self.subTest(at=at):
                auth = self.authority()
                handle = auth.approve(self.owner, **EXAMPLE)
                tool = MetadataTool(auth, lambda _: self.a, self.lab.metadata)
                setattr(tool, at, stop)
                with self.assertRaises(KeyboardInterrupt):
                    tool.invoke(None, dict(READ, handle=handle))
                reasons = [(event["phase"], event["reason"]) for event in auth.events[1:]]
                self.assertEqual(reasons, [("invoke", "approved"), ("failed", "retry_permitted")] if at == "provider"
                                 else [("invoke", "verifier_unavailable")])
                self.assertEqual(auth._host.pending()["invoked"], [])

    def test_an_interrupted_commit_reaches_the_caller_though_its_assignment_ended(self):
        tool = MetadataTool(self.auth, lambda _: self.a, self.lab.metadata, store=self.lab)
        handle = self.auth.approve(self.owner, **dict(EXAMPLE, action="metadata.write"))

        def commit(_):
            self.auth.close(self.owner, handle, "cancelled")
            raise KeyboardInterrupt

        # The worker of an ended assignment gets only a denial. The host's caller still gets the interrupt.
        with patch.object(self.lab, "commit", commit), patch("jitaa.authorization.COMMIT_WAIT", 0.05), \
                self.assertRaises(KeyboardInterrupt):
            tool.write(None, dict(handle=handle, resource="alpha", value="held"))
        self.assertEqual(self.auth._host.state(handle), "cancelled")

    def test_input_that_is_not_exactly_a_known_one_is_refused(self):
        # No Python check stands before these calls, so Rust refuses each itself.
        class Text(str):
            """A subclass can compare as it likes."""

        auth, tool = self.auth, MetadataTool(self.auth, lambda _: self.a, self.lab.metadata)
        handle, writer = (auth.approve(self.owner, **dict(EXAMPLE, action=f"metadata.{key}", request_key=key))
                          for key in ("read", "write"))
        for name, call in {
            "a str subclass": lambda: tool.invoke(None, dict(READ, handle=Text(handle))),
            "a misnamed field": lambda: tool.invoke(None, dict(handle=handle, action="metadata.read", target="alpha")),
            "a write without a store": lambda: tool.write(None, dict(handle=writer, resource="alpha", value="held")),
        }.items():
            with self.subTest(name), self.assertRaisesRegex(PermissionError, "^Access denied$"):
                call()
            self.assertEqual(auth.events.pop()["reason"], "malformed_request")
        for name, call in {
            "phase": lambda: auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "raw message"),
            "outcome": lambda: auth.close(self.owner, handle, "raw message"),
            "record phase": lambda: auth.record_denial("raw message", "malformed_request", "r"),
            "record reason": lambda: auth.record_denial("invoke", "raw message", "r"),
            "ending": lambda: auth._host.reveal({"completed", "raw message"}),
            "wait": lambda: auth._host.close(self.owner, handle, "cancelled", float("nan")),
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                call()
        self.assertEqual((len(auth.events), auth._host.state(handle), self.lab.calls), (2, "active", []))

    def test_a_reading_is_an_exact_number_that_a_float_can_hold(self):
        # A subclass can answer each comparison as it likes. Beyond 2^53 a float skips integers.
        for reading in (type("Float", (float,), {})(1), type("Int", (int,), {})(1), 2 ** 53 + 1):
            self.lab.now = reading
            with self.subTest(reading=type(reading).__name__), self.assertRaises(ValueError):
                self.auth.approve(self.owner, **EXAMPLE)
        self.lab.now = 2 ** 53
        self.auth.approve(self.owner, **EXAMPLE)
        self.assertEqual([event["time"] for event in self.auth.events], [2 ** 53])

    def test_a_worker_that_cannot_be_asked_proves_nothing(self):
        def fails(*_):
            raise ConnectionError("private-runtime-detail")

        unreadable = type("Unreadable", (), {"__eq__": fails})()
        for name, client in {"its proof": SimpleNamespace(instance_id="one", proves=fails),
                             "its instance": SimpleNamespace(instance_id=unreadable, proves=lambda _: True)}.items():
            bound = _jitaa_rust.Workers()
            self.assertTrue(bound.bind(self.a, client))
            with self.subTest(name), self.assertRaisesRegex(OSError, "^Worker verification unavailable$"):
                bound.verify("channel")
        with self.assertRaisesRegex(OSError, "^Worker verification unavailable$"):  # No instance: nothing is bound.
            bound.bind(self.b, SimpleNamespace(proves=fails))

    def test_two_clients_work_with_every_python_decision_disabled(self):
        # Two real client processes. Any call that Python would decide fails this test.
        Counted.calls.clear()
        host = workers.Host(lambda alias: LocalWorker(), bindings=Counted(_jitaa_rust.Workers()))
        self.addCleanup(host.close)
        with patch.multiple(Authority, **PYTHON_DECISIONS), \
                patch.multiple(MetadataTool, _admit=python_decided, _decide=python_decided), \
                patch.object(authorization, "_decide", python_decided):
            first, second = host.start(self.a), host.start(self.b)
            tool = MetadataTool(self.auth, host.verify, self.lab.metadata, store=self.lab)
            handle = self.auth.approve(self.owner, **EXAMPLE)
            writer = self.auth.approve(self.owner, **dict(EXAMPLE, worker=self.b, recipient=self.b, request_key="w",
                                                          action="metadata.write"))
            self.assertEqual(first.invoke(tool, dict(READ, handle=handle)), {"region": "east"})
            for client, resource in ((second, "alpha"), (first, "beta")):
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    client.invoke(tool, dict(READ, handle=handle, resource=resource))
            self.assertEqual(tool.write(second.channel, dict(handle=writer, resource="alpha", value="held")),
                             {"committed": True})
            host.unbind(self.a)
            with self.assertRaises(PermissionError):
                first.invoke(tool, dict(READ, handle=handle))
            with self.assertRaises(ValueError):  # A retired alias never names another worker.
                host.start(self.a)
            self.auth.close(self.owner, handle, "cancelled")
        self.assertEqual((len(self.lab.calls), self.lab.statuses["alpha"]), (1, "held"))
        # The compiled table proved every caller: at both boundaries of the read and the write that went through,
        # and once for each of the three that were refused.
        self.assertEqual(Counted.calls.count("verify"), 7)
        self.assertEqual([(event["phase"], event["reason"]) for event in self.auth.events], [
            ("approve", "approved"), ("approve", "approved"), ("invoke", "approved"), ("release", "approved"),
            ("invoke", "wrong_worker"), ("invoke", "outside_assignment"), ("invoke", "approved"), ("release", "approved"),
            ("invoke", "wrong_worker"), ("cancelled", "approved")])

    def test_a_hung_store_blocks_neither_other_assignments_nor_the_ending(self):
        tool = MetadataTool(self.auth, lambda channel: channel, self.lab.metadata, store=self.lab)
        handle = self.auth.approve(self.owner, **dict(EXAMPLE, action="metadata.write"))
        peer = self.auth.approve(self.owner, **dict(EXAMPLE, worker=self.b, recipient=self.b, request_key="peer"))
        entered, resume = Event(), Event()
        self.addCleanup(resume.set)

        def commit(_):
            entered.set()
            resume.wait(10)
            raise OSError("private-store-detail")

        with patch.object(self.lab, "commit", commit), patch("jitaa.authorization.COMMIT_WAIT", 0.2), \
                ThreadPoolExecutor(1) as executor:
            try:
                write = executor.submit(tool.write, self.a, dict(handle=handle, resource="alpha", value="held"))
                self.assertTrue(entered.wait(5))
                self.assertEqual(tool.invoke(self.b, dict(READ, handle=peer)), {"region": "east"})
                self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
            finally:
                resume.set()
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                write.result(5)

    def test_every_provider_call_and_released_result_has_its_record(self):
        # Reconcile the redacted records with what the provider saw and what the worker got.
        auth, released, during = self.auth, [], [lambda: None]

        def provider(resource, request_id):
            result = self.lab.metadata(resource, request_id)
            during[0]()
            return result

        tool = MetadataTool(auth, lambda _: self.a, provider)
        handles = {key: auth.approve(self.owner, **dict(EXAMPLE, request_key=key)) for key in ("private-one", "private-two")}

        def read(key):
            try:
                released.append(tool.invoke(None, dict(READ, handle=handles[key])))
            except PermissionError:
                pass

        read("private-one")
        during[0] = lambda: auth.close(self.owner, handles["private-one"], "cancelled")
        read("private-one")
        during[0] = lambda: None
        read("private-one")
        read("private-two")
        calls = [request_id for _, request_id in self.lab.calls]
        allowed = lambda phase: [e["request_id"] for e in auth.events if (e["phase"], e["decision"]) == (phase, "allow")]
        self.assertEqual((allowed("invoke"), len(calls)), (calls, 3))
        self.assertEqual((allowed("release"), len(released)), ([calls[0], calls[2]], 2))
        self.assertEqual([(e["phase"], e["reason"]) for e in auth.events if e["decision"] == "deny"],
                         [("release", "cancelled"), ("invoke", "cancelled")])
        text = json.dumps(auth.events)
        for secret in (*handles, *handles.values(), *(str(value) for result in released for value in result.values())):
            self.assertNotIn(secret, text)

    def test_records_share_their_names_and_fixed_values(self):
        self.permissions.add((self.owner, "third", "alpha"))
        auth = self.authority(adapters={self.GOOD: {self.REGION.digest}})
        task = auth.task(self.owner, auth.task(self.owner))
        for number in range(100):
            wide = dict(delegator=self.a, resource="alpha", action="metadata.write", duration=5, reads=1, grants=1,
                        capability=self.REGION.reference, task=task, effect="one")
            upper = auth.allow_delegation(self.owner, recipients={self.b, "third"}, **wide, request_key=f"u{number}")
            auth.allow_delegation(self.owner, recipients={"third"}, **{**wide, "delegator": self.b}, under=upper,
                                  request_key=f"l{number}")
            with self.assertRaises(PermissionError):
                auth.authorize(self.b, upper, "metadata.read", "alpha", f"r{number}", "invoke")
        self.assertEqual(len(auth.events), 300)
        names = [name for event in auth.events for name in event]
        self.assertEqual(set(map(type, names)), {str})
        self.assertEqual((len(set(names)), len(set(map(id, names)))), (18, 18))  # The log keeps each one alive.
        for field, values in (("phase", 2), ("decision", 2), ("reason", 2)):
            held = [event[field] for event in auth.events]
            self.assertEqual((len(set(held)), len(set(map(id, held)))), (values, values), field)
        # The records stay apart, so a log can change one alone.
        before = [dict(event) for event in auth.events]
        auth.events[0].update(phase="changed", note="added")
        del auth.events[0]["reason"]
        self.assertEqual(auth.events[1:], before[1:])

    def test_records_share_permission_strings_without_interning_them(self):
        perms = {("owner-cache-check", "worker-cache-check", "res-cache-check")}
        first = Authority(perms, self.lab.clock, engine="rust")
        second = Authority(perms, self.lab.clock, engine="rust")
        for auth in (first, second):
            auth.stewards = {("steward-outside-perms", "organization", "res-cache-check")}
            for index in range(5):
                handle = auth.approve(
                    "owner-cache-check",
                    worker="worker-cache-check",
                    recipient="worker-cache-check",
                    resource="res-cache-check",
                    action="metadata.read",
                    duration=30,
                    request_key=f"k-{index}",
                )
                auth.authorize("worker-cache-check", handle, "metadata.read", "res-cache-check", f"r-{index}", "invoke")
            for index in range(2):
                auth.approve(
                    "owner-cache-check",
                    requester="worker-cache-check",
                    worker="worker-cache-check",
                    recipient="worker-cache-check",
                    resource="res-cache-check",
                    action="metadata.write",
                    duration=30,
                    request_key=f"w-{index}",
                )
            auth.restrict("steward-outside-perms", "organization", "res-cache-check")
            auth.lift("steward-outside-perms", "organization", "res-cache-check")
        # Permission and fixed-operation values share one Python string per authority.
        read_approves = [e for e in first.events if e["phase"] == "approve" and e["operation"] == "metadata.read"]
        write_approves = [e for e in first.events if e["phase"] == "approve" and e["operation"] == "metadata.write"]
        invokes = [e for e in first.events if e["phase"] == "invoke"]
        self.assertEqual((len(read_approves), len(write_approves), len(invokes)), (5, 2, 5))
        for field in ("principal", "worker", "operation", "approved_resource", "requested_resource"):
            vals = [e[field] for e in read_approves]
            self.assertEqual((len(set(vals)), len(set(map(id, vals)))), (1, 1), field)
        for field in ("operation", "requester"):
            vals = [e[field] for e in write_approves]
            self.assertEqual((len(set(vals)), len(set(map(id, vals)))), (1, 1), field)
        self.assertIs(read_approves[0]["worker"], invokes[0]["principal"])
        self.assertIs(read_approves[0]["worker"], write_approves[0]["requester"])
        self.assertIs(read_approves[0]["approved_resource"], invokes[0]["requested_resource"])
        # Separate authorities keep separate non-interned strings (not globally immortalized).
        second_read = next(e for e in second.events if e["phase"] == "approve" and e["operation"] == "metadata.read")
        second_write = next(e for e in second.events if e["phase"] == "approve" and e["operation"] == "metadata.write")
        for field in ("principal", "worker", "approved_resource", "operation"):
            self.assertIsNot(read_approves[0][field], second_read[field], field)
        for field in ("operation", "requester"):
            self.assertIsNot(write_approves[0][field], second_write[field], field)
        # An actor outside permissions is never added to the cache across calls.
        steward_events = [e for e in first.events if e["phase"] in ("restrict", "lift")]
        self.assertEqual([e["principal"] for e in steward_events], ["steward-outside-perms", "steward-outside-perms"])
        self.assertIsNot(steward_events[0]["principal"], steward_events[1]["principal"])

    def test_two_requests_for_the_last_pool_reads_admit_one(self):
        for _ in range(40):
            auth, start = self.authority(organization_reads=3), Barrier(2)

            def ask(key):
                start.wait()
                try:
                    return auth.approve(self.owner, **dict(EXAMPLE, reads=2, request_key=key))
                except PermissionError:
                    return None

            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(map(bool, pool.map(ask, ("one", "two")))), [False, True])

    def test_a_policy_rust_refuses_changes_neither(self):
        auth = self.auth
        open_ended = auth.approve(self.owner, **EXAMPLE)  # Without a read limit, so no pool can count it.
        changed = Capability("region", 1, ("region", "status"))
        for name, value in {"organization_reads": 5, "owner_reads": {self.owner: 5}, "capabilities": (changed,)}.items():
            before = getattr(auth, name)
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    setattr(auth, name, value)
                self.assertEqual(getattr(auth, name), before)
        with self.assertRaises(TypeError):  # Changed in place it would not reach Rust, so it is read-only.
            auth.preapproved[self.a, "alpha"] = (self.owner, 30, 1)
        with self.assertRaisesRegex(ValueError, "^Capability definitions are immutable$"):  # Rust's own refusal.
            auth._host.define([(changed.reference, changed.digest, changed.fields)])
        auth.close(self.owner, open_ended, "completed")  # Once it has ended, a pool can count everything live.
        auth.organization_reads = 2
        budgeted = auth.approve(self.owner, **dict(EXAMPLE, request_key="budgeted", reads=2))
        tool = MetadataTool(auth, lambda channel: channel, self.lab.metadata)
        self.assertEqual(tool.invoke(self.a, dict(READ, handle=budgeted)), {"region": "east"})

    def test_the_compiled_host_refuses_the_policy_that_python_refuses(self):
        """Each rule of a Python setter, asked of the compiled host with no Python check before it (PFL-235)."""
        digest, good = self.REGION.digest, self.GOOD
        refused = {
            "govern": ({("", "owner", "alpha")}, {("security", "platform", "alpha")}, {("security", "Owner", "alpha")},
                       {("security", "owner", "Alpha")}, {self.STEWARD, ("security", "", "beta")}),
            "project": ("private", "Region", "region ", ""),
            # Each has the digest of its own fields, so only the fields can refuse it.
            "define": tuple([("leak@1", digest_of("leak@1", fields), fields)] for fields in (
                ["private"], ["region", "private"], ["status", "region"], ["region", "region"], [])),
            "require_review": ({"gamma"}, {"alpha", "Alpha"}, {""}),
            "require_narrower": ({"gamma"}, {"alpha", "Alpha"}, {""}),
            "disclose": ({(self.a, "Alpha", "region@1")}, {("Worker A", "alpha", "region@1")},
                         {(self.a, "alpha", "region")}, {(self.a, "alpha", "region@01")}),
            "adapt": ({("good", digest)}, {("Bad Name", digest)}, {(good.upper(), digest)}, {(good, "nonsense")},
                      {(good, digest.upper())}, {(good, digest), (good, digest[:-1])}),
        }
        for call, policies in refused.items():
            for policy in policies:
                with self.subTest(call=call, policy=policy):
                    with self.assertRaisesRegex(ValueError, "^Invalid request$"):
                        getattr(self.bare([].append), call)(policy)
        # A refused policy changes nothing: the steward and the field from before it still decide.
        rust = self.bare([].append)
        rust.govern({self.STEWARD})
        rust.project("region")
        for call, policy in (("govern", {("", "owner", "alpha")}), ("project", "private")):
            with self.assertRaises(ValueError):
                getattr(rust, call)(policy)
        handle = rust.approve(self.owner, None, astuple(Request(**EXAMPLE)), False)[0]
        read = dict(READ, handle=handle)
        self.assertEqual(rust.read(lambda: self.a, lambda: good, read, self.lab.metadata), {"region": "east"})
        with self.assertRaises(PermissionError):
            rust.restrict("", "owner", "alpha", 0)
        rust.restrict(*self.STEWARD, 0)
        self.assertEqual(rust.state(handle), "revoked")

    def test_the_compiled_host_takes_a_definition_only_with_its_own_digest(self):
        """An owner approves a definition by its digest, so the compiled host computes it. No Python check comes
        before it here (PFL-236)."""
        region, other = self.REGION, Capability("other", 1, ("region",))
        self.assertEqual(digest_of(region.reference, region.fields), region.digest)
        rust, entry = self.bare([].append), lambda given: (given.reference, given.digest, given.fields)
        rust.define([entry(region)])
        rust.adapt({(self.GOOD, region.digest)})
        request = Request(**dict(EXAMPLE, capability=region.reference))
        handle = rust.approve(self.owner, None, astuple(request), False)[0]
        read = lambda: rust.read(lambda: self.a, lambda: self.GOOD, dict(READ, handle=handle), self.lab.metadata)
        self.assertEqual(read(), {"region": "east"})
        for reference, digest, fields in (
                # The approved version with other fields under the approved digest.
                (region.reference, region.digest, ("region", "status")), (region.reference, region.digest, ("status",)),
                # The digest of another name, and of another version.
                (other.reference, region.digest, other.fields), ("region@2", region.digest, region.fields),
                # A text in the right form that is the digest of nothing, and texts in no form.
                (other.reference, "sha256:" + "0" * 64, other.fields),
                (other.reference, other.digest.upper(), other.fields),
                (other.reference, other.digest[len("sha256:"):], other.fields), (other.reference, "", other.fields)):
            with self.subTest(reference=reference, digest=digest, fields=fields):
                with self.assertRaisesRegex(ValueError, "^Invalid request$"):
                    rust.define([entry(region), (reference, digest, fields)])
                self.assertEqual(read(), {"region": "east"})
        # With its own digest, the changed version is refused for what it is, and a new definition is taken.
        with self.assertRaisesRegex(ValueError, "^Capability definitions are immutable$"):
            rust.define([entry(Capability("region", 1, ("region", "status")))])
        rust.define([entry(region), entry(other)])
        self.assertEqual(read(), {"region": "east"})

    def test_a_definition_cannot_give_the_digest_of_another_through_the_python_api(self):
        """A subclass of `Capability` can give any digest. The `capabilities` setter computes the digest itself and
        refuses such a definition before Rust is asked, and the facade keeps the ones it had (PFL-236). The compiled
        host's own check is held by the bare-host test above."""
        region, auth = self.REGION, self.authority(adapters={self.GOOD: {self.REGION.digest}})
        wider = type("Wider", (Capability,), {"digest": property(lambda _: region.digest)})
        handle = auth.approve(self.owner, **dict(EXAMPLE, capability=region.reference))
        provider = lambda resource, request_id: {"region": "east", "status": "ready"}
        tool = MetadataTool(auth, lambda _: self.a, provider, adapter="good", configuration={})
        read = lambda: tool.invoke(None, dict(READ, handle=handle))
        self.assertEqual(read(), {"region": "east"})
        with self.assertRaisesRegex(ValueError, "^Invalid capability$"):
            auth.capabilities = (wider("region", 1, ("region", "status")),)
        self.assertEqual(auth.capabilities, (region,))
        self.assertEqual(read(), {"region": "east"})

    def test_rust_and_python_compute_the_same_digest_for_a_definition(self):
        """The compiled host takes one text for a definition. For each of these it is the text that `Capability.digest`
        gives, and that text with one digit changed is refused."""
        chance, letters = random.Random(130), "abcdefghijklmnopqrstuvwxyz0123456789_-"
        name = lambda length: chance.choice(letters[:36]) + "".join(chance.choices(letters, k=length - 1))
        every = (("region",), ("status",), ("region", "status"))
        # Every length of a name with every count of digits in a version, then any of them.
        definitions = {Capability(name(length), version, fields)
                       for length in range(1, 65) for version in (1, 9, 10, 99, 100, 999) for fields in every}
        while len(definitions) < 4000:
            definitions.add(Capability(name(chance.randint(1, 64)), chance.randint(1, 999), chance.choice(every)))
        differences = []
        for definition in sorted(definitions, key=astuple):
            digest, at = definition.digest, chance.randrange(len("sha256:"), 71)
            another = chance.choice([digit for digit in "0123456789abcdef" if digit != digest[at]])
            for given, expected in ((digest[:at] + another + digest[at + 1:], False), (digest, True)):
                try:
                    self.bare([].append).define([(definition.reference, given, definition.fields)])
                    taken = True
                except ValueError:
                    taken = False
                if taken != expected:
                    differences.append((definition.reference, definition.fields, given))
        self.assertEqual(differences[:3], [], f"{len(differences)} of {2 * len(definitions)} answers differ")

    def test_a_policy_outside_the_rules_gets_the_error_of_the_python_engine(self):
        python = Authority(self.permissions, self.lab.clock, stewards=(self.STEWARD,), capabilities=(self.REGION,))
        digest = self.REGION.digest
        outside = {"stewards": {("", "owner", "alpha")}, "projection": "private", "recovery": {"gamma": "review"},
                   "narrower": {"gamma": "require"}, "discoverable": {(self.a, "Alpha", "region@1")},
                   "adapters": {"good": {digest}}}
        for name, value in outside.items():
            with self.subTest(name=name):
                before, errors = getattr(self.auth, name), []
                for auth in (python, self.auth):
                    with self.assertRaises(ValueError) as refused:
                        setattr(auth, name, value)
                    errors.append(str(refused.exception))
                self.assertEqual(*errors)
                self.assertEqual(getattr(self.auth, name), before)

    def pair(self):
        """A Python authority and a bare compiled host under the same policy, each with a log. Neither sees the other."""
        python = Authority(self.permissions, self.lab.clock, stewards=(self.STEWARD,), capabilities=(self.REGION,),
                           adapters={self.GOOD: {self.REGION.digest}})
        python.events, records = Log(), Log()
        rust = self.bare(records.append)
        python.projection = "region"
        rust.project("region")
        rust.govern({self.STEWARD})
        rust.define([(self.REGION.reference, self.REGION.digest, self.REGION.fields)])
        rust.adapt({(self.GOOD, self.REGION.digest)})
        return python, rust, records

    @staticmethod
    def told(log, ids):
        """The records since the last call. Only random IDs are replaced, each by the order it first appeared in.
        Failures that one ending keeps are independent, so their order says nothing."""
        events = [dict(event, assignment=event["assignment"] and ids.setdefault(event["assignment"], len(ids)),
                       request_id=event["request_id"] if (event["request_id"] or "").startswith("call") else None)
                  for event in log]
        log.clear()
        kept = iter(sorted((event for event in events if event["phase"] == "failed"), key=lambda e: e["request_id"]))
        return [next(kept) if event["phase"] == "failed" else event for event in events]

    def step(self, pick, python, rust, pairs, calls):
        """One random call, made to both. Returns what it was and the two answers."""
        owner, resource = pick(self.owners), pick(("alpha", "alpha", "beta"))
        answers_outcome, rust_asks = lambda _: self.outcome, self.asked.append
        policy = {
            "recovery": ({"alpha": "review"}, {"alpha": "retry"}),
            "narrower": ({"alpha": "require"}, {"alpha": "recommend"}, {}),
            "adapters": (*({self.GOOD: {self.REGION.digest}},) * 2, {self.OTHER: {self.REGION.digest}}, {},
                         {self.GOOD: {self.REGION.digest}, self.OTHER: {self.REGION.digest}}),
            "capabilities": ((self.REGION,), (self.REGION,), ()),
            "organization_reads": (None, 2, 4),
            "owner_reads": ({}, {self.owner: 2}),
            "discoverable": ((), {(self.a, "alpha", "region@1"), (self.b, "beta", "region@2")}),
            "projection": ("region", "status"),
            "disclosed": ((), ("cancelled",), ("completed", "expired", "revoked", "surrendered")),
        }
        act = pick((*("invoke",) * 12, *("release",) * 9, *("approve",) * 8, "launch", "bind", "discover",
                    "fence", *("committed",) * 4, *("commit_failed",) * 3, *("answer",) * 4, *("fail",) * 6, "review", "review",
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
            request = Request(worker, pick(("metadata.read",) * 4 + ("metadata.write",) * 3), resource, worker, 10,
                              f"k{pick(range(12))}", pick((None, 1, 2, 3)), pick((None, None, "region@1")))
            if request.capability:
                request = replace(request, adapter=pick((None, None, self.GOOD, self.OTHER)))
            requester, preapproved = pick(((None, False), (worker, True)))
            both = (lambda: python.approve(owner, requester=requester, preapproved=preapproved, **vars(request)),
                    lambda: rust.approve(owner, requester, astuple(request), preapproved)[0])
        elif act in ("invoke", "release", "launch", "bind"):
            # Most calls are right, so the later rules decide them too.
            worker = pick((held.request.worker if held else self.a,) * 9 + (self.a, self.b, None))
            resource = pick((held.request.resource if held else resource,) * 9 + ("alpha", "beta", "raw message"))
            action = pick((held.request.action if held else "metadata.read",) * 11 + ("metadata.read", "metadata.write"))
            adapter = pick((held and held.adapter or self.GOOD,) * 6 + (self.GOOD, self.OTHER, "other", None))
            if act == "invoke":
                calls.append(f"call-{len(calls)}")
                used = calls[-1]
                if action == "metadata.write" and pick((True, True, False)):
                    python.fence(used, answers_outcome)
                    rust.fence(used, rust_asks)
            elif act != "release" or used in python._committing:  # A write has one commit check.
                used = "call"


            def by_python():
                fields = python.authorize(worker, ours, action, resource, used, act, adapter)
                return str(fields or (python._assignments[ours].projection,)) if act in ("invoke", "release") else None

            def by_rust():
                self.allowed(rust.authorize(act, worker, theirs, action, resource, used, adapter))
                return str(tuple(rust.fields(theirs))) if act in ("invoke", "release") else None

            both = by_python, by_rust
        elif act == "fail":
            both = lambda: python.fail(ours, used), lambda: rust.fail(theirs, used)
        elif act == "fence":
            stores = pick(((answers_outcome, rust_asks), (None, None)))
            both = lambda: python.fence(used, stores[0]), lambda: rust.fence(used, stores[1])
        elif act == "committed":
            both = lambda: python.committed(used), lambda: rust.committed(used)
        elif act == "commit_failed":
            both = lambda: python.commit_failed(ours, used), lambda: rust.commit_failed(theirs, used, 0)
        elif act == "answer":
            self.outcome = outcome = pick(("revoked", "revoked", "committed", None))
            if not self.questions:
                return act, [None, None]
            asked = pick(sorted(self.asked))
            self.asked.remove(asked)
            both = lambda: self.questions.pop(asked)(), lambda: rust.answered(asked, outcome)
        elif act == "discover":
            by = pick((self.a, self.b, None))  # No worker is a caller that no channel proves.
            both = (lambda: str([tuple(found.values()) for found in python.discover(by, resource, "call")["capabilities"]]),
                    lambda: str(rust.discover(by, resource, "call")))
        elif act in policy:
            value = pick(policy[act])
            both = lambda: setattr(python, act, value), {
                "recovery": lambda: rust.require_review({r for r, mode in value.items() if mode == "review"}),
                "narrower": lambda: rust.require_narrower({r for r, mode in value.items() if mode == "require"}),
                "adapters": lambda: rust.adapt({(name, digest) for name in value for digest in value[name]}),
                "capabilities": lambda: rust.define([(c.reference, c.digest, c.fields) for c in value]),
                "organization_reads": lambda: rust.pool(value, dict(python.owner_reads)),
                "owner_reads": lambda: rust.pool(python.organization_reads, value),
                "discoverable": lambda: rust.disclose(set(value)),
                "projection": lambda: rust.project(value),
                "disclosed": lambda: rust.reveal(set(value)),
            }[act]
        elif act in ("settle", "review"):
            both = (lambda: getattr(python, act)(owner, resource if act == "settle" else ours),
                    lambda: getattr(rust, act)(owner, resource if act == "settle" else theirs))
        elif act in ("restrict", "suspend", "lift"):
            steward = pick((self.STEWARD,) * 9 + (("stranger", *self.STEWARD[1:]), (*self.STEWARD[:2], "raw message")))
            both = lambda: getattr(python, act)(*steward), lambda: getattr(rust, act)(*steward, *(() if act == "lift" else (0,)))
        else:
            by = pick((self.a, self.b)) if act in ("surrender", "status") else owner
            both = {
                "surrender": lambda: python.surrender(by, ours, "call"),
                "status": lambda: (lambda told: (told["active"], told.get("reason")))(python.status(by, ours, "call")),
                "resume": lambda: python.resume(by, ours),
            }.get(act, lambda: python.close(by, ours, act)), {
                "surrender": lambda: rust.surrender(by, theirs, "call", 0) and None,
                "status": lambda: rust.status(by, theirs, "call"),
                "resume": lambda: self.allowed(rust.resume(by, theirs)),
            }.get(act, lambda: rust.close(by, theirs, act, 0))
        answers = []
        for call in both:
            try:
                answers.append(call())
            except (PermissionError, ValueError) as error:
                # Only an approval tells its owner why. Elsewhere the two hosts name an unusable time differently.
                answers.append(ValueError if act == "approve" and isinstance(error, ValueError) else PermissionError)
            except RuntimeError as error:
                answers.append(str(error))
        return act, answers

    @staticmethod
    def allowed(answer):
        if answer not in ("approved", "active"):
            raise PermissionError

    def test_the_compiled_host_alone_decides_like_python(self):
        choose, seen, states, lost, answered = random.Random(128), set(), set(), set(), set()
        logging.disable(logging.ERROR)  # Python reports each refused record to the operator.
        self.addCleanup(logging.disable, logging.NOTSET)
        # Questions to a store wait here until a step answers them, so both hosts hear the same answer.
        thread = lambda target, args, daemon: SimpleNamespace(
            start=lambda: self.questions.update({args[0]: lambda: target(*args)}))
        for changed in (patch("jitaa.authorization.Thread", thread), patch("jitaa.authorization.COMMIT_WAIT", 0)):
            changed.start()
            self.addCleanup(changed.stop)
        for round_ in range(8000):
            self.lab.now, pairs, calls, ids, self.questions, self.asked = 0, [], [], ({}, {}), {}, []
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
                answered.add((act, answers[0]) if type(answers[0]) in (bool, str) else act)
                owed = len(python._owed)
                issued = {theirs for _, theirs in pairs}
                for event in records:  # Rust names every record, and never by a handle.
                    self.assertTrue(event["request_id"] and event["request_id"] not in issued, where)
                events, others = map(self.told, logs, ids)
                self.assertEqual(events, others, where)
                self.assertFalse(refuses and events)
                # The same writes are unsettled, and the same questions went to their store.
                unsettled = {name: sorted(ids) for name, ids in rust.pending().items()}
                self.assertEqual(unsettled, {
                    **{name: sorted(getattr(python, f"_{name}")) for name in unsettled if name != "owed"},
                    "owed": sorted(event["phase"] for event in python._owed),
                    "restrictions": sorted(map("/".join, python._restrictions))}, where)
                self.assertEqual(sorted(self.asked), sorted(self.questions), where)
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
               "adapter_unapproved", "narrower_required", "outcome_unknown")
        own = ("approved", "untimed", "unknown_assignment", "wrong_worker", "invalid_time", "clock_unavailable",
               "expired", "revoked", "cancelled", "completed", "surrendered")
        self.assertEqual(set(), {(phase, reason) for phase, reasons in {
            "approve": ("approved",),
            "invoke": (*use, "wrong_worker", "review_required", "budget_exhausted"),
            "release": (*use, "wrong_recipient"),
            "failed": ("review_required", "retry_permitted", "untimed"),
            "review": ("approved", "nothing_to_review", "untimed"),
            "settle": ("approved", "untimed"),
            "commit": ("revoked", "quarantined", "untimed"),
            "launch": ("approved", "wrong_worker", "suspended"),
            "bind": ("approved", "wrong_worker", "suspended"),
            "discover": ("approved", "nothing_discoverable", "untimed"),
            "surrender": own,
            "status": (*own, "suspended"),
            "resume": ("approved", "not_resumable", "invalid_time", "restricted", "expired"),
            **dict.fromkeys(("restrict", "suspend", "lift"), ("approved", "not_steward", "invalid_time")),
            **dict.fromkeys(("cancelled", "completed", "expired", "revoked", "suspended"), ("approved",)),
        }.items() for reason in reasons} - seen)
        # What a refused record does: nothing is granted, and an ending is not confirmed.
        self.assertEqual(set(), {(act, PermissionError, False) for act in (
            "approve", "invoke", "release", "review", "settle", "lift", "resume", "status")} - lost)
        endings = ("cancelled", "completed", "restrict", "suspend")
        unwritten = "Access ended, but its record is not written yet"
        self.assertEqual(set(), {(act, unwritten, True) for act in endings} - lost)
        may_land = "Access ended, but a write may still land"
        self.assertEqual(set(), {*product(("committed", "commit_failed"), (True, False)),
                                 *((act, may_land) for act in endings)} - answered)
        self.assertGreater(len(states), 60)


class ReferenceCoverageTests(unittest.TestCase):
    """PFL-177: a case defined on the Python class alone never reaches the binding, and a green run hides it."""

    def test_native_classes_collect_every_local_reference_case(self):
        # A fresh loader: -k filters the default one, which would compare two empty lists.
        names = unittest.TestLoader().getTestCaseNames
        for reference, native in SHARED:
            with self.subTest(native=native.__name__):
                named = set(native.NOT_SHARED)
                self.assertEqual(set(names(reference)) - set(names(native)), named)

    def test_a_python_function_that_ran_fails_its_case_although_a_handler_took_its_error(self):
        # PFL-209: `suppress(Exception)` and a compiled call take the error. The list of what ran is still there.
        class Swallows(unittest.TestCase):
            def run(self, result=None):
                with stopped(self, Authority, KEPT):
                    return super().run(result)

            def runTest(self):
                try:
                    getattr(Authority, PYTHON[0])()
                except Exception:
                    pass

        result = unittest.TestResult()
        Swallows().run(result)
        self.assertEqual(len(result.failures), 1)
        self.assertIn(f"Authority.{PYTHON[0]}", result.failures[0][1])
        self.assertEqual(TRIPPED, [])

    def test_every_check_named_for_a_case_is_a_test(self):
        # PFL-177: a name is no evidence. A check that a list names must be a test that this suite or cargo collects.
        names = unittest.TestLoader().getTestCaseNames
        here = {name for value in globals().values()
                if isinstance(value, type) and issubclass(value, unittest.TestCase) for name in names(value)}
        for _, native in SHARED:
            for case, checks in native.NOT_SHARED.items():
                for check in checks:
                    with self.subTest(case=case, check=check):
                        file, _, test = check.rpartition(": ")
                        if file:
                            source = (Path(__file__).parents[1] / "rust" / file).read_text()
                            self.assertTrue(re.search(rf"#\[test\]\s+fn {test}\(\)", source), "It is not a test")
                        else:
                            self.assertIn(check, here)
