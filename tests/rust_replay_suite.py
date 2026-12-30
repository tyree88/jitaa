"""Issue #130: T1 to T9 and the broken client, replayed with Rust deciding and no Python decision live.

Each case runs two real client processes through the protected tool on `Authority(..., engine="rust")`. It asserts the
reply the client got, the provider calls it added and the records. It proves the engine three ways: the authority is
the Rust one over the compiled host, the compiled host and the compiled worker bindings count what they decided, and
every Python decision fails the test if it runs. Evidence and limits: dev-docs/rust-m6-replay.md."""

import inspect
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import _ephemeral_authorization
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
import authorization
from _rust_authority import RustAuthority
from authorization import Assignment, Authority, MetadataTool, Request
from rust_binding_suite import DECISIONS, PYTHON, Counted
from scenario import IssuanceSnapshot, LocalWorker
from test_authorization import EXAMPLE, AuthorizationCases, RefusingLog
from test_broken_sdk import BrokenSDKCases

EAST, DENIED = ({"region": "east"}, 1), ("Access denied", 0)  # (the reply the client got, provider calls added)


class RustOnly:
    """The fixture of a shared suite on the Rust engine, with every Python decision turned into a failure."""

    def setUp(self):
        self.python = []  # Each Python decision that ran. A compiled call turns its error into a denial, so keep it.

        def off(name):
            def decided(*_, **__):
                self.python.append(name)
                raise AssertionError(f"Python decided: {name}")

            return decided

        def never_for_rust(check):
            # The tool's own Python checks. Only the test-only snapshot of T9 may use them.
            def checked(subject, *args, **kwargs):
                if isinstance(getattr(subject, "authority", subject), RustAuthority):
                    off(check.__name__)()
                return check(subject, *args, **kwargs)

            return checked

        for tripwire in (
            patch.multiple(Authority, **{name: off(name) for name in PYTHON}),
            patch.object(Assignment, "status", off("Assignment.status")),
            patch.object(authorization, "_decide", never_for_rust(authorization._decide)),
            patch.multiple(MetadataTool, _admit=never_for_rust(MetadataTool._admit),
                           _decide=never_for_rust(MetadataTool._decide)),
        ):
            self.enterContext(tripwire)
        self.scene()

    def counted(self, auth):
        """Prove the engine, then count what the compiled host is asked, as rust_binding_suite.Inspected does."""
        self.assertIs(type(auth), RustAuthority)
        self.assertIs(type(auth._host), _ephemeral_authorization.Host)
        self.assertTrue(inspect.isbuiltin(auth._host.read))
        auth._host = Counted(auth._host)
        return auth

    def open_authority(self, permissions=None):
        return self.counted(Authority(permissions or self.permissions, self.lab.clock, engine="rust"))

    def bindings(self):
        self.proofs = Counted(_ephemeral_authorization.Workers())
        return self.proofs

    def launch(self, alias):
        return LocalWorker()

    def decided(self, auth=None):
        """What the compiled host decided, and how many worker proofs the compiled bindings decided."""
        native = (auth or self.auth)._host.decided
        return {**{call: count for call, count in native.items() if call in DECISIONS},
                "verify": self.proofs.decided["verify"]}

    def records(self, start=0, auth=None):
        return [(event["phase"], event["reason"]) for event in (auth or self.auth).events[start:]]

    def tearDown(self):
        self.assertEqual(self.python, [], "a Python decision ran")
        self.assertIs(type(self.auth._host.native), _ephemeral_authorization.Host)
        self.assertIs(type(self.proofs.native), _ephemeral_authorization.Workers)
        self.assertIs(self.host._bindings, self.proofs)
        for event in self.auth.events:
            self.assertEqual(event["decision"], "allow" if event["reason"] == "approved" else "deny")
        super().tearDown()


class ReplayT1ToT9(RustOnly, unittest.TestCase):
    """SPEC.md "Testing Decisions", T1 to T9, in order."""

    # The fixture and helpers of the shared cases, without the cases.
    scene, approval, read, cancellation_sequence = (
        AuthorizationCases.setUp, AuthorizationCases.approval, AuthorizationCases.read,
        AuthorizationCases.cancellation_sequence)

    def attempt(self, handle, caller=None, **changes):
        """One client call: the reply the client process got, and the provider calls it added."""
        before = len(self.lab.calls)
        try:
            reply = self.read(handle, caller, **changes)
        except PermissionError as denial:
            reply = str(denial)
        return reply, len(self.lab.calls) - before

    def test_the_tripwires_fail_a_python_decision(self):
        handle = self.approval()
        for call in (lambda: Authority.authorize(self.auth, self.a, handle, "metadata.read", "alpha", "r", "invoke"),
                     lambda: self.tool._admit({}, set(), "invoke", "r"),
                     lambda: Assignment.status(None, 0),
                     lambda: Authority(self.permissions, self.lab.clock).approve(self.owner, **EXAMPLE)):
            with self.assertRaisesRegex(AssertionError, "^Python decided"):
                call()
        self.assertEqual(self.python, ["authorize", "_admit", "Assignment.status", "approve"])
        self.python.clear()

    def test_a_worker_asks_about_its_own_access_with_no_python_check(self):
        """Status, discovery and surrender. Rust reads the message, proves the worker and decides (#130)."""
        ask = lambda method, message, caller=None: self.host.worker(caller or self.a).invoke(self.tool, message, method)
        handle, start = self.approval(), len(self.auth.events)
        self.auth.disclosed = ("surrendered",)
        self.assertEqual(ask("status", {"handle": handle}), {"active": True})
        self.assertEqual(ask("discover", {"resource": "alpha"}), {"capabilities": []})
        refused = [lambda: ask("status", {"handle": handle}, self.b),  # Another worker's assignment.
                   lambda: ask("status", {"handle": handle, "more": "text"}), lambda: ask("status", {"handle": 1}),
                   lambda: self.tool.status(None, {"handle": handle}),  # No channel proves nobody.
                   lambda: self.tool.discover(None, {"resource": "alpha"})]
        for call in refused:
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                call()
        with patch.object(self.tool, "verify", side_effect=ConnectionError("private-detail")):
            for method in ("status", "discover", "surrender"):
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    ask(method, {"handle": handle} if method != "discover" else {"resource": "alpha"})
        self.assertEqual(ask("surrender", {"handle": handle}), {"active": False})
        self.assertEqual(ask("status", {"handle": handle}), {"active": False, "reason": "surrendered"})
        self.auth.disclosed = ()
        self.assertEqual(ask("status", {"handle": handle}), {"active": False})
        self.assertEqual(self.records(start), [
            ("status", "approved"), ("discover", "nothing_discoverable"), ("status", "wrong_worker"),
            ("status", "malformed_request"), ("status", "malformed_request"), ("status", "wrong_worker"),
            ("discover", "unverified"), ("status", "verifier_unavailable"), ("discover", "verifier_unavailable"),
            ("surrender", "verifier_unavailable"), ("surrender", "approved"), ("status", "surrendered"),
            ("status", "surrendered")])
        self.assertNotIn("private-detail", json.dumps(self.auth.events))
        # Three malformed messages are refused before any proof. A verifier that fails is not the compiled one.
        self.assertEqual(self.decided(), {"approve": 1, "worker_status": 8, "worker_discover": 3, "worker_surrender": 2,
                                          "verify": 8})

    def test_a_worker_asks_for_its_own_access_with_no_python_check(self):
        """A request under a preapproval, a case and a taken offer. Rust reads the message, proves the worker and
        decides (#131)."""
        ask = lambda method, message, caller=None: self.host.worker(caller or self.a).invoke(self.tool, message, method)
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 1)}
        wanted = {"resource": "alpha", "request_key": "ask"}
        handle = ask("request", wanted)["handle"]
        self.assertEqual(ask("request", wanted), {"handle": handle})  # The same key gets the same assignment again.
        case = ask("escalate", {"resource": "beta", "question": "May I?"})["reference"]
        offered = {"reference": case, "request_key": "take"}
        refused = [lambda: ask("request", dict(wanted, request_key="other")),  # One preapproval, one assignment.
                   lambda: ask("request", wanted, self.b), lambda: ask("request", {"resource": "alpha"}),
                   lambda: ask("escalate", {"resource": "beta", "question": 1}),
                   lambda: ask("take", offered),  # The owner has not answered yet.
                   lambda: self.tool.request(None, wanted),  # No channel proves nobody.
                   lambda: self.tool.escalate(None, {"resource": "beta", "question": "May I?"}),
                   lambda: self.tool.take(None, offered)]
        for call in refused:
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                call()
        with patch.object(self.tool, "verify", side_effect=ConnectionError("private-detail")):
            for method, message in (("request", wanted), ("escalate", {"resource": "beta", "question": "May I?"}),
                                    ("take", offered)):
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    ask(method, message)
        self.auth.offer(self.owner, self.auth.escalations(self.owner)[0]["reference"], duration=10, reads=1)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            ask("take", offered, self.b)  # Another worker's case.
        taken = ask("take", offered)["handle"]
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            ask("take", dict(offered, request_key="again"))  # One offer, one assignment.
        self.assertEqual(self.attempt(handle), EAST)
        self.assertEqual(self.attempt(taken, resource="beta"), ({"region": "west"}, 1))
        self.assertEqual(self.records(), [
            ("approve", "approved"), ("request", "approved"), ("request", "approved"), ("escalate", "pending"),
            ("request", "already_issued"), ("request", "not_preapproved"), ("request", "malformed_request"),
            ("escalate", "malformed_request"), ("take", "pending"), ("request", "not_preapproved"),
            ("escalate", "unverified"), ("take", "unknown_case"), ("request", "verifier_unavailable"),
            ("escalate", "verifier_unavailable"), ("take", "verifier_unavailable"), ("offer", "approved"),
            ("take", "unknown_case"), ("approve", "approved"), ("take", "approved"), ("take", "already_taken"),
            ("invoke", "approved"), ("release", "approved"), ("invoke", "approved"), ("release", "approved")])
        self.assertNotIn("private-detail", json.dumps(self.auth.events))
        # Two malformed messages are refused before any proof. A verifier that fails is not the compiled one.
        self.assertEqual(self.decided(), {"worker_request": 7, "worker_escalate": 4, "worker_take": 6, "offer": 1,
                                          "read": 2, "verify": 16})

    def test_t1_approval_retries_issue_one_assignment(self):
        first = self.approval()
        self.assertEqual(self.approval(), first)
        with self.assertRaisesRegex(ValueError, "^Request key already used with different inputs$"):
            self.approval(resource="beta")
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
            self.auth.approve("unknown", **EXAMPLE)
        with self.assertRaisesRegex(ValueError, "^Expected 1 to 300 seconds$"):
            self.approval(duration=301, request_key="long")  # Python's shape check answers first.
        with patch.object(Request, "__post_init__", lambda request: None):
            with self.assertRaisesRegex(ValueError, "^Invalid request$"):
                self.approval(duration=301, request_key="long")  # Without it the compiled host refuses the same call.
        other = self.approval(resource="beta", request_key="second")
        backup = self.auth.approve("backup", **EXAMPLE)
        self.assertEqual(len({first, other, backup}), 3)
        self.assertEqual(self.records(), [("approve", "approved")] * 3)  # No refused request left a record.
        self.assertEqual(self.attempt(first), EAST)
        self.assertEqual(self.attempt(other, resource="beta"), ({"region": "west"}, 1))
        self.assertEqual(self.attempt(first, resource="beta"), DENIED)
        self.assertEqual(self.attempt(other), DENIED)
        self.assertEqual(self.records(3), [("invoke", "approved"), ("release", "approved")] * 2
                         + [("invoke", "outside_assignment")] * 2)
        self.assertEqual(self.decided(), {"approve": 7, "read": 4, "verify": 6})

    def test_t2_scope_and_released_fields(self):
        handle = self.approval()
        self.assertEqual(self.attempt(handle), EAST)  # The provider row also holds "private". It never leaves.
        self.assertEqual(self.attempt(handle, resource="beta"), DENIED)
        event = self.auth.events[-1]
        self.assertEqual((event["approved_resource"], event["requested_resource"]), ("alpha", "beta"))
        for target in ("alpha/../beta", "*", ["alpha"]):
            self.assertEqual(self.attempt(handle, resource=target), DENIED)
        self.assertEqual(self.attempt(handle, action="write"), DENIED)
        self.assertEqual(self.attempt("unknown"), DENIED)
        self.assertEqual(self.lab.calls, [("alpha", self.auth.events[1]["request_id"])])
        self.assertEqual(self.records(), [
            ("approve", "approved"), ("invoke", "approved"), ("release", "approved"),
            ("invoke", "outside_assignment"), ("invoke", "outside_assignment"), ("invoke", "outside_assignment"),
            ("invoke", "malformed_request"), ("invoke", "outside_assignment"), ("invoke", "unknown_assignment")])
        self.assertEqual(self.decided(), {"approve": 1, "read": 7, "verify": 7})

    def test_t3_the_channel_names_the_worker(self):
        self.assertNotEqual(self.host.worker(self.a).instance_id, self.host.worker(self.b).instance_id)
        first = self.approval()
        second = self.approval(worker=self.b, recipient=self.b, request_key="second")
        self.assertEqual(self.attempt(first, caller=self.b), DENIED)
        self.assertEqual(self.attempt(first, caller=self.b, worker=self.a), DENIED)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.tool.invoke(None, dict(handle=first, action="metadata.read", resource="alpha"))
        self.assertEqual(self.lab.calls, [])
        self.assertEqual([(event["phase"], event["principal"], event["reason"]) for event in self.auth.events[2:]], [
            ("invoke", self.b, "wrong_worker"), ("invoke", None, "malformed_request"),
            ("invoke", None, "wrong_worker")])
        self.assertEqual(self.attempt(first), EAST)
        self.assertEqual(self.attempt(second, caller=self.b), EAST)
        self.assertEqual(self.records(5), [("invoke", "approved"), ("release", "approved")] * 2)
        # The compiled bindings also decide that a missing channel proves nobody.
        self.assertEqual(self.decided(), {"approve": 2, "read": 5, "verify": 6})

    def test_t4_cancelling_one_assignment_leaves_the_others(self):
        self.assertEqual(self.cancellation_sequence(), [1, 0, 1, 1])
        self.assertEqual(self.records(), [("approve", "approved")] * 3 + [
            ("invoke", "approved"), ("release", "approved"), ("cancelled", "approved"), ("invoke", "cancelled"),
            ("invoke", "approved"), ("release", "approved"), ("invoke", "approved"), ("release", "approved")])
        self.assertEqual(self.decided(), {"approve": 3, "close": 3, "read": 4, "verify": 9})

    def test_t5_completion_and_expiry_are_final(self):
        handle = self.approval()
        self.assertEqual(self.auth.close(self.owner, handle, "completed"), "completed")
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "completed")
        self.assertEqual(self.approval(), handle)  # The repeated request returns the finished assignment.
        self.assertEqual(self.attempt(handle), DENIED)
        timed = self.approval(request_key="timed")
        self.lab.now = 299
        self.assertEqual(self.attempt(timed), EAST)
        self.assertEqual(self.approval(request_key="timed"), timed)
        self.lab.now = 300
        self.assertEqual(self.attempt(timed), DENIED)
        self.assertEqual(self.auth.close(self.owner, timed, "completed"), "expired")
        self.assertEqual(self.records(), [
            ("approve", "approved"), ("completed", "approved"), ("invoke", "completed"), ("approve", "approved"),
            ("invoke", "approved"), ("release", "approved"), ("invoke", "expired")])
        self.assertEqual([event["time"] for event in self.auth.events[4:]], [299, 299, 300])
        self.assertEqual(self.decided(), {"approve": 4, "close": 3, "read": 3, "verify": 4})

    def test_t6_outages_deny_and_a_restart_forgets_every_handle(self):
        cancelled, active = self.approval(), self.approval(request_key="other")
        self.auth.close(self.owner, cancelled, "cancelled")
        # This engine keeps its state in the trusted process, so there is no store to lose. What it needs from outside
        # can fail: the worker proof, the clock and the log. Each fails alone, and no read reaches the provider.
        outages = {
            "verifier": (lambda: patch.object(self.tool, "verify", side_effect=ConnectionError("private-detail")),
                         [("invoke", "verifier_unavailable")] * 2),
            "clock": (lambda: patch.object(self.auth, "clock", side_effect=OSError("private-detail")),
                      [("invoke", "clock_unavailable")] * 2),
            "log": (lambda: patch.object(self.auth, "events", RefusingLog(self.auth.events)), []),
        }
        with self.assertLogs("authorization", "ERROR") as operator:
            for name, (outage, recorded) in outages.items():
                with self.subTest(outage=name):
                    start = len(self.auth.events)
                    with outage():
                        self.assertEqual(self.attempt(active), DENIED)
                        self.assertEqual(self.attempt(cancelled), DENIED)
                    self.assertEqual(self.records(start), recorded)
                    # Service is back. The cancellation survived it, and the outage revoked nothing.
                    self.assertEqual(self.attempt(cancelled), DENIED)
                    self.assertEqual(self.attempt(active), EAST)
                    self.assertEqual(self.records(start + len(recorded)), [
                        ("invoke", "cancelled"), ("invoke", "approved"), ("release", "approved")])
        # Only the refused records reach the operator, without the log's own error.
        self.assertEqual([line.partition(" request=")[0] for line in operator.output], [
            "ERROR:authorization:Audit record not written: phase=invoke reason=approved",
            "ERROR:authorization:Audit record not written: phase=invoke reason=cancelled"])
        self.assertNotIn("private", "".join(operator.output))
        undated = {event["time"] for event in self.auth.events if event["reason"] == "clock_unavailable"}
        self.assertEqual(undated, {None})  # A denial without a usable reading has no time.
        self.assertEqual(self.decided(), {"approve": 2, "close": 1, "read": 12, "verify": 13})

        self.tool.authority = fresh = self.open_authority()  # A restart: a new host generation.
        for handle in (active, cancelled):
            self.assertEqual(self.attempt(handle), DENIED)
        self.assertEqual(self.attempt(fresh.approve(self.owner, **EXAMPLE)), EAST)
        self.assertEqual(self.records(auth=fresh), [("invoke", "unknown_assignment")] * 2 + [
            ("approve", "approved"), ("invoke", "approved"), ("release", "approved")])
        self.assertEqual(self.decided(fresh), {"approve": 1, "read": 3, "verify": 17})

    def test_t7_a_result_is_withheld_after_cancellation_or_a_changed_recipient(self):
        entered, resume = Event(), Event()
        handle = self.approval()

        def paused(resource, request_id):
            result = self.lab.metadata(resource, request_id)
            entered.set()
            self.assertTrue(resume.wait(5))
            return result

        with patch.object(self.tool, "provider", paused), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.attempt, handle)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
            finally:
                resume.set()
            self.assertEqual(pending.result(timeout=5), ("Access denied", 1))
        release = self.auth.events[-1]
        self.assertEqual((release["phase"], release["reason"], release["request_id"]),
                         ("release", "cancelled", self.lab.calls[0][1]))

        def unbound(resource, request_id):
            self.host.unbind(self.a)  # The channel stops proving worker A while the provider reads.
            return self.lab.metadata(resource, request_id)

        other = self.approval(request_key="other")
        with patch.object(self.tool, "provider", unbound):
            self.assertEqual(self.attempt(other), ("Access denied", 1))
        self.assertEqual(self.records(), [
            ("approve", "approved"), ("invoke", "approved"), ("cancelled", "approved"), ("release", "cancelled"),
            ("approve", "approved"), ("invoke", "approved"), ("release", "wrong_recipient")])
        self.assertEqual(self.decided(), {"approve": 2, "close": 1, "read": 2, "verify": 4})

    def test_t8_the_trace_correlates_and_holds_nothing_sensitive(self):
        handle = self.approval(request_key="sensitive-input")
        self.assertEqual(self.attempt(handle), EAST)
        self.assertEqual(self.attempt(handle, resource="synthetic-secret"), DENIED)
        self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
        self.assertEqual(self.attempt(handle), DENIED)
        events = self.auth.events
        self.assertEqual(self.records(), [
            ("approve", "approved"), ("invoke", "approved"), ("release", "approved"),
            ("invoke", "outside_assignment"), ("cancelled", "approved"), ("invoke", "cancelled")])
        self.assertEqual(len({event["assignment"] for event in events}), 1)
        self.assertEqual([event["request_id"] for event in events[1:3]], [self.lab.calls[0][1]] * 2)
        self.assertEqual([event["principal"] for event in events],
                         [self.owner, self.a, self.a, self.a, self.owner, self.a])
        self.assertIsNone(events[3]["requested_resource"])  # A name that policy does not know is not copied.
        trace = json.dumps(events, allow_nan=False)
        for value in (handle, "synthetic-secret", "sensitive-input", "synthetic-private-field", "east"):
            self.assertNotIn(value, trace)
        self.assertEqual(self.decided(), {"approve": 1, "close": 1, "read": 3, "verify": 4})

    def test_t9_the_frozen_control_admits_the_stale_read(self):
        live, reads = self.cancellation_sequence(), self.decided().get("read")
        self.scene()  # A second fixture for the control: new clients, authority and provider counter.
        frozen = self.cancellation_sequence(frozen=True)
        self.assertEqual((live, frozen), ([1, 0, 1, 1], [1, 1, 1, 1]))
        # Only the decision strategy differs. The control's four reads were decided by the test-only snapshot, in
        # Python, so the compiled host saw no read. It still approved, cancelled and proved each worker.
        self.assertIs(type(self.tool.authority), IssuanceSnapshot)
        self.assertEqual((reads, self.decided()), (4, {"approve": 3, "close": 3, "verify": 10}))
        self.assertEqual(self.records(), [("approve", "approved")] * 3 + [("cancelled", "approved")])


class BrokenClientReplay(RustOnly, BrokenSDKCases, unittest.TestCase):
    """M3 on this engine: a client that caches its request, claims an allow and accepts every reply."""

    engine = "rust"
    # It replaces `Authority.authorize`, which this engine never calls for a read. The same control on Rust removes
    # the release check from a build: dev-docs/rust-m6-rules.md.
    test_control_trusting_cached_allow_discloses_canary = None
    # What this engine needs from outside, and the record of a release and a retry denied while it is missing.
    OUTAGES = {"verifier": "verifier_unavailable", "clock": "clock_unavailable", "log": None}

    def scene(self):
        BrokenSDKCases.setUp(self)  # It opens the counted authority and takes the compiled worker bindings.

    def tearDown(self):
        self.assertTrue(self.auth._host.decided["read"], "the compiled host decided no read")
        self.assertTrue(self.proofs.decided["verify"], "the compiled bindings proved no worker")
        super().tearDown()

    def test_outage_after_admission_and_stale_retry(self):
        """The shared case breaks `Authority.authorize`. Here each thing this engine needs from outside breaks."""
        starting, down = set(), set()

        def answered(resource, request_id):
            payload = self.provider(resource, request_id)
            down.update(starting)  # The outage starts once the read is admitted and the provider has answered.
            starting.clear()
            return payload

        def verify(channel):
            if "verifier" in down:
                raise OSError("private-verifier-detail")
            return self.host.verify(channel)

        def clock():
            if "clock" in down:
                raise OSError("private-clock-detail")
            return self.lab.clock()

        self.auth.events = RefusingLog(self.auth.events, lambda event: "log" in down)
        with patch.multiple(self.tool, provider=answered, verify=verify), patch.object(self.auth, "clock", clock), \
                self.assertLogs("authorization", "ERROR") as operator:
            for outage, reason in self.OUTAGES.items():
                with self.subTest(outage=outage):
                    calls, count = len(self.lab.calls), len(self.auth.events)
                    starting.add(outage)
                    replies = self.call() + self.call()  # The admitted read, then the stale retry of the cached one.
                    self.assertEqual(len(self.lab.calls), calls + 1, "the retry reached the provider")
                    self.assertEqual(replies, b'{"error": "Access denied"}' * 2)
                    for value in self.payloads[self.lab.calls[-1][1]].values():
                        self.assertNotIn(value.encode(), replies)
                    self.assertEqual(self.records(count), [("invoke", "approved")] + (
                        [("release", reason), ("invoke", reason)] if reason else []))
                    down.clear()  # Service is back. The peer reads, and the outage revoked nothing.
                    self.check_peer()
                    self.check_success(self.a, json.loads(self.call())["result"])
        self.assertEqual([line.partition(" request=")[0] for line in operator.output], [
            "ERROR:authorization:Audit record not written: phase=release reason=approved",
            "ERROR:authorization:Audit record not written: phase=invoke reason=approved"])
        self.assertNotIn("private", "".join(operator.output))


if __name__ == "__main__":
    unittest.main()
