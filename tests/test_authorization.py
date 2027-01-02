import hashlib
import json
import os
import subprocess
import sys
import time
import traceback
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from decimal import Decimal
from fractions import Fraction
from functools import partial
from pathlib import Path
from threading import Barrier, Event, Thread, Timer, get_ident
from unittest.mock import MagicMock, Mock, patch

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from jitaa import authorization
from jitaa.authorization import PASSED_OVER, UNDATED, Authority, Capability, MetadataTool, Request, Unconfirmed, binding
from workers import Host
from scenario import IssuanceSnapshot, LocalWorker, Scenario


EXAMPLE = json.loads(Path(__file__).with_name("approval.example.json").read_text())


class AuthorizationCases:
    """Supply a host-side launcher and run the same assertions on each runtime."""

    # principle P16
    def test_provider_itself_allows_both_buckets(self):
        lab = Scenario()
        for bucket in ("alpha", "beta"):
            self.assertIn("private", lab.metadata(bucket, "sample"))
        self.assertEqual(len(lab.calls), 2)

    def open_authority(self):
        """Backends override this to open a host generation on the same store."""
        return Authority(self.permissions, self.lab.clock)

    def bindings(self):
        """Engines override this to decide which worker a channel proves."""

    def restart_authority(self):
        self.auth = self.open_authority()
        self.tool.authority = self.auth

    def setUp(self):
        self.lab = Scenario()
        self.owner = self.lab.owner
        self.a, self.b = self.lab.workers
        self.permissions = {
            (self.owner, self.a, "alpha"),
            (self.owner, self.b, "alpha"),
            (self.owner, self.a, "beta"),
            ("backup", self.a, "alpha"),
        }
        self.auth = self.open_authority()
        self.host = Host(self.launch, bindings=self.bindings())
        self.addCleanup(self.host.close)
        for alias in self.lab.workers:
            self.host.start(alias)
        self.tool = MetadataTool(self.auth, self.host.verify, self.lab.metadata, store=self.lab)

    # principle P04.1
    def test_bounded_request(self):
        for key, values in {
            "duration": [0, -1, 301, True, 1.5, "5"],
            "resource": ["*", "../alpha", "alpha ", "alpha/beta", None],
            "worker": ["", "*"],
            "recipient": ["*"],
            "action": ["write", "*"],
            "request_key": ["", "a" * 65],
            "command": ["unexpected"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises((TypeError, ValueError)):
                    self.approval(**{key: value})

    # principle P04.1 P05.1
    def test_approval_requires_owner_scope(self):
        for owner, change in [
            ("unknown", {}),
            ("backup", {"resource": "beta"}),
            (self.owner, {"recipient": self.b}),
            (self.owner, {"worker": "other", "recipient": "other"}),
        ]:
            with self.subTest(owner=owner, change=change), self.assertRaises(PermissionError):
                self.auth.approve(owner, **{**EXAMPLE, **change})

    def test_simultaneous_retries_issue_one_handle(self):
        with ThreadPoolExecutor(4) as pool:
            handles = list(pool.map(lambda _: self.approval(), range(8)))
        self.assertEqual(len(set(handles)), 1)
        self.assertEqual(len(self.auth.events), 1)

    # principle P04.1 P25
    def test_owner_scoped_retries(self):
        first = self.auth.approve(self.owner, **EXAMPLE)
        self.assertTrue(first == self.auth.approve(self.owner, **EXAMPLE), "retry changed handle")
        self.assertTrue(first != self.auth.approve("backup", **EXAMPLE), "owners shared a handle")
        beta = dict(EXAMPLE, resource="beta")
        with self.assertRaises(ValueError):
            self.auth.approve(self.owner, **beta)
        other = self.auth.approve(self.owner, **dict(beta, request_key="second"))
        self.assertTrue(first != other, "distinct approvals shared a handle")

    # principle P04.2
    def test_new_approval_changes_scope_with_inventory_fixed(self):
        first = self.approval()
        self.denied(first, resource="beta")
        second = self.approval(resource="beta", request_key="review-2")
        self.assertTrue(first != second, "distinct scopes shared a handle")
        self.denied(second, resource="alpha")
        self.assertEqual(self.read(second, resource="beta"), {"region": "west"})
        self.assertEqual(self.read(first), {"region": "east"})
        self.assertEqual([target for target, _ in self.lab.calls], ["beta", "alpha"])

    def approval(self, **changes):
        return self.auth.approve(self.owner, **{**EXAMPLE, **changes})

    def read(self, handle, caller=None, **changes):
        message = dict(handle=handle, action="metadata.read", resource="alpha")
        message.update(changes)
        return self.host.worker(self.a if caller is None else caller).invoke(self.tool, message)

    def denied(self, *args, **kwargs):
        before = len(self.lab.calls)
        with self.assertRaises(PermissionError):
            self.read(*args, **kwargs)
        self.assertEqual(len(self.lab.calls), before)

    def test_host_read_checks_both_boundaries_and_recovers(self):
        handle = self.approval(duration=10)
        channel = self.host.worker(self.a).channel

        def verify():
            return self.host.verify(channel)

        for proof, target in ((lambda: self.b, "alpha"), (verify, "beta"), (verify, {}),
                              (lambda: None, "alpha")):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                with self.auth.reading(proof, handle, target):
                    self.fail("provider reached")

        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            with self.auth.reading(Mock(side_effect=[self.a, OSError()]), handle, "alpha"):
                pass
        self.assertEqual(self.auth.events[-1]["reason"], "verifier_unavailable")
        self.assertFalse(self.auth._invoked)
        for error, seen in ((RuntimeError("private"), PermissionError), (KeyboardInterrupt(), KeyboardInterrupt)):
            with self.subTest(error=type(error).__name__), self.assertRaises(seen) as caught:
                with self.auth.reading(Mock(side_effect=[self.a, error]), handle, "alpha"):
                    pass
            self.assertNotIn("private", str(caught.exception))
            self.assertEqual(self.auth.events[-1]["reason"], "verifier_unavailable")
            self.assertFalse(self.auth._invoked)
        with patch.object(self.tool, "verify", side_effect=RuntimeError("private")):
            self.denied(handle)
        with self.assertRaises(ZeroDivisionError):
            with self.auth.reading(verify, handle, "alpha") as request:
                1 / 0
        self.assertEqual(self.auth.events[-1]["request_id"], request)
        self.auth.recovery = {"alpha": "review"}
        with self.assertRaises(PermissionError):
            with self.auth.reading(verify, handle, "alpha"):
                self.fail("review required")
        self.auth.recovery = {"alpha": "retry"}
        with self.assertRaises(PermissionError):
            with self.auth.reading(verify, handle, "alpha"):
                self.lab.now = 10
        self.assertEqual(self.auth.events[-1]["reason"], "expired")

    def test_host_read_refuses_clock_fault_and_pinned_or_write_grants(self):
        self.wire(self.REGION)
        for handle in (self.approval(capability="metadata-region@1"), self.writer()):
            with self.assertRaises(PermissionError):
                with self.auth.reading(lambda: self.a, handle, "alpha"):
                    self.fail("wrong adapter")
        handle = self.approval(request_key="plain")
        with self.assertRaises(PermissionError):
            with self.auth.reading(lambda: self.a, handle, "alpha"):
                self.lab.now = float("nan")
        self.assertFalse(self.auth._invoked)

    # principle P17.1 P21.1
    def test_shared_read_contract(self):
        handle = self.approval(duration=10)
        self.lab.now = 5
        self.assertTrue(handle == self.approval(duration=10), "retry changed handle")
        self.assertEqual(sum(e["phase"] == "approve" for e in self.auth.events), 1)
        self.denied(handle, resource="beta")
        self.assertEqual(self.read(handle), {"region": "east"})
        request_id = self.lab.calls[0][1]
        self.assertEqual(
            [(e["phase"], e["decision"]) for e in self.auth.events
             if e["request_id"] == request_id],
            [("invoke", "allow"), ("release", "allow")],
        )
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "cancelled")
        self.assertEqual(self.lab.calls, [("alpha", request_id)])

    def test_retry_deadline_and_denial_order(self):
        handle = self.approval(duration=10)
        self.lab.now = 9
        self.assertTrue(handle == self.approval(duration=10), "retry changed handle")
        self.assertEqual(self.read(handle), {"region": "east"})
        self.lab.now = 10
        self.denied(handle, caller=self.b)
        self.assertEqual(self.auth.events[-1]["reason"], "wrong_worker")
        self.denied(handle, resource="beta")
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.assertEqual(len(self.lab.calls), 1)

    # principle P12.1
    def test_only_host_selects_status_projection(self):
        def provider(resource, request_id):
            return {"status": 2, "region": "east", "private": "hidden"}

        self.auth.projection = "status"
        self.tool = MetadataTool(self.auth, self.host.verify, provider, field="status")
        handle = self.approval()
        self.denied(handle, field="region")
        self.assertEqual(self.read(handle), {"status": 2})
        with self.assertRaises(ValueError):
            MetadataTool(self.auth, self.host.verify, provider, field="private")

    # principle P46.2
    def test_unpinned_projection_follows_approval_across_rewiring(self):
        original = self.approval()

        def both(resource, request_id):
            self.tool.field = "status"
            return {**self.lab.metadata(resource, request_id), "status": "ready"}

        self.tool.provider = both
        self.assertEqual(self.read(original), {"region": "east"})
        first = self.tool
        with self.assertRaises(ValueError):
            MetadataTool(self.auth, self.host.verify, both, field="status")
        second = MetadataTool(self.auth, self.host.verify, both, field="region")
        unchanged = self.approval(request_key="unchanged")
        self.assertEqual(self.read(unchanged), {"region": "east"})
        self.auth.projection = "status"
        self.tool = MetadataTool(self.auth, self.host.verify, both, field="status")
        self.assertEqual(self.read(unchanged), {"region": "east"})
        self.assertEqual(self.approval(), original)
        self.assertEqual(self.read(original), {"region": "east"})
        fresh = self.approval(request_key="fresh")
        with self.assertRaises(ValueError):
            MetadataTool(self.auth, self.host.verify, both, field="region")
        self.auth.projection = "region"
        for self.tool in (first, second):
            self.assertEqual(self.read(fresh), {"status": "ready"})
        self.assertEqual(self.read(original), {"region": "east"})

    # principle P04.2 P12.1
    def test_scope_and_filter(self):
        handle = self.approval()
        self.assertEqual(self.read(handle), {"region": "east"})
        self.assertEqual(len(self.lab.calls), 1)
        self.denied(handle, resource="beta")
        event = self.auth.events[-1]
        self.assertEqual(event["approved_resource"], "alpha")
        self.assertEqual(event["requested_resource"], "beta")
        for target in ("alpha/../beta", "*", ["alpha"]):
            self.denied(handle, resource=target)
        self.denied(handle, action="write")
        self.denied("unknown")

    # principle P04.1 P04.5 P32
    def test_completion_and_expiry_are_terminal(self):
        handle = self.approval()
        self.assertEqual(self.auth.close(self.owner, handle, "completed"), "completed")
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "completed")
        self.denied(self.approval())

        timed = self.approval(request_key="timed")
        self.lab.now = 299
        self.read(timed)
        self.assertTrue(timed == self.approval(request_key="timed"), "retry changed handle")
        self.lab.now = 300
        self.denied(timed)
        self.assertEqual(self.auth.close(self.owner, timed, "completed"), "expired")

    # principle P18.1
    def test_outage_recovery_and_restart(self):
        cancelled = self.approval()
        active = self.approval(request_key="other")
        self.auth.close(self.owner, cancelled, "cancelled")
        for service, method in [(self.tool, "verify"), (self.auth, "authorize")]:
            with patch.object(service, method, side_effect=ConnectionError):
                self.denied(active)
                event = self.auth.events[-1]
                reason = "verifier_unavailable" if method == "verify" else "authority_unavailable"
                self.assertEqual(event["reason"], reason)
                self.assertEqual(event["decision"], "deny")
            self.denied(cancelled)
            self.read(active)

        self.restart_authority()
        self.denied(active)
        self.denied(cancelled)

    def held_read(self):
        """Hold the next read inside the provider, after it was called, until the returned event is set."""
        entered, resume = Event(), Event()
        self.addCleanup(resume.set)
        provider = self.tool.provider

        def paused(resource, request_id):
            result = provider(resource, request_id)
            entered.set()
            self.assertTrue(resume.wait(5))
            return result

        self.tool.provider = paused
        return entered, resume

    def told(self, authority, request_id):
        return [(e["phase"], e["reason"]) for e in authority.events if e["request_id"] == request_id]

    def retired(self, authority):
        """Retire until it is confirmed. A store is asked on a thread, so its answer comes a moment later."""
        end = time.monotonic() + 5
        while True:
            try:
                return authority.retire()
            except Unconfirmed:
                self.assertLess(time.monotonic(), end)
                time.sleep(0.01)

    # principle P22 P25.4
    def test_a_retired_authority_admits_nothing_and_no_handle_revives(self):
        # 142: stop admission, invalidate every handle, and require a fresh approval on the next authority.
        old = self.auth
        reader, writer, lapsed = self.approval(), self.writer(), self.approval(request_key="short", duration=1)
        with patch.object(self.lab, "now", float("nan")), self.assertRaises(ValueError):
            old.retire()  # A retirement that cannot be dated changes nothing.
        # Nor does one that names something that is no request ID, or one ID that is not in a collection.
        for abandon in ([1], [None], None, "ab"):
            with self.assertRaises(TypeError):
                old.retire(abandon)
        with self.assertRaises(UnicodeEncodeError):
            old.retire(["\ud800"])  # Text that no log or store can hold. Both engines refuse it alike.
        self.assertEqual(self.read(reader), {"region": "east"})
        # What a worker asked for and an owner has not granted yet: a preapproval, an offer and an open case.
        old.preapproved = {(self.b, "alpha"): (self.owner, 30, 1)}
        offered, waiting = (self.escalate(resource="beta")["reference"], self.escalate(self.b)["reference"])
        answered, unanswered = (case["reference"] for case in old.escalations(self.owner))
        old.offer(self.owner, answered, duration=10, reads=1)
        before, self.lab.now = len(old.events), 5
        self.assertIsNone(old.retire())
        # One reading ends them all, in the order they were issued. A lapsed one expires, so no clock revives it.
        self.assertEqual([(e["phase"], e["reason"], e["time"], e["principal"]) for e in old.events[before:]],
                         [(phase, "approved", 5, None) for phase in ("retire", "revoked", "revoked", "expired")])
        self.assertEqual([e["assignment"] for e in old.events[before + 1:]], [e["assignment"] for e in old.events[:3]])
        for refused in (self.approval, lambda: self.approval(request_key="later"),
                        lambda: old.resume(self.owner, reader)):
            with self.assertRaises(PermissionError):
                refused()
        self.denied(reader)
        self.assertEqual((old.events[-1]["phase"], old.events[-1]["reason"]), ("invoke", "revoked"))
        self.denied(lapsed)
        self.denied_write(writer)
        self.assertEqual(old.status(self.a, reader, "host"), {"active": False})
        self.assertEqual(old.close(self.owner, reader, "cancelled"), "revoked")
        # Nothing that waited is granted or answered: no preapproval issues, no offer is taken, made or withdrawn.
        for refused in (lambda: self.ask(self.b), lambda: self.take(offered), lambda: self.take(waiting, self.b),
                        lambda: old.offer(self.owner, unanswered, duration=10, reads=1),
                        lambda: old.decline(self.owner, answered), lambda: old.decline(self.owner, unanswered)):
            with self.assertRaises(PermissionError):
                refused()
        self.assertEqual(old.escalations(self.owner), [])
        self.assertEqual([(e["phase"], e["reason"]) for e in old.events[before + 4:] if e["decision"] == "allow"], [])
        self.assertEqual([(e["phase"], e["reason"]) for e in old.events[-3:]],
                         [("request", "approval_denied"), ("take", "approval_denied"), ("take", "pending")])
        count = len(old.events)
        self.assertIsNone(old.retire())  # Retiring again changes and records nothing.
        self.assertEqual((len(old.events), set(map(len, old.unsettled().values()))), (count, {0}))
        self.restart_authority()
        self.denied(reader)
        self.assertEqual(self.auth.events[-1]["reason"], "unknown_assignment")
        self.assertEqual(self.read(self.approval()), {"region": "east"})
        self.assertEqual(len(self.lab.calls), 2)

    # principle P21.1
    def test_a_read_in_flight_when_its_authority_retires_blocks_it_and_no_other_authority_decides_it(self):
        old, handle = self.auth, self.approval()
        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            read = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                request_id = self.lab.calls[0][1]
                with self.assertRaisesRegex(Unconfirmed, "^Access ended, but a call is still in flight$"):
                    old.retire()
                self.assertEqual(old.unsettled()["invoked"], [request_id])
                # Even a tool that is moved too early leaves the request with the authority that admitted it.
                self.restart_authority()
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                read.result(timeout=5)
        self.assertEqual(self.told(old, request_id), [("invoke", "approved"), ("release", "revoked")])
        self.assertEqual((self.told(self.auth, request_id), len(self.lab.calls)), ([], 1))
        self.assertIsNone(old.retire())
        self.assertEqual(self.read(self.approval()), {"region": "east"})

    # principle P20.3 P22.2
    def test_a_commit_in_flight_when_its_authority_retires_blocks_it_until_the_store_reports(self):
        old, handle = self.auth, self.writer()
        paused, entered, resume = self.paused_commit()
        self.addCleanup(resume.set)
        with paused, ThreadPoolExecutor(1) as executor:
            write = executor.submit(self.write, handle)
            try:
                self.assertTrue(entered.wait(5))
                request_id = self.lab.writes[0][2]
                for abandon in ((), [request_id]):  # A decided commit is never abandoned: its store must report.
                    with self.assertRaisesRegex(Unconfirmed, "^Access ended, but a write may still land$"):
                        old.retire(abandon)
                self.assertEqual(old.unsettled()["committing"], [request_id])
            finally:
                resume.set()
            with self.assertRaises(PermissionError):  # It landed after the end, so its receipt is withheld.
                write.result(timeout=5)
        self.assertEqual(self.lab.statuses["alpha"], "held")
        self.assertEqual(self.told(old, request_id), [("invoke", "approved"), ("release", "approved"),
                                                      ("failed", "retry_permitted"), ("commit", "quarantined")])
        self.assertIsNone(old.retire())

    # principle P07 P22
    def test_a_retirement_asks_the_store_to_refuse_a_write_that_has_not_reported(self):
        old, handle, asked = self.auth, self.writer(), []

        def revoke(request_id):
            asked.append(request_id)
            if len(asked) == 1:
                raise TimeoutError("unreachable")
            return "revoked"

        def during():
            # The store cannot say yet whether the write landed. Each retirement asks it again.
            with self.assertRaisesRegex(Unconfirmed, "^Access ended, but a write may still land$"):
                old.retire()
            self.assertEqual(old.unsettled()["ending"], [self.lab.writes[-1][2]])  # Its store was asked.
            self.retired(old)

        with patch.object(self.lab, "revoke", revoke, create=True):
            reply, request_id = self.late_commit(handle, "alpha", during)
        # The store refused the write, so the retirement was confirmed while the call itself still ran.
        self.assertIsInstance(reply, PermissionError)
        self.assertEqual(asked, [request_id] * 2)
        self.assertIn(("commit", "revoked"), self.told(old, request_id))
        self.assertIsNone(old.retire())

    # principle P20.3 P22.2
    def test_a_commit_that_an_earlier_ending_stopped_waiting_for_blocks_retirement_until_its_store_reports(self):
        # Review of PR 242: an ending forgot a commit that it gave up on a store with no `revoke`. The retirement was
        # then confirmed, the next authority wrote, and the old commit landed over that write.
        def unreachable(staged):
            raise TimeoutError("unreachable")

        for name, commit, last in (("lands", self.lab.commit, ("commit", "quarantined")),
                                   ("fails", unreachable, ("failed", "retry_permitted"))):
            with self.subTest(commit=name), patch.object(self.lab, "commit", commit):
                old, handle = self.auth, self.approval(action="metadata.write", request_key=f"late-{name}")

                def during():
                    self.assertEqual(old.close(self.owner, handle, "cancelled"), "cancelled")  # It stops waiting.
                    for _ in range(2):  # Only the store's own call settles it, so retiring again changes nothing.
                        with self.assertRaisesRegex(Unconfirmed, "^Access ended, but a write may still land$"):
                            old.retire()
                    self.assertEqual(old.unsettled()["late"], [self.lab.writes[-1][2]])

                reply, request_id = self.late_commit(handle, "alpha", during)
                self.assertIsInstance(reply, PermissionError)
                self.assertEqual(self.told(old, request_id)[-1], last)
                self.assertIsNone(old.retire())
                self.assertEqual(set(map(len, old.unsettled().values())), {0})
                self.restart_authority()

    # principle P07 P22.2
    def test_a_fenced_write_that_an_earlier_ending_left_unknown_blocks_retirement_until_its_store_answers(self):
        old, handle, answer = self.auth, self.writer(), []

        def revoke(request_id):
            if not answer:
                raise TimeoutError("unreachable")
            return answer[0]

        def during():
            with self.assertRaisesRegex(Unconfirmed, "^Access ended, but a write may still land$"):
                old.close(self.owner, handle, "cancelled")  # It stops waiting, and the store cannot say.
            with self.assertRaisesRegex(Unconfirmed, "^Access ended, but a write may still land$"):
                old.retire()
            unsettled = old.unsettled()
            self.assertEqual((unsettled["late"], unsettled["committing"]), ([self.lab.writes[-1][2]], []))
            answer.append("revoked")
            self.retired(old)

        with patch.object(self.lab, "revoke", revoke, create=True):
            reply, request_id = self.late_commit(handle, "alpha", during)
        self.assertIsInstance(reply, PermissionError)
        self.assertIn(("commit", "revoked"), self.told(old, request_id))
        self.assertEqual(old.unsettled()["late"], [])

    # principle P22
    def test_a_retirement_ends_a_suspended_assignment_and_nothing_resumes_it(self):
        old = self.auth
        old.stewards = self.STEWARDS
        handle = self.approval(resource="beta")
        old.suspend("beta-owner", "owner", "beta")
        before = len(old.events)
        self.assertIsNone(old.retire())
        self.assertEqual([(e["phase"], e["reason"]) for e in old.events[before:]],
                         [("retire", "approved"), ("revoked", "approved")])
        old.lift("beta-owner", "owner", "beta")
        with self.assertRaises(PermissionError):
            old.resume(self.owner, handle)
        self.assertEqual((old.events[-1]["phase"], old.events[-1]["reason"]), ("resume", "not_resumable"))
        self.denied(handle, resource="beta")

    # principle P22.2
    def test_a_log_or_a_clock_that_retires_its_own_authority_is_refused(self):
        # PFL-201: the Python engine ran a retirement from its own log, and confirmed it while the record that called
        # it was not written yet.
        inner, armed = [], []

        def again():
            try:
                inner.append(self.auth.retire())
            except ConnectionError as refused:
                inner.append(str(refused))

        def clock():
            if armed:
                armed.clear()
                again()
            return self.lab.now

        def refuses(event):
            again()
            return True  # The log calls back, and then does not take the record.

        self.approval()
        self.auth.events = RefusingLog(self.auth.events, refuses)
        with self.assertLogs("jitaa.authorization", "ERROR"), \
                self.assertRaisesRegex(Unconfirmed, "^Access ended, but its record is not written yet$"):
            self.auth.retire()
        self.assertEqual((set(inner), self.auth.unsettled()["owed"]),
                         ({"The host cannot decide"}, ["retire", "revoked"]))
        self.auth.events.refuses = lambda event: False
        self.assertIsNone(self.auth.retire())
        self.assertEqual([e["phase"] for e in self.auth.events[-2:]], ["retire", "revoked"])
        del inner[:]
        with patch.object(self.lab, "clock", clock):
            self.restart_authority()
        self.approval()
        armed.append(True)
        self.assertIsNone(self.auth.retire())  # The reading that called back still dates this retirement.
        self.assertEqual(inner, ["The host cannot decide"])

    # principle P21 P22.2
    def test_a_retirement_waits_for_its_records_and_keeps_an_abandoned_call_as_a_failure(self):
        old, handle = self.auth, self.approval()
        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            read = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                request_id, before = self.lab.calls[0][1], len(old.events)
                with self.refusing():
                    with self.assertRaisesRegex(Unconfirmed, "in flight"):
                        old.retire()
                    # This call will not return. Naming it keeps it as a failure, and the records are still owed.
                    with self.assertRaisesRegex(Unconfirmed, "^Access ended, but its record is not written yet$"):
                        old.retire(["unknown", request_id])
                    self.assertEqual(old.unsettled()["owed"], ["retire", "revoked", "failed"])
                self.assertEqual((len(old.events), old.unsettled()["invoked"]), (before, []))
                self.assertIsNone(old.retire())
                self.assertEqual([(e["phase"], e["reason"]) for e in old.events[before:]],
                                 [("retire", "approved"), ("revoked", "approved"), ("failed", "retry_permitted")])
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                read.result(timeout=5)
        self.assertEqual(self.told(old, request_id)[-1], ("release", "revoked"))  # A late result is still withheld.
        self.assertEqual(len(self.lab.calls), 1)

    # principle P14.1 P21.1
    def test_redacted_trace(self):
        handle = self.approval(request_key="sensitive-input")
        self.read(handle)
        self.denied(handle, resource="synthetic-secret")
        self.auth.close(self.owner, handle, "cancelled")
        self.denied(handle)
        events = self.auth.events
        self.assertEqual(len({event["assignment"] for event in events}), 1)
        self.assertEqual(events[1]["request_id"], self.lab.calls[0][1])
        self.assertEqual(events[1]["principal"], self.a)
        self.assertEqual(events[-1]["reason"], "cancelled")
        for value in [handle, "synthetic-secret", "sensitive-input", "synthetic-private-field"]:
            self.assertFalse(value in json.dumps(events), "audit included a sensitive value")

    # principle P04.3 P25.2
    def test_channel_identity_is_independent_of_handle(self):
        self.assertNotEqual(self.host.worker(self.a).instance_id, self.host.worker(self.b).instance_id)
        first = self.approval()
        second = self.approval(worker=self.b, recipient=self.b, request_key="second")
        self.denied(first, caller=self.b)
        self.assertEqual(self.auth.events[-1]["principal"], self.b)
        self.assertEqual(self.auth.events[-1]["reason"], "wrong_worker")
        self.denied(first, caller=self.b, worker=self.a)
        self.assertEqual(self.auth.events[-1]["reason"], "malformed_request")
        with self.assertRaises(PermissionError):
            self.tool.invoke(None, dict(handle=first, action="metadata.read", resource="alpha"))
        self.assertEqual(self.auth.events[-1]["reason"], "wrong_worker")
        self.assertIsNone(self.auth.events[-1]["principal"])
        self.assertFalse(self.lab.calls)
        self.read(first)
        self.read(second, caller=self.b)

    def cancellation_sequence(self, *, frozen=False):
        snapshot = IssuanceSnapshot(self.lab.clock)
        if frozen:
            self.tool.authority = snapshot

        def issue(**changes):
            handle = self.approval(**changes)
            snapshot.remember(handle, Request(**{**EXAMPLE, **changes}))
            return handle

        primary = issue()
        sibling = issue(worker=self.b, recipient=self.b, request_key="peer")
        independent = issue(request_key="independent")
        with self.assertRaises(PermissionError):
            self.auth.close("backup", primary, "cancelled")

        deltas = []

        def attempt(handle, caller=None):
            before = len(self.lab.calls)
            try:
                result = self.read(handle, caller)
            except PermissionError:
                self.assertEqual(self.auth.events[-1]["reason"], "cancelled")
                self.assertEqual(len(self.lab.calls), before)
            else:
                self.assertEqual(result, {"region": "east"})
                self.assertEqual(len(self.lab.calls), before + 1)
            deltas.append(len(self.lab.calls) - before)

        attempt(primary)
        self.lab.now = 120
        for _ in range(2):
            self.assertEqual(self.auth.close(self.owner, primary, "cancelled"), "cancelled")
        attempt(primary)
        attempt(sibling, caller=self.b)
        attempt(independent)
        for alias in self.lab.workers:
            self.assertEqual(self.host.verify(self.host.worker(alias).channel), alias)
        return deltas

    # principle P04.4 P06.1 P07.1
    def test_cancel_only_one_assignment(self):
        self.assertEqual(self.cancellation_sequence(), [1, 0, 1, 1])

    # principle P06
    def test_frozen_permissions_admit_the_stale_read(self):
        self.assertEqual(self.cancellation_sequence(frozen=True), [1, 1, 1, 1])

    # principle P06.2 P08.1 P28.1
    def test_cancellation_during_read_withholds_result(self):
        handle = self.approval()

        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.close(self.owner, handle, "cancelled")
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.assertEqual(len(self.lab.calls), 1)
        release = self.auth.events[-1]
        self.assertEqual(release["phase"], "release")
        self.assertEqual(release["request_id"], self.lab.calls[0][1])
        self.assertEqual(release["reason"], "cancelled")

    def write(self, handle, value="held", caller=None, **changes):
        message = dict(handle=handle, resource="alpha", value=value)
        message.update(changes)
        worker = self.host.worker(self.a if caller is None else caller)
        return worker.invoke(self.tool, message, method="write")

    def denied_write(self, *args, staged=0, **kwargs):
        before = len(self.lab.writes)
        with self.assertRaises(PermissionError):
            self.write(*args, **kwargs)
        # A denied commit staged once and aborted; any other denial touched the store not at all.
        self.assertEqual([step for step, _, _ in self.lab.writes[before:]], ["prepare", "abort"] * staged)

    def writer(self, **changes):
        return self.approval(action="metadata.write", request_key="write-1", **changes)

    @contextmanager
    def refusing(self, refuses=lambda event: True):
        """The audit log refuses events inside the block. Yields the operator's log lines."""
        self.auth.events = RefusingLog(self.auth.events, refuses)
        try:
            with self.assertLogs("jitaa.authorization", "ERROR") as logged:
                yield logged.output
        finally:
            self.auth.events.refuses = lambda event: False
        self.assertNotIn("private-audit-detail", "".join(logged.output))

    def denied_without_detail(self, call):
        with self.assertRaises(PermissionError) as denied:
            call()
        error = denied.exception
        self.assertEqual(str(error), "Access denied")
        self.assertIsNone(error.__cause__ or error.__context__, "the audit error travels with the denial")

    # principle P20.2
    def test_a_refused_decision_record_denies_without_its_detail(self):
        # EA-REV-001: the log itself fails, at either check. The caller sees a denial, the operator a signal.
        handle = self.approval()
        for phase in ("invoke", "release"):
            with self.subTest(phase=phase):
                calls = len(self.lab.calls)
                with self.refusing(lambda event: event["phase"] == phase) as logged:
                    self.denied_without_detail(lambda: self.read(handle))
                self.assertEqual(len(self.lab.calls) - calls, int(phase == "release"))
                self.assertIn(phase, "".join(logged))
                self.assertEqual(self.auth._invoked, {})
                self.assertEqual(self.read(handle), {"region": "east"})

    # principle P22.1
    def test_a_cancellation_holds_and_is_recorded_once_the_log_recovers(self):
        # EA-REV-010: the ending never waits for the log, and repeating it writes the missing record once.
        handle = self.approval()
        with self.refusing():
            for _ in range(2):
                with self.assertRaises(Unconfirmed) as unconfirmed:
                    self.auth.close(self.owner, handle, "cancelled")
                self.assertNotIn("private", str(unconfirmed.exception))
            self.assertEqual(self.auth._assignments[handle].state, "cancelled")
            self.denied_without_detail(lambda: self.read(handle))
        for _ in range(2):
            self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
        self.assertEqual([e["phase"] for e in self.auth.events].count("cancelled"), 1)
        self.assertEqual(self.lab.calls, [])

    # principle P22.1
    def test_an_expiry_the_log_refuses_is_final_and_recorded_later(self):
        handle = self.approval(duration=5)
        with patch.object(self.auth, "clock", return_value=6), self.refusing():
            self.denied_without_detail(lambda: self.read(handle))
        self.denied_without_detail(lambda: self.read(handle))  # The clock steps back; the expiry holds.
        self.assertEqual([e["reason"] for e in self.auth.events], ["approved", "expired", "expired"])
        self.assertEqual(self.lab.calls, [])

    # principle P22.1
    def test_a_surrender_the_log_refuses_holds_and_is_recorded_later(self):
        handle = self.approval()
        with self.refusing():
            self.assertEqual(self.surrender(handle), {"active": False})
        self.assertEqual(self.auth._assignments[handle].state, "surrendered")
        self.surrender(handle)
        self.assertEqual([(e["phase"], e["reason"]) for e in self.auth.events[1:]],
                         [("surrender", "approved"), ("surrender", "surrendered")])

    # principle P22.1
    def test_a_write_whose_commit_check_is_unrecorded_leaves_no_commit_to_wait_for(self):
        handle = self.approval(action="metadata.write", request_key="write")
        with self.refusing(lambda event: event["phase"] == "release"):
            self.denied_without_detail(lambda: self.write(handle))
        self.assertEqual((self.auth._committing, self.auth._invoked), ({}, {}))
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")

    # principle P14.1
    def test_a_refused_denial_record_keeps_the_original_denial(self):
        # Nothing underneath may surface, and an interrupt is never turned into a denial.
        handle = self.approval()
        for fault in (OSError("private-verifier-detail"), KeyboardInterrupt()):
            with self.subTest(fault=type(fault).__name__), self.refusing(), \
                    patch.object(self.tool, "verify", side_effect=fault):
                with self.assertRaises((PermissionError, KeyboardInterrupt)) as raised:
                    self.tool.invoke(None, {"handle": handle, "action": "metadata.read", "resource": "alpha"})
                shown = "".join(traceback.format_exception(raised.exception))
                self.assertNotIn("private-", shown)
                self.assertEqual(type(raised.exception), PermissionError if type(fault) is OSError else type(fault))
        write = self.writer()
        with self.refusing(lambda event: event["phase"] == "abort"), \
                patch.object(self.tool.store, "abort", side_effect=OSError("private-store-detail")), \
                patch.object(self.tool.store, "prepare", side_effect=lambda *args: self.auth.close(
                    self.owner, write, "cancelled")), self.assertRaises(PermissionError) as raised:
            self.tool.write(self.host.worker(self.a).channel, {"handle": write, "resource": "alpha", "value": "held"})
        self.assertNotIn("private-", "".join(traceback.format_exception(raised.exception)))

    def test_only_a_change_that_stands_is_owed_a_record(self):
        with self.refusing():
            for _ in range(3):
                with self.assertRaises(PermissionError):
                    self.auth.restrict("nobody", "owner", "alpha")
        self.assertEqual(self.auth._owed, [])

    def when_logged(self, phase, act):
        """The log runs act() once, as it takes the first event of this phase."""
        pending = [act]
        self.auth.events = RefusingLog(self.auth.events, lambda event: event["phase"] == phase and pending
                                       and pending.pop()())

    # principle P22.1
    def test_a_restriction_made_while_a_grant_is_logged_still_applies(self):
        self.auth.stewards = self.STEWARDS

        def restrict():
            self.auth.restrict("organization", "organization", "alpha")

        self.when_logged("approve", restrict)
        handle = self.approval()
        self.assertEqual(self.auth._assignments[handle].state, "revoked")
        self.denied(handle)
        self.when_logged("lift", restrict)
        self.auth.lift("organization", "organization", "alpha")
        with self.assertRaises(PermissionError):
            self.approval(request_key="after-lift")

    # principle P22.1
    def test_an_interrupted_log_still_owes_the_record(self):
        handle = self.approval()
        self.when_logged("cancelled", Mock(side_effect=KeyboardInterrupt))
        with self.assertRaises(KeyboardInterrupt):
            self.auth.close(self.owner, handle, "cancelled")
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
        self.assertEqual([e["phase"] for e in self.auth.events].count("cancelled"), 1)

    # principle P22.1
    def test_a_log_that_calls_back_into_the_host_records_an_ending_once(self):
        handle = self.approval()
        self.auth.events = RefusingLog(self.auth.events, lambda event: event["phase"] == "cancelled" and self.auth.settle(
            self.owner, "alpha"))
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
        self.assertEqual([e["phase"] for e in self.auth.events].count("cancelled"), 1)

    # principle P22.1
    def test_a_restriction_ends_every_assignment_while_the_log_is_down(self):
        self.auth.stewards = self.STEWARDS
        handles = [self.approval(request_key=key) for key in ("one", "two")]
        with self.refusing(), self.assertRaises(Unconfirmed):
            self.auth.restrict("organization", "organization", "alpha")
        self.assertEqual([self.auth._assignments[handle].state for handle in handles], ["revoked"] * 2)
        self.auth.restrict("organization", "organization", "alpha")
        self.assertEqual([e["phase"] for e in self.auth.events].count("revoked"), 2)

    # principle P07.2
    def test_write_commits_once_after_two_checks(self):
        handle = self.writer()
        self.assertEqual(self.write(handle), {"committed": True})
        self.assertEqual(self.lab.statuses, {"alpha": "held", "beta": "ready"})
        request_id = self.lab.writes[0][2]
        self.assertEqual(self.lab.writes, [("prepare", "alpha", request_id), ("commit", "alpha", request_id)])
        self.assertEqual(
            [(e["phase"], e["decision"], e["operation"]) for e in self.auth.events if e["request_id"] == request_id],
            [("invoke", "allow", "metadata.write"), ("release", "allow", "metadata.write")])
        self.assertEqual(self.lab.calls, [])
        # A committed write cannot be reported as failed later.
        events = len(self.auth.events)
        self.auth.fail(handle, request_id)
        self.assertEqual(len(self.auth.events), events)

    def interrupted_write(self, handle, interrupt, reason):
        """Pause after the store stages the value, interrupt, then let the write reach its commit check."""
        entered, resume = Event(), Event()
        prepare = self.lab.prepare

        def paused(resource, value, request_id):
            staged = prepare(resource, value, request_id)
            entered.set()
            self.assertTrue(resume.wait(5))
            return staged

        with patch.object(self.lab, "prepare", paused), ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.write, handle)
            try:
                self.assertTrue(entered.wait(5))
                interrupt()
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.assertEqual([step for step, _, _ in self.lab.writes], ["prepare", "abort"])
        self.assertEqual(self.lab.statuses["alpha"], "ready")
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("release", reason))

    # principle P07.2
    def test_cancellation_before_commit_aborts_the_write(self):
        handle = self.writer()
        self.interrupted_write(handle, lambda: self.auth.close(self.owner, handle, "cancelled"), "cancelled")
        self.denied_write(handle)

    # principle P07.2
    def test_suspension_before_commit_aborts_the_write_even_once_resumed(self):
        self.auth.stewards = self.STEWARDS
        handle = self.writer()

        def suspend_and_resume():
            self.auth.suspend("organization", "organization", "alpha")
            self.auth.lift("organization", "organization", "alpha")
            self.auth.resume(self.owner, handle)

        self.interrupted_write(handle, suspend_and_resume, "suspended")
        self.assertEqual(self.write(handle), {"committed": True})

    # principle P07 P30
    def test_a_failed_prepare_or_commit_is_kept_for_review(self):
        self.auth.recovery = {"alpha": "review"}
        for step in ("prepare", "commit"):
            with self.subTest(step=step):
                handle = self.approval(action="metadata.write", request_key=f"write-{step}")

                def failing(*args):
                    raise ZeroDivisionError("store failed")

                with patch.object(self.lab, step, failing), self.assertRaises(ZeroDivisionError):
                    self.write(handle)
                self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]),
                                 ("failed", "review_required"))
                self.denied_write(handle)
                self.assertEqual(self.auth.events[-1]["reason"], "review_required")
                self.auth.review(self.owner, handle)
                self.assertEqual(self.write(handle), {"committed": True})

    # principle P07.2
    def test_expiry_before_commit_aborts_the_write(self):
        handle = self.writer(duration=10)
        prepare = self.lab.prepare

        def slow(resource, value, request_id):
            self.lab.now = 10
            return prepare(resource, value, request_id)

        with patch.object(self.lab, "prepare", slow):
            self.denied_write(handle, staged=1)
        self.assertEqual(self.lab.statuses["alpha"], "ready")
        self.assertEqual(self.auth.events[-1]["reason"], "expired")

    def paused_commit(self):
        """Hold the next commit after its commit check passed, until the returned event is set."""
        entered, resume = Event(), Event()
        commit = self.lab.commit

        def paused(staged):
            entered.set()
            self.assertTrue(resume.wait(5))
            commit(staged)

        return patch.object(self.lab, "commit", paused), entered, resume

    # principle P07
    def test_an_ending_waits_for_a_commit_already_decided(self):
        self.auth.stewards = self.STEWARDS
        enders = [
            ("cancel", "alpha", lambda handle: self.auth.close(self.owner, handle, "cancelled")),
            ("surrender", "alpha", lambda handle: self.auth.surrender(self.a, handle, "host")),
            ("suspend", "beta", lambda handle: self.auth.suspend("beta-owner", "owner", "beta")),
            ("restrict", "alpha", lambda handle: self.auth.restrict("organization", "organization", "alpha")),
        ]
        for name, resource, end in enders:
            with self.subTest(ender=name):
                handle = self.approval(action="metadata.write", resource=resource, request_key=f"write-{name}")
                start = len(self.lab.writes)
                paused, entered, resume = self.paused_commit()

                def acknowledged(handle=handle, end=end):
                    end(handle)
                    # What the store had done when the ending was acknowledged.
                    return self.lab.writes[-1][0]

                with paused, ThreadPoolExecutor(2) as executor:
                    write = executor.submit(self.write, handle, resource=resource)
                    try:
                        self.assertTrue(entered.wait(5))
                        ending = executor.submit(acknowledged)
                        with self.assertRaises(TimeoutError):
                            ending.result(timeout=0.3)
                    finally:
                        resume.set()
                    self.assertEqual(write.result(timeout=5), {"committed": True})
                    self.assertEqual(ending.result(timeout=5), "commit")
                self.assertEqual([step for step, _, _ in self.lab.writes[start:]], ["prepare", "commit"])
                self.assertNotIn("failed", [e["phase"] for e in self.auth.events])
                self.denied_write(handle, resource=resource)

    # principle P07
    def test_an_ending_waits_only_for_its_own_commits(self):
        self.auth.stewards = self.STEWARDS
        alpha = self.writer()
        beta = self.approval(action="metadata.write", resource="beta", request_key="write-beta")
        peer = self.approval(action="metadata.write", worker=self.b, recipient=self.b, request_key="write-peer")
        paused, entered, resume = self.paused_commit()
        with patch("jitaa.authorization.COMMIT_WAIT", 5), paused, ThreadPoolExecutor(1) as executor:
            write = executor.submit(self.write, beta, resource="beta")
            try:
                self.assertTrue(entered.wait(5))
                # Another assignment's commit holds up neither a closure nor a restriction elsewhere.
                with ThreadPoolExecutor(1) as other:
                    self.assertEqual(other.submit(self.auth.close, self.owner, alpha, "cancelled").result(timeout=1),
                                     "cancelled")
                    other.submit(self.auth.surrender, self.b, peer, "host").result(timeout=1)
                    other.submit(self.auth.restrict, "organization", "organization", "alpha").result(timeout=1)
            finally:
                resume.set()
            self.assertEqual(write.result(timeout=5), {"committed": True})
        self.assertNotIn("failed", [e["phase"] for e in self.auth.events])

    def enders(self):
        """The four endings that wait for a commit, each for one grant of worker A on alpha."""
        return {
            "cancel": lambda handle: self.auth.close(self.owner, handle, "cancelled"),
            "surrender": lambda handle: self.auth.surrender(self.a, handle, "host"),
            "suspend": lambda handle: self.auth.suspend("organization", "organization", "alpha"),
            "restrict": lambda handle: self.auth.restrict("organization", "organization", "alpha"),
        }

    def use(self, handle, value=None, resource="alpha"):
        """A read, or a write of `value`, on worker A's own channel while its process is busy with another call."""
        channel, message = self.host.worker(self.a).channel, {"handle": handle, "resource": resource}
        if value is None:
            return self.tool.invoke(channel, {**message, "action": "metadata.read"})
        return self.tool.write(channel, {**message, "value": value})

    @contextmanager
    def held_commit(self, handle):
        """Hold the commit of a first write under `handle`. Yields a pool, that write and `waits(end)`, which starts an
        ending and returns once it waits. The store never says what became of the write, so only its commit does."""
        entered, asked, resume = Event(), Event(), Event()
        commit = self.lab.commit

        def paused(staged):
            if not entered.is_set():
                entered.set()
                self.assertTrue(resume.wait(15))
            commit(staged)

        def waits(end, patience=10):
            asked.clear()
            with patch("jitaa.authorization.COMMIT_WAIT", patience):
                ending = pool.submit(end)
                self.assertTrue(asked.wait(5))
            return ending

        with patch.object(self.lab, "commit", paused), ThreadPoolExecutor(5) as pool, \
                patch.object(self.lab, "revoke", lambda request_id: asked.set(), create=True):
            try:
                first = pool.submit(self.use, handle, "first")
                self.assertTrue(entered.wait(5))
                yield pool, first, waits
            finally:
                resume.set()

    # principle P07.1 P07.2 P22.1
    def test_a_grant_starts_nothing_new_while_its_ending_waits(self):
        # PFL-254: the ending waits with the lock released, and the grant stayed usable until the wait was over.
        self.auth.stewards = self.STEWARDS
        for name, end in self.enders().items():
            with self.subTest(ender=name):
                writer = self.approval(action="metadata.write", request_key=f"write-{name}")
                reader = self.approval(request_key=f"read-{name}")
                grants = [event["assignment"] for event in self.auth.events[-2:]]
                beta = self.approval(resource="beta", request_key=f"beta-{name}")
                both = name in ("suspend", "restrict")  # They cover every grant on the resource.
                staged, answered, go = Event(), Event(), Event()
                prepare = self.lab.prepare

                def prepared(resource, value, request_id):
                    kept = prepare(resource, value, request_id)
                    if value == "staged":
                        staged.set()
                        self.assertTrue(go.wait(15))
                    return kept

                def provider(resource, request_id):
                    result = self.lab.metadata(resource, request_id)
                    if not answered.is_set():
                        answered.set()
                        self.assertTrue(go.wait(15))
                    return result

                self.tool.provider = provider
                writes, calls, told = len(self.lab.writes), len(self.lab.calls), len(self.auth.events)
                steps = lambda: [step for step, _, _ in self.lab.writes[writes:]]
                with self.held_commit(writer) as (pool, first, waits), patch.object(self.lab, "prepare", prepared):
                    try:
                        second = pool.submit(self.use, writer, "staged")
                        self.assertTrue(staged.wait(5))
                        pending = pool.submit(self.use, reader)
                        self.assertTrue(answered.wait(5))
                        ending = waits(lambda: end(writer))
                        # Nothing new reaches the store or the provider.
                        with suppress(PermissionError):
                            self.use(writer, "third")
                        self.assertEqual((steps(), len(self.lab.calls) - calls), (["prepare", "prepare"], 1))
                        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]),
                                         ("invoke", "authority_unavailable"))
                        go.set()
                        # What was staged is aborted, and what was read is not released.
                        self.assertIsInstance(second.exception(timeout=5), PermissionError)
                        self.assertEqual(steps(), ["prepare", "prepare", "abort"])
                        if both:
                            self.assertIsInstance(pending.exception(timeout=5), PermissionError)
                            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                                self.use(reader)
                            self.assertEqual(len(self.lab.calls) - calls, 1)
                        else:  # The worker's other grant on the same resource.
                            self.assertEqual(pending.result(timeout=5), {"region": "east"})
                            self.assertEqual(self.use(reader), {"region": "east"})
                        self.assertEqual(self.use(beta, resource="beta"), {"region": "west"})
                        self.assertFalse(ending.done())
                    finally:
                        go.set()
                # The write that was already committing keeps its receipt, and nothing landed over it.
                self.assertEqual(first.result(timeout=5), {"committed": True})
                ending.result(timeout=5)
                self.assertEqual((steps(), self.lab.statuses["alpha"]),
                                 (["prepare", "prepare", "abort", "commit"], "first"))
                self.assertEqual(self.told(self.auth, self.lab.writes[writes][2]),
                                 [("invoke", "approved"), ("release", "approved")])
                self.assertEqual(self.told(self.auth, self.lab.writes[writes + 1][2]),
                                 [("invoke", "approved"), ("release", "authority_unavailable")])
                ended = {"cancel": "cancelled", "surrender": "surrender", "suspend": "suspended", "restrict": "revoked"}
                self.assertEqual([event["assignment"] for event in self.auth.events[told:]
                                  if event["phase"] == ended[name] and event["assignment"] in grants], grants[:1 + both])
                self.denied_write(writer)
                self.assertEqual(self.auth.events[-1]["reason"],
                                 "surrendered" if name == "surrender" else ended[name])
            with suppress(PermissionError):  # Also after a failure, so the next ending starts from the same state.
                self.auth.lift("organization", "organization", "alpha")

    # principle P07.1 P31.3
    def test_an_ending_by_someone_who_may_not_end_the_grant_stops_nothing(self):
        self.auth.stewards = self.STEWARDS
        strangers = {
            "cancel": lambda handle: self.auth.close("backup", handle, "cancelled"),
            "surrender": lambda handle: self.auth.surrender(self.b, handle, "host"),
            "suspend": lambda handle: self.auth.suspend("beta-owner", "owner", "alpha"),
            "restrict": lambda handle: self.auth.restrict("beta-owner", "owner", "alpha"),
        }
        writer, reader = self.writer(), self.approval(request_key="read")
        with self.held_commit(writer) as (pool, first, _), patch("jitaa.authorization.COMMIT_WAIT", 10):
            for name, end in strangers.items():
                with self.subTest(ender=name):
                    # It is refused without the wait in which it could stop the grant.
                    self.assertIsInstance(pool.submit(end, writer).exception(timeout=5), PermissionError)
                    self.assertEqual(self.use(writer, name), {"committed": True})
                    self.assertEqual(self.use(reader), {"region": "east"})
        self.assertEqual(first.result(timeout=5), {"committed": True})

    # principle P07.1 P22
    def test_a_refused_ending_leaves_its_grants_usable(self):
        blind = set()  # The threads for which the clock fails.
        with patch.object(self.lab, "clock", lambda: float("nan") if get_ident() in blind else self.lab.now):
            self.restart_authority()
        self.auth.stewards = self.STEWARDS
        for name, end in self.enders().items():
            with self.subTest(ender=name):
                writer = self.approval(action="metadata.write", request_key=f"write-{name}")
                reader = self.approval(request_key=f"read-{name}")

                def refused():
                    blind.add(get_ident())
                    try:
                        end(writer)
                    finally:
                        blind.clear()

                with self.held_commit(writer) as (_, first, waits):
                    ending, writes = waits(refused), len(self.lab.writes)
                    with self.assertRaises(PermissionError):
                        self.use(writer, "second")
                    self.assertEqual(len(self.lab.writes), writes)
                self.assertEqual(first.result(timeout=5), {"committed": True})
                self.assertIsInstance(ending.exception(timeout=5), (PermissionError, ValueError))
                self.assertEqual(self.status(writer), {"active": True})
                self.assertEqual(self.write(writer), {"committed": True})
                self.assertEqual(self.read(reader), {"region": "east"})

    # principle P07.1 P22
    def test_an_interrupted_ending_leaves_its_grants_usable(self):
        self.auth.stewards = self.STEWARDS
        for name, end in self.enders().items():
            with self.subTest(ender=name):
                writer = self.approval(action="metadata.write", request_key=f"write-{name}")

                def interrupted(settled, patience):
                    self.assertFalse(settled())
                    with self.assertRaises(PermissionError):
                        self.use(writer, "second")
                    raise KeyboardInterrupt

                with self.held_commit(writer) as (_, first, _):
                    with patch.object(self.auth._commits_done, "wait_for", interrupted), \
                            self.assertRaises(KeyboardInterrupt):
                        end(writer)
                    self.assertEqual(self.use(writer, "third"), {"committed": True})
                self.assertEqual(first.result(timeout=5), {"committed": True})

    # principle P07.1 P22
    def test_an_ending_that_is_over_leaves_the_grants_of_another_that_waits_stopped(self):
        self.auth.stewards = self.STEWARDS
        writer, reader = self.writer(), self.approval(request_key="read")
        with self.held_commit(writer) as (_, first, waits):
            other = waits(lambda: self.auth.restrict("organization", "organization", "alpha"), 3)
            over = waits(lambda: self.auth.suspend("alpha-owner", "owner", "alpha"), 0.2)
            self.assertIsInstance(over.exception(timeout=5), Unconfirmed)
            self.auth.lift("alpha-owner", "owner", "alpha")
            self.auth.resume(self.owner, reader)  # Active again, and still covered by the restriction that waits.
            with self.assertRaises(PermissionError):
                self.use(reader)
            self.assertEqual(self.lab.calls, [])
            self.assertFalse(other.done())
        self.assertIsInstance(first.exception(timeout=5), PermissionError)  # The suspension gave it up (PFL-152).
        other.result(timeout=5)
        self.denied(reader)
        self.assertEqual(self.auth.events[-1]["reason"], "revoked")

    def late_commit(self, handle, resource, during):
        """Run one write whose commit is held while `during` runs; return what the worker got and its request ID."""
        paused, entered, resume = self.paused_commit()
        with patch("jitaa.authorization.COMMIT_WAIT", 0.2), paused, ThreadPoolExecutor(1) as executor:
            write = executor.submit(self.write, handle, resource=resource)
            try:
                self.assertTrue(entered.wait(5))
                during()
            finally:
                resume.set()
            try:
                reply = write.result(timeout=5)
            except PermissionError as denial:
                reply = denial
        return reply, self.lab.writes[-1][2]

    # principle P20.3 P07
    def test_a_commit_whose_order_against_an_ending_is_unknown_is_quarantined(self):
        # PFL-152: a commit still running when an ending stopped waiting for it gave the worker a receipt after its
        # assignment ended, though nothing showed which came first.
        self.auth.stewards = self.STEWARDS
        enders = [
            ("cancel", "alpha", lambda handle: self.auth.close(self.owner, handle, "cancelled")),
            ("surrender", "alpha", lambda handle: self.auth.surrender(self.a, handle, "host")),
            ("restrict", "alpha", lambda handle: self.auth.restrict("organization", "organization", "alpha")),
            # Resumed before the commit returns: the assignment is active again, and the order is still unknown.
            ("suspend", "beta", lambda handle: (self.auth.suspend("beta-owner", "owner", "beta"),
                                                self.auth.lift("beta-owner", "owner", "beta"),
                                                self.auth.resume(self.owner, handle))),
        ]
        for name, resource, end in enders:
            with self.subTest(ender=name):
                handle = self.approval(action="metadata.write", resource=resource, request_key=f"late-{name}")
                reply, request_id = self.late_commit(handle, resource, lambda: end(handle))
                # The worker gets the same denial as any refused write, not a receipt.
                self.assertIsInstance(reply, PermissionError)
                self.assertEqual(str(reply), "Access denied")
                # The effect may have landed. The outcome is kept as a failure and the receipt marked quarantined.
                self.assertEqual(self.lab.statuses[resource], "held")
                self.assertEqual([(e["phase"], e["reason"]) for e in self.auth.events
                                  if e["request_id"] == request_id],
                                 [("invoke", "approved"), ("release", "approved"), ("failed", "retry_permitted"),
                                  ("commit", "quarantined")])
                self.lab.statuses[resource] = "ready"

    # principle P20.3
    def test_a_commit_that_returns_past_its_deadline_or_without_a_clock_is_quarantined(self):
        # A commit that returns in time, on a working clock, is acknowledged once.
        handle = self.approval(action="metadata.write", request_key="in-time")
        reply, request_id = self.late_commit(handle, "alpha", lambda: setattr(self.lab, "now", 1))
        self.assertEqual(reply, {"committed": True})
        self.assertNotIn("commit", [e["phase"] for e in self.auth.events if e["request_id"] == request_id])
        # One that returns at or past the deadline lapsed at an unknown point against it.
        for index, reading in enumerate((EXAMPLE["duration"], EXAMPLE["duration"] + 1)):
            with self.subTest(reading=reading):
                self.lab.now = 0
                handle = self.approval(action="metadata.write", request_key=f"late-{index}")
                reply, request_id = self.late_commit(handle, "alpha", lambda: setattr(self.lab, "now", reading))
                self.assertIsInstance(reply, PermissionError)
                self.assertEqual([(e["phase"], e["reason"]) for e in self.auth.events
                                  if e["request_id"] == request_id][-2:],
                                 [("failed", "retry_permitted"), ("commit", "quarantined")])
        # One that returns with no usable reading cannot be placed at all. SQLite cannot date the failure and fences.
        self.lab.now = 0
        handle = self.approval(action="metadata.write", request_key="no-clock")
        reply, request_id = self.late_commit(handle, "alpha", lambda: setattr(self.lab, "now", float("nan")))
        self.assertIsInstance(reply, PermissionError)
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"], self.auth.events[-1]["time"]),
                         ("commit", "quarantined", None))

    # principle P07.2 P22
    def test_an_ending_is_acknowledged_only_once_the_store_has_decided_its_writes(self):
        self.auth.stewards = self.STEWARDS
        enders = {
            "cancel": lambda handle: self.auth.close(self.owner, handle, "cancelled"),
            "suspend": lambda handle: self.auth.suspend("beta-owner", "owner", "beta"),
            "restrict": lambda handle: self.auth.restrict("beta-owner", "owner", "beta"),
        }

        def silent(request_id):
            raise TimeoutError("store unreachable")

        for name, end in enders.items():
            for answer in ("revoked", "committed", "unsure", silent):
                label = answer if type(answer) is str else "silent"
                with self.subTest(ender=name, answer=label):
                    handle = self.approval(action="metadata.write", resource="beta", request_key=f"{name}-{label}")
                    asked = []

                    def revoke(request_id):
                        asked.append(request_id)
                        return answer(request_id) if callable(answer) else answer

                    known = answer in ("revoked", "committed")

                    def during():
                        if known:
                            end(handle)
                            return
                        with self.assertRaises(Unconfirmed):
                            end(handle)
                        # The host stopped this worker anyway, and asking again gets the same honest answer.
                        with self.assertRaises(PermissionError):
                            self.tool.write(self.host.worker(self.a).channel,
                                            {"handle": handle, "resource": "beta", "value": "again"})
                        with self.assertRaises(Unconfirmed):
                            self.auth.close(self.owner, handle, "cancelled")

                    with patch.object(self.lab, "revoke", revoke, create=True):
                        reply, request_id = self.late_commit(handle, "beta", during)
                        self.assertIsInstance(reply, PermissionError)
                        self.assertEqual(set(asked), {request_id})
                        # The commit has since returned, so nothing is unknown and the ending is confirmed.
                        self.auth.close(self.owner, handle, "cancelled")
                    failed = [e["phase"] for e in self.auth.events if e["request_id"] == request_id].count("failed")
                    self.assertEqual(failed, 0 if answer == "revoked" else 1)
                    self.assertEqual((self.auth._fences, self.auth._late, self.auth._committing, self.auth._ending),
                                     ({}, {}, {}, set()))
                    if name != "cancel":
                        self.auth.lift("beta-owner", "owner", "beta")

    # principle P07 P30
    def test_a_refusal_that_answers_after_the_commit_fails_leaves_nothing_to_review(self):
        self.auth.recovery, self.auth.stewards = {"alpha": "review"}, self.STEWARDS
        handle, committing, asked = self.writer(), Event(), Event()

        def commit(staged):
            committing.set()
            self.assertTrue(asked.wait(5))
            raise ZeroDivisionError("refused by the store")

        def revoke(request_id):
            asked.set()
            time.sleep(0.2)  # The commit's error reaches the host first.
            return "revoked"

        with patch.object(self.lab, "revoke", revoke, create=True), patch.object(self.lab, "commit", commit), \
                ThreadPoolExecutor(1) as executor:
            write = executor.submit(self.write, handle)
            self.assertTrue(committing.wait(5))
            self.auth.suspend("organization", "organization", "alpha")
            self.assertIsInstance(write.exception(timeout=5), PermissionError)
        self.assertNotIn("failed", [e["phase"] for e in self.auth.events])

    # principle P07 P14
    def test_a_lost_refusal_does_not_show_the_worker_the_stores_error(self):
        handle, committing, lost = self.writer(), Event(), Event()

        def commit(staged):
            committing.set()
            self.assertTrue(lost.wait(5))
            with self.auth._lock:
                self.assertTrue(self.auth._commits_done.wait_for(lambda: not self.auth._asking, 1))
            raise ZeroDivisionError("refused by the store")

        def revoke(request_id):
            if lost.is_set():
                return "revoked"
            lost.set()
            raise TimeoutError("reply lost")

        with patch.object(self.lab, "revoke", revoke, create=True), patch.object(self.lab, "commit", commit), \
                ThreadPoolExecutor(1) as executor:
            write = executor.submit(self.write, handle)
            self.assertTrue(committing.wait(5))
            self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
            self.assertIsInstance(write.exception(timeout=5), PermissionError)
        self.assertEqual(self.auth._ending, set())
        self.assertNotIn("failed", [e["phase"] for e in self.auth.events])

    # principle P07.2 P22
    def test_an_ending_applies_when_the_store_cannot_be_asked(self):
        handle = self.writer()

        def during():
            with patch("jitaa.authorization.Thread.start", side_effect=RuntimeError("can't start new thread")):
                with self.assertRaises(Unconfirmed):
                    self.auth.close(self.owner, handle, "cancelled")
            self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")

        with patch.object(self.lab, "revoke", lambda request_id: "revoked", create=True):
            self.assertIsInstance(self.late_commit(handle, "alpha", during)[0], PermissionError)

    # principle P07 P14
    def test_a_worker_cannot_pile_up_questions_to_a_hung_store(self):
        handle, asked, answer = self.writer(), [], Event()

        def hung(request_id):
            asked.append(request_id)
            answer.wait(5)
            return "revoked"

        def during():
            for _ in range(4):
                self.auth.surrender(self.a, handle, "host")
            self.assertEqual(len(asked), 1)
            answer.set()
            self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "surrendered")

        with patch.object(self.lab, "revoke", hung, create=True):
            self.late_commit(handle, "alpha", during)
        self.assertEqual(self.auth._asking, set())

    # principle P07 P22
    def test_a_lift_does_not_refuse_a_write_in_flight(self):
        self.auth.stewards, asked = self.STEWARDS, []
        handle = self.writer()
        with patch.object(self.lab, "revoke", lambda request_id: asked.append(request_id) or "revoked", create=True):
            reply, _ = self.late_commit(handle, "alpha",
                                        lambda: self.auth.lift("organization", "organization", "alpha"))
        self.assertEqual((reply, asked), ({"committed": True}, []))

    # principle P07 P30
    def test_a_failed_commit_is_settled_without_waiting_for_an_ending(self):
        handle = self.writer()
        with patch.object(self.lab, "revoke", lambda request_id: "revoked", create=True), \
                patch.object(self.lab, "commit", side_effect=TimeoutError("reply lost")):
            with self.assertRaises(TimeoutError):
                self.write(handle)
            with self.auth._lock:
                self.assertTrue(self.auth._commits_done.wait_for(lambda: not self.auth._late, 5))
        self.assertEqual(self.auth._fences, {})

    # principle P07 P30
    def test_a_write_the_store_refused_leaves_nothing_to_review(self):
        self.auth.recovery = {"alpha": "review"}
        self.auth.stewards = self.STEWARDS
        handle, committing, refused = self.writer(), Event(), Event()

        def commit(staged):
            committing.set()
            self.assertTrue(refused.wait(5))
            raise ZeroDivisionError("refused by the store")

        def suspend():
            self.assertTrue(committing.wait(5))
            self.auth.suspend("organization", "organization", "alpha")
            refused.set()

        with patch.object(self.lab, "revoke", lambda request_id: "revoked", create=True):
            with patch.object(self.lab, "commit", commit), ThreadPoolExecutor(1) as executor:
                suspension = executor.submit(suspend)
                with self.assertRaises(PermissionError):  # Not the store's error: like any other refusal (P14).
                    self.write(handle)
                suspension.result(timeout=5)
            self.assertNotIn("failed", [e["phase"] for e in self.auth.events])
            self.auth.lift("organization", "organization", "alpha")
            self.auth.resume(self.owner, handle)
            self.assertEqual(self.write(handle), {"committed": True})
            # A write denied at its commit check never reached the store, so there is nothing to refuse later.
            prepare = self.lab.prepare

            def cancelled(*args):
                self.auth.close(self.owner, handle, "cancelled")
                return prepare(*args)

            with patch.object(self.lab, "prepare", cancelled):
                self.denied_write(handle, staged=1)
        self.assertEqual((self.auth._fences, self.auth._late), ({}, {}))

    # principle P07 P30
    def test_a_failed_commit_keeps_its_ending_unconfirmed_until_the_store_answers(self):
        handle = self.writer()

        def lost(staged):
            raise TimeoutError("reply lost")

        def revoke(request_id):
            if not reachable:
                raise TimeoutError("store unreachable")
            return "revoked"

        reachable = False
        with patch.object(self.lab, "revoke", revoke, create=True), patch.object(self.lab, "commit", lost), \
                patch("jitaa.authorization.COMMIT_WAIT", 0.2):
            with self.assertRaises(TimeoutError):
                self.write(handle)
            # The write is over for the host, yet the store may still land it.
            with self.assertRaises(Unconfirmed):
                self.auth.close(self.owner, handle, "cancelled")
        reachable = True
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
        self.assertEqual((self.auth._fences, self.auth._late), ({}, {}))

    # principle P07 P30
    def test_a_refused_write_needs_no_review_even_without_an_ending(self):
        handle = self.writer()
        with patch.object(self.lab, "revoke", lambda request_id: "revoked", create=True):
            self.auth.recovery = {"alpha": "review"}
            with patch.object(self.lab, "commit", side_effect=TimeoutError("refused by the store")):
                with self.assertRaises(TimeoutError):
                    self.write(handle)
            self.assertNotIn("failed", [e["phase"] for e in self.auth.events])
            self.assertEqual(self.write(handle), {"committed": True})
            # An earlier failure that nothing settled still needs its review.
            self.auth.recovery = {}
            with patch.object(self.lab, "prepare", side_effect=TimeoutError("staging failed")):
                with self.assertRaises(TimeoutError):
                    self.write(handle)
            with patch.object(self.lab, "commit", side_effect=TimeoutError("refused by the store")):
                with self.assertRaises(TimeoutError):
                    self.write(handle)
            self.auth.recovery = {"alpha": "review"}
            self.denied_write(handle)
            self.assertEqual(self.auth.events[-1]["reason"], "review_required")

    # principle P07 P14
    def test_an_undecided_write_blocks_the_next_one_until_the_store_answers(self):
        handle, asked, answer = self.writer(), [], []

        def revoke(request_id):
            asked.append(request_id)
            if not answer:
                raise TimeoutError("store unreachable")
            return answer[0]

        def settled(check):
            with self.auth._lock:
                self.assertTrue(self.auth._commits_done.wait_for(check, 5))

        with patch.object(self.lab, "revoke", revoke, create=True):
            with patch.object(self.lab, "commit", side_effect=TimeoutError("reply lost")):
                with self.assertRaises(TimeoutError):
                    self.write(handle)
                for _ in range(5):
                    self.denied_write(handle)
                    self.assertEqual(self.auth.events[-1]["reason"], "outcome_unknown")
                    settled(lambda: not self.auth._asking)
            self.assertEqual((len(self.auth._late), len(set(asked))), (1, 1))
            # The denied write asks again, so an outage does not lock the worker out for good.
            answer.append("revoked")
            self.denied_write(handle)
            settled(lambda: not self.auth._late)
            self.assertEqual(self.write(handle), {"committed": True})

    # principle P07 P06
    def test_a_write_already_staged_does_not_commit_past_an_undecided_one(self):
        handle, prepare = self.writer(), self.lab.prepare

        def silent(request_id):
            raise TimeoutError("store unreachable")

        def overtaken(*args):
            with patch.object(self.lab, "prepare", prepare), \
                    patch.object(self.lab, "commit", side_effect=TimeoutError("reply lost")):
                with self.assertRaises(TimeoutError):
                    self.tool.write(self.host.worker(self.a).channel,
                                    {"handle": handle, "resource": "alpha", "value": "first"})
            return prepare(*args)

        with patch.object(self.lab, "revoke", silent, create=True), patch.object(self.lab, "prepare", overtaken):
            with self.assertRaises(PermissionError):
                self.write(handle)
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]),
                         ("release", "outcome_unknown"))
        self.assertEqual(self.lab.writes[-1][0], "abort")

    # principle P07 P30
    def test_no_write_starts_while_the_store_is_still_being_asked(self):
        # Otherwise the second write gets a receipt and the first, still undecided, lands over it.
        for recovery in ({}, {"alpha": "review"}):
            for answer in ("committed", "revoked"):
                with self.subTest(recovery=recovery, answer=answer):
                    self.auth.recovery = recovery
                    handle = self.approval(action="metadata.write", request_key=f"{answer}-{len(recovery)}")
                    asked, resume = Event(), Event()

                    def revoke(request_id):
                        asked.set()
                        self.assertTrue(resume.wait(5))
                        return answer

                    with patch.object(self.lab, "revoke", revoke, create=True), ThreadPoolExecutor(1) as executor:
                        with patch.object(self.lab, "commit", side_effect=TimeoutError("reply lost")):
                            first = executor.submit(self.write, handle)
                            self.assertTrue(asked.wait(5))
                        try:
                            with self.assertRaises(PermissionError):
                                self.tool.write(self.host.worker(self.a).channel,
                                                {"handle": handle, "resource": "alpha", "value": "second"})
                            self.assertEqual(self.auth.events[-1]["reason"], "outcome_unknown")
                        finally:
                            resume.set()
                        self.assertIsInstance(first.exception(timeout=5), TimeoutError)
                    self.assertEqual(self.auth._failing, {})
                    if answer == "committed" and recovery:
                        self.denied_write(handle)
                    else:
                        self.assertEqual(self.write(handle), {"committed": True})

    # principle P07 P30
    def test_an_interrupt_while_the_store_is_asked_still_keeps_the_failure(self):
        handle = self.writer()
        with patch.object(self.lab, "revoke", side_effect=TimeoutError("unreachable"), create=True), \
                patch.object(self.lab, "commit", side_effect=TimeoutError("reply lost")), \
                patch.object(self.auth._commits_done, "wait_for", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.tool.write(self.host.worker(self.a).channel,
                                {"handle": handle, "resource": "alpha", "value": "held"})
        self.assertEqual([e["phase"] for e in self.auth.events].count("failed"), 1)
        self.assertEqual((self.auth._committing, len(self.auth._late)), ({}, 1))

    # principle P07 P28
    def test_a_suspension_outranks_an_undecided_write_at_the_commit_check(self):
        # Replay expects `suspended` for any release whose invoke came before a suspension (PFL-120).
        self.auth.stewards = self.STEWARDS
        handle, prepare = self.writer(), self.lab.prepare

        def overtaken(*args):
            with patch.object(self.lab, "prepare", prepare), \
                    patch.object(self.lab, "commit", side_effect=TimeoutError("reply lost")):
                with self.assertRaises(TimeoutError):
                    self.tool.write(self.host.worker(self.a).channel,
                                    {"handle": handle, "resource": "alpha", "value": "first"})
            with self.assertRaises(Unconfirmed):
                self.auth.suspend("organization", "organization", "alpha")
            self.auth.lift("organization", "organization", "alpha")
            self.auth.resume(self.owner, handle)
            return prepare(*args)

        with patch("jitaa.authorization.COMMIT_WAIT", 0.2), patch.object(self.lab, "prepare", overtaken), \
                patch.object(self.lab, "revoke", side_effect=TimeoutError("unreachable"), create=True):
            with self.assertRaises(PermissionError):
                self.write(handle)
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("release", "suspended"))

    # principle P07 P22
    def test_an_ending_asks_again_when_an_older_question_fails(self):
        handle, first, asked = self.writer(), Event(), []

        def revoke(request_id):
            asked.append(request_id)
            if len(asked) > 1:
                return "revoked"
            self.assertTrue(first.wait(5))
            raise TimeoutError("reply lost")

        def during():
            with self.auth._lock:
                self.auth._ask(next(iter(self.auth._committing)))  # An older question is still running.
            Timer(0.05, first.set).start()
            self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")

        with patch.object(self.lab, "revoke", revoke, create=True):
            self.assertIsInstance(self.late_commit(handle, "alpha", during)[0], PermissionError)
        self.assertEqual(len(asked), 2)

    # principle P07 P22
    def test_a_write_that_starts_during_an_ending_is_asked_about_at_once(self):
        self.auth.stewards = self.STEWARDS
        handle, asked, started = self.writer(), [], []

        def revoke(request_id):
            asked.append(time.monotonic())
            if len(asked) == 1:  # Approved while the ending waits: what it covered before that starts nothing (PFL-254).
                other = self.approval(action="metadata.write", worker=self.b, recipient=self.b, request_key="write-2")
                started.append(executor.submit(self.write, other, caller=self.b))
                time.sleep(1)
            return "revoked"

        paused, entered, resume = self.paused_commit()
        with patch.object(self.lab, "revoke", revoke, create=True), paused, ThreadPoolExecutor(2) as executor:
            started.append(executor.submit(self.write, handle))
            try:
                self.assertTrue(entered.wait(5))
                self.auth.restrict("organization", "organization", "alpha")
            finally:
                resume.set()
            for write in started:
                self.assertIsInstance(write.exception(timeout=5), PermissionError)
        self.assertEqual(len(asked), 2)
        self.assertLess(asked[1] - asked[0], 1)

    # principle P07
    def test_a_question_that_exits_does_not_block_the_next_one(self):
        handle = self.writer()
        with patch.object(self.lab, "commit", side_effect=TimeoutError("reply lost")), \
                patch.object(self.lab, "revoke", side_effect=SystemExit, create=True), \
                patch("jitaa.authorization.COMMIT_WAIT", 0.2):
            with self.assertRaises(TimeoutError):
                self.write(handle)
        self.assertEqual(self.auth._asking, set())

    # principle P07 P14
    def test_an_ended_write_never_shows_the_worker_the_stores_error(self):
        handle = self.writer()

        def late(staged):
            self.lab.now = EXAMPLE["duration"]
            raise TimeoutError("store detail")

        with patch.object(self.lab, "commit", late), self.assertRaises(PermissionError):
            self.write(handle)
        self.lab.now = 0
        handle, prepare = self.approval(action="metadata.write", request_key="write-2"), self.lab.prepare

        def cancelled(*args):
            self.auth.close(self.owner, handle, "cancelled")
            return prepare(*args)

        with patch.object(self.lab, "prepare", cancelled), \
                patch.object(self.lab, "abort", side_effect=TimeoutError("store detail")):
            with self.assertRaises(PermissionError):
                self.write(handle)
        # The operator still learns that staged data may be left, without the store's message.
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("abort", "abort_failed"))
        self.assertNotIn("store detail", str(self.auth.events))

    # principle P20.3 P07
    def test_a_write_started_while_an_ending_waits_is_waited_for_or_quarantined(self):
        # Review finding on PFL-152: a restriction or suspension listed the assignments to wait for before it waited.
        # A write approved and started during the wait was not in the list, so it got a receipt after the ending.
        self.auth.stewards = self.STEWARDS
        enders = [
            # Lifted before the second commit returns: the restriction is no longer in force, and the order is unknown.
            ("restrict", "alpha", lambda handles: (self.auth.restrict("organization", "organization", "alpha"),
                                                   self.auth.lift("organization", "organization", "alpha"))),
            # Resumed before the second commit returns: active again, and the order is still unknown.
            ("suspend", "alpha", lambda handles: (self.auth.suspend("organization", "organization", "alpha"),
                                                  self.auth.lift("organization", "organization", "alpha"),
                                                  [self.auth.resume(self.owner, handle) for handle in handles])),
        ]
        commit, drain = self.lab.commit, self.auth._drain
        for name, resource, end in enders:
            with self.subTest(ender=name):
                gates = [(Event(), Event()), (Event(), Event())]
                waiting, queue = Event(), list(gates)

                def paused(staged):
                    entered, resume = queue.pop(0)
                    entered.set()
                    self.assertTrue(resume.wait(5))
                    commit(staged)

                def marked(*args):
                    waiting.set()  # The ending has chosen what to wait for and is about to wait.
                    return drain(*args)

                handles = [self.approval(action="metadata.write", resource=resource, request_key=f"first-{name}")]
                start = len(self.lab.writes)
                with patch("jitaa.authorization.COMMIT_WAIT", 0.5), patch.object(self.lab, "commit", paused), \
                        patch.object(self.auth, "_drain", marked), ThreadPoolExecutor(3) as executor:
                    try:
                        first = executor.submit(self.write, handles[0], resource=resource)
                        self.assertTrue(gates[0][0].wait(5))
                        ending = executor.submit(end, handles)
                        self.assertTrue(waiting.wait(5))
                        # No restriction is in force yet, so another worker's approval and write go ahead.
                        handles.append(self.approval(action="metadata.write", resource=resource, worker=self.b,
                                                     recipient=self.b, request_key=f"second-{name}"))
                        second = executor.submit(self.write, handles[1], resource=resource, caller=self.b)
                        self.assertTrue(gates[1][0].wait(5))
                        gates[0][1].set()
                        self.assertEqual(first.result(timeout=5), {"committed": True})
                        ending.result(timeout=5)
                    finally:
                        for _, resume in gates:
                            resume.set()
                    try:
                        reply = second.result(timeout=5)
                    except PermissionError as denial:
                        reply = denial
                # The second commit was still running when the ending stopped waiting: no receipt, a kept failure.
                self.assertIsInstance(reply, PermissionError)
                late = [entry[2] for entry in self.lab.writes[start:] if entry[0] == "prepare"][1]
                self.assertEqual([(e["phase"], e["reason"]) for e in self.auth.events if e["request_id"] == late],
                                 [("invoke", "approved"), ("release", "approved"), ("failed", "retry_permitted"),
                                  ("commit", "quarantined")])
                self.lab.statuses[resource] = "ready"

    # principle P20.3
    def test_a_commit_that_returns_to_a_committed_expiry_is_quarantined_though_the_clock_steps_back(self):
        # Review finding on PFL-152: expiry does not wait for commits. Once a status call committed the expiry, a
        # clock that stepped back before the commit returned made it look in time, and it got a receipt.
        handle = self.approval(action="metadata.write", request_key="expiring")

        def expire_then_step_back():
            # The worker's channel is busy with the write, so the host asks for it.
            self.lab.now = EXAMPLE["duration"] + 1
            self.assertEqual(self.auth.status(self.a, handle, "status-during-commit"), {"active": False})
            self.lab.now = 1

        reply, request_id = self.late_commit(handle, "alpha", expire_then_step_back)
        self.assertIsInstance(reply, PermissionError)
        self.assertEqual([(e["phase"], e["reason"]) for e in self.auth.events if e["request_id"] == request_id][-2:],
                         [("failed", "retry_permitted"), ("commit", "quarantined")])

    # principle P20.3
    def test_a_quarantined_commit_that_then_fails_is_kept_once(self):
        handle = self.writer()
        entered, resume = Event(), Event()

        def failing(staged):
            entered.set()
            self.assertTrue(resume.wait(5))
            raise OSError("store")

        with patch("jitaa.authorization.COMMIT_WAIT", 0.2), patch.object(self.lab, "commit", failing), \
                ThreadPoolExecutor(1) as executor:
            write = executor.submit(self.write, handle)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.close(self.owner, handle, "cancelled")
            finally:
                resume.set()
            with self.assertRaises(OSError):
                write.result(timeout=5)
        request_id = self.lab.writes[-1][2]
        self.assertEqual([e["phase"] for e in self.auth.events if e["request_id"] == request_id],
                         ["invoke", "release", "failed"])

    # principle P23.3
    def test_each_assignment_records_who_requested_it_apart_from_who_approved_it(self):
        # PFL-150: an approval recorded only the approving owner, so an assignment another agent asked for
        # did not say who asked. The requester is recorded, never trusted: it grants nothing.
        own = self.approval()
        asked = self.approval(request_key="asked", requester="discovery")
        self.assertEqual([(e["principal"], e["requester"]) for e in self.auth.events if e["phase"] == "approve"],
                         [(self.owner, self.owner), (self.owner, "discovery")])
        # A retry under the same key cannot change who asked.
        with self.assertRaises(ValueError):
            self.approval(request_key="asked", requester="other")
        self.assertEqual(self.approval(request_key="asked", requester="discovery"), asked)
        # Every later decision on the assignment names the same requester and approver.
        self.read(asked)
        self.denied(own, caller=self.b)
        self.assertEqual([(e["phase"], e["requester"]) for e in self.auth.events[-3:]],
                         [("invoke", "discovery"), ("release", "discovery"), ("invoke", self.owner)])
        # A name the journal can hold safely, or none: free text, a handle or a non-string is refused.
        for index, bad in enumerate(("", "Bad Name", "x" * 65, own, 7, ["discovery"])):
            with self.subTest(requester=bad), self.assertRaises(ValueError):
                self.approval(request_key=f"bad-{index}", requester=bad)
        self.assertEqual(sum(e["phase"] == "approve" for e in self.auth.events), 2)

    # principle P23.3 P30
    def test_naming_a_requester_changes_the_record_not_the_decision(self):
        # Review finding on PFL-150: the mandatory-review gate keyed on any named requester, so an owner's
        # approval of a commissioned proposal was refused where the same approval without a name passed.
        self.auth.recovery = {"alpha": "review"}
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5)}
        self.failing_handle = self.approval(reads=2)
        self.fail_next_read()
        for key, requester in (("unnamed", None), ("named-owner", self.owner), ("commissioned", "discovery")):
            with self.subTest(requester=requester):
                self.assertTrue(self.approval(request_key=key, requester=requester))
        # Only a request under a preapproval cannot step around the unreviewed failure.
        with self.assertRaises(PermissionError):
            self.host.worker(self.a).invoke(self.tool, dict(resource="alpha", request_key="preapproved"),
                                            method="request")

    # principle P07
    def test_read_and_write_approvals_do_not_cross(self):
        reader = self.approval()
        writer = self.writer()
        self.denied_write(reader)
        # The method fixes the operation: invoke reads, even when the message names the write.
        self.denied(writer)
        self.denied(writer, action="metadata.write")
        self.assertEqual((self.auth.events[-1]["principal"], self.auth.events[-1]["reason"]),
                         (self.a, "outside_assignment"))
        self.denied_write(writer, caller=self.b)
        self.denied_write(writer, resource="beta")
        for value in ("Not valid", "", "a" * 65, "../alpha"):
            self.denied_write(writer, value=value)
        self.assertEqual(self.lab.writes, [])
        self.assertEqual(self.write(writer), {"committed": True})
        self.assertEqual(self.read(reader), {"region": "east"})

    def surrender(self, handle, caller=None, **changes):
        message = dict(handle=handle, **changes)
        worker = self.host.worker(self.a if caller is None else caller)
        return worker.invoke(self.tool, message, method="surrender")

    # principle P37.2
    def test_worker_surrender_ends_only_its_assignment(self):
        primary = self.approval()
        sibling = self.approval(worker=self.b, recipient=self.b, request_key="peer")
        independent = self.approval(request_key="independent")
        self.assertEqual(self.read(primary), {"region": "east"})
        for _ in range(2):
            self.assertEqual(self.surrender(primary), {"active": False})
        ended, repeated = self.auth.events[-2:]
        self.assertEqual((ended["phase"], ended["principal"], ended["decision"], ended["reason"]),
                         ("surrender", self.a, "allow", "approved"))
        self.assertEqual((repeated["decision"], repeated["reason"]), ("deny", "surrendered"))
        self.assertEqual(ended["assignment"], self.auth.events[0]["assignment"])
        self.assertFalse(primary in json.dumps(self.auth.events), "audit included a handle")

        self.denied(primary)
        self.assertEqual(self.auth.events[-1]["reason"], "surrendered")
        # The owner sees the recorded outcome. Neither closure reopens access.
        for outcome in ("cancelled", "completed"):
            self.assertEqual(self.auth.close(self.owner, primary, outcome), "surrendered")
        self.denied(primary)
        self.assertEqual(self.read(sibling, caller=self.b), {"region": "east"})
        self.assertEqual(self.read(independent), {"region": "east"})
        self.assertEqual(len(self.lab.calls), 3)

    # principle P37.2
    def test_only_the_assigned_worker_can_surrender(self):
        handle = self.approval()
        for args, changes, reason in [
            ((handle, self.b), {}, "wrong_worker"),
            (("unknown",), {}, "unknown_assignment"),
            ((handle,), {"resource": "alpha"}, "malformed_request"),
            (("\ud800",), {}, "malformed_request"),
        ]:
            with self.subTest(reason=reason), self.assertRaises(PermissionError):
                self.surrender(*args, **changes)
            self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]),
                             ("surrender", reason))
        with self.assertRaises(PermissionError):
            self.tool.surrender(None, {"handle": handle})
        self.assertEqual(self.auth.events[-1]["reason"], "wrong_worker")
        self.assertIsNone(self.auth.events[-1]["principal"])
        # A peer's handle and an unknown one get the same reply.
        replies = []
        for caller, target in ((self.b, handle), (self.a, "unknown")):
            with self.assertRaises(PermissionError) as denied:
                self.tool.surrender(self.host.worker(caller).channel, {"handle": target})
            replies.append(str(denied.exception))
        self.assertEqual(replies, ["Access denied", "Access denied"])
        with patch.object(self.tool, "verify", side_effect=OSError), self.assertRaises(PermissionError):
            self.surrender(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "verifier_unavailable")
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P28 P37.2
    def test_an_unavailable_authority_denies_a_worker_without_claiming_an_end(self):
        handle = self.approval()
        for method, ask in (("status", self.status), ("surrender", self.surrender)):
            with patch.object(self.auth, method, side_effect=ConnectionError), self.assertRaises(PermissionError):
                ask(handle)
            self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")
        self.assertEqual(self.read(handle), {"region": "east"})

    def test_surrender_at_the_deadline_records_expiry(self):
        handle = self.approval()
        self.lab.now = 300
        # A peer at the deadline is refused before any time check.
        with self.assertRaises(PermissionError):
            self.surrender(handle, self.b)
        self.assertEqual(self.auth.events[-1]["reason"], "wrong_worker")
        self.assertEqual(self.surrender(handle), {"active": False})
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "expired")

    def test_invalid_clock_denies_surrender_without_change(self):
        handle = self.approval()
        for bad_time in (float("nan"), float("inf")):
            self.lab.now = bad_time
            with self.assertRaises(PermissionError):
                self.surrender(handle)
            self.assertEqual(self.auth.events[-1]["reason"], "invalid_time")
        self.lab.now = 1
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P37.2
    def test_surrender_during_read_withholds_result(self):
        handle = self.approval()
        independent = self.approval(request_key="independent")

        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                # The worker's pipe carries the paused read. Its verified channel carries the surrender.
                channel = self.host.worker(self.a).channel
                self.assertEqual(self.tool.surrender(channel, {"handle": handle}), {"active": False})
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.assertEqual(len(self.lab.calls), 1)
        release = self.auth.events[-1]
        self.assertEqual((release["phase"], release["reason"]), ("release", "surrendered"))
        self.assertEqual(release["request_id"], self.lab.calls[0][1])
        self.tool.provider = self.lab.metadata
        self.assertEqual(self.read(independent), {"region": "east"})

    # principle P37
    def test_surrender_and_owner_close_end_in_one_state(self):
        handle = self.approval()
        channel = self.host.worker(self.a).channel
        barrier = Barrier(2)

        def run(step):
            barrier.wait(timeout=5)
            return step()

        with ThreadPoolExecutor(2) as pool:
            closed = pool.submit(run, lambda: self.auth.close(self.owner, handle, "cancelled"))
            gave_up = pool.submit(run, lambda: self.tool.surrender(channel, {"handle": handle}))
            self.assertEqual(gave_up.result(timeout=5), {"active": False})
            state = closed.result(timeout=5)
        self.assertIn(state, ("cancelled", "surrendered"))
        self.assertEqual(self.auth.close(self.owner, handle, "completed"), state)
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], state)

    def status(self, handle, caller=None):
        worker = self.host.worker(self.a if caller is None else caller)
        return worker.invoke(self.tool, {"handle": handle}, method="status")

    # principle P28.2 P28.3
    def test_worker_learns_its_assignment_ended_without_the_reason(self):
        cancelled = self.approval()
        timed = self.approval(request_key="timed")
        self.assertEqual(self.status(cancelled), {"active": True})
        self.auth.close(self.owner, cancelled, "cancelled")
        self.lab.now = 300
        # Without a disclosure policy, cancellation and expiry look the same.
        self.assertEqual([self.status(cancelled), self.status(timed)], [{"active": False}] * 2)
        self.assertEqual([e["reason"] for e in self.auth.events[-2:]], ["cancelled", "expired"])
        self.auth.disclosed = frozenset({"cancelled"})
        self.assertEqual(self.status(cancelled), {"active": False, "reason": "cancelled"})
        self.assertEqual(self.status(timed), {"active": False})
        # A retry keeps the original decision.
        self.assertTrue(cancelled == self.approval(), "retry changed handle")
        self.assertEqual(self.status(cancelled), {"active": False, "reason": "cancelled"})
        for policy in ("cancelled", {"unknown"}):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                self.auth.disclosed = policy
        self.assertEqual(Authority(set(), self.lab.clock, disclosed=["expired"]).disclosed,
                         frozenset({"expired"}))

    # principle P28.5
    def test_status_reveals_nothing_to_other_callers(self):
        active = self.approval()
        cancelled = self.approval(request_key="cancelled")
        timed = self.approval(request_key="timed", duration=10)
        self.auth.close(self.owner, cancelled, "cancelled")
        self.lab.now = 10
        self.auth.disclosed = frozenset({"cancelled", "expired"})
        # Whether the peer's assignment is active, cancelled or expired, the reply matches an unknown handle.
        replies = []
        for caller, target, reason in ((self.b, active, "wrong_worker"), (self.b, cancelled, "wrong_worker"),
                                       (self.b, timed, "wrong_worker"), (self.a, "unknown", "unknown_assignment")):
            with self.assertRaises(PermissionError) as denied:
                self.tool.status(self.host.worker(caller).channel, {"handle": target})
            replies.append(str(denied.exception))
            self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("status", reason))
        self.assertEqual(replies, ["Access denied"] * 4)
        with self.assertRaises(PermissionError):
            self.tool.status(self.host.worker(self.a).channel, {"handle": active, "resource": "alpha"})
        self.assertEqual(self.auth.events[-1]["reason"], "malformed_request")

    # principle P28
    def test_unverifiable_status_never_claims_the_assignment_ended(self):
        handle = self.approval()
        with patch.object(self.tool, "verify", side_effect=OSError), self.assertRaises(PermissionError):
            self.status(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "verifier_unavailable")
        self.lab.now = float("nan")
        with self.assertRaises(PermissionError):
            self.status(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "invalid_time")
        self.lab.now = 1
        self.assertEqual(self.status(handle), {"active": True})

    def test_status_after_cancelled_read_reports_the_end(self):
        self.test_cancellation_during_read_withholds_result()
        handle = self.approval()
        self.assertEqual(self.status(handle), {"active": False})
        self.assertEqual(len(self.lab.calls), 1)

    STEWARDS = frozenset({
        ("alpha-owner", "owner", "alpha"), ("organization", "organization", "alpha"),
        ("beta-owner", "owner", "beta"),
    })

    # principle P31.1 P31.2 P31.3
    def test_restriction_withholds_a_pending_release_and_blocks_new_work(self):
        self.auth.stewards = self.STEWARDS
        alpha = self.approval()
        beta = self.approval(resource="beta", request_key="beta")

        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, alpha)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.restrict("alpha-owner", "owner", "alpha")
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.tool.provider = self.lab.metadata
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("release", "revoked"))

        # New approvals and retries fail without another provider call.
        for key in ("new", EXAMPLE["request_key"]):
            with self.subTest(key=key), self.assertRaises(PermissionError):
                self.approval(request_key=key)
        self.denied(alpha)
        self.assertEqual(self.auth.events[-1]["reason"], "revoked")
        # Beta is independent, and the alpha owner cannot restrict it.
        self.assertEqual(self.read(beta, resource="beta"), {"region": "west"})
        with self.assertRaises(PermissionError):
            self.auth.restrict("alpha-owner", "owner", "beta")
        self.assertEqual(self.read(beta, resource="beta"), {"region": "west"})
        self.assertEqual(len(self.lab.calls), 3)

    # principle P31.4 P31.5
    def test_lifting_one_restriction_leaves_the_others_and_revives_nothing(self):
        self.auth.stewards = self.STEWARDS
        old = self.approval()
        self.auth.restrict("alpha-owner", "owner", "alpha")
        self.auth.restrict("organization", "organization", "alpha")
        # Neither steward can lift the other's restriction.
        for actor, level in (("alpha-owner", "organization"), ("organization", "owner")):
            with self.subTest(actor=actor), self.assertRaises(PermissionError):
                self.auth.lift(actor, level, "alpha")
        self.auth.lift("alpha-owner", "owner", "alpha")
        with self.assertRaises(PermissionError):
            self.approval(request_key="while-blocked")
        self.auth.lift("organization", "organization", "alpha")
        # Lifting grants nothing. The revoked assignment stays revoked.
        self.denied(old)
        self.assertEqual(self.auth.close(self.owner, old, "cancelled"), "revoked")
        self.assertEqual(self.read(self.approval(request_key="fresh")), {"region": "east"})
        restrictions = [e for e in self.auth.events
                        if e["phase"] in ("restrict", "lift") and e["decision"] == "allow"]
        self.assertEqual([(e["phase"], e["principal"]) for e in restrictions], [
            ("restrict", "alpha-owner"), ("restrict", "organization"),
            ("lift", "alpha-owner"), ("lift", "organization")])
        self.assertFalse(old in json.dumps(self.auth.events), "audit included a handle")

    # principle P31
    def test_invalid_clock_denies_restriction_without_change(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        for bad_time in (float("nan"), float("inf")):
            self.lab.now = bad_time
            for change in (self.auth.restrict, self.auth.lift):
                with self.subTest(bad_time=bad_time, change=change.__name__), self.assertRaises(PermissionError):
                    change("organization", "organization", "alpha")
        self.lab.now = 1
        # Nothing was restricted, revoked or fenced.
        self.assertEqual(self.read(handle), {"region": "east"})
        self.assertEqual(self.read(self.approval(request_key="after")), {"region": "east"})

    # principle P31.3
    def test_only_a_steward_can_restrict(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        for actor, level, resource in ((self.owner, "owner", "alpha"), ("alpha-owner", "organization", "alpha"),
                                       ("alpha-owner", "owner", "*"), ("alpha-owner", "owner", "beta"),
                                       ("organization", "owner", "alpha")):
            with self.subTest(actor=actor, level=level, resource=resource), self.assertRaises(PermissionError):
                self.auth.restrict(actor, level, resource)
            event = self.auth.events[-1]
            self.assertEqual((event["phase"], event["principal"], event["reason"]), ("restrict", actor, "not_steward"))
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P31
    def test_steward_policy_names_real_actors_and_resources(self):
        for entry in (("", "owner", "alpha"), (None, "owner", "alpha"), ("s", "organization", "Alpha"),
                      ("s", "organization", "*"), ("s", "root", "alpha"), ("s", "owner")):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.auth.stewards = {entry}

    # principle P31
    def test_restriction_ends_every_assignment_on_the_resource(self):
        self.auth.stewards = self.STEWARDS
        mine = self.approval()
        peer = self.approval(request_key="peer", worker=self.b, recipient=self.b)
        backup = self.auth.approve("backup", **{**EXAMPLE, "request_key": "backup"})
        other = self.approval(request_key="other", resource="beta")
        self.auth.restrict("organization", "organization", "alpha")
        for handle, caller in ((mine, self.a), (peer, self.b), (backup, self.a)):
            with self.subTest(caller=caller):
                self.denied(handle, caller=caller)
                self.assertEqual(self.auth.events[-1]["reason"], "revoked")
        self.assertEqual(self.read(other, resource="beta"), {"region": "west"})

    # principle P31
    def test_restriction_survives_a_clock_that_steps_back(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval(duration=10)
        self.lab.now = 20
        self.auth.restrict("organization", "organization", "alpha")
        self.lab.now = 5
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        with self.assertRaises(PermissionError):
            self.approval(request_key="after")

    def test_unreadable_clock_refuses_restriction_without_fencing(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        for failure in (OSError, ValueError):
            with patch.object(self.auth, "clock", side_effect=failure):
                for change in (self.auth.restrict, self.auth.lift):
                    with self.subTest(failure=failure.__name__, change=change.__name__), \
                            self.assertRaises(PermissionError):
                        change("organization", "organization", "alpha")
        self.assertEqual(self.read(handle), {"region": "east"})

    def direct(self, handle):
        """Call the tool on the worker's verified channel, outside the one-message transport."""
        message = {"handle": handle, "action": "metadata.read", "resource": "alpha"}
        return self.tool.invoke(self.host.worker(self.a).channel, message)

    # principle P24
    def test_read_budget_stops_at_its_limit_without_a_provider_call(self):
        handle = self.approval(reads=2)
        for _ in range(2):
            self.assertEqual(self.read(handle), {"region": "east"})
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "budget_exhausted")
        self.assertEqual(len(self.lab.calls), 2)
        # A request outside the assignment spends nothing.
        other = self.approval(request_key="other", reads=1)
        self.denied(other, resource="beta")
        self.assertEqual(self.read(other), {"region": "east"})

    # principle P24.1
    def test_only_one_request_gets_the_last_read(self):
        handle = self.approval(reads=1)

        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(PermissionError):
                    self.direct(handle)
            finally:
                resume.set()
            self.assertEqual(future.result(timeout=5), {"region": "east"})
        self.assertEqual(len(self.lab.calls), 1)
        invokes = [e["reason"] for e in self.auth.events if e["phase"] == "invoke"]
        self.assertEqual(invokes, ["approved", "budget_exhausted"])

    # principle P24.3
    def test_pools_reserve_at_approval_and_keep_spent_reads_after_the_end(self):
        self.auth.organization_reads = 20
        handle = self.approval(reads=20)
        # The reservation reduces the shared pool at once.
        with self.assertRaises(PermissionError):
            self.approval(request_key="no-room", reads=1)
        for _ in range(5):
            self.read(handle)

        def lost(resource, request_id):
            self.lab.metadata(resource, request_id)
            raise ConnectionError("outcome unknown")

        self.tool.provider = lost
        for _ in range(2):
            with self.assertRaises(ConnectionError):
                self.direct(handle)
        self.tool.provider = self.lab.metadata
        # A retry of the approval reserves nothing more.
        self.assertTrue(handle == self.approval(reads=20), "retry changed handle")
        self.auth.close(self.owner, handle, "cancelled")
        # Five confirmed and two uncertain reads stay spent. Thirteen return, once.
        self.assertEqual(self.read(self.approval(request_key="rest", reads=13)), {"region": "east"})
        for key in ("one-more", "again"):
            with self.subTest(key=key), self.assertRaises(PermissionError):
                self.approval(request_key=key, reads=1)
        self.assertEqual(len(self.lab.calls), 8)

    # principle P47.1 P47.2 P47.3 P47.4
    def test_an_agent_outlives_its_executions_but_only_an_execution_holds_authority(self):
        # P47: one organizational agent, identified by trusted issuer and subject, runs two executions.
        identity, agent = ("spiffe://lab.test", "sales"), "agent-sales"
        host = Host(self.launch, agents={identity: agent})
        self.addCleanup(host.close)
        first, second = (host.start(alias, identity=identity) for alias in (self.a, self.b))
        tool = MetadataTool(self.auth, host.verify, self.lab.metadata)
        message = dict(handle=self.approval(), action="metadata.read", resource="alpha")
        self.assertEqual(first.invoke(tool, message), {"region": "east"})
        # The same agent's other execution cannot use the first execution's handle.
        with self.assertRaises(PermissionError):
            second.invoke(tool, message)
        self.assertEqual((host.agent(self.a), host.agent(self.b)), (agent, agent))
        # A replacement gets its own approval; nothing carries over from the retired execution.
        host.retire(self.a)
        self.assertIsNone(host.verify(first.channel))
        replacement = dict(handle=self.approval(worker=self.b, recipient=self.b, request_key="replacement"),
                           action="metadata.read", resource="alpha")
        self.assertEqual(second.invoke(tool, replacement), {"region": "east"})
        host.retire(self.b)
        # The agent stays identifiable, and no execution of it can exercise anything.
        self.assertEqual(host.executions(agent), [self.a, self.b])
        self.assertEqual((host.verify(first.channel), host.verify(second.channel)), (None, None))
        # The same subject from another issuer is not this agent, and is refused before any provider call.
        calls = len(self.lab.calls)
        intruder = host.start("intruder", identity=("spiffe://other.test", "sales"))
        self.assertIsNone(host.agent("intruder"))
        with self.assertRaises(PermissionError):
            intruder.invoke(tool, dict(message, handle=self.approval(request_key="intruder")))
        self.assertEqual(len(self.lab.calls), calls)
        self.assertIsNone(self.auth.events[-1]["principal"])

    # principle P47
    def test_agent_identities_are_validated(self):
        for agents in ({("spiffe://lab.test",): "agent"}, {("issuer", 1): "agent"}, {("issuer", "sales"): ""},
                       [(("issuer", "sales"), "agent")]):
            with self.subTest(agents=agents), self.assertRaises(ValueError):
                Host(self.launch, agents=agents)
        host = Host(self.launch, agents={("issuer", "sales"): "agent-sales"})
        self.addCleanup(host.close)
        with self.assertRaises(ValueError):
            host.start(self.a, identity="sales")
        # A host that maps agents admits no execution without an identity, and its mapping cannot be swapped.
        with self.assertRaises(ValueError):
            host.start(self.b)
        with self.assertRaises(AttributeError):
            host.agents = {("issuer", "sales"): "agent-other"}
        self.assertEqual(dict(host.agents), {("issuer", "sales"): "agent-sales"})

    # principle P33.3
    def test_a_shared_limit_admits_one_of_two_concurrent_reservations(self):
        # P33: two workers, each eligible on its own, share a five-read limit.
        self.auth.organization_reads = 5
        start = Barrier(2)

        def reserve(worker):
            start.wait(5)
            try:
                return self.approval(worker=worker, recipient=worker, request_key="shared-" + worker, reads=3)
            except PermissionError:
                return None

        with ThreadPoolExecutor(2) as executor:
            handles = list(executor.map(reserve, (self.a, self.b)))
        self.assertEqual(sum(handle is not None for handle in handles), 1)
        # A different request key or worker cannot bypass the limit.
        for worker in (self.a, self.b):
            with self.subTest(worker=worker), self.assertRaises(PermissionError):
                self.approval(worker=worker, recipient=worker, request_key="again-" + worker, reads=3)

    # principle P24.2
    def test_withheld_release_still_spends_the_read(self):
        self.auth.organization_reads = 3
        handle = self.approval(reads=2)

        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.close(self.owner, handle, "cancelled")
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.tool.provider = self.lab.metadata
        self.approval(request_key="fits", reads=2)
        with self.assertRaises(PermissionError):
            self.approval(request_key="over", reads=1)

    # principle P24
    def test_owner_pool_limits_only_that_owner(self):
        self.auth.owner_reads = {self.owner: 2}
        # Another owner's reservation never counts against this owner's pool.
        backup = self.auth.approve("backup", **{**EXAMPLE, "request_key": "backup", "reads": 1})
        self.approval(reads=2)
        with self.assertRaises(PermissionError):
            self.approval(request_key="over", reads=1)
        self.assertEqual(self.read(backup), {"region": "east"})

    # principle P24
    def test_expiry_returns_reads_and_a_clock_step_back_cannot_reuse_them(self):
        self.auth.organization_reads = 2
        lapsed = self.approval(reads=2, duration=10)
        self.read(lapsed)
        self.lab.now = 10
        # The lapsed assignment keeps its one spent read; the other returns.
        fresh = self.approval(request_key="fresh", reads=1)
        with self.assertRaises(PermissionError):
            self.approval(request_key="over", reads=1)
        self.lab.now = 5
        self.denied(lapsed)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.assertEqual(self.read(fresh), {"region": "east"})
        self.assertEqual(len(self.lab.calls), 2)

    # principle P24
    def test_pools_refuse_while_an_unbudgeted_assignment_is_live(self):
        open_ended = self.approval()
        for name, value in (("organization_reads", 2), ("owner_reads", {self.owner: 2})):
            with self.subTest(name=name), self.assertRaises(ValueError):
                setattr(self.auth, name, value)
        self.auth.close(self.owner, open_ended, "completed")
        self.auth.organization_reads = 2
        self.assertEqual(self.read(self.approval(request_key="budgeted", reads=2)), {"region": "east"})

    # principle P24
    def test_invalid_clock_refuses_a_reservation(self):
        self.auth.organization_reads = 2
        for bad_time in (float("nan"), float("inf")):
            self.lab.now = bad_time
            with self.subTest(bad_time=bad_time), self.assertRaises(ValueError):
                self.approval(request_key="bad-time", reads=1)
        self.lab.now = 1
        self.assertEqual(self.read(self.approval(request_key="good-time", reads=2)), {"region": "east"})

    # principle P24
    def test_read_budget_must_be_a_small_positive_integer(self):
        for reads in (0, 1001, True, 2.0, "3"):
            with self.subTest(reads=reads), self.assertRaises(ValueError):
                self.approval(request_key="bad", reads=reads)
        # An empty pool is valid policy and refuses every budgeted approval.
        self.auth.organization_reads = 0
        with self.assertRaises(PermissionError):
            self.approval(request_key="empty", reads=1)
        # With a pool in force, every approval names its read limit.
        self.auth.organization_reads = 5
        with self.assertRaises(ValueError):
            self.approval(request_key="unbudgeted")
        for pools in ({"organization_reads": -1}, {"owner_reads": {self.owner: True}}):
            for name, value in pools.items():
                with self.subTest(**{name: str(value)}), self.assertRaises(ValueError):
                    setattr(self.auth, name, value)

    def ask(self, caller=None, **message):
        """The worker asks, through its own transport, for access under preapproved policy."""
        message = {"resource": "alpha", "request_key": "ask", **message}
        return self.host.worker(self.a if caller is None else caller).invoke(self.tool, message, method="request")

    def escalate(self, caller=None, **message):
        """P39: the worker makes its case for broader authority through its own transport."""
        message = {"resource": "alpha", "question": "Which region holds alpha?", **message}
        return self.host.worker(self.a if caller is None else caller).invoke(self.tool, message, method="escalate")

    def take(self, reference, caller=None, request_key="take"):
        return self.host.worker(self.a if caller is None else caller).invoke(
            self.tool, {"reference": reference, "request_key": request_key}, method="take")

    # principle P39.1
    def test_a_case_for_more_authority_grants_nothing_until_an_offer_is_freshly_approved(self):
        reference = self.escalate()["reference"]
        # The explanation alone grants nothing.
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.take(reference)
        self.assertEqual(self.auth.escalations(self.owner), [{"reference": reference, "worker": self.a,
                                                              "resource": "alpha",
                                                              "question": "Which region holds alpha?"}])
        # The owner offers narrower terms than asked for: one read, briefly.
        self.auth.offer(self.owner, reference, duration=10, reads=1)
        handle = self.take(reference)["handle"]
        self.assertEqual(self.read(handle), {"region": "east"})
        self.denied(handle)
        # A lost reply can be retried with the same key; a second assignment cannot be taken.
        self.assertTrue(self.take(reference)["handle"] == handle)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.take(reference, request_key="again")
        self.assertEqual(self.auth.escalations(self.owner), [])
        # Once the assignment ends, a retried take returns nothing and records no grant.
        self.auth.close(self.owner, handle, "cancelled")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.take(reference)
        self.assertEqual(self.auth.events[-1]["reason"], "ended")

    # principle P39.1 P39.5
    def test_a_withdrawn_or_overtaken_offer_restores_nothing(self):
        reference = self.escalate()["reference"]
        self.auth.offer(self.owner, reference, duration=10, reads=1)
        self.auth.decline(self.owner, reference)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.take(reference)
        # Taking an offer is a fresh decision: a restriction since the offer refuses it.
        self.auth.stewards = self.STEWARDS
        reference = self.escalate()["reference"]
        self.auth.offer(self.owner, reference, duration=10, reads=1)
        self.auth.restrict("alpha-owner", "owner", "alpha")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.take(reference)
        case = self.escalate(resource="beta")["reference"]
        for terms in ({"duration": 0, "reads": 1}, {"duration": 10, "reads": 0}, {"duration": True, "reads": 1}):
            with self.subTest(terms=terms), self.assertRaises(ValueError):
                self.auth.offer(self.owner, case, **terms)

    # principle P39.2
    def test_every_outcome_short_of_a_grant_looks_the_same(self):
        # Two cases differ only in a fact the owner keeps private: one is declined, one is never answered.
        first, second = self.escalate()["reference"], self.escalate(caller=self.b)["reference"]
        self.auth.decline(self.owner, first)
        for reference, caller in ((first, self.a), (second, self.b), (second, self.a), ("0" * 24, self.a)):
            with self.subTest(caller=caller), self.assertRaisesRegex(PermissionError, "^Access denied$"):
                self.take(reference, caller=caller)
        # Escalating about a resource that does not exist reads the same as one that does.
        self.assertEqual(set(self.escalate(resource="zeta")), {"reference"})
        # Asking again joins the open case under a fresh reference, so no reply shows whether the owner has
        # answered. Either reference takes the case's one offer.
        third = self.escalate(caller=self.b)["reference"]
        self.assertNotEqual(third, second)
        self.assertNotEqual(self.escalate()["reference"], first)
        self.assertEqual([case["reference"] for case in self.auth.escalations(self.owner)
                          if case["worker"] == self.b], [second])
        self.auth.offer(self.owner, second, duration=10, reads=1)
        handle = self.take(third, caller=self.b)["handle"]
        self.assertTrue(self.take(second, caller=self.b)["handle"] == handle)
        # Another case's reference with the same request key takes nothing.
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.take(first, caller=self.b)
        for message in ({"resource": "alpha"}, {"resource": "../alpha", "question": "q"},
                        {"resource": "alpha", "question": ""}, {"resource": "alpha", "question": "q" * 201}):
            with self.subTest(message=message), self.assertRaisesRegex(PermissionError, "^Access denied$"):
                self.host.worker(self.a).invoke(self.tool, message, method="escalate")

    # principle P39
    def test_only_an_owner_who_governs_a_case_sees_or_answers_it(self):
        own, other = self.escalate()["reference"], self.escalate(caller=self.b)["reference"]
        # "backup" may grant A's alpha, not B's; a stranger governs neither.
        self.assertEqual([case["reference"] for case in self.auth.escalations("backup")], [own])
        self.assertEqual(self.auth.escalations("mallory"), [])
        for owner, reference in (("mallory", own), ("backup", other)):
            for answer in (lambda: self.auth.offer(owner, reference, duration=10, reads=1),
                           lambda: self.auth.decline(owner, reference)):
                with self.subTest(owner=owner), self.assertRaises(PermissionError):
                    answer()
        # The governing owner's answer still stands, and the offer is on the record.
        self.auth.offer(self.owner, other, duration=10, reads=1)
        offered = self.auth.events[-1]
        self.assertEqual((offered["phase"], offered["principal"], offered["reason"]), ("offer", self.owner, "approved"))
        self.assertTrue(self.take(other, caller=self.b)["handle"])

    # principle P39.1
    def test_a_taken_offer_cannot_step_around_a_mandatory_review(self):
        self.auth.recovery = {"alpha": "review"}
        self.failing_handle = self.approval()
        self.fail_next_read()
        reference = self.escalate()["reference"]
        self.auth.offer(self.owner, reference, duration=10, reads=1)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.take(reference)
        self.assertEqual(self.auth.events[-1]["reason"], "approval_denied")

    # principle P39
    def test_a_worker_cannot_flood_the_owner_queue(self):
        limit = self.auth.ESCALATION_LIMIT
        references = {self.escalate(resource=f"r{n}")["reference"] for n in range(limit)}
        # Past the limit a case reaches no owner and stores nothing, yet the reply looks the same.
        references |= {self.escalate()["reference"] for _ in range(5)}
        self.assertEqual(len(references), limit + 5)
        self.assertEqual(self.auth.escalations(self.owner), [])
        self.assertEqual(len(self.auth._references), limit)
        # Another worker's case still reaches its owner.
        self.escalate(caller=self.b)
        self.assertEqual(len(self.auth.escalations(self.owner)), 1)

    # principle P15 P39
    def test_terminal_accepted_escalations_release_their_slots(self):
        limit = self.auth.ESCALATION_LIMIT
        handles = []
        for i in range(limit):
            ref = self.escalate()["reference"]
            self.auth.offer(self.owner, ref, duration=10, reads=1)
            handles.append(self.take(ref, request_key=f"k{i}")["handle"])
        # While all accepted assignments remain active, the next escalation still hits the limit.
        self.escalate()
        self.assertEqual(self.auth.events[-1]["reason"], "limit")
        self.assertEqual(self.auth.escalations(self.owner), [])
        # Once one accepted assignment ends, its slot is released for a new escalation.
        self.auth.close(self.owner, handles[0], "cancelled")
        self.escalate()
        self.assertEqual(self.auth.events[-1]["reason"], "pending")
        self.assertEqual(len(self.auth.escalations(self.owner)), 1)
        # The slots of open assignments stay full until their deadline, also when the clock cannot be read.
        self.escalate()
        self.assertEqual(self.auth.events[-1]["reason"], "limit")
        self.lab.now = float("nan")
        self.escalate()
        self.assertEqual(self.auth.events[-1]["reason"], "limit")
        # An assignment that ended only by its deadline releases its slot, though no call touched its handle.
        self.lab.now = 1000
        self.escalate()
        self.assertEqual(self.auth.events[-1]["reason"], "pending")

    # principle P29
    def test_a_required_narrower_operation_blocks_broader_access_without_a_provider_call(self):
        # P29: beta stands for the pickup check that a verified shortage makes unnecessary.
        self.auth.narrower = {"beta": "require", "alpha": "require"}
        held = self.approval(resource="beta", request_key="held", reads=1)
        own_alpha = self.approval(request_key="own-alpha")
        other_owner = self.auth.approve("backup", **dict(EXAMPLE, request_key="other-owner"))
        self.auth.preapproved = {(self.a, "beta"): (self.owner, 30, 1)}
        # Before the context settles, the requirement blocks nothing.
        self.assertEqual(self.read(own_alpha), {"region": "east"})
        self.auth.settle(self.owner, "beta")
        self.auth.settle(self.owner, "alpha")
        self.denied(held, resource="beta")
        self.assertEqual(self.auth.events[-1]["reason"], "narrower_required")
        for attempt in (lambda: self.ask(resource="beta"),
                        lambda: self.approval(resource="beta", request_key="later"),
                        lambda: self.approval(resource="beta", request_key="held", reads=1)):
            with self.assertRaisesRegex(PermissionError, "^(Access|Approval) denied$"):
                attempt()
        self.assertEqual([e["reason"] for e in self.auth.events if e["phase"] == "request"], ["approval_denied"])
        self.denied(own_alpha)
        self.assertEqual(self.auth.events[-1]["reason"], "narrower_required")
        # The context belongs to one owner. shortcut: it covers that owner's every commission (PFL-121).
        self.assertEqual(self.read(other_owner), {"region": "east"})
        # Nothing was charged or ended: current policy decides each check, and the worker may still give it up.
        self.auth.narrower = {"beta": "recommend"}
        self.assertEqual(self.read(held, resource="beta"), {"region": "west"})
        self.assertEqual(self.surrender(held), {"active": False})
        self.assertEqual([target for target, _ in self.lab.calls], ["alpha", "alpha", "beta"])
        # Pins PFL-121: the settled context lives in host memory, so a restart forgets it until the host settles again.
        self.restart_authority()
        self.auth.narrower = {"alpha": "require"}
        self.assertTrue(self.approval(request_key="after-restart"))

    # principle P29.1
    def test_a_recommended_narrower_operation_leaves_the_choice_to_the_agent(self):
        self.auth.narrower = {"beta": "recommend"}
        handle = self.approval(resource="beta", request_key="held")
        self.auth.settle(self.owner, "beta")
        self.assertEqual(self.read(handle, resource="beta"), {"region": "west"})
        self.auth.preapproved = {(self.a, "beta"): (self.owner, 30, 1)}
        self.assertEqual(self.read(self.ask(resource="beta")["handle"], resource="beta"), {"region": "west"})

    # principle P29
    def test_a_requirement_that_settles_during_a_read_withholds_the_release(self):
        self.auth.narrower = {"beta": "require"}
        handle = self.approval(resource="beta", request_key="held")
        sibling = self.approval()

        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle, resource="beta")
            try:
                self.assertTrue(entered.wait(5))
                self.auth.settle(self.owner, "beta")
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        release = self.auth.events[-1]
        self.assertEqual((release["phase"], release["reason"]), ("release", "narrower_required"))
        self.assertEqual(len(self.lab.calls), 1)
        self.tool.provider = self.lab.metadata
        self.assertEqual(self.read(sibling), {"region": "east"})

    # principle P07 P29
    def test_a_requirement_applies_to_writes_at_approval_invoke_and_commit(self):
        self.auth.narrower = {"alpha": "require"}
        handle = self.writer()
        prepare = self.lab.prepare

        def settling(resource, value, request_id):
            self.auth.settle(self.owner, "alpha")
            return prepare(resource, value, request_id)

        # The requirement settles while the value is staged: the commit check withholds it.
        self.lab.prepare = settling
        self.denied_write(handle, staged=1)
        self.assertEqual([(e["phase"], e["reason"]) for e in self.auth.events][-1], ("release", "narrower_required"))
        self.lab.prepare = prepare
        self.denied_write(handle)
        self.assertEqual([(e["phase"], e["reason"]) for e in self.auth.events][-1], ("invoke", "narrower_required"))
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
            self.approval(action="metadata.write", request_key="write-2")
        self.assertEqual(self.lab.statuses["alpha"], "ready")

    # principle P29
    def test_an_explanation_alone_never_makes_an_exception(self):
        # No policy-defined exception exists yet, so neither a case nor an owner's offer gets past a requirement.
        self.auth.narrower = {"beta": "require"}
        self.auth.settle(self.owner, "beta")
        reference = self.escalate(resource="beta", question="Is a pickup slot open today?")["reference"]
        self.auth.offer(self.owner, reference, duration=10, reads=1)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.take(reference)
        self.assertEqual(self.auth.events[-1]["reason"], "approval_denied")
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
            self.approval(resource="beta", request_key="direct")
        # An offer made before the context settled is decided afresh when taken.
        self.auth.narrower = {"alpha": "require"}
        early = self.escalate()["reference"]
        self.auth.offer(self.owner, early, duration=10, reads=1)
        self.auth.settle(self.owner, "alpha")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.take(early)
        self.assertEqual(self.lab.calls, [])

    # principle P29
    def test_a_suspension_still_outranks_a_requirement_at_release(self):
        # Replay expects "suspended" for any release whose invoke came before a suspension.
        self.auth.stewards = self.STEWARDS
        self.auth.narrower = {"alpha": "require"}
        handle = self.approval()

        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.suspend("organization", "organization", "alpha")
                self.auth.lift("organization", "organization", "alpha")
                self.auth.resume(self.owner, handle)
                self.auth.settle(self.owner, "alpha")
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.tool.provider = self.lab.metadata
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("release", "suspended"))
        # The store still replays its history, so it serves the next read.
        self.auth.narrower = {}
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P29
    def test_narrowing_policy_and_context_are_validated(self):
        for policy in ({"zeta": "require"}, {"alpha": "maybe"}, {"alpha": None}, {"alpha": "review"}):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                self.auth.narrower = policy
        for owner, resource in ((self.owner, "zeta"), ("", "alpha"), (None, "alpha")):
            with self.subTest(owner=owner, resource=resource), self.assertRaises(ValueError):
                self.auth.settle(owner, resource)
        self.assertEqual(dict(self.auth.narrower), {})

    # principle P37.3
    def test_preapproved_worker_requests_a_bounded_assignment(self):
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5)}
        handle = self.ask()["handle"]
        self.assertEqual(self.read(handle), {"region": "east"})
        # The same request returns the same assignment instead of a second grant.
        self.assertTrue(self.ask()["handle"] == handle, "retry changed handle")
        request = [e for e in self.auth.events if e["phase"] == "request"][-1]
        self.assertEqual((request["principal"], request["reason"]), (self.a, "approved"))
        approval = [e for e in self.auth.events if e["phase"] == "approve"][-1]
        self.assertEqual(approval["principal"], self.owner)
        # The policy fixed the duration.
        self.lab.now = 30
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.assertFalse(handle in json.dumps(self.auth.events), "audit included a handle")

    # principle P37.3
    def test_eligibility_is_not_a_grant(self):
        # Without a preapproval nothing is issued.
        with self.assertRaises(PermissionError):
            self.ask()
        self.assertEqual(self.auth.events[-1]["reason"], "not_preapproved")
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5),
                                 (self.b, "beta"): (self.owner, 30, 5)}
        # Another worker, or a resource the owner cannot grant, gets nothing.
        for caller, resource in ((self.b, "alpha"), (self.a, "beta"), (self.b, "beta")):
            with self.subTest(caller=caller, resource=resource), self.assertRaises(PermissionError):
                self.ask(caller=caller, resource=resource)
        handle = self.ask()["handle"]
        # Withdrawing eligibility stops new requests. The issued assignment keeps its own lifecycle.
        self.auth.preapproved = {}
        with self.assertRaises(PermissionError):
            self.ask(request_key="later")
        self.assertEqual(self.read(handle), {"region": "east"})
        self.auth.close(self.owner, handle, "cancelled")
        self.denied(handle)
        self.assertEqual(len(self.lab.calls), 1)

    # principle P37.3
    def test_preapproved_request_obeys_restrictions_and_budgets(self):
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 1), (self.b, "alpha"): (self.owner, 30, 1)}
        self.auth.organization_reads = 1
        handle = self.ask()["handle"]
        # The pool is full, so the second worker's preapproval issues nothing.
        with self.assertRaises(PermissionError):
            self.ask(caller=self.b)
        self.assertEqual(self.auth.events[-1]["reason"], "approval_denied")
        self.read(handle)
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "budget_exhausted")
        self.auth.stewards = self.STEWARDS
        self.auth.organization_reads = None
        self.auth.restrict("organization", "organization", "alpha")
        with self.assertRaises(PermissionError):
            self.ask(caller=self.b, request_key="restricted")
        self.assertEqual(self.auth.events[-1]["reason"], "approval_denied")

    # principle P37
    def test_worker_request_keys_never_reach_the_owner_keys(self):
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5),
                                 (self.b, "alpha"): (self.owner, 30, 5)}
        owned = self.approval(request_key="shared", duration=60)
        mine = self.ask(request_key="shared")["handle"]
        peer = self.ask(caller=self.b, request_key="shared")["handle"]
        self.assertEqual(len({owned, mine, peer}), 3)
        self.assertEqual(self.read(peer, caller=self.b), {"region": "east"})

    # principle P37.3
    def test_one_preapproval_issues_one_assignment(self):
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5)}
        self.auth.organization_reads = 20
        handle = self.ask()["handle"]
        # A fresh key cannot chain deadlines or drain the shared pool.
        self.lab.now = 29
        with self.assertRaises(PermissionError):
            self.ask(request_key="fresh")
        self.assertEqual(self.auth.events[-1]["reason"], "already_issued")
        self.assertTrue(self.ask()["handle"] == handle, "retry changed handle")
        # Changed terms make the retry fail rather than reissue.
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 60, 5)}
        with self.assertRaises(PermissionError):
            self.ask()
        self.assertEqual(self.auth.events[-1]["reason"], "approval_denied")
        # Withdrawing and granting again allows one more.
        self.auth.preapproved = {}
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5)}
        other = self.ask(request_key="fresh")["handle"]
        self.assertNotEqual(other, handle)
        request = [e for e in self.auth.events if e["phase"] == "request" and e["decision"] == "allow"][-1]
        self.assertIsNotNone(request["assignment"])

    # principle P37.3
    def test_withdrawal_waits_for_a_request_in_progress(self):
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 1)}
        entered, release, withdrawn = Event(), Event(), Event()
        approve = self.auth.approve

        def paused_approve(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return approve(*args, **kwargs)

        def withdraw():
            self.auth.preapproved = {}
            withdrawn.set()

        with patch.object(self.auth, "approve", side_effect=paused_approve), ThreadPoolExecutor(2) as executor:
            asked = executor.submit(self.direct_request)
            self.assertTrue(entered.wait(5))
            executor.submit(withdraw)
            # The withdrawal cannot return while the request it races is still deciding.
            self.assertFalse(withdrawn.wait(0.2))
            release.set()
            self.assertIn("handle", asked.result(timeout=5))
            self.assertTrue(withdrawn.wait(5))
        with self.assertRaises(PermissionError):
            self.ask(request_key="after")

    def direct_request(self, **message):
        message = {"resource": "alpha", "request_key": "ask", **message}
        return self.tool.request(self.host.worker(self.a).channel, message)

    # principle P20.2
    def test_closing_a_lapsed_assignment_records_its_expiry(self):
        handle = self.approval()
        reference = self.auth.events[-1]["assignment"]
        self.lab.now = EXAMPLE["duration"]
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "expired")
        ending = [e for e in self.auth.events if e["assignment"] == reference][-1]
        self.assertEqual((ending["phase"], ending["decision"], ending["time"]),
                         ("expired", "allow", EXAMPLE["duration"]))

    # principle P20.2
    def test_a_clock_that_steps_back_cannot_revive_an_expired_assignment(self):
        # PFL-139: once the host tells the worker its assignment expired, a clock that steps back cannot revive it.
        handle = self.approval()
        self.lab.now = EXAMPLE["duration"]
        self.assertFalse(self.auth.status(self.a, handle, "status-at-deadline")["active"])
        self.lab.now = EXAMPLE["duration"] - 1
        with self.assertRaises(PermissionError):
            self.read(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.lab.now = EXAMPLE["duration"] + 1
        with self.assertRaises(PermissionError):
            self.read(handle)

    # principle P37
    def test_request_survives_a_clock_fault_after_approval(self):
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 1)}
        approve = self.auth.approve

        def approve_then_fail_clock(*args, **kwargs):
            handle = approve(*args, **kwargs)
            self.lab.now = float("nan")
            return handle

        with patch.object(self.auth, "approve", side_effect=approve_then_fail_clock):
            handle = self.direct_request()["handle"]
        self.lab.now = 1
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P37
    def test_malformed_or_unverified_requests_are_denied(self):
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5)}
        channel = self.host.worker(self.a).channel
        for message in ({"resource": "alpha"}, {"resource": "alpha", "request_key": "k", "duration": "300"},
                        {"resource": "alpha", "request_key": 3}, ["alpha"]):
            with self.subTest(message=message), self.assertRaises(PermissionError):
                self.tool.request(channel, message)
            self.assertEqual(self.auth.events[-1]["reason"], "malformed_request")
        with self.assertRaises(PermissionError):
            self.tool.request(None, {"resource": "alpha", "request_key": "k"})
        for policy in ({(self.a, "alpha"): ("", 30, 1)}, {(self.a, "alpha"): (self.owner, 301, 1)},
                       {(self.a, "Alpha"): (self.owner, 30, 1)}, {(self.a, "alpha"): (self.owner, 30, 0)},
                       {(self.a, "alpha"): (self.owner, 30, None)}):
            with self.subTest(policy=str(policy)), self.assertRaises(ValueError):
                self.auth.preapproved = policy

    # principle P32.1
    def test_suspension_withholds_a_pending_release_and_blocks_reads(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()

        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.suspend("organization", "organization", "alpha")
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.tool.provider = self.lab.metadata
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("release", "suspended"))
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "suspended")
        with self.assertRaises(PermissionError):
            self.approval(request_key="while-suspended")
        self.assertEqual(self.status(handle), {"active": False})
        self.assertEqual(len(self.lab.calls), 1)

    # principle P32.1 P32.2
    def test_only_the_owner_resumes_once_every_restriction_clears(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval(duration=10)
        self.auth.suspend("alpha-owner", "owner", "alpha")
        # Resuming under a restriction, by anyone but the owner, or an unknown handle fails.
        for owner, target in ((self.owner, handle), ("backup", handle), (self.owner, "unknown")):
            with self.subTest(owner=owner, target=target), self.assertRaises(PermissionError):
                self.auth.resume(owner, target)
        self.auth.lift("alpha-owner", "owner", "alpha")
        # Lifting alone resumes nothing.
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "suspended")
        with self.assertRaises(PermissionError):
            self.auth.resume("backup", handle)
        self.auth.resume(self.owner, handle)
        self.assertEqual(self.read(handle), {"region": "east"})
        # The original deadline still applies.
        self.lab.now = 10
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.assertFalse(handle in json.dumps(self.auth.events), "audit included a handle")

    # principle P32.3
    def test_resuming_after_the_deadline_expires_instead(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval(duration=10)
        self.auth.suspend("organization", "organization", "alpha")
        self.lab.now = 10
        self.auth.lift("organization", "organization", "alpha")
        with self.assertRaises(PermissionError):
            self.auth.resume(self.owner, handle)
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.assertEqual(self.lab.calls, [])

    # principle P32
    def test_suspension_keeps_the_remaining_budget(self):
        self.auth.stewards = self.STEWARDS
        self.auth.organization_reads = 2
        handle = self.approval(reads=2)
        self.read(handle)
        self.auth.suspend("organization", "organization", "alpha")
        self.auth.lift("organization", "organization", "alpha")
        # A suspended assignment keeps its reservation.
        with self.assertRaises(PermissionError):
            self.approval(request_key="no-room", reads=1)
        self.auth.resume(self.owner, handle)
        self.read(handle)
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "budget_exhausted")

    # principle P32.1 P32.2
    def test_revocation_during_suspension_is_final(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.auth.suspend("alpha-owner", "owner", "alpha")
        self.auth.restrict("organization", "organization", "alpha")
        self.auth.lift("alpha-owner", "owner", "alpha")
        self.auth.lift("organization", "organization", "alpha")
        with self.assertRaises(PermissionError):
            self.auth.resume(self.owner, handle)
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "revoked")

    # principle P32.4
    def test_resumption_never_releases_a_result_read_before_suspension(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()

        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.suspend("organization", "organization", "alpha")
                self.auth.lift("organization", "organization", "alpha")
                self.auth.resume(self.owner, handle)
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.tool.provider = self.lab.metadata
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("release", "suspended"))
        # A fresh read after resumption works, and the host stays healthy.
        self.assertEqual(self.read(handle), {"region": "east"})

    REGION = Capability("metadata-region", 1, ("region",))
    BROAD = Capability("metadata-region", 2, ("region", "status"))

    def bound(self, adapter="region-adapter"):
        """The name an approval gives an adapter with the tool's current configuration (P46.5)."""
        canonical = json.dumps(self.tool.configuration, separators=(",", ":"), sort_keys=True)
        return f"{adapter}@sha256:{hashlib.sha256(canonical.encode()).hexdigest()}"

    def wire(self, *capabilities, adapter="region-adapter"):
        """Register definitions, approve one adapter as configured for all of them, and give the tool that adapter."""
        self.auth.capabilities = capabilities
        self.tool.adapter = adapter
        self.auth.adapters = {self.bound(adapter): {capability.digest for capability in capabilities}}

        def changed_adapter(resource, request_id):
            # The adapter's output gained a field without a version change.
            return {**self.lab.metadata(resource, request_id), "status": 2}

        self.tool.provider = changed_adapter

    def fail_next_read(self):
        """The next provider call fails after its invoke was approved, so the read's outcome is uncertain."""
        provider = self.tool.provider

        def failing(resource, request_id):
            self.tool.provider = provider
            raise ZeroDivisionError("provider failed")

        self.tool.provider = failing
        with self.assertRaises(ZeroDivisionError):
            self.read(self.failing_handle)

    # principle P30.1
    def test_a_recommended_review_still_permits_a_retry_within_budget(self):
        self.auth.recovery = {"alpha": "retry"}
        self.failing_handle = handle = self.approval(reads=2)
        self.fail_next_read()
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]),
                         ("failed", "retry_permitted"))
        self.assertEqual(self.read(handle), {"region": "east"})
        # Recovery never resets the budget: the failed read stays spent.
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "budget_exhausted")

    # principle P30.2 P30.3
    def test_a_mandatory_review_blocks_the_retry_without_a_provider_call(self):
        self.auth.recovery = {"alpha": "review"}
        self.failing_handle = handle = self.approval()
        other = self.approval(request_key="other", resource="beta")
        self.fail_next_read()
        self.assertEqual(self.auth.events[-1]["reason"], "review_required")
        for _ in range(2):
            self.denied(handle)
            self.assertEqual(self.auth.events[-1]["reason"], "review_required")
        # The mandate applies to this assignment only. The worker and its other assignment carry on.
        self.assertEqual(self.read(other, resource="beta"), {"region": "west"})
        self.auth.review(self.owner, handle)
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P30.2
    def test_a_failure_is_kept_even_if_the_worker_does_not_verify_at_that_moment(self):
        # The worker's credential lapses while the provider fails, then verifies again.
        self.auth.recovery = {"alpha": "review"}
        handle = self.approval()
        verify, lapsed = self.tool.verify, []
        self.tool.verify = lambda channel: None if lapsed else verify(channel)

        def failing(resource, request_id):
            lapsed.append(True)
            raise ZeroDivisionError("provider failed")

        self.tool.provider = failing
        with self.assertRaises(ZeroDivisionError):
            self.direct(handle)
        lapsed.clear()
        self.tool.provider = self.lab.metadata
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "review_required")

    # principle P30.2
    def test_any_provider_failure_or_malformed_result_is_kept(self):
        class Cancelled(BaseException):
            pass

        self.auth.recovery = {"alpha": "review"}
        for number, outcome in enumerate((Cancelled("cancelled"), {}, None, ["east"])):
            with self.subTest(outcome=outcome):
                handle = self.approval(request_key="outcome-" + str(number))

                def provider(resource, request_id):
                    if isinstance(outcome, BaseException):
                        raise outcome
                    return outcome

                self.tool.provider = provider
                with self.assertRaises(BaseException):
                    self.direct(handle)
                self.tool.provider = self.lab.metadata
                self.denied(handle)
                self.assertEqual(self.auth.events[-1]["reason"], "review_required")

    # principle P30.2
    def test_a_review_hold_charges_nothing(self):
        self.auth.recovery = {"alpha": "review"}
        self.failing_handle = handle = self.approval(reads=2)
        self.fail_next_read()
        for _ in range(3):
            self.denied(handle)
        self.auth.review(self.owner, handle)
        # One read was spent by the failure; the held attempts spent none, so one remains.
        self.assertEqual(self.read(handle), {"region": "east"})
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "budget_exhausted")

    # principle P30
    def test_recovery_policy_names_known_resources(self):
        for policy in ({"alpha ": "review"}, {"zeta": "review"}, {"alpha": "maybe"}):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                self.auth.recovery = policy

    # principle P30.2
    def test_current_policy_decides_each_retry(self):
        self.auth.recovery = {"alpha": "retry"}
        self.failing_handle = handle = self.approval(reads=5)
        self.fail_next_read()
        self.auth.recovery = {"alpha": "review"}
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "review_required")
        self.auth.recovery = {}
        self.assertEqual(self.read(handle), {"region": "east"})
        # A permitted retry is not a review. The failure stays unreviewed.
        self.auth.recovery = {"alpha": "review"}
        self.denied(handle)
        self.auth.review(self.owner, handle)
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P30.4
    def test_review_cannot_revive_or_extend_an_assignment(self):
        self.auth.recovery = {"alpha": "review"}
        self.failing_handle = cancelled = self.approval()
        self.fail_next_read()
        self.auth.close(self.owner, cancelled, "cancelled")
        with self.assertRaises(PermissionError):
            self.auth.review(self.owner, cancelled)
        self.denied(cancelled)
        self.assertEqual(self.auth.events[-1]["reason"], "cancelled")
        self.failing_handle = lapsed = self.approval(request_key="lapsed")
        self.fail_next_read()
        self.lab.now = 300
        with self.assertRaises(PermissionError):
            self.auth.review(self.owner, lapsed)
        self.denied(lapsed)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")

    # principle P30
    def test_only_the_owner_reviews_an_actual_failure(self):
        self.auth.recovery = {"alpha": "review"}
        self.failing_handle = handle = self.approval()
        with self.assertRaises(PermissionError):
            self.auth.review(self.owner, handle)
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]),
                         ("review", "nothing_to_review"))
        self.fail_next_read()
        for owner, target in (("backup", handle), (self.owner, "unknown-handle")):
            with self.subTest(owner=owner), self.assertRaises(PermissionError):
                self.auth.review(owner, target)
        self.auth.review(self.owner, handle)
        self.assertEqual((self.auth.events[-1]["principal"], self.auth.events[-1]["reason"]), (self.owner, "approved"))
        with self.assertRaises(PermissionError):
            self.auth.review(self.owner, handle)

    # principle P30
    def test_a_review_under_a_broken_clock_is_denied_and_can_be_repeated(self):
        self.auth.recovery = {"alpha": "review"}
        self.failing_handle = handle = self.approval()
        self.fail_next_read()
        self.lab.now = float("nan")
        with self.assertRaises(PermissionError):
            self.auth.review(self.owner, handle)
        self.lab.now = 1
        self.auth.review(self.owner, handle)
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P30
    def test_recovery_policy_is_validated(self):
        for policy in ({"alpha": "maybe"}, {1: "review"}, {"alpha": None}, ["alpha"]):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                self.auth.recovery = policy

    def discover(self, resource="alpha", caller=None):
        worker = self.host.worker(self.a if caller is None else caller)
        return worker.invoke(self.tool, {"resource": resource}, method="discover")["capabilities"]

    # principle P38.1
    def test_discovery_lists_only_what_policy_allows(self):
        self.wire(self.REGION, self.BROAD)
        self.auth.discoverable = {(self.a, "alpha", "metadata-region@1"), (self.b, "beta", "metadata-region@2")}
        self.assertEqual(self.discover(), [{"capability": "metadata-region@1", "fields": ["region"]}])
        # Another worker, another resource and an unknown resource all look like nothing (P14).
        for caller, resource in ((self.b, "alpha"), (self.a, "beta"), (self.a, "zeta")):
            with self.subTest(caller=caller, resource=resource):
                self.assertEqual(self.discover(resource, caller), [])
        listed, *_, hidden = [e for e in self.auth.events if e["phase"] == "discover"]
        self.assertEqual((listed["principal"], listed["decision"]), (self.a, "allow"))
        self.assertEqual((hidden["decision"], hidden["reason"], hidden["requested_resource"]),
                         ("deny", "nothing_discoverable", None))

    # principle P38.2
    def test_discovery_grants_nothing_and_reads_nothing(self):
        self.wire(self.REGION)
        self.auth.discoverable = {(self.a, "alpha", "metadata-region@1")}
        calls = []
        self.tool.provider = lambda resource, request_id: calls.append(resource)
        self.assertTrue(self.discover())
        self.assertEqual(calls, [])
        # Discovery is not eligibility: without a preapproval the worker still cannot request it.
        with self.assertRaises(PermissionError):
            self.host.worker(self.a).invoke(self.tool, {"resource": "alpha", "request_key": "found"}, method="request")
        self.assertEqual(self.auth.events[-1]["reason"], "not_preapproved")

    # principle P38.1
    def test_discovery_follows_the_live_registry_and_policy(self):
        self.wire(self.REGION)
        self.auth.discoverable = {(self.a, "alpha", "metadata-region@1"), (self.a, "alpha", "metadata-region@2")}
        # An entry for an unregistered version reveals nothing.
        self.assertEqual([c["capability"] for c in self.discover()], ["metadata-region@1"])
        self.auth.capabilities = ()
        self.assertEqual(self.discover(), [])
        self.auth.capabilities = (self.REGION,)
        self.auth.discoverable = ()
        self.assertEqual(self.discover(), [])

    # principle P38
    def test_discovery_refuses_an_unverified_caller(self):
        self.wire(self.REGION)
        self.auth.discoverable = {(self.a, "alpha", "metadata-region@1")}
        tool = MetadataTool(self.auth, lambda channel: None, self.lab.metadata)
        with self.assertRaises(PermissionError):
            self.host.worker(self.a).invoke(tool, {"resource": "alpha"}, method="discover")
        event = self.auth.events[-1]
        self.assertEqual((event["principal"], event["reason"]), (None, "unverified"))

    # principle P38.1
    def test_discovery_keeps_its_policy_and_issues_nothing(self):
        self.wire(self.REGION)
        entries = {(self.a, "alpha", "metadata-region@1")}
        self.auth.discoverable = entries
        entries.add((self.b, "alpha", "metadata-region@1"))  # The caller's set is not the policy.
        self.assertEqual(self.discover(caller=self.b), [])
        for resource in ("beta", "zeta"):
            self.discover(resource)
        hidden = [e for e in self.auth.events if e["phase"] == "discover" and e["reason"] == "nothing_discoverable"]
        self.assertEqual([e["requested_resource"] for e in hidden], [None] * 3)
        # Discovering first leaves a preapproved request free to issue.
        self.assertTrue(self.discover())
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5)}
        reply = self.host.worker(self.a).invoke(self.tool, {"resource": "alpha", "request_key": "found"},
                                                method="request")
        self.assertIn("handle", reply)

    # principle P38
    def test_any_clock_fault_only_loses_the_discovery_timestamp(self):
        self.wire(self.REGION)
        self.auth.discoverable = {(self.a, "alpha", "metadata-region@1")}

        def broken():
            raise RuntimeError("clock")

        self.auth.clock = broken
        self.assertEqual([c["capability"] for c in self.discover()], ["metadata-region@1"])
        self.assertIsNone(self.auth.events[-1]["time"])

    # principle P38
    def test_discovery_policy_is_validated(self):
        for entries in ({("worker", "alpha")}, {("worker", "alpha", "Bad@1")}, {(1, "alpha", "metadata-region@1")},
                        {("worker", "alpha", "metadata-region")}, {("*", "*", "metadata-region@1")},
                        {("", "", "metadata-region@1")}, {("worker", "ALPHA", "metadata-region@1")},
                        {("worker", "alpha ", "metadata-region@1")}, {("w" * 5000, "alpha", "metadata-region@1")}):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                self.auth.discoverable = entries
        for message in ({}, {"resource": 1}, {"resource": "alpha", "extra": "x"}):
            with self.subTest(message=message), self.assertRaises(PermissionError):
                self.host.worker(self.a).invoke(self.tool, message, method="discover")
            self.assertEqual(self.auth.events[-1]["reason"], "malformed_request")

    # principle P46.1 P46.2
    def test_a_new_definition_never_widens_a_pinned_assignment(self):
        self.wire(self.REGION)
        pinned = self.approval(capability="metadata-region@1")
        self.wire(self.REGION, self.BROAD)
        # Neither the new version nor the adapter's extra output reaches the region-only assignment.
        self.assertEqual(self.read(pinned), {"region": "east"})
        broad = self.approval(request_key="broad", capability="metadata-region@2")
        self.assertEqual(self.read(broad), {"region": "east", "status": 2})
        # Rewiring the host's own projection cannot widen a pinned assignment either.
        self.tool.field = "status"
        self.assertEqual(self.read(pinned), {"region": "east"})
        event = self.auth.events[-1]
        self.assertEqual((event["capability"], event["adapter"]), (self.REGION.digest, self.bound()))

    # principle P46.3
    def test_an_unapproved_adapter_makes_no_provider_call(self):
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1", reads=1)
        for adapter in ("other-adapter", None):
            with self.subTest(adapter=adapter):
                self.tool.adapter = adapter
                self.denied(handle)
                self.assertEqual(self.auth.events[-1]["reason"], "adapter_unapproved")
        self.assertEqual(self.lab.calls, [])
        # The denial spent no read.
        self.tool.adapter = "region-adapter"
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P46.3
    def test_an_adapter_approved_later_serves_no_existing_grant(self):
        # PFL-245: a grant followed the policy, so approving another adapter gave it another route.
        self.wire(self.REGION)
        fields = dict(capability=self.REGION.reference)
        first, other, digests = self.bound(), self.bound("other-adapter"), {self.REGION.digest}
        old = self.approval(**fields)
        self.assertEqual(self.auth.events[-1]["adapter"], first)

        def through(handle, adapter):
            self.tool.adapter = adapter
            try:
                return self.read(handle)
            except PermissionError:
                return self.auth.events[-1]["reason"]

        self.auth.adapters = {first: digests, other: digests}
        self.assertEqual(self.approval(**fields), old)  # A retry keeps the first route.
        self.assertEqual(through(old, "other-adapter"), "adapter_unapproved")
        self.assertEqual(self.lab.calls, [])
        self.assertEqual(through(old, "region-adapter"), {"region": "east"})
        with self.assertRaises(ValueError):  # The same request for another route is another request.
            self.approval(adapter=other, **fields)
        with self.assertRaises(ValueError):  # Several serve the definition, so the owner says which.
            self.approval(request_key="unnamed", **fields)
        fresh = self.approval(request_key="fresh", adapter=other, **fields)
        self.assertEqual(through(fresh, "region-adapter"), "adapter_unapproved")
        self.assertEqual(through(fresh, "other-adapter"), {"region": "east"})
        self.assertEqual(len(self.lab.calls), 2)
        # A withdrawn adapter stops its grants and moves none of them. Approved again, it serves them again.
        self.auth.adapters = {other: digests}
        for adapter in ("region-adapter", "other-adapter"):
            self.assertEqual(through(old, adapter), "adapter_unapproved")
        with self.assertRaises(PermissionError):
            self.approval(request_key="withdrawn", adapter=first, **fields)
        self.auth.adapters = {first: digests}
        self.assertEqual(through(old, "region-adapter"), {"region": "east"})
        # Without an approved adapter there is nothing to grant.
        self.auth.adapters = {}
        with self.assertRaises(PermissionError):
            self.approval(request_key="none", **fields)
        for adapter in ("region-adapter", 1, ""):
            with self.subTest(adapter=adapter), self.assertRaises(ValueError):
                self.approval(request_key="malformed", adapter=adapter, **fields)
        with self.assertRaises(ValueError):  # An unpinned grant has no definition for an adapter to serve.
            self.approval(request_key="unpinned", adapter=first)

    # principle P46.5
    def test_adapter_approval_covers_its_configuration(self):
        # PFL-151: approval named an adapter but not its configuration, so a host could repoint an approved adapter
        # (another endpoint, another mapping) and keep reading under the same approval.
        self.tool.configuration = {"endpoint": "regions-a", "timeout": 5}
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1")
        self.assertEqual(self.read(handle), {"region": "east"})
        self.assertEqual(self.auth.events[-1]["adapter"], self.bound())
        calls = len(self.lab.calls)
        # A changed configuration, even edited in place, is an unapproved adapter: no provider call.
        for changed in ({"endpoint": "regions-b", "timeout": 5}, {"endpoint": "regions-a"}, {}):
            with self.subTest(configuration=changed):
                self.tool.configuration.clear()
                self.tool.configuration.update(changed)
                self.denied(handle)
                self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]),
                                 ("invoke", "adapter_unapproved"))
        # A configuration no canonical form can name is refused the same way, never raised.
        circular, deep = {}, []
        circular["self"] = circular
        for _ in range(100_000):
            deep = [deep]
        # Only JSON's own types with text keys are named, so a configuration an adapter could read differently
        # never shares the approved name (review finding on PFL-151), and nothing it holds can raise.
        class Alias(dict):
            pass

        class Broken(dict):
            def items(self):
                raise RuntimeError("broken mapping")

        class Text(str):
            def __lt__(self, other):
                raise RuntimeError("broken key")

        approved = {"endpoint": "regions-a", "timeout": 5}
        for unnamed in ({"endpoint": object()}, {1: "a", "b": 2}, circular, deep, Alias(approved), Broken(approved),
                        {"endpoint": Text("regions-a"), "timeout": 5}, {Text("endpoint"): "regions-a", Text("timeout"): 5},
                        {"endpoint": "regions-a", "timeout": 10 ** 5000}):
            with self.subTest(configuration=type(unnamed).__name__):
                self.tool.configuration = unnamed
                self.denied(handle)
                self.assertEqual(self.auth.events[-1]["reason"], "adapter_unapproved")
        # Keys and containers that encode like other values get no name, so they cannot share one.
        for aliased in ({1: "x"}, {True: "x"}, {None: 1}, {"v": (1, 2)}, {"v": "\ud83d\ude00"}, {"\ud83d": 1}):
            with self.subTest(configuration=repr(aliased)):
                self.assertIsNone(binding("region-adapter", aliased))
        # An astral character and its surrogate pair encode alike, so only the character is named.
        self.assertIsNotNone(binding("region-adapter", {"v": "\U0001F600"}))
        # A host editing the configuration in place while a call names it gets a name or a refusal, never an error.
        edited, stop, interval = {f"key-{index}": index for index in range(200)}, Event(), sys.getswitchinterval()

        def edit():
            while not stop.is_set():
                edited["moved"] = edited.pop("key-100")
                edited["key-100"] = edited.pop("moved")

        sys.setswitchinterval(1e-6)  # Switch threads often, so the edit lands inside the walk.
        editor = Thread(target=edit)
        editor.start()
        try:
            for _ in range(2000):
                binding("region-adapter", edited)
        finally:
            stop.set()
            editor.join()
            sys.setswitchinterval(interval)
        self.assertEqual(len(self.lab.calls), calls)
        # Changed while the provider reads: release checks the configuration again and withholds the result.
        self.tool.configuration = {"endpoint": "regions-a", "timeout": 5}
        self.assertEqual(self.read(handle), {"region": "east"})

        def repointed(resource, request_id):
            self.tool.configuration["endpoint"] = "regions-b"
            return self.lab.metadata(resource, request_id)

        self.tool.provider = repointed
        with self.assertRaises(PermissionError):
            self.read(handle)
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]),
                         ("release", "adapter_unapproved"))
        # A pinned write is refused before anything is staged, the same way.
        self.tool.configuration["endpoint"] = "regions-a"
        writer = self.writer(capability="metadata-region@1")
        self.assertEqual(self.write(writer), {"committed": True})
        self.tool.configuration["endpoint"] = "regions-c"
        self.denied_write(writer)
        self.assertEqual(self.auth.events[-1]["reason"], "adapter_unapproved")
        # Approving a name with no configuration digest is refused, so every approval covers one.
        with self.assertRaises(ValueError):
            self.auth.adapters = {"region-adapter": {self.REGION.digest}}

    # principle P46.4
    def test_withdrawing_an_adapter_withholds_a_pending_result(self):
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1")
        self.tool.provider = self.lab.metadata
        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.adapters = {}
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]),
                         ("release", "adapter_unapproved"))
        # The journal of that denial stays valid: the next read works once the adapter returns.
        self.tool.provider = self.lab.metadata
        self.auth.adapters = {self.bound(): {self.REGION.digest}}
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P32.4 P46
    def test_a_suspension_outranks_an_adapter_withdrawn_after_resumption(self):
        self.auth.stewards = self.STEWARDS
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1")
        self.tool.provider = self.lab.metadata
        entered, resume = self.held_read()
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                self.auth.suspend("organization", "organization", "alpha")
                self.auth.lift("organization", "organization", "alpha")
                self.auth.resume(self.owner, handle)
                self.auth.adapters = {}
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.assertEqual(self.auth.events[-1]["reason"], "suspended")
        self.tool.provider = self.lab.metadata
        self.auth.adapters = {self.bound(): {self.REGION.digest}}
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P46
    def test_a_removed_version_can_never_be_redefined(self):
        self.wire(self.REGION)
        self.auth.capabilities = ()
        with self.assertRaises(ValueError):
            self.auth.capabilities = (Capability("metadata-region", 1, ("region", "status")),)
        self.auth.capabilities = (self.REGION,)
        self.assertEqual(self.read(self.approval(capability="metadata-region@1")), {"region": "east"})

    def test_a_changed_registry_entry_denies_the_pinned_assignment(self):
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1")
        # Defense in depth: even a registry changed behind the setter cannot widen the pin.
        with patch.dict(self.auth._capabilities, {"metadata-region@1": self.BROAD}):
            self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "capability_unverified")

    def test_digests_cover_name_version_and_fields(self):
        base = self.REGION.digest
        for other in (Capability("metadata-region", 2, ("region",)), Capability("metadata-other", 1, ("region",)),
                      Capability("metadata-region", 1, ("region", "status"))):
            with self.subTest(other=other):
                self.assertNotEqual(other.digest, base)
        for capability in ("metadata-region@0", "Bad@1", "x@1000", 1):
            with self.subTest(capability=capability), self.assertRaises(ValueError):
                Request(self.a, "metadata.read", "alpha", self.a, 30, "check", None, capability)

    # principle P46.1
    def test_definitions_are_immutable_and_a_removed_one_denies(self):
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1")
        with self.assertRaises(ValueError):
            self.auth.capabilities = (Capability("metadata-region", 1, ("region", "status")),)
        self.assertEqual(self.read(handle), {"region": "east"})
        self.auth.capabilities = ()
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "capability_unverified")

    def test_a_definition_that_gives_the_digest_of_another_is_refused(self):
        """A subclass of `Capability` can give any digest. Each engine computes the digest itself (PFL-236)."""
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1")
        region = self.REGION
        wider = type("Wider", (Capability,), {"digest": property(lambda _: region.digest)})
        with self.assertRaises(ValueError):
            self.auth.capabilities = (wider("metadata-region", 1, ("region", "status")),)
        self.assertEqual(self.auth.capabilities, (region,))
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P46.3
    def test_capabilities_must_be_registered_and_well_formed(self):
        self.wire(self.REGION)
        for capability in ("metadata-region@9", "other@1", "Metadata@1", "metadata-region", "metadata-region@0"):
            with self.subTest(capability=capability), self.assertRaises(ValueError):
                self.approval(request_key="bad", capability=capability)
        for name, version, fields in (("Bad", 1, ("region",)), ("ok", 0, ("region",)), ("ok", 1, ()),
                                      ("ok", 1, ("private",)), ("ok", 1, ("status", "region")),
                                      ("ok", 1, ["region"]), ("ok", True, ("region",))):
            with self.subTest(name=name, version=version, fields=fields), self.assertRaises(ValueError):
                Capability(name, version, fields)
        bound = "ok@sha256:" + "0" * 64
        for adapters in ({"Bad": set()}, {bound: {"sha256:x"}}, {bound: "sha256:" + "0" * 64}, {bound: None},
                         {"ok": {self.REGION.digest}}, {"ok@sha256:x": set()}, {"Bad@" + bound[3:]: set()}):
            with self.subTest(adapters=adapters), self.assertRaises(ValueError):
                self.auth.adapters = adapters
        for fields in ((1, "region"), ([],), ("region", None)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                Capability("ok", 1, fields)
        # The live policy cannot be edited around its validation.
        with self.assertRaises(TypeError):
            self.auth.adapters["region-adapter"] = "junk" + self.REGION.digest
        handle = self.approval(request_key="listed", capability="metadata-region@1")
        self.tool.adapter = ["region-adapter"]
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "adapter_unapproved")

    def lifecycle(self):
        return [e["phase"] for e in self.auth.events
                if e["phase"] in ("suspended", "expired", "revoked", "active")]

    # principle P32
    def test_lapsed_assignment_expires_instead_of_suspending(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval(duration=10)
        self.lab.now = 10
        self.auth.suspend("organization", "organization", "alpha")
        # Suspension records the expiry at once, so a clock that steps back cannot revive it.
        self.assertEqual(self.lifecycle(), ["expired"])
        self.lab.now = 5
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")

    # principle P32
    def test_a_second_suspension_changes_nothing(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.auth.suspend("alpha-owner", "owner", "alpha")
        self.auth.suspend("organization", "organization", "alpha")
        self.assertEqual(self.lifecycle(), ["suspended"])
        self.auth.lift("alpha-owner", "owner", "alpha")
        self.auth.lift("organization", "organization", "alpha")
        self.auth.resume(self.owner, handle)
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P32.1
    def test_same_level_escalation_revokes_a_suspended_assignment(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        self.auth.restrict("organization", "organization", "alpha")
        self.assertEqual(self.lifecycle(), ["suspended", "revoked"])
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "revoked")
        # The host stays healthy for unrelated work.
        other = self.approval(request_key="other", resource="beta")
        self.assertEqual(self.read(other, resource="beta"), {"region": "west"})

    def test_resuming_past_the_deadline_expires_even_under_restriction(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval(duration=10)
        self.auth.suspend("organization", "organization", "alpha")
        self.lab.now = 10
        with self.assertRaises(PermissionError):
            self.auth.resume(self.owner, handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.assertEqual(self.lifecycle(), ["suspended", "expired"])

    def test_suspended_assignment_under_an_invalid_clock_reports_invalid_time(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        self.lab.now = float("nan")
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "invalid_time")

    # principle P32
    def test_owner_and_worker_can_end_a_suspended_assignment(self):
        self.auth.stewards = self.STEWARDS
        closed = self.approval()
        surrendered = self.approval(request_key="surrendered")
        self.auth.suspend("organization", "organization", "alpha")
        self.assertEqual(self.auth.close(self.owner, closed, "cancelled"), "cancelled")
        self.assertEqual(self.surrender(surrendered), {"active": False})
        self.auth.lift("organization", "organization", "alpha")
        for handle in (closed, surrendered):
            with self.subTest(handle=handle), self.assertRaises(PermissionError):
                self.auth.resume(self.owner, handle)

    # principle P20.1
    def test_deadline_reached_during_read(self):
        def slow_read(resource, request_id):
            self.lab.now = 300
            return self.lab.metadata(resource, request_id)

        self.tool.provider = slow_read
        with self.assertRaises(PermissionError):
            self.read(self.approval())
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")

    # principle P20.2
    def test_nonfinite_clock_blocks_each_phase(self):
        handle = self.approval()
        for bad_time in (float("nan"), float("inf"), float("-inf")):
            for phase in ("invoke", "release"):
                with self.subTest(phase=phase, now=bad_time):
                    self.lab.now = bad_time if phase == "invoke" else 0
                    before = len(self.lab.calls)

                    def provider(resource, request_id):
                        self.lab.now = bad_time
                        return self.lab.metadata(resource, request_id)

                    self.tool.provider = provider
                    with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                        self.read(handle)
                    self.assertEqual(len(self.lab.calls) - before, int(phase == "release"))
                    event = self.auth.events[-1]
                    self.assertEqual((event["phase"], event["reason"]), (phase, "invalid_time"))
                    self.assertIsNone(event["time"])
        json.dumps(self.auth.events, allow_nan=False)

    def assert_exit_denied(self, stop):
        worker = self.host.worker(self.a)

        def exit_before_release(resource, request_id):
            metadata = self.lab.metadata(resource, request_id)
            stop(worker)
            worker.process.wait(timeout=5)
            return metadata

        self.tool.provider = exit_before_release
        with self.assertRaises(PermissionError):
            self.read(self.approval())
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual(self.auth.events[-1]["phase"], "release")
        self.assertEqual(self.auth.events[-1]["reason"], "wrong_recipient")

    # principle P06.3
    def test_recipient_is_reverified(self):
        def changed_binding(resource, request_id):
            self.host.unbind(self.a)
            return self.lab.metadata(resource, request_id)

        self.tool.provider = changed_binding
        with self.assertRaises(PermissionError):
            self.read(self.approval())
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual(self.auth.events[-1]["decision"], "deny")
        self.assertEqual(self.auth.events[-1]["reason"], "wrong_recipient")

    def test_unpaired_surrogates_are_malformed_before_authorization(self):
        handle = self.approval(duration=10)
        self.denied(handle, resource="café")
        self.assertEqual(self.auth.events[-1]["reason"], "outside_assignment")
        for now in (9, 10):
            self.lab.now = now
            for field, value in (("action", "\ud800"), ("resource", "\udfff")):
                with self.subTest(now=now, field=field):
                    self.denied(handle, **{field: value})
                    event = self.auth.events[-1]
                    self.assertEqual(event["reason"], "malformed_request")
                    self.assertIsNone(event["assignment"])
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")

    def test_malformed_request_still_records_denial_with_invalid_time(self):
        handle = self.approval()
        self.lab.now = float("nan")
        before = len(self.auth.events)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.read(handle, resource="\udfff")
        self.assertFalse(self.lab.calls)
        self.assertEqual(len(self.auth.events), before + 1)
        event = self.auth.events[-1]
        self.assertEqual((event["phase"], event["decision"], event["reason"]),
                         ("invoke", "deny", "malformed_request"))
        self.assertIsNone(event["time"])
        self.assertIsNone(event["assignment"])
        self.assertFalse(handle in json.dumps(event, allow_nan=False), "audit included a handle")

    def test_authorize_rejects_unknown_phase(self):
        # Unknown phases must raise ValueError before charging budget or recording an allow (P07/P29/P30, PFL-200).
        for bad in ("typo", "", None, 1):
            with self.subTest(phase=bad):
                self.setUp()
                handle = self.approval(reads=1)
                before = len(self.auth.events)
                expected = ValueError if type(bad) is str else (ValueError, TypeError)
                with self.assertRaises(expected) as raised:
                    self.auth.authorize(self.a, handle, "metadata.read", "alpha", "a" * 24, bad)
                if type(bad) is str:
                    self.assertEqual(str(raised.exception), "Invalid metadata phase")
                self.assertEqual(len(self.auth.events), before)
                # Valid invoke and release still succeed and spend the single allowed read.
                self.assertEqual(self.read(handle), {"region": "east"})
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    self.auth.authorize(self.a, handle, "metadata.read", "alpha", "b" * 24, "invoke")
                self.assertEqual(self.auth.events[-1]["reason"], "budget_exhausted")


# Every way a clock can fail to give a usable reading. Each must be denied and recorded, never let through.
CLOCK_FAULTS = (OSError("synthetic-clock-detail"), ValueError("synthetic-clock-detail"),
                RuntimeError("synthetic-clock-detail"), OverflowError("synthetic-clock-detail"), 10 ** 400, "now",
                True, Decimal("5"), Fraction(5))


def reading(fault):
    """A clock side effect: raise the fault, or return it as the reading."""
    return fault if isinstance(fault, BaseException) else (lambda: fault)


class RefusingLog(list):
    """An audit log that refuses the chosen events. Its error carries a detail nobody else may see."""

    def __init__(self, events, refuses=lambda event: True):
        super().__init__(events)
        self.refuses = refuses

    def append(self, event):
        if self.refuses(event):
            raise OSError("private-audit-detail")
        super().append(event)


class MemoryClockCases:
    """EA-REV-001: the memory host denies and records a clock it cannot read, then resumes. SQLite fences on a clock
    that raises and records invalid_time for a reading it cannot use (test_sqlite_authorization)."""

    # principle P20.2
    def test_an_owner_decision_reads_the_clock_once_and_any_fault_changes_nothing(self):
        # PFL-054, PFL-132: one valid reading decides and dates each change. NaN or infinity would set a deadline
        # that never passes, so they refuse the change as a fault does.
        for n, fault in enumerate((*CLOCK_FAULTS, float("nan"), float("inf"))):
            with self.subTest(fault=repr(fault)[:24]):
                key = f"fault-{n}"
                before = (len(self.auth._assignments), len(self.auth.events))
                with patch.object(self.auth, "clock", side_effect=reading(fault)), self.assertRaises(ValueError):
                    self.approval(request_key=key)
                self.assertEqual((len(self.auth._assignments), len(self.auth.events)), before)
                with patch.object(self.auth, "clock", wraps=self.lab.clock) as clock:
                    handle = self.approval(request_key=key)
                self.assertEqual(clock.call_count, 1)
                events = len(self.auth.events)
                with patch.object(self.auth, "clock", side_effect=reading(fault)), self.assertRaises(ValueError):
                    self.auth.close(self.owner, handle, "cancelled")
                self.assertEqual((self.auth._assignments[handle].state, len(self.auth.events)), ("active", events))
                with patch.object(self.auth, "clock", wraps=self.lab.clock) as clock:
                    self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
                self.assertEqual((clock.call_count, len(self.auth.events)), (1, events + 1))
                # Closing it again decides nothing, so it needs no reading and survives a faulty clock.
                with patch.object(self.auth, "clock", side_effect=reading(fault)) as clock:
                    self.assertEqual(self.auth.close(self.owner, handle, "completed"), "cancelled")
                self.assertEqual((clock.call_count, len(self.auth.events)), (0, events + 1))
                # An owner's answer to a case is a decision too.
                case = self.escalate()["reference"]
                pending = self.auth.escalations(self.owner)
                events = len(self.auth.events)
                for decide in (lambda: self.auth.offer(self.owner, case, duration=10, reads=1),
                               lambda: self.auth.decline(self.owner, case)):
                    with patch.object(self.auth, "clock", side_effect=reading(fault)), self.assertRaises(ValueError):
                        decide()
                    self.assertEqual((self.auth.escalations(self.owner), len(self.auth.events)), (pending, events))
                with patch.object(self.auth, "clock", wraps=self.lab.clock) as clock:
                    self.auth.decline(self.owner, case)
                self.assertEqual((clock.call_count, len(self.auth.events)), (1, events + 1))

    # principle P20.2
    def test_a_restriction_change_refuses_any_clock_fault_and_records_it(self):
        # PFL-071: a restriction, suspension, lift or resumption that cannot be dated is refused and recorded.
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        for fault in CLOCK_FAULTS:
            for name, change in (("restrict", lambda: self.auth.restrict("alpha-owner", "owner", "alpha")),
                                 ("lift", lambda: self.auth.lift("organization", "organization", "alpha")),
                                 ("resume", lambda: self.auth.resume(self.owner, handle))):
                with self.subTest(fault=repr(fault)[:24], change=name):
                    start = len(self.auth.events)
                    with patch.object(self.auth, "clock", side_effect=reading(fault)) as clock, \
                            self.assertRaises(PermissionError):
                        change()
                    self.assertEqual(clock.call_count, 1)
                    self.assertEqual([(e["phase"], e["reason"], e["time"]) for e in self.auth.events[start:]],
                                     [(name, "invalid_time", None)])
                    self.assertEqual(self.auth._assignments[handle].state, "suspended")
                    self.assertEqual(len(self.auth._restrictions), 1)

    # principle P20.2
    def test_an_approval_whose_deadline_a_float_cannot_hold_is_refused(self):
        # PFL-132: the reading is finite, but reading plus duration is not, so the deadline could never be checked.
        edge = int(sys.float_info.max) + 2 ** 970 - 1
        with patch.object(self.auth, "clock", return_value=edge), self.assertRaises(ValueError):
            self.approval()
        # At 1e20 a float cannot add the duration, so the deadline would equal the approval time: already over.
        self.assertEqual(1e20 + EXAMPLE["duration"], 1e20)
        with patch.object(self.auth, "clock", return_value=1e20), self.assertRaises(ValueError):
            self.approval()
        self.assertEqual((self.auth._assignments, self.auth.events), ({}, []))

    # principle P20.2
    def test_a_review_under_a_faulty_clock_waits_and_reads_the_clock_once(self):
        self.auth.recovery = {"alpha": "review"}
        self.failing_handle = handle = self.approval()
        self.fail_next_read()
        for fault in CLOCK_FAULTS:
            with self.subTest(fault=repr(fault)[:24]):
                start = len(self.auth.events)
                with patch.object(self.auth, "clock", side_effect=reading(fault)) as clock, \
                        self.assertRaises(PermissionError):
                    self.auth.review(self.owner, handle)
                self.assertEqual(clock.call_count, 1)
                self.assertEqual([(e["phase"], e["reason"], e["time"]) for e in self.auth.events[start:]],
                                 [("review", "nothing_to_review", None)])
        self.auth.review(self.owner, handle)
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P20.2
    def test_a_clock_fault_and_a_refused_record_together_expose_nothing(self):
        # EA-REV-001: both fail at once. The denial stays generic and the operator learns which phase went unrecorded.
        handle = self.approval()
        for fault in (OSError("synthetic-clock-detail"), ValueError("synthetic-clock-detail")):
            for phase in ("invoke", "release"):
                with self.subTest(fault=repr(fault)[:12], phase=phase):
                    calls = len(self.lab.calls)
                    samples = [0] * (phase == "release") + [fault]
                    with patch.object(self.auth, "clock", side_effect=samples), \
                            self.refusing(lambda event: event["reason"] == "clock_unavailable") as logged:
                        self.denied_without_detail(lambda: self.read(handle))
                    self.assertEqual(len(self.lab.calls) - calls, int(phase == "release"))
                    self.assertIn(phase, "".join(logged))
                    self.assertNotIn("synthetic-clock-detail", "".join(logged))
                    self.assertEqual(self.auth._invoked, {})
                    self.assertEqual(self.read(handle), {"region": "east"})

    # principle P20.2
    def test_an_approval_the_log_refuses_grants_nothing_and_its_retry_grants_one(self):
        # EA-REV-010: the record comes first, so a retry cannot leave a second live assignment.
        with self.refusing():
            self.denied_without_detail(self.approval)
        self.assertEqual((self.auth._assignments, self.auth._requests, self.auth._handles), ({}, {}, {}))
        handle = self.approval()
        self.assertEqual(self.approval(), handle)
        self.assertEqual(len(self.auth._assignments), 1)
        self.assertEqual([e["phase"] for e in self.auth.events], ["approve"])

    def test_a_log_that_approves_during_a_restriction_leaves_none_of_it_undone(self):
        self.auth.stewards = self.STEWARDS
        test = self

        class Log(list):
            when = lift = None

            def append(self, event):
                super().append(event)
                if event["phase"] == self.when:
                    self.when = None
                    if self.lift:
                        test.auth.lift("organization", "organization", "alpha")
                    self.fresh = test.auth.approve(test.owner, **dict(EXAMPLE, resource=self.lift or "beta", request_key="fresh"))

        # During one assignment's record it approves elsewhere. During the restriction's own record it can also lift it.
        for call, state in (("restrict", "revoked"), ("suspend", "suspended")):
            for when, lift in ((state, None), (call, "alpha")):
                with self.subTest(call=call, when=when):
                    self.setUp()
                    self.auth.stewards = self.STEWARDS
                    handles = [self.approval(request_key=key) for key in ("one", "two")]
                    self.auth.events = log = Log()
                    log.when, log.lift = when, lift
                    getattr(self.auth, call)("organization", "organization", "alpha")
                    self.assertEqual([self.auth._assignments[h].state for h in handles], [state] * 2)
                    for handle in handles:
                        with self.assertRaises(PermissionError):
                            self.auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke")
                    self.auth.authorize(self.a, log.fresh, "metadata.read", lift or "beta", "r", "invoke")

    # principle P22.1
    def test_an_interrupt_anywhere_in_an_approval_leaves_no_live_assignment_without_its_record(self):
        def interrupt(line):
            def trace(frame, kind, _):
                if frame.f_code is not Authority.approve.__code__:
                    return None
                if kind == "line" and frame.f_lineno == line:
                    raise KeyboardInterrupt
                return trace
            return trace

        lines = sorted({line for _, _, line in Authority.approve.__code__.co_lines() if line})
        interrupted = 0
        for line in lines:
            with self.subTest(line=line):
                self.setUp()
                before = sys.gettrace()
                sys.settrace(interrupt(line))
                try:
                    self.approval()
                except KeyboardInterrupt:
                    interrupted += 1
                finally:
                    sys.settrace(before)
                live = {assignment.reference for assignment in self.auth._assignments.values()}
                self.assertEqual(live, {event["assignment"] for event in self.auth.events})
                handle = self.approval()  # A retry is never blocked, and never a second assignment.
                self.assertEqual((list(self.auth._assignments), len(self.auth.events)), ([handle], 1))
        self.assertGreater(interrupted, 15)

    # principle P22.1
    def test_an_interrupted_log_cannot_stop_a_restriction_halfway(self):
        for call, state in (("restrict", "revoked"), ("suspend", "suspended")):
            with self.subTest(call=call):
                self.setUp()
                self.auth.stewards = self.STEWARDS
                handles = [self.approval(request_key=key) for key in ("one", "two")]
                with patch.object(self.auth, "events", Mock(append=Mock(side_effect=KeyboardInterrupt))), \
                        self.assertRaises(KeyboardInterrupt):
                    getattr(self.auth, call)("organization", "organization", "alpha")
                self.assertEqual([self.auth._assignments[handle].state for handle in handles], [state] * 2)
                self.auth.settle(self.owner, "beta")  # Any later record writes the owed ones first, in order.
                self.assertEqual([e["phase"] for e in self.auth.events[2:]], [call, state, state, "settle"])

    # principle P22.1
    def test_an_interrupt_between_the_endings_of_a_restriction_loses_no_record(self):
        for call, state in (("restrict", "revoked"), ("suspend", "suspended")):
            with self.subTest(call=call):
                self.setUp()
                self.auth.stewards = self.STEWARDS
                live = [self.auth._assignments[self.approval(request_key=str(key))] for key in range(4)]

                def interrupted(assignment, state, apply=self.auth._apply):
                    if assignment is live[3]:
                        raise KeyboardInterrupt
                    apply(assignment, state)

                with patch.object(self.auth, "_apply", interrupted), self.assertRaises(KeyboardInterrupt):
                    getattr(self.auth, call)("organization", "organization", "alpha")
                self.assertEqual([assignment.state for assignment in live], [state] * 3 + ["active"])
                getattr(self.auth, call)("organization", "organization", "alpha")  # Repeating it ends the rest.
                self.assertEqual([assignment.state for assignment in live], [state] * 4)
                # The next record writes the owed ones first: the first call's own, then one for each ending it made.
                self.assertEqual([(e["phase"], e["assignment"]) for e in self.auth.events[4:]], [
                    (call, None), *((state, assignment.reference) for assignment in live[:3]),
                    (call, None), (state, live[3].reference)])

    # principle P21.1
    def test_a_write_held_in_its_store_when_its_tool_moves_stays_with_the_authority_that_admitted_it(self):
        # PFL-185: the tool took its authority again at each step, so a write whose tool moved had two deciders.
        # Memory only: a SQLite restart shuts the old generation down, and both generations write one log.
        for step in ("prepare", "commit"):
            with self.subTest(step=step):
                old, handle = self.auth, self.approval(action="metadata.write", request_key=f"moved-{step}")
                entered, resume, call = Event(), Event(), getattr(self.lab, step)
                self.addCleanup(resume.set)

                def paused(*args):
                    entered.set()
                    self.assertTrue(resume.wait(5))
                    return call(*args)

                with patch.object(self.lab, step, paused), ThreadPoolExecutor(1) as executor:
                    write = executor.submit(self.write, handle)
                    try:
                        self.assertTrue(entered.wait(5))
                        self.restart_authority()
                    finally:
                        resume.set()
                    self.assertEqual(write.result(timeout=5), {"committed": True})
                request_id = self.lab.writes[-1][2]
                self.assertEqual(self.told(old, request_id), [("invoke", "approved"), ("release", "approved")])
                self.assertEqual(self.told(self.auth, request_id), [])
        # A step that fails after the tool moved is the admitting authority's too. It keeps the failure, and it is the
        # one that fences the store, asks it, and takes the fence down. The new authority hears nothing, and the old
        # one can then retire. With no failing step, the owner closes the assignment while the tool moves.
        failed, kept = ("failed", "retry_permitted"), [("invoke", "approved"), ("release", "approved")]
        for moves, fails, action, outcome in (
                ("metadata", "metadata", "metadata.read", [kept[0], failed]),
                ("prepare", "prepare", "metadata.write", [kept[0], failed]),
                ("commit", "commit", "metadata.write", [*kept, failed]),
                ("prepare", "commit", "metadata.write", [*kept, ("commit", "revoked")]),  # Its store has `revoke`.
                ("prepare", None, "metadata.write", [kept[0], ("release", "cancelled")])):  # So has this one.
            with self.subTest(moves=moves, fails=fails):
                old, handle = self.auth, self.approval(action=action, request_key=f"lost-{moves}-{fails or 'closed'}")
                steps = {name: getattr(self.lab, name) for name in (moves, fails) if name}

                def step(name, *args):
                    if name == moves:
                        self.restart_authority()  # The host moves the tool while this call is in the provider or store.
                        if not fails:
                            old.close(self.owner, handle, "cancelled")
                    if name == fails:
                        raise TimeoutError("reply lost")
                    return steps[name](*args)

                with ExitStack() as patched:
                    for name in steps:  # The tool holds the provider itself, and looks each store step up.
                        place = (self.tool, "provider") if name == "metadata" else (self.lab, name)
                        patched.enter_context(patch.object(*place, partial(step, name)))
                    if moves != fails:
                        patched.enter_context(patch.object(self.lab, "revoke", lambda _: "revoked", create=True))
                    with self.assertRaises(TimeoutError if fails else PermissionError):
                        (self.read if action == "metadata.read" else self.write)(handle)
                request_id = [e["request_id"] for e in old.events if e["phase"] == "invoke"][-1]
                self.assertEqual((self.told(old, request_id), self.told(self.auth, request_id)), (outcome, []))
                self.assertIsNone(self.retired(old))
                self.assertEqual(old.unsettled()["fences"], [])

    # principle P20.3 P22.2
    def test_an_interrupt_while_an_ending_gives_a_commit_up_cannot_let_a_retirement_outrun_it(self):
        # PFL-229: the Python engine took the commit out of `committing` before it kept it as `late`. Ctrl-C in the
        # clock reading or the log write between the two left it in neither, and the retirement was confirmed.
        enders = [
            ("cancel", "alpha", lambda handle: self.auth.close(self.owner, handle, "cancelled")),
            ("surrender", "alpha", lambda handle: self.auth.surrender(self.a, handle, "host")),
            ("suspend", "beta", lambda handle: self.auth.suspend("beta-owner", "owner", "beta")),
            ("restrict", "alpha", lambda handle: self.auth.restrict("organization", "organization", "alpha")),
        ]
        armed = []

        def clock():
            if armed == ["clock"]:
                armed.clear()
                raise KeyboardInterrupt
            return self.lab.now

        def interrupts(event):
            if armed == ["log"] and event["phase"] == "failed":
                armed.clear()
                raise KeyboardInterrupt
            return False

        for name, resource, end in enders:
            for where in ("log", "clock"):
                with self.subTest(ender=name, interrupt=where):
                    with patch.object(self.lab, "clock", clock):
                        self.restart_authority()
                    old = self.auth
                    old.stewards = self.STEWARDS
                    old.events = RefusingLog(old.events, interrupts)
                    handle = self.approval(action="metadata.write", resource=resource, request_key=f"{name}-{where}")

                    def during():
                        armed.append(where)
                        try:
                            with self.assertRaises(KeyboardInterrupt):
                                end(handle)
                        finally:
                            armed.clear()  # A reading or a record after this must not stop the whole run.
                        for _ in range(2):  # The page says to retire again after an interrupt.
                            with self.assertRaisesRegex(Unconfirmed, "^Access ended, but a write may still land$"):
                                old.retire()
                        left = old.unsettled()
                        self.assertIn(self.lab.writes[-1][2], left["late"] + left["committing"])

                    reply, request_id = self.late_commit(handle, resource, during)
                    self.assertIsInstance(reply, PermissionError)
                    self.assertEqual(self.told(old, request_id)[-1], ("commit", "quarantined"))
                    self.assertIsNone(old.retire())
                    left = old.unsettled()
                    self.assertEqual([left[kind] for kind in ("invoked", "committing", "late", "owed")], [[]] * 4)

    # principle P07 P22.2
    def test_an_interrupt_as_a_failed_commit_is_kept_cannot_let_a_retirement_outrun_it(self):
        # PFL-229, the same order in `_failed`: a write whose store call failed left `_committing` before it was kept
        # as late. Ctrl-C between the two left it in neither, though its store had not said whether it landed.
        old, handle, answer = self.auth, self.writer(), []

        class Interrupted(dict):
            def __setitem__(self, request_id, reference):
                raise KeyboardInterrupt

        def revoke(request_id):
            if not answer:
                raise TimeoutError("unreachable")
            return answer[0]

        with patch.object(self.lab, "revoke", revoke, create=True), patch("jitaa.authorization.COMMIT_WAIT", 0.2):
            with patch.object(self.lab, "commit", side_effect=TimeoutError("reply lost")), \
                    patch.object(old, "_late", Interrupted()), self.assertRaises(KeyboardInterrupt):
                self.tool.write(self.host.worker(self.a).channel,
                                {"handle": handle, "resource": "alpha", "value": "held"})
            request_id = self.lab.writes[-1][2]
            with self.assertRaisesRegex(Unconfirmed, "^Access ended, but a write may still land$"):
                old.retire()
            left = old.unsettled()
            self.assertEqual(left["committing"] + left["late"], [request_id])
            answer.append("revoked")
            self.assertIsNone(self.retired(old))
        self.assertIn(("commit", "revoked"), self.told(old, request_id))

    # principle P22.1
    def test_an_interrupt_between_the_endings_of_a_retirement_loses_no_record(self):
        live = [self.auth._assignments[self.approval(request_key=str(key))] for key in range(4)]

        def interrupted(assignment, state, apply=self.auth._apply):
            if assignment is live[3]:
                raise KeyboardInterrupt
            apply(assignment, state)

        def stopped(*args):
            raise KeyboardInterrupt

        # Before the first ending: the authority is retired, and the record that marks it is owed already.
        with patch.object(self.auth, "_narrowed", stopped), self.assertRaises(KeyboardInterrupt):
            self.auth.retire()
        self.assertEqual(([assignment.state for assignment in live], self.auth.unsettled()["owed"]),
                         (["active"] * 4, ["retire"]))
        with patch.object(self.auth, "_apply", interrupted), self.assertRaises(KeyboardInterrupt):
            self.auth.retire()
        self.assertEqual([assignment.state for assignment in live], ["revoked"] * 3 + ["active"])
        with self.assertRaises(PermissionError):  # It is retired already, so it approves nothing meanwhile.
            self.approval(request_key="later")
        self.assertIsNone(self.auth.retire())  # Retiring again ends the rest, and only then confirms.
        self.assertEqual([assignment.state for assignment in live], ["revoked"] * 4)
        self.assertEqual([(e["phase"], e["assignment"]) for e in self.auth.events[4:]],
                         [("retire", None), *(("revoked", assignment.reference) for assignment in live)])

    # principle P20.2
    def test_a_change_that_restores_access_needs_its_record_first(self):
        self.auth.stewards = self.STEWARDS
        self.auth.recovery = {"alpha": "review"}
        handle = self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        with self.refusing():
            self.denied_without_detail(lambda: self.auth.lift("organization", "organization", "alpha"))
        self.assertEqual(len(self.auth._restrictions), 1)
        self.auth.lift("organization", "organization", "alpha")
        with self.refusing():
            self.denied_without_detail(lambda: self.auth.resume(self.owner, handle))
        self.assertEqual(self.auth._assignments[handle].state, "suspended")
        self.auth.resume(self.owner, handle)
        self.failing_handle = handle
        self.fail_next_read()
        with self.refusing():
            self.denied_without_detail(lambda: self.auth.review(self.owner, handle))
        self.denied(handle)  # The failure is still unreviewed.
        self.assertEqual(self.auth.events[-1]["reason"], "review_required")
        self.auth.review(self.owner, handle)
        with self.refusing():
            case = self.escalate()["reference"]  # It grants nothing, so it stands and its record is owed.
        self.assertEqual([e["phase"] for e in self.auth._owed], ["escalate"])
        for answer in (lambda: self.auth.offer(self.owner, case, duration=10, reads=1),
                       lambda: self.auth.decline(self.owner, case)):
            pending = self.auth.escalations(self.owner)
            with self.refusing():
                self.denied_without_detail(answer)
            self.assertEqual(self.auth.escalations(self.owner), pending)
            answer()

    def test_a_grant_cannot_be_recorded_without_a_usable_time(self):
        for now in (None, UNDATED, float("inf"), True):
            with self.subTest(now=now), self.assertRaises(TypeError):
                self.auth._record(None, self.owner, "approve", "approved", "request", now=now)

    # principle P20.2
    def test_a_worker_call_about_its_own_assignment_records_any_clock_fault(self):
        handle = self.approval()
        for fault in CLOCK_FAULTS:
            for call in (self.status, self.surrender):
                with self.subTest(fault=repr(fault)[:24], call=call.__name__):
                    start = len(self.auth.events)
                    with patch.object(self.auth, "clock", side_effect=reading(fault)) as clock, \
                            self.assertRaisesRegex(PermissionError, "^Access denied$"):
                        call(handle)
                    self.assertEqual(clock.call_count, 1, "the denial sampled the clock again")
                    events = self.auth.events[start:]
                    self.assertEqual([(e["decision"], e["reason"], e["time"]) for e in events],
                                     [("deny", "clock_unavailable", None)])
                    self.assertNotIn("synthetic-clock-detail", json.dumps(events))
        self.assertEqual(self.status(handle), {"active": True})

    # principle P20.2
    def test_a_clock_fault_after_a_grant_commits_keeps_the_handle(self):
        for n, fault in enumerate(CLOCK_FAULTS):
            with self.subTest(fault=repr(fault)[:24]):
                # The grant reads the clock once; the record of the worker's call reads it again and fails.
                self.auth.preapproved = {}
                self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 1)}
                with patch.object(self.auth, "clock", side_effect=[0, fault]) as clock:
                    handle = self.direct_request(request_key=f"survive-{n}")["handle"]
                self.assertEqual(clock.call_count, 2)
                self.assertEqual(self.read(handle), {"region": "east"})
                case = self.escalate()["reference"]
                self.auth.offer(self.owner, case, duration=10, reads=1)
                with patch.object(self.auth, "clock", side_effect=[0, fault]) as clock:
                    taken = self.take(case)["handle"]
                self.assertEqual(clock.call_count, 2)
                self.assertEqual(self.read(taken), {"region": "east"})
                for phase in ("request", "take"):
                    grant = [e for e in self.auth.events if e["phase"] == phase and e["decision"] == "allow"][-1]
                    self.assertIsNone(grant["time"])

    def test_clock_failure_denies_without_resampling(self):
        handle = self.approval()
        reference = self.auth.events[-1]["assignment"]
        peer = self.approval(worker=self.b, recipient=self.b, request_key="peer")
        for fault in CLOCK_FAULTS:
            for phase in ("invoke", "release"):
                with self.subTest(fault=repr(fault)[:24], phase=phase):
                    before, start = len(self.lab.calls), len(self.auth.events)
                    samples = [0] if phase == "release" else []
                    samples.append(fault)
                    with patch.object(self.auth, "clock", side_effect=samples) as clock:
                        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                            self.read(handle)
                        self.assertEqual(clock.call_count, len(samples))
                    # A fault at release still made the one admitted provider call; at invoke, none.
                    self.assertEqual(len(self.lab.calls) - before, int(phase == "release"))
                    events = self.auth.events[start:]
                    self.assertEqual(len(events), len(samples))
                    event = events[-1]
                    self.assertEqual((event["phase"], event["decision"], event["reason"]),
                                     (phase, "deny", "clock_unavailable"))
                    self.assertIsNone(event["time"])
                    self.assertTrue(reference and event["assignment"] == reference)
                    self.assertTrue(event["request_id"])
                    # A release fault ends the invoke too, so nothing is left waiting for an outcome.
                    self.assertNotIn(event["request_id"], self.auth._invoked)
                    if phase == "release":
                        self.assertEqual(events[0]["decision"], "allow")
                        self.assertTrue(events[0]["request_id"] == event["request_id"] == self.lab.calls[-1][1])
                    audit = json.dumps(events, allow_nan=False)
                    self.assertFalse(handle in audit or "synthetic-clock-detail" in audit)
                    # Nothing is fenced: both workers read again once the clock recovers.
                    self.assertEqual(self.read(peer, caller=self.b), {"region": "east"})
                    self.assertEqual(self.read(handle), {"region": "east"})


class LocalWorkerCases:
    """Memory-host cases on local worker processes, shared by the Python and Rust engines."""

    def launch(self, alias):
        return LocalWorker()

    # principle P30
    def test_a_cancelled_provider_keeps_the_channel_in_step(self):
        class Cancelled(BaseException):
            pass

        handle = self.approval(reads=3)

        def cancelled(resource, request_id):
            raise Cancelled("cancelled")

        self.tool.provider = cancelled
        with self.assertRaises(Cancelled):
            self.read(handle)
        self.tool.provider = self.lab.metadata
        # The worker got a denial for the cancelled call, so the next exchange lines up.
        self.assertEqual(self.read(handle), {"region": "east"})


class AuthorizationTests(LocalWorkerCases, MemoryClockCases, AuthorizationCases, unittest.TestCase):
    pass


class BusyAuthorityTests(unittest.TestCase):
    """PFL-288. The Python engine alone: whoever asked last could go first, so an ending waited while its reads went on."""

    PERMISSIONS = {("alpha-owner", "worker-a", "alpha")}

    class SlowLog(list):
        def append(self, event):
            time.sleep(0.001)
            super().append(event)

    def test_busy_threads_do_not_hold_up_an_ending(self):
        auth, stop, took = Authority(self.PERMISSIONS, time.monotonic), Event(), []
        auth.events = self.SlowLog()
        live, *ending = [auth.approve("alpha-owner", **dict(EXAMPLE, request_key=f"key-{n}")) for n in range(11)]

        def ask():
            while not stop.is_set():
                auth.authorize("worker-a", live, "metadata.read", "alpha", "call", "invoke")

        others = [Thread(target=ask) for _ in range(9)]
        for other in others:
            other.start()
        try:
            for handle in ending:
                started = time.monotonic()
                auth.close("alpha-owner", handle, "cancelled")
                took.append(time.monotonic() - started)
        finally:
            stop.set()
            for other in others:
                other.join()
        self.assertLess(max(took), 1)

    def test_a_thread_that_waited_goes_before_one_that_asks_again_at_once(self):
        # The timing above can come out short by luck without the queue.
        lock, order = Authority(self.PERMISSIONS, time.monotonic)._lock, []

        def wait():
            with lock:
                order.append("waited")

        for _ in range(5):
            with self.subTest():
                waiter = Thread(target=wait)
                with lock:
                    waiter.start()
                    time.sleep(5 * PASSED_OVER)
                with lock:
                    order.append("came later")
                waiter.join()
                self.assertEqual(order, ["waited", "came later"])
                order.clear()

    def test_a_signal_handler_can_end_access_while_its_own_thread_waits(self):
        # Each in a process of its own, because the fault stops it for good.
        code = """if True:
            import signal, sys, threading, time
            from jitaa.authorization import Authority, PASSED_OVER
            auth = Authority({("alpha-owner", "worker-a", "alpha")}, time.monotonic)
            handle = auth.approve("alpha-owner", worker="worker-a", action="metadata.read", resource="alpha",
                                  recipient="worker-a", duration=60, request_key="key")
            held, answers, landed, main = threading.Event(), [], [], threading.get_ident()
            def end(*_):
                answers.append(auth.close("alpha-owner", handle, "cancelled") == "cancelled")
            def end_after_a_commit(*_):  # As an ending waits for a write: the other thread must get the lock for it.
                threading.Thread(target=commit).start()
                with auth._lock:
                    answers.append(auth._commits_done.wait_for(lambda: landed, 10))
            def commit():
                with auth._lock:
                    landed.append(True)
                    auth._commits_done.notify_all()
            signal.signal(signal.SIGUSR1, locals()[sys.argv[1]])
            def hold():
                with auth._lock:
                    held.set()
                    time.sleep(5 * PASSED_OVER)  # The main thread now waits in front.
                    signal.pthread_kill(main, signal.SIGUSR1)
                    time.sleep(5 * PASSED_OVER)
            threading.Thread(target=hold).start()
            held.wait()
            with auth._lock:
                sys.exit(not answers or not answers[0])
        """
        env = {**os.environ, "PYTHONPATH": str(Path(authorization.__file__).parents[1])}
        for handler in "end", "end_after_a_commit":
            with self.subTest(handler=handler):
                self.assertEqual(subprocess.run([sys.executable, "-c", code, handler], env=env, timeout=30).returncode, 0)

    def test_an_interrupt_leaves_the_lock_as_the_caller_expects(self):
        # It can come once the lock is taken and before the caller's `with` can give it back.
        lock = Authority(self.PERMISSIONS, time.monotonic)._lock

        def taken(*, timeout=-1):
            type(lock).__base__.acquire(lock, timeout=timeout)
            raise KeyboardInterrupt

        for held in 0, 1:
            with self.subTest(held=held):
                with patch.object(type(lock), "acquire", staticmethod(taken), create=True):
                    with self.assertRaises(KeyboardInterrupt), lock:
                        self.fail("The block ran")
                self.assertEqual(lock._recursion_count(), held)
                lock.acquire()
        # After a wait on its Condition, the caller's `with` still gives the lock back, so it must be held.
        state = lock._release_save()
        with patch.object(lock, "_next", MagicMock()) as following:
            following.__enter__.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                lock._acquire_restore(state)
        self.assertEqual(lock._recursion_count(), 2)


class EngineSelectionTests(unittest.TestCase):
    def test_only_explicit_rust_selection_requires_the_binding(self):
        with patch.dict("sys.modules", {"_jitaa_rust": None}):
            Authority(set(), Scenario().clock)
            with self.assertRaises(ImportError):
                Authority(set(), Scenario().clock, engine="rust")
            with self.assertRaises(ValueError):
                Authority(set(), Scenario().clock, engine="auto")


class ExistingAgentTests(unittest.TestCase):
    def test_worker_input_excludes_provider_credentials(self):
        secret = "synthetic-provider-credential"
        lab = Scenario()
        worker = LocalWorker()
        self.addCleanup(worker.close)
        auth = Authority({(lab.owner, "worker-a", "alpha")}, lab.clock)
        handle = auth.approve(lab.owner, **EXAMPLE)

        def provider(resource, request_id):
            return {**lab.metadata(resource, request_id), "credential": secret, "status": "private"}

        tool = MetadataTool(auth, lambda channel: "worker-a" if worker.proves(channel) else None,
                            provider, field="status")
        # Capture both actual inputs to the process, including the filtered response.
        with patch.object(worker.control, "send_bytes", wraps=worker.control.send_bytes) as commands, \
                patch.object(worker.channel, "send_bytes", wraps=worker.channel.send_bytes) as replies:
            message = dict(handle=handle, action="metadata.read", resource="alpha")
            # Approved before any field was configured, so it takes the first one. The host never chose region.
            self.assertEqual(worker.invoke(tool, message), {"status": "private"})
            frames = [json.loads(call.args[0]) for pipe in (commands, replies) for call in pipe.call_args_list]
            self.assertEqual(frames, [message, {"status": "private"}])
            self.assertNotIn(secret, json.dumps([frames, auth.events]))
        fresh = auth.approve(lab.owner, **dict(EXAMPLE, request_key="status"))
        with self.assertRaises(ValueError):
            MetadataTool(auth, tool.verify, provider, field="region")
        self.assertEqual(worker.invoke(tool, dict(message, handle=fresh)), {"status": "private"})
        # A tool moved to a new authority keeps its own field until that authority names another default.
        tool.authority = moved = Authority({(lab.owner, "worker-a", "alpha")}, lab.clock)
        handle = moved.approve(lab.owner, **EXAMPLE)
        self.assertEqual(worker.invoke(tool, dict(message, handle=handle)), {"status": "private"})
        moved.projection = "region"
        self.assertEqual(worker.invoke(tool, dict(message, handle=handle)), {"status": "private"})
        self.assertEqual(Authority({(lab.owner, "worker-a", "alpha")}, lab.clock, projection="status").projection, "status")

    # principle P25.1 P28
    def test_receipt_alone_cannot_reissue_a_handle(self):
        lab = Scenario()
        permissions = {(lab.owner, EXAMPLE["worker"], EXAMPLE["resource"])}
        original = Authority(permissions, lab.clock)
        handle = original.approve(lab.owner, **EXAMPLE)
        # Simulate only the retained history, with no live indexes.
        restarted = Authority(permissions, lab.clock)
        restarted._requests = original._requests.copy()
        self.assertFalse(handle in repr(restarted._requests), "receipt included a handle")
        with self.assertRaises(PermissionError):
            restarted.approve(lab.owner, **EXAMPLE)
        self.assertFalse(restarted.events)

    # principle P01.2
    def test_existing_worker_requires_approval(self):
        # The application owns this process before the tool or assignment exists.
        worker = LocalWorker()
        self.addCleanup(worker.close)
        lab = Scenario()
        alias = lab.workers[0]

        def verify(channel):
            return alias if worker.proves(channel) else None

        authority = Authority({(lab.owner, alias, "alpha")}, lab.clock)
        tool = MetadataTool(authority, verify, lab.metadata)
        request = {"action": "metadata.read", "resource": "alpha"}

        with self.assertRaises(PermissionError):
            worker.invoke(tool, dict(request, handle="unissued"))
        self.assertEqual(lab.calls, [])
        self.assertEqual(authority.events[-1]["principal"], alias)
        self.assertEqual(authority.events[-1]["reason"], "unknown_assignment")

        handle = authority.approve(lab.owner, **EXAMPLE)
        result = worker.invoke(tool, dict(request, handle=handle))
        self.assertEqual(result, {"region": "east"})
        self.assertEqual(lab.calls, [("alpha", authority.events[-1]["request_id"])])
