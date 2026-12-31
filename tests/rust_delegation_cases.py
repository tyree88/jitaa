"""An allowance to delegate on the compiled Rust host (#262), with the worker processes and the provider process of
rust_chain_cases.py. rust_binding_suite.py collects these cases."""

import json
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from threading import Barrier, Event
from time import monotonic, sleep
from unittest.mock import patch

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from jitaa._rust_authority import RustAuthority
from jitaa import Authority, Capability, MetadataTool, Unconfirmed
from rust_chain_cases import ORDER, ORDERS, REFUND, ROUTE_A, ROUTE_B, TWO_ROUTES, ChainLab, Counts, Refunds
from test_authorization import RefusingLog

# It releases a field that no order grant here may release, through the same adapter.
WIDER = Capability("order-full", 1, ("region", "status"))
PAID, NOTHING = {"status": "paid"}, Counts(0, 0, 0, 0, 0)


class RustDelegationTests(ChainLab):
    """The owner `ann` lets `lead` ask for grants for `stock` and `audit`. No owner may approve anything for `lead`
    itself, and `clerk` is no recipient."""

    WORKERS = ("lead", "stock", "audit", "clerk")
    UNPERMITTED = ("lead",)
    STEWARD = ("security", "owner", "order-1")

    def setUp(self):
        super().setUp()
        self.lead, self.stock, self.audit, self.clerk = map(self.host.worker, self.WORKERS)
        self.now = 0
        self.auth.clock = lambda: self.now
        self.auth.stewards = {self.STEWARD}
        self.task = self.auth.task("ann")

    def allow(self, definition=ORDER, **more):
        self.keys += 1
        return self.auth.allow_delegation("ann", **{**dict(
            delegator="lead", recipients={"stock", "audit"}, grants=9, resource="order-1", duration=60, reads=4,
            action="metadata.read" if definition is ORDER else "metadata.write", capability=definition.reference,
            request_key=f"allow-{self.keys}", task=self.task), **more})

    def below(self, allowance, definition=ORDER, **more):
        """The owner lets `stock`, a recipient of `lead`, ask for grants for `audit` under that allowance."""
        return self.allow(definition, **{**dict(under=allowance, delegator="stock", recipients={"audit"}, grants=4,
                                                duration=50, reads=3), **more})

    def message(self, allowance, definition=ORDER, **more):
        self.keys += 1
        return {**dict(handle=allowance, worker="stock", resource="order-1", capability=definition.reference,
                       action="metadata.read" if definition is ORDER else "metadata.write", duration=30, reads=2,
                       request_key=f"ask-{self.keys}"), **more}

    def send(self, message, by=None):
        """What the worker process got for its message: the reference of a grant, or None. It never gets more."""
        try:
            reply = (by or self.lead).invoke(self.orders, message, "delegate")
        except PermissionError as error:
            self.assertEqual(str(error), "Access denied")
            return None
        self.assertEqual(list(reply), ["reference"])
        return reply["reference"]

    def delegate(self, allowance, definition=ORDER, by=None, **more):
        """The handle that the host gives the recipient, or None when nothing was granted."""
        reference = self.send(self.message(allowance, definition, **more), by)
        return reference and next(grant["handle"] for grant in self.auth.delegated("ann")
                                  if grant["reference"] == reference)

    def third(self, allowance, definition=ORDER, **more):
        """What `stock` gets for `audit` under its own allowance."""
        return self.delegate(allowance, definition, self.stock, **{**dict(worker="audit", reads=1), **more})

    def states(self, *handles):
        return [self.auth._host.state(handle) for handle in handles]

    def issued(self):
        return len(self.auth.delegated("ann"))

    def active(self, worker, handle):
        return worker.invoke(self.orders, {"handle": handle}, "status")["active"]

    def until(self, call, count):
        limit = monotonic() + 5
        while self.ask("count")[call] != count:
            self.assertLess(monotonic(), limit)
            sleep(0.005)

    def test_a_delegator_can_provision_and_cannot_use(self):
        allowance = self.allow()
        grant = self.delegate(allowance)
        self.assertEqual(self.read(grant, worker=self.stock), PAID)
        self.assertEqual(self.counts(), Counts(1, 0, 0, 0, 1))
        self.assertTrue(self.active(self.lead, allowance))
        self.assertEqual(self.read(allowance, worker=self.lead), "delegation_only")
        self.assertEqual(self.read(allowance, worker=self.stock), "delegation_only")
        self.assertEqual(self.read(grant, worker=self.lead), "wrong_worker")
        self.assertEqual(self.refund(self.allow(REFUND), worker=self.lead), "delegation_only")
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):  # It has no permission of its own either.
            self.grant(ORDER, worker="lead")
        self.assertEqual(self.counts(), Counts(1, 0, 0, 0, 1))

    def test_a_request_outside_the_allowance_issues_nothing(self):
        self.auth.capabilities = (ORDER, REFUND, WIDER)
        self.auth.adapters = {**TWO_ROUTES, ORDERS: {ORDER.digest, WIDER.digest}}
        read, refund = self.allow(), self.allow(REFUND, adapter=ROUTE_A)
        self.now = 40
        ended, plain = self.auth.task("ann"), self.grant(ORDER, worker="clerk")
        over = self.allow(task=ended)
        self.auth.end_task("ann", ended)
        within = dict(duration=10)
        for name, message, by in (
                ("a worker that is no recipient", self.message(read, **within, worker="clerk"), None),
                ("the delegator itself", self.message(read, **within, worker="lead"), None),
                ("another action", self.message(read, **within, action="metadata.write"), None),
                ("another resource", self.message(read, **within, resource="order-2"), None),
                ("a wider definition", self.message(read, **within, capability=WIDER.reference), None),
                ("another route", self.message(refund, REFUND, **within, adapter=ROUTE_B), None),
                ("a later end", self.message(read, duration=21), None),
                ("more reads", self.message(read, **within, reads=5), None),
                ("a task that ended", self.message(over, **within), None),
                ("another worker's allowance", self.message(read, **within), self.clerk),
                ("a grant that is no allowance", self.message(plain, **within), self.clerk),
                ("no such allowance", self.message("A" * 65, **within), None),
                ("no read limit", {key: value for key, value in self.message(read, **within).items() if key != "reads"},
                 None),
                ("reads that are no number", self.message(read, **within, reads=True), None),
                ("no reads", self.message(read, **within, reads=0), None),
                ("a task", self.message(read, **within, task="other"), None),
                ("an effect", self.message(refund, REFUND, **within, effect="refund-9"), None),
                ("a route that is no text", self.message(refund, REFUND, **within, adapter=1), None)):
            with self.subTest(name):
                self.assertIsNone(self.send(message, by))
                self.assertEqual(self.issued(), 0)
        # Current policy decides too, whatever the allowance says.
        for name, change in (("adapters", {}), ("capabilities", ())):
            with self.subTest(name):
                before = getattr(self.auth, name)
                setattr(self.auth, name, change)
                self.assertIsNone(self.send(self.message(read, **within)))
                setattr(self.auth, name, before)
        self.assertEqual((self.issued(), self.counts()), (0, NOTHING))
        # The same requests within the allowance are granted, one with its route named.
        self.assertEqual(self.read(self.delegate(read, duration=20), worker=self.stock), PAID)
        routed = self.delegate(refund, REFUND, duration=20, adapter=ROUTE_A)
        self.assertEqual(self.refund(routed, worker=self.stock), {"committed": True})
        self.assertEqual((self.issued(), self.counts()), (2, Counts(1, 1, 1, 1, 2)))

    def test_an_owner_allows_only_what_it_could_approve(self):
        people = ("ann", "lead", "stock")
        self.auth = RustAuthority({("ann", worker, "order-1") for worker in people}, lambda: 0,
                                  capabilities=(ORDER,), adapters={ORDERS: {ORDER.digest}})
        self.task = self.auth.task("ann")
        good = dict(recipients={"stock"})
        for name, error, more in (
                ("a recipient it may not approve", PermissionError, dict(recipients={"stock", "audit"})),
                ("the owner as delegator", ValueError, dict(good, delegator="ann")),
                ("the owner as recipient", ValueError, dict(recipients={"stock", "ann"})),
                ("the delegator as recipient", ValueError, dict(recipients={"stock", "lead"})),
                ("no recipient", ValueError, dict(recipients=set())),
                ("no grants", ValueError, dict(good, grants=0)),
                ("grants that are no number", ValueError, dict(good, grants=True)),
                ("no read limit", ValueError, dict(good, reads=None)),
                ("no definition", ValueError, dict(good, capability=None)),
                ("no task", TypeError, dict(good, task=None)),
                ("a task that ended", PermissionError, dict(good, task=self.ended()))):
            with self.subTest(name):
                with self.assertRaises(error):
                    self.allow(**more)
                self.assertEqual(self.auth.events, [])
        allowance = self.allow(**good, request_key="one")
        self.assertEqual(self.allow(**good, request_key="one"), allowance)
        for more in (dict(good, grants=8), dict(recipients={"stock", "audit"}), dict(good, reads=3)):
            with self.subTest(more=more), self.assertRaises((ValueError, PermissionError)):
                self.allow(**more, request_key="one")
        with self.assertRaises(ValueError):  # An allowance is no grant of the same request, nor the other way round.
            self.auth.approve("ann", worker="lead", recipient="lead", action="metadata.read", resource="order-1",
                              duration=60, reads=4, capability=ORDER.reference, request_key="one", task=self.task)
        self.assertEqual([event["phase"] for event in self.auth.events], ["allow"])

    def ended(self):
        task = self.auth.task("ann")
        self.auth.end_task("ann", task)
        return task

    def test_a_repeated_request_mints_once_and_a_changed_one_is_refused(self):
        allowance = self.allow()
        message = self.message(allowance)
        reference = self.send(message)
        self.assertIsNotNone(reference)
        self.now = 45  # A new grant of this length would end after the allowance. The retry makes none.
        self.assertEqual(self.send(message), reference)
        for change in (dict(reads=1), dict(duration=5), dict(worker="audit"), dict(handle=self.allow())):
            with self.subTest(change=change):
                self.assertIsNone(self.send({**message, **change}))
        self.assertEqual(self.issued(), 1)
        # The key of another delegator is its own.
        theirs = self.allow(delegator="clerk")
        self.assertNotIn(self.send({**message, "handle": theirs, "duration": 5}, self.clerk), (None, reference))
        self.assertEqual(self.issued(), 2)

    def test_two_sibling_requests_cannot_exceed_the_allowance(self):
        allowance, both = self.allow(), Barrier(2)

        def verify(channel):
            worker = self.host.verify(channel)
            both.wait(5)
            return worker

        tool = MetadataTool(self.auth, verify, self.order, field="status", adapter="orders",
                            configuration={"account": 1})

        def ask(message):
            try:
                return tool.delegate(self.lead.channel, message)["reference"]
            except PermissionError:
                return None

        asked = [self.message(allowance, worker=worker, reads=3) for worker in ("stock", "audit")]
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(ask, asked))
        self.assertEqual((replies.count(None), self.issued()), (1, 1))
        rest = self.delegate(allowance, reads=1)
        self.assertIsNotNone(rest)
        self.assertIsNone(self.send(self.message(allowance, reads=1)))
        for grant in self.auth.delegated("ann"):
            for _ in range(4):
                self.read(grant["handle"], worker=self.host.worker(grant["worker"]))
        self.assertEqual(self.counts(), Counts(4, 0, 0, 0, 4))

    def test_the_grant_cap_holds_after_a_grant_ended(self):
        allowance = self.allow(grants=2)
        for _ in range(2):
            self.auth.close("ann", self.delegate(allowance, reads=1), "cancelled")
        self.assertIsNone(self.send(self.message(allowance, reads=1)))
        self.assertEqual(self.issued(), 2)
        self.assertIsNotNone(self.send(self.message(self.allow(grants=2, reads=3))))  # Another has a cap of its own.
        self.assertEqual(self.issued(), 3)

    def test_an_ended_grant_returns_only_unspent_reads(self):
        for ending in ("cancelled", "expired"):
            with self.subTest(ending):
                self.setUp()
                allowance = self.allow()
                spent = self.delegate(allowance, reads=3, duration=10)
                for _ in range(2):
                    self.assertEqual(self.read(spent, worker=self.stock), PAID)
                self.assertIsNone(self.send(self.message(allowance)))
                if ending == "expired":
                    self.now = 10
                else:
                    self.auth.close("ann", spent, ending)
                self.assertIsNone(self.send(self.message(allowance, reads=3)))
                self.assertIsNotNone(self.send(self.message(allowance)))
                self.assertIsNone(self.send(self.message(allowance, reads=1)))
                self.now = 0  # A clock that steps back frees no read twice.
                self.assertEqual(self.read(spent, worker=self.stock), ending)
                self.assertEqual((self.issued(), self.counts()), (2, Counts(2, 0, 0, 0, 2)))

    def test_an_allowance_is_counted_once_in_the_pools(self):
        for pool in ("owner_reads", "organization_reads"):
            with self.subTest(pool):
                self.setUp()
                setattr(self.auth, pool, {"ann": 6} if pool == "owner_reads" else 6)
                allowance = self.allow()
                with self.assertRaises(PermissionError):  # The allowance holds all four before anyone asked.
                    self.grant(ORDER, worker="clerk", reads=3)
                grant = self.delegate(allowance, reads=3)
                self.grant(ORDER, worker="clerk", reads=1)
                self.grant(ORDER, worker="clerk", reads=1)
                with self.assertRaises(PermissionError):
                    self.grant(ORDER, worker="clerk", reads=1)
                self.assertIsNotNone(self.send(self.message(allowance, reads=1)))  # It adds nothing to the pool.
                self.assertEqual(self.read(grant, worker=self.stock), PAID)
                self.auth.close("ann", allowance, "completed")
                with self.assertRaises(PermissionError):  # What was spent stays spent.
                    self.grant(ORDER, worker="clerk", reads=4)
                self.grant(ORDER, worker="clerk", reads=3)

    def test_ending_an_allowance_stops_its_grants_and_withholds_a_pending_read(self):
        def expire(allowance):
            self.now = 60
            self.assertFalse(self.active(self.lead, allowance))
            self.now = 0

        for name, end, last, by in (
                ("cancelled", lambda allowance: self.auth.close("ann", allowance, "cancelled"), "cancelled", "ann"),
                ("completed", lambda allowance: self.auth.close("ann", allowance, "completed"), "cancelled", "ann"),
                ("surrendered", lambda allowance: self.lead.invoke(self.orders, {"handle": allowance}, "surrender"),
                 "cancelled", "lead"),
                ("expired", expire, "expired", "lead")):
            with self.subTest(name):
                self.setUp()
                allowance, unrelated = self.allow(), self.grant(ORDER, worker="clerk", task=self.task)
                one, two = self.delegate(allowance), self.delegate(allowance, worker="audit")
                self.held = entered, resume = Event(), Event()
                with ThreadPoolExecutor(1) as pool:
                    pending = pool.submit(self.read, one, worker=self.stock)
                    try:
                        self.assertTrue(entered.wait(5))
                        end(allowance)
                    finally:
                        resume.set()
                    self.assertEqual(pending.result(5), last)
                self.held = None
                self.assertEqual(self.read(one, worker=self.stock), last)
                self.assertEqual(self.read(two, worker=self.audit), last)
                self.assertIsNone(self.send(self.message(allowance)))
                self.assertEqual((self.issued(), self.counts()), (2, Counts(1, 0, 0, 0, 0)))
                self.assertEqual([self.auth._host.state(handle) for handle in (allowance, one, two)], [name, last, last])
                # Each ending is recorded once, with who caused it.
                ended = [(event["principal"], event["assignment"]) for event in self.auth.events
                         if event["phase"] == last and event["worker"] != "lead"]
                self.assertEqual(ended, [(by, grant["reference"]) for grant in self.auth.delegated("ann")])
                self.assertEqual(self.read(unrelated, worker=self.clerk), PAID)
                self.assertEqual(self.counts(), Counts(2, 0, 0, 0, 1))

    def test_ending_one_grant_leaves_its_sibling_and_an_unrelated_grant(self):
        allowance, unrelated = self.allow(), self.grant(ORDER, worker="clerk")
        one, two, three = (self.delegate(allowance, reads=1, worker=worker) for worker in ("stock", "stock", "audit"))
        self.auth.close("ann", one, "cancelled")
        self.stock.invoke(self.orders, {"handle": two}, "surrender")
        self.assertEqual([self.read(handle, worker=self.stock) for handle in (one, two)], ["cancelled", "surrendered"])
        self.assertEqual(self.read(three, worker=self.audit), PAID)
        self.assertEqual(self.read(unrelated, worker=self.clerk), PAID)
        self.assertEqual(self.read(self.delegate(allowance, reads=1), worker=self.stock), PAID)
        self.assertEqual(self.counts(), Counts(3, 0, 0, 0, 3))
        self.auth.close("ann", allowance, "cancelled")  # What had ended keeps how it ended.
        self.assertEqual([self.auth._host.state(handle) for handle in (one, two, three, unrelated)],
                         ["cancelled", "surrendered", "cancelled", "active"])

    def test_an_expiry_that_another_call_finds_ends_the_branch(self):
        for how in ("request", "resume", "suspend"):
            with self.subTest(how):
                self.setUp()
                allowance = self.allow()
                message = self.message(allowance, duration=60)
                self.assertIsNotNone(self.send(message))
                if how != "request":
                    self.auth.suspend(*self.STEWARD)
                    self.auth.lift(*self.STEWARD)
                if how == "suspend":
                    self.auth.resume("ann", allowance)  # Its grant stays suspended, so the next suspension skips it.
                self.now = 60
                if how == "suspend":
                    self.auth.suspend(*self.STEWARD)
                    self.auth.lift(*self.STEWARD)
                elif how == "resume":
                    with self.assertRaises(PermissionError):
                        self.auth.resume("ann", allowance)
                else:
                    self.assertIsNone(self.send(message))  # Not even the answer to a retry.
                self.now = 0  # A clock that steps back revives nothing.
                (grant,) = self.auth.delegated("ann")
                self.assertEqual([self.auth._host.state(handle) for handle in (allowance, grant["handle"])],
                                 ["expired", "expired"])
                self.assertEqual([event["reason"] for event in self.auth.events if event["phase"] == "expired"
                                  and event["assignment"] == grant["reference"]], ["approved"])
                with self.assertRaises(PermissionError):
                    self.auth.resume("ann", grant["handle"])
                self.assertEqual(self.read(grant["handle"], worker=self.stock), "expired")
                self.assertIsNone(self.send(message))
                self.assertEqual((self.issued(), self.counts()), (1, NOTHING))

    def test_a_failure_that_awaits_review_stops_new_grants_for_every_recipient(self):
        for policy in ("review", "retry"):
            with self.subTest(policy):
                self.setUp()
                self.auth.recovery = {"order-1": policy}
                allowance, another = self.allow(), self.allow()
                failing, sibling = (self.delegate(allowance, reads=1, worker=worker) for worker in ("stock", "audit"))
                self.ask("mode", fails=True)
                self.assertEqual(self.read(failing, worker=self.stock), "lost")
                self.ask("mode")
                if policy == "review":
                    for worker in ("stock", "audit"):
                        self.assertIsNone(self.send(self.message(allowance, worker=worker, reads=1)))
                        self.assertEqual(self.issued(), 2)
                    self.assertIsNotNone(self.send(self.message(another, worker="audit", reads=1)))
                    self.assertEqual(self.read(sibling, worker=self.audit), PAID)  # It was issued before.
                    self.assertEqual(self.counts(), Counts(2, 0, 0, 0, 1))
                    self.auth.review("ann", failing)
                for worker in ("stock", "audit"):
                    grant = self.delegate(allowance, worker=worker, reads=1)
                    self.assertEqual(self.read(grant, worker=self.host.worker(worker)), PAID)
                self.assertIsNone(self.send(self.message(allowance, reads=1)))  # The review gives no read back.
                self.assertEqual(self.counts(), Counts(4, 0, 0, 0, 3) if policy == "review" else Counts(3, 0, 0, 0, 2))

    def test_a_delegator_cannot_step_around_a_failure_the_owner_must_review(self):
        self.auth.recovery = {"order-1": "review"}
        allowance = self.allow(REFUND)
        self.lose_a_refund(self.delegate(allowance, REFUND, reads=1), self.stock)
        self.settle()
        self.assertIsNone(self.send(self.message(allowance, REFUND, reads=1)))
        self.assertEqual((self.issued(), self.counts()), (1, Counts(0, 1, 1, 1, 0)))

    def test_a_delegator_cannot_end_a_grant(self):
        allowance, unrelated = self.allow(), self.grant(ORDER, worker="clerk")
        grant = self.delegate(allowance)
        for handle in (grant, unrelated):
            for method in ("surrender", "status"):
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    self.lead.invoke(self.orders, {"handle": handle}, method)
        for owner in ("bob", "lead"):  # Nor another owner, nor a recipient the allowance itself.
            for handle in (allowance, grant):
                with self.assertRaisesRegex(PermissionError, "^Closure denied$"):
                    self.auth.close(owner, handle, "cancelled")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.stock.invoke(self.orders, {"handle": allowance}, "surrender")
        self.assertEqual(self.read(grant, worker=self.stock), PAID)
        self.assertEqual(self.read(unrelated, worker=self.clerk), PAID)
        self.assertIsNotNone(self.delegate(allowance))
        self.assertEqual(self.counts(), Counts(2, 0, 0, 0, 2))

    def test_a_branch_ending_reports_a_write_that_may_land(self):
        allowance = self.allow(REFUND, effect="refund-1")
        one, two = (self.delegate(allowance, REFUND, worker=worker, reads=1) for worker in ("stock", "audit"))
        lost = self.lose_a_refund(one, self.stock)
        # The grants share the one effect that the owner named, so no other grant repeats it, also a later one.
        for handle in (two, self.delegate(allowance, REFUND, worker="audit", reads=1)):
            self.assertEqual(self.refund(handle, worker=self.audit), "outcome_unknown")
        self.settle()
        for _ in range(2):
            with self.assertRaises(Unconfirmed):
                self.auth.close("ann", allowance, "cancelled")
            self.settle()
        self.assertEqual((self.outcomes(lost), self.counts()), (["outcome_unknown"], Counts(0, 1, 1, 1, 0)))
        self.ask("mode")
        self.auth.close("ann", allowance, "cancelled")  # The store answers now, so the ending is confirmed.
        self.assertEqual(self.outcomes(lost), ["outcome_unknown", "committed"])
        for handle, worker in ((one, self.stock), (two, self.audit)):
            self.assertEqual(self.refund(handle, worker=worker), "cancelled")
        self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 0))

    def test_nothing_under_an_allowance_starts_while_its_ending_waits(self):
        for end in (lambda handle: self.auth.close("ann", handle, "cancelled"),
                    lambda handle: self.lead.invoke(self.orders, {"handle": handle}, "surrender")):
            self.setUp()
            allowance = self.allow(REFUND)
            one, two = (self.delegate(allowance, REFUND, worker=worker) for worker in ("stock", "audit"))
            returned, resume = self.held_commit()
            with patch("jitaa.authorization.COMMIT_WAIT", 10), ThreadPoolExecutor(2) as pool:
                running = pool.submit(self.refund, one, worker=self.stock)
                try:
                    self.assertTrue(returned.wait(5))
                    ending = pool.submit(end, allowance)
                    self.until("lookup", 1)  # The ending asks the store what became of the write.
                    self.assertEqual(self.refund(two, worker=self.audit), "cancelled")
                    self.assertFalse(self.active(self.audit, two))
                    # The process of `lead` may be busy with its surrender, so the host asks for it here.
                    with self.assertRaises(PermissionError):
                        self.orders.delegate(self.lead.channel, self.message(allowance, REFUND, reads=1))
                    self.assertEqual((self.issued(), self.counts()), (2, Counts(0, 1, 1, 1, 0)))
                    self.assertFalse(ending.done())
                finally:
                    resume.set()
                self.assertEqual(running.result(5), {"committed": True})
                ending.result(5)
            self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 1))
            self.assertEqual({self.auth._host.state(handle) for handle in (one, two)}, {"cancelled"})

    def test_nothing_is_issued_while_a_restriction_waits(self):
        for how in ("suspend", "restrict"):
            with self.subTest(how):
                self.setUp()
                allowance, refund = self.allow(), self.grant(REFUND, worker="clerk")
                returned, resume = self.held_commit()
                with patch("jitaa.authorization.COMMIT_WAIT", 10), ThreadPoolExecutor(2) as pool:
                    running = pool.submit(self.refund, refund, worker=self.clerk)
                    try:
                        self.assertTrue(returned.wait(5))
                        narrowing = pool.submit(getattr(self.auth, how), *self.STEWARD)
                        self.until("lookup", 1)
                        self.assertIsNone(self.send(self.message(allowance)))
                        self.assertEqual(self.issued(), 0)
                        self.assertFalse(narrowing.done())
                    finally:
                        resume.set()
                    running.result(5)
                    narrowing.result(5)
                self.auth.lift(*self.STEWARD)
                self.assertIsNone(self.send(self.message(allowance)))  # Lifting revives nothing.
                if how == "suspend":
                    self.auth.resume("ann", allowance)
                    self.assertIsNotNone(self.send(self.message(allowance)))
                self.assertEqual(self.issued(), how == "suspend")

    def test_an_ending_without_a_clock_still_stops_the_branch(self):
        def close(allowance):
            with self.assertRaises(ValueError):
                self.auth.close("ann", allowance, "cancelled")

        def surrender(allowance):
            with self.assertRaises(PermissionError):
                self.lead.invoke(self.orders, {"handle": allowance}, "surrender")

        for end in (close, surrender):
            with self.subTest(end.__name__):
                self.setUp()
                allowance, unrelated = self.allow(), self.grant(ORDER, worker="clerk")
                one, two = self.delegate(allowance), self.delegate(allowance, worker="audit", reads=1)
                self.auth.suspend(*self.STEWARD)
                self.auth.lift(*self.STEWARD)
                for handle in (allowance, one, unrelated):  # `two` stays suspended.
                    self.auth.resume("ann", handle)
                self.now = None
                end(allowance)
                self.now = 0
                states = [self.auth._host.state(handle) for handle in (allowance, one, two)]
                self.assertEqual(states, ["active", "active", "suspended"])  # Nothing is recorded yet.
                self.assertEqual(self.read(one, worker=self.stock), "cancelled")
                self.assertFalse(self.active(self.stock, one))
                self.assertFalse(self.active(self.lead, allowance))
                for handle in (allowance, two):
                    with self.assertRaises(PermissionError):
                        self.auth.resume("ann", handle)
                self.assertIsNone(self.send(self.message(allowance, reads=1)))
                self.assertEqual((self.issued(), self.counts()), (2, NOTHING))
                self.auth.close("ann", allowance, "cancelled")  # The owner asks again and it is recorded.
                ended = [event["assignment"] for event in self.auth.events if event["phase"] == "cancelled"]
                self.assertEqual((len(ended), len(set(ended))), (3, 3))
                self.assertEqual(self.read(unrelated, worker=self.clerk), PAID)

    def test_a_request_that_races_with_an_ending_leaves_nothing_usable(self):
        for case in range(30):
            task = self.auth.task("ann")
            allowance, both = self.allow(task=task), Barrier(2)
            message = self.message(allowance, reads=1)

            def ask():
                both.wait(5)
                return self.send(message)

            with ThreadPoolExecutor(1) as pool:
                asked = pool.submit(ask)
                both.wait(5)
                if case % 2:
                    self.auth.end_task("ann", task)
                else:
                    self.auth.close("ann", allowance, "cancelled")
                asked.result(5)
            self.assertIsNone(self.send({**message, "request_key": f"late-{case}"}))
        for grant in self.auth.delegated("ann"):
            self.assertEqual(self.read(grant["handle"], worker=self.stock), "cancelled")
        self.assertEqual(self.counts(), NOTHING)

    def test_an_unrecorded_delegation_grants_nothing(self):
        events = self.auth.events
        self.auth.events = RefusingLog(events, lambda event: event["phase"] == "allow")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.allow(request_key="one")
        self.auth.events = events
        allowance = self.allow(request_key="one")
        message = self.message(allowance)
        self.auth.events = RefusingLog(events, lambda event: event["phase"] == "approve")
        self.assertIsNone(self.send(message))
        self.assertEqual(self.issued(), 0)
        self.auth.events = RefusingLog(events, lambda event: event["phase"] == "delegate")
        self.assertIsNone(self.send(message))  # The grant stands, and nobody was told of it.
        self.auth.events = events
        self.assertEqual(self.send(message), self.auth.delegated("ann")[0]["reference"])
        self.assertEqual((self.issued(), self.counts()), (1, NOTHING))

    def test_the_records_show_the_upstream_and_no_handle(self):
        allowance, unrelated = self.allow(), self.grant(ORDER, worker="clerk", task=self.task)
        message = self.message(allowance)
        reference = self.send(message)
        (listed,) = self.auth.delegated("ann")
        self.assertEqual(self.auth.delegated("bob"), [])
        self.read(listed["handle"], worker=self.stock)
        self.read(unrelated, worker=self.clerk)
        self.assertIsNone(self.send(self.message(allowance, worker="clerk")))
        self.auth.close("ann", allowance, "cancelled")
        allowed, plain, *_ = self.auth.events
        self.assertEqual((allowed["phase"], allowed["principal"], allowed["worker"]), ("allow", "ann", "lead"))
        self.assertEqual((listed["reference"], listed["upstream"], listed["worker"]),
                         (reference, allowed["assignment"], "stock"))
        by = {}
        for event in self.auth.events:
            by.setdefault(event["assignment"], []).append((event["principal"], event["phase"], event["reason"]))
            # The task lineage is one thing and the delegation lineage another.
            self.assertEqual(event["task"], allowed["task"])
            self.assertEqual(event.get("upstream"), allowed["assignment"] if event["assignment"] == reference else None)
            self.assertEqual(event["requester"], {allowed["assignment"]: "ann", reference: "lead",
                                                  plain["assignment"]: "ann"}[event["assignment"]])
        yes = "approved"
        self.assertEqual(by[reference], [("ann", "approve", yes), ("lead", "delegate", yes), ("stock", "invoke", yes),
                                         ("stock", "release", yes), ("ann", "cancelled", yes)])
        self.assertEqual(by[allowed["assignment"]], [("ann", "allow", yes), ("lead", "delegate", "wrong_recipient"),
                                                     ("ann", "cancelled", yes)])
        text = json.dumps(self.auth.events)
        for private in (allowance, listed["handle"], unrelated, message["request_key"], "private-region"):
            self.assertNotIn(private, text)

    def test_no_redelegation_by_default(self):
        allowance = self.allow()
        grant = self.delegate(allowance)
        for handle in (grant, allowance):
            self.assertIsNone(self.send(self.message(handle, worker="audit", reads=1), self.stock))
        # Only the owner puts one allowance under another. No message of a worker does.
        for more in (dict(recipients=["audit"]), dict(grants=1), dict(under=allowance)):
            for by, handle in ((self.lead, allowance), (self.stock, grant)):
                self.assertIsNone(self.send(self.message(handle, worker="audit", reads=1, **more), by))
        self.assertEqual((self.issued(), self.counts()), (1, NOTHING))

    def test_a_second_level_can_provision_and_neither_delegator_can_use(self):
        upper = self.allow()
        lower = self.below(upper)
        grant = self.third(lower)
        self.assertEqual(self.read(grant, worker=self.audit), PAID)
        self.assertEqual(self.counts(), Counts(1, 0, 0, 0, 1))
        self.assertEqual(self.read(lower, worker=self.stock), "delegation_only")
        for worker in (self.lead, self.stock):
            self.assertEqual(self.read(grant, worker=worker), "wrong_worker")
        for worker, others in ((self.lead, (lower, grant)), (self.stock, (upper, grant)), (self.audit, (upper, lower))):
            for handle in others:
                for method in ("surrender", "status"):
                    with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                        worker.invoke(self.orders, {"handle": handle}, method)
                self.assertIsNone(self.send(self.message(handle, worker="audit", reads=1, duration=5), worker))
        self.assertEqual(self.states(upper, lower, grant), ["active"] * 3)
        self.assertEqual((self.issued(), self.counts()), (2, Counts(1, 0, 0, 0, 1)))

    def test_a_second_level_cannot_widen_or_go_deeper(self):
        self.auth.capabilities = (ORDER, REFUND, WIDER)
        self.auth.adapters = {**TWO_ROUTES, ORDERS: {ORDER.digest, WIDER.digest}}
        self.auth.stewards = {(*self.STEWARD[:2], "order-2")}
        upper, refund = self.allow(), self.allow(REFUND, adapter=ROUTE_A, effect="refund-1")
        self.below(upper, reads=1)
        plain = self.delegate(upper, reads=1, worker="audit")
        # Every worker fits here, so only its depth can refuse the third level.
        lower = self.below(self.allow(recipients={"stock", "audit", "clerk"}), recipients={"audit", "clerk"})
        ended = self.allow()
        self.auth.close("ann", ended, "cancelled")
        with patch.object(self, "task", self.auth.task("ann")):
            over = self.allow()
        self.now = 10
        records, issued = len(self.auth.events), self.issued()
        good = dict(duration=20, reads=1)
        for name, call in (
                ("a recipient that the upper one does not list",
                 lambda: self.below(upper, **good, recipients={"clerk"})),
                ("one such recipient among others",
                 lambda: self.below(upper, **good, recipients={"audit", "clerk"})),
                ("the upper delegator as recipient", lambda: self.below(upper, **good, recipients={"audit", "lead"})),
                ("the lower delegator as recipient", lambda: self.below(upper, **good, recipients={"audit", "stock"})),
                ("the owner as recipient", lambda: self.below(upper, **good, recipients={"audit", "ann"})),
                ("a delegator that is no recipient", lambda: self.below(upper, **good, delegator="clerk")),
                ("the upper delegator again", lambda: self.below(upper, **good, delegator="lead")),
                ("the owner as delegator", lambda: self.below(upper, **good, delegator="ann")),
                ("another action", lambda: self.below(upper, **good, action="metadata.write")),
                ("another resource", lambda: self.below(upper, **good, resource="order-2")),
                ("a wider definition", lambda: self.below(upper, **good, capability=WIDER.reference)),
                ("another route", lambda: self.below(refund, REFUND, **good, adapter=ROUTE_B, effect="refund-1")),
                ("another effect", lambda: self.below(refund, REFUND, **good, effect="refund-2")),
                ("no effect", lambda: self.below(refund, REFUND, **good)),
                ("another task", lambda: self.below(over, **good)),
                ("a later end", lambda: self.below(upper, reads=1, duration=51)),
                ("more reads than are left", lambda: self.below(upper, duration=20, reads=3)),
                ("more grants", lambda: self.below(upper, **good, grants=10)),
                ("an allowance that ended", lambda: self.below(ended, **good)),
                ("no such allowance", lambda: self.below("A" * 65, **good)),
                ("a grant that is no allowance", lambda: self.below(plain, **good, delegator="audit",
                                                                    recipients={"stock"})),
                ("a third level", lambda: self.below(lower, **good, delegator="audit", recipients={"clerk"}))):
            with self.subTest(name):
                with self.assertRaises((PermissionError, ValueError)):
                    call()
                self.assertEqual((len(self.auth.events), self.issued()), (records, issued))
        with self.assertRaises(PermissionError):  # Another owner, who could approve every part of it alone.
            self.auth.allow_delegation("bob", under=upper, delegator="stock", recipients={"audit"}, grants=1,
                                       resource="order-1", action="metadata.read", capability=ORDER.reference,
                                       request_key="theirs", task=self.task, **good)
        self.assertEqual((len(self.auth.events), self.issued(), self.counts()), (records, issued, NOTHING))

    def test_a_second_level_that_fits_exactly_is_allowed_and_bound_to_the_upper_route(self):
        self.auth.adapters = TWO_ROUTES
        upper = self.allow(REFUND, adapter=ROUTE_A, effect="refund-1")
        self.now = 10
        # It names no route, so two are approved for it, and it gets the one of the upper allowance.
        fits = dict(duration=50, reads=4, grants=9, effect="refund-1", request_key="fits")
        lower = self.below(upper, REFUND, **fits)
        self.assertEqual(self.below(upper, REFUND, **fits), lower)
        with self.assertRaises(ValueError):  # The key names one allowance in one place.
            self.allow(REFUND, **{**fits, "delegator": "stock", "recipients": {"audit"}, "adapter": ROUTE_A})
        for more in (dict(adapter=ROUTE_B), dict(worker="stock"), dict(worker="lead"), dict(worker="clerk"),
                     dict(reads=5), dict(duration=51), dict(resource="order-2"), dict(action="metadata.read"),
                     dict(capability=ORDER.reference)):
            with self.subTest(more=more):
                self.assertIsNone(self.third(lower, REFUND, **more))
        grant = self.third(lower, REFUND, reads=2)
        self.assertEqual(self.refund(grant, self.b, worker=self.audit), "adapter_unapproved")
        self.assertEqual(self.refund(grant, worker=self.audit), {"committed": True})
        again = self.third(lower, REFUND)  # The chain shares the one effect that the owner named.
        self.assertEqual(self.refund(again, worker=self.audit), "effect_committed")
        self.assertEqual((self.issued(), self.counts()), (3, Counts(0, 1, 1, 1, 1)))

    def test_a_lower_allowance_holds_its_reads_and_returns_only_unspent_ones(self):
        for ending in ("cancelled", "surrendered", "expired"):
            with self.subTest(ending):
                self.setUp()
                upper = self.allow()
                lower = self.below(upper, duration=20)
                self.assertIsNone(self.send(self.message(upper)))  # Three of the four are held before anyone asked.
                one, two = self.third(lower, duration=20), self.third(lower, reads=2, duration=20)
                self.assertIsNone(self.third(lower))
                self.assertEqual(self.read(one, worker=self.audit), PAID)
                self.auth.close("ann", one, "completed")  # It spent all it had, so nothing comes back below.
                self.assertIsNone(self.third(lower))
                self.assertEqual(self.read(two, worker=self.audit), PAID)
                if ending == "expired":
                    self.now = 20  # Nobody has noticed yet. The next request at the upper level does.
                elif ending == "surrendered":
                    self.stock.invoke(self.orders, {"handle": lower}, "surrender")
                else:
                    self.auth.close("ann", lower, "cancelled")
                self.assertIsNone(self.send(self.message(upper, reads=3)))  # Two were spent below it.
                rest = self.delegate(upper, reads=2)
                self.now = 0  # A clock that steps back revives nothing and frees nothing twice.
                last = "expired" if ending == "expired" else "cancelled"
                self.assertEqual(self.states(upper, lower, one, two), ["active", ending, "completed", last])
                self.assertEqual(self.read(two, worker=self.audit), last)
                self.assertIsNone(self.third(lower))
                self.assertIsNone(self.send(self.message(upper, reads=1)))
                for _ in range(2):
                    self.assertEqual(self.read(rest, worker=self.stock), PAID)
                self.assertEqual(self.read(rest, worker=self.stock), "budget_exhausted")
                self.assertEqual((self.issued(), self.counts()), (4, Counts(4, 0, 0, 0, 4)))
                ended = [event["assignment"] for event in self.auth.events if event["phase"] == last]
                self.assertEqual(len(ended), len(set(ended)))

    def test_no_chain_issues_more_grants_than_the_upper_allowance(self):
        upper = self.allow(grants=4)
        lower = self.below(upper, grants=2)  # The first of the four.
        first = self.third(lower)
        self.auth.close("ann", first, "cancelled")
        self.assertIsNotNone(self.third(lower))
        self.assertIsNone(self.third(lower))  # Its own number, also after one ended.
        self.assertIsNotNone(self.delegate(upper, reads=1))
        self.assertIsNone(self.send(self.message(upper, reads=1)))
        self.assertEqual(self.issued(), 4)
        upper = self.allow(grants=3)
        lower = self.below(upper, grants=3)
        self.assertIsNotNone(self.delegate(upper, reads=1))
        self.assertIsNotNone(self.third(lower))
        self.assertIsNone(self.third(lower))  # Its own number has room, and that of the upper allowance has none.
        with self.assertRaises(PermissionError):
            self.below(upper, grants=1, reads=1)
        self.assertEqual((self.issued(), self.counts()), (7, NOTHING))

    def test_a_chain_is_counted_once_in_the_pools(self):
        for pool in ("owner_reads", "organization_reads"):
            with self.subTest(pool):
                self.setUp()
                setattr(self.auth, pool, {"ann": 6} if pool == "owner_reads" else 6)
                upper = self.allow()
                lower = self.below(upper)
                grant = self.third(lower, reads=2)
                self.assertIsNotNone(grant)
                spare = self.grant(ORDER, worker="clerk", reads=2)  # Six less the four of the upper allowance.
                with self.assertRaises(PermissionError):
                    self.grant(ORDER, worker="clerk", reads=1)
                self.assertEqual(self.read(grant, worker=self.audit), PAID)
                self.auth.close("ann", spare, "cancelled")
                self.auth.close("ann", lower, "cancelled")  # The upper allowance still holds all four.
                with self.assertRaises(PermissionError):
                    self.grant(ORDER, worker="clerk", reads=3)
                self.auth.close("ann", upper, "cancelled")
                with self.assertRaises(PermissionError):  # What was spent at the bottom stays spent.
                    self.grant(ORDER, worker="clerk", reads=6)
                self.grant(ORDER, worker="clerk", reads=5)

    def test_an_ended_lower_allowance_returns_only_unspent_reads_to_the_pools(self):
        for pool in ("owner_reads", "organization_reads"):
            with self.subTest(pool):
                self.setUp()
                setattr(self.auth, pool, {"ann": 6} if pool == "owner_reads" else 6)
                upper = self.allow()
                lower = self.below(upper)
                grant = self.third(lower, reads=2)
                self.assertEqual(self.read(grant, worker=self.audit), PAID)
                self.auth.close("ann", lower, "cancelled")
                with self.assertRaises(PermissionError):
                    self.grant(ORDER, worker="clerk", reads=3)
                self.grant(ORDER, worker="clerk", reads=2)  # The upper one holds four. The read below is one of them.
                with self.assertRaises(PermissionError):
                    self.grant(ORDER, worker="clerk", reads=1)
                self.auth.close("ann", upper, "cancelled")
                with self.assertRaises(PermissionError):  # Three of the four come back.
                    self.grant(ORDER, worker="clerk", reads=4)
                self.grant(ORDER, worker="clerk", reads=3)
                self.assertEqual(self.counts(), Counts(1, 0, 0, 0, 1))

    def test_requests_at_both_levels_at_once_exceed_neither_limit(self):
        for bound, limits in (("reads", dict(reads=5)), ("grants", dict(reads=300, grants=6))):
            with self.subTest(bound):
                self.setUp()
                upper = self.allow(**limits)
                lower = self.below(upper, **(dict(reads=3) if bound == "reads" else dict(reads=100, grants=6)))
                everyone = Barrier(8)

                def verify(channel):
                    worker = self.host.verify(channel)
                    everyone.wait(5)
                    return worker

                tool = MetadataTool(self.auth, verify, self.order, field="status", adapter="orders",
                                    configuration={"account": 1})

                def ask(call):
                    worker, message = call
                    try:
                        return tool.delegate(worker.channel, message)["reference"]
                    except PermissionError:
                        return None

                asked = [(self.lead, self.message(upper, reads=1)) for _ in range(4)]
                asked += [(self.stock, self.message(lower, worker="audit", reads=1)) for _ in range(4)]
                with ThreadPoolExecutor(8) as pool:
                    replies = list(pool.map(ask, asked))
                above, under = (sum(reply is not None for reply in half) for half in (replies[:4], replies[4:]))
                if bound == "reads":
                    self.assertEqual((above, under), (2, 3))
                else:
                    self.assertEqual(above + under, 5)
                self.assertEqual(self.issued(), 6)
                for grant in self.auth.delegated("ann"):
                    for _ in range(2):
                        self.read(grant["handle"], worker=self.host.worker(grant["worker"]))
                self.assertEqual(self.counts(), Counts(5, 0, 0, 0, 5))

    def test_ending_a_link_stops_what_is_below_it_and_nothing_beside_it(self):
        def close(handle):
            self.auth.close("ann", handle, "cancelled")

        def surrender(name):  # The process of `audit` is busy with its read, so the host asks for each worker here.
            return lambda handle: self.orders.surrender(self.host.worker(name).channel, {"handle": handle})

        for name, link, end, by, over in (
                ("the owner ends the upper", 0, close, "ann", (0, 1, 2, 3, 4)),
                ("the upper delegator gives it up", 0, surrender("lead"), "lead", (0, 1, 2, 3, 4)),
                ("the owner ends the lower", 1, close, "ann", (1, 2, 3)),
                ("the lower delegator gives it up", 1, surrender("stock"), "stock", (1, 2, 3)),
                ("the owner ends the grant", 2, close, "ann", (2,)),
                ("its worker gives it up", 2, surrender("audit"), "audit", (2,))):
            with self.subTest(name):
                self.setUp()
                upper = self.allow()
                lower = self.below(upper)
                unrelated = self.grant(ORDER, worker="clerk", task=self.task)
                chain = [upper, lower, self.third(lower), self.third(lower), self.delegate(upper, reads=1), unrelated]
                people = (self.lead, self.stock, self.audit, self.audit, self.stock, self.clerk)
                self.held = entered, resume = Event(), Event()
                with ThreadPoolExecutor(1) as pool:
                    pending = pool.submit(self.read, chain[2], worker=self.audit)
                    try:
                        self.assertTrue(entered.wait(5))
                        end(chain[link])
                    finally:
                        resume.set()
                    pending.result(5)
                self.held = None
                self.assertEqual(self.counts(), Counts(1, 0, 0, 0, 0))  # The pending result was withheld.
                live = [place for place in range(6) if place not in over]
                self.assertEqual([state == "active" for state in self.states(*chain)],
                                 [place in live for place in range(6)])
                for place in (2, 3, 4, 5):
                    self.assertEqual(self.read(chain[place], worker=people[place]) == PAID, place in live)
                reads = 1 + len([place for place in live if place > 1])
                self.assertEqual(self.counts(), Counts(reads, 0, 0, 0, reads - 1))
                self.assertEqual(self.third(lower, reads=1, request_key="late") is not None, link == 2)
                self.assertEqual(self.send(self.message(upper, reads=1)) is not None, link == 1)
                # One record for each link that ended, with who caused it.
                ended = [event for event in self.auth.events if event["phase"] in ("cancelled", "surrender")]
                self.assertEqual([event["principal"] for event in ended], [by] * len(over))
                self.assertEqual(len({event["assignment"] for event in ended}), len(over))

    def test_nothing_in_a_chain_starts_while_a_link_above_it_waits(self):
        for level in ("upper", "lower"):
            with self.subTest(level):
                self.setUp()
                upper = self.allow(REFUND)
                lower = self.below(upper, REFUND, reads=2)
                one, two = self.third(lower, REFUND), self.third(lower, REFUND)
                beside = self.delegate(upper, REFUND, reads=1)
                returned, resume = self.held_commit()
                with patch("jitaa.authorization.COMMIT_WAIT", 10), ThreadPoolExecutor(2) as pool:
                    running = pool.submit(self.refund, one, worker=self.audit)
                    try:
                        self.assertTrue(returned.wait(5))
                        ending = pool.submit(self.auth.close, "ann", upper if level == "upper" else lower, "cancelled")
                        self.until("lookup", 1)
                        # The process of `audit` waits for its write, so the host asks for it here.
                        with self.assertRaises(PermissionError):
                            self.a.write(self.audit.channel, dict(handle=two, resource="order-1", value="amount-10"))
                        self.assertIsNone(self.third(lower, REFUND))
                        with self.assertRaises(PermissionError):
                            self.below(upper if level == "upper" else lower, REFUND, reads=1)
                        self.assertEqual(self.active(self.stock, beside), level == "lower")
                        self.assertEqual((self.issued(), self.counts()), (4, Counts(0, 1, 1, 1, 0)))
                        self.assertFalse(ending.done())
                    finally:
                        resume.set()
                    self.assertEqual(running.result(5), {"committed": True})
                    ending.result(5)
                self.ask("mode")
                self.a.store = Refunds(self.ask, "payments-a")
                self.assertEqual(self.refund(beside, worker=self.stock) == {"committed": True}, level == "lower")
                self.assertEqual(self.states(one, two), ["cancelled"] * 2)
                self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 1) if level == "upper" else Counts(0, 2, 2, 2, 2))

    def test_an_ending_waits_only_for_the_writes_below_its_link(self):
        for busy in ("grant", "beside"):
            with self.subTest(busy):
                self.setUp()
                upper = self.allow(REFUND, reads=9)
                lower = self.below(upper, REFUND)
                grant, beside = self.third(lower, REFUND), self.delegate(upper, REFUND, reads=1)
                returned, resume = self.held_commit()
                handle, worker = (grant, self.audit) if busy == "grant" else (beside, self.stock)
                with patch("jitaa.authorization.COMMIT_WAIT", 10), ThreadPoolExecutor(4) as pool:
                    running = pool.submit(self.refund, handle, worker=worker)
                    try:
                        self.assertTrue(returned.wait(5))
                        if busy == "grant":
                            endings = [pool.submit(self.auth.close, "ann", grant, "cancelled")]
                            self.until("lookup", 1)
                            # Its end stops only it, so both levels go on.
                            self.assertIsNotNone(self.third(lower, REFUND))
                            self.assertIsNotNone(self.delegate(upper, REFUND, reads=1))
                            # Two endings above it then wait for the same write.
                            for link in (lower, upper):
                                endings.append(pool.submit(self.auth.close, "ann", link, "cancelled"))
                            until = monotonic() + 5
                            while self.active(self.lead, upper) or self.active(self.stock, lower):
                                self.assertLess(monotonic(), until)
                            self.assertEqual([ending.done() for ending in endings], [False] * 3)
                        else:
                            self.auth.close("ann", lower, "cancelled")  # That write is beside it.
                            self.assertEqual(self.ask("count")["lookup"], 0)
                            self.assertFalse(running.done())
                            endings = []
                    finally:
                        resume.set()
                    self.assertEqual(running.result(5), {"committed": True})
                    for ending in endings:
                        ending.result(5)
                left = ["active", "cancelled", "cancelled", "active"] if busy == "beside" else ["cancelled"] * 4
                self.assertEqual(self.states(upper, lower, grant, beside), left)
                ended = [event["assignment"] for event in self.auth.events if event["phase"] == "cancelled"]
                self.assertEqual((len(ended), len(set(ended))), (2, 2) if busy == "beside" else (6, 6))
                self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 1))

    def test_an_ending_above_reports_a_write_at_the_bottom_that_may_land(self):
        for level in ("upper", "lower"):
            with self.subTest(level):
                self.setUp()
                upper = self.allow(REFUND, effect="refund-1")
                lower = self.below(upper, REFUND, effect="refund-1", reads=2)
                grant, beside = self.third(lower, REFUND), self.delegate(upper, REFUND, reads=1)
                lost = self.lose_a_refund(grant, self.audit)
                self.assertEqual(self.refund(beside, worker=self.stock), "outcome_unknown")
                self.settle()
                link = upper if level == "upper" else lower
                for _ in range(2):
                    with self.assertRaises(Unconfirmed):
                        self.auth.close("ann", link, "cancelled")
                    self.settle()
                self.ask("mode")
                self.auth.close("ann", link, "cancelled")
                self.assertEqual(self.outcomes(lost), ["outcome_unknown", "committed"])
                self.assertEqual(self.refund(beside, worker=self.stock),
                                 "cancelled" if level == "upper" else "effect_committed")
                self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 0))

    def test_an_ending_without_a_clock_stops_what_is_below_the_link(self):
        for level in ("upper", "lower", "grant"):
            with self.subTest(level):
                self.setUp()
                upper = self.allow()
                lower = self.below(upper, reads=2)
                grant, other, beside = self.third(lower), self.third(lower), self.delegate(upper, reads=1)
                link = {"upper": upper, "lower": lower, "grant": grant}[level]
                self.now = None
                with self.assertRaises(ValueError):
                    self.auth.close("ann", link, "cancelled")
                for by, handle in ((self.lead, upper), (self.stock, lower)):  # Nor does a request without a clock.
                    self.assertIsNone(self.send(self.message(handle, worker="audit", reads=1), by))
                with self.assertRaises(PermissionError):
                    self.below(upper, reads=1)
                self.now = 0
                self.assertEqual(self.states(upper, lower, grant, other, beside), ["active"] * 5)
                stopped = {"upper": 3, "lower": 2, "grant": 0}[level]
                read = [self.read(handle, worker=worker) == PAID for handle, worker in
                        ((grant, self.audit), (other, self.audit), (beside, self.stock))]
                self.assertEqual(read, [place >= stopped for place in range(3)])
                self.assertEqual(self.active(self.stock, lower), level == "grant")
                self.assertEqual(self.active(self.lead, upper), level != "upper")
                self.assertIsNone(self.third(lower))
                self.assertEqual((self.issued(), self.counts()), (4, Counts(3 - stopped, 0, 0, 0, 3 - stopped)))
                self.auth.close("ann", link, "cancelled")
                ended = [event["assignment"] for event in self.auth.events if event["phase"] == "cancelled"]
                self.assertEqual((len(ended), len(set(ended))), ({"upper": 5, "lower": 3, "grant": 1}[level],) * 2)

    def test_ending_the_task_ends_every_link_of_a_chain(self):
        upper = self.allow()
        lower = self.below(upper)
        grant = self.third(lower)
        links = [event["assignment"] for event in self.auth.events if event["phase"] in ("allow", "approve")]
        self.auth.end_task("ann", self.task)
        self.assertEqual(self.states(upper, lower, grant), ["cancelled"] * 3)
        self.assertEqual(self.read(grant, worker=self.audit), "cancelled")
        self.assertIsNone(self.third(lower))
        self.assertIsNone(self.send(self.message(upper, reads=1)))
        self.assertEqual((self.issued(), self.counts()), (2, NOTHING))
        ended = [event["assignment"] for event in self.auth.events if event["phase"] == "cancelled"]
        self.assertEqual((len(links), ended), (3, links))  # One record for each link.

    def test_a_task_ending_without_a_clock_stops_the_whole_chain(self):
        upper = self.allow()
        lower = self.below(upper)
        grant, beside = self.third(lower), self.delegate(upper, reads=1)
        unrelated = self.grant(ORDER, worker="clerk", task=self.auth.task("ann"))
        self.now = None
        with self.assertRaises(ValueError):
            self.auth.end_task("ann", self.task)
        self.now = 0
        self.assertEqual(self.states(upper, lower, grant, beside), ["active"] * 4)  # Nothing is recorded yet.
        self.assertEqual(self.read(grant, worker=self.audit), "cancelled")
        self.assertEqual(self.read(beside, worker=self.stock), "cancelled")
        self.assertIsNone(self.third(lower))
        self.assertIsNone(self.send(self.message(upper, reads=1)))
        with self.assertRaises(PermissionError):
            self.below(upper, reads=1)
        self.assertEqual((self.issued(), self.counts()), (3, NOTHING))
        self.auth.end_task("ann", self.task)  # The owner asks again and it is recorded.
        ended = [event["assignment"] for event in self.auth.events if event["phase"] == "cancelled"]
        self.assertEqual((len(ended), len(set(ended))), (4, 4))
        self.assertEqual(self.read(unrelated, worker=self.clerk), PAID)

    def test_an_expiry_at_either_level_ends_what_is_below_it(self):
        for how, bottom in product(("a request below", "a request above", "a status", "a surrender", "a resume",
                                    "a suspension", "an allowance", "a pool"), ("active", "suspended")):
            with self.subTest(how, bottom=bottom):
                self.setUp()
                if how == "a pool":
                    self.auth.owner_reads = {"ann": 40}
                upper = self.allow(reads=9)
                lower = self.below(upper, duration=20)
                grant = self.third(lower, duration=20)
                late = self.message(upper, reads=1, duration=1)
                if bottom == "suspended" or how == "a resume":
                    self.auth.suspend(*self.STEWARD)
                    self.auth.lift(*self.STEWARD)
                    # Each link is resumed alone, so a link can be active above one that is still suspended.
                    for link in [upper] + [lower] * (how != "a resume") + [grant] * (bottom == "active"):
                        self.auth.resume("ann", link)
                self.now = 20
                if how == "a request below":
                    self.assertIsNone(self.third(lower, duration=1))
                elif how == "a request above":
                    self.assertIsNotNone(self.send(late))
                elif how == "a status":
                    self.assertFalse(self.active(self.stock, lower))
                elif how == "a surrender":
                    self.assertEqual(self.stock.invoke(self.orders, {"handle": lower}, "surrender"), {"active": False})
                elif how == "a suspension":
                    self.auth.suspend(*self.STEWARD)
                    self.auth.lift(*self.STEWARD)
                elif how == "an allowance":
                    self.assertIsNotNone(self.below(upper, reads=1, duration=1))
                elif how == "a pool":
                    self.grant(ORDER, worker="clerk", reads=1)
                else:
                    with self.assertRaises(PermissionError):
                        self.auth.resume("ann", lower)
                self.now = 0  # A clock that steps back revives nothing.
                self.assertEqual(self.states(upper, lower, grant),
                                 ["suspended" if how == "a suspension" else "active", "expired", "expired"])
                for link in (lower, grant):
                    with self.assertRaises(PermissionError):
                        self.auth.resume("ann", link)
                self.assertEqual(self.read(grant, worker=self.audit), "expired")
                self.assertIsNone(self.third(lower))
                below = [entry["reference"] for entry in self.auth.delegated("ann")[:2]]
                ended = [event["assignment"] for event in self.auth.events if event["phase"] == "expired"]
                # An end that a worker's own call finds is recorded as that call.
                own = how in ("a request below", "a status", "a surrender")
                self.assertEqual(sorted(ended), sorted(below[own:]))
                self.assertEqual(self.counts(), NOTHING)
        self.setUp()
        upper = self.allow()
        lower = self.below(upper)
        grant = self.third(lower)
        self.now = 60
        with self.assertRaises(PermissionError):  # Another owner does not make the end final, even with this task.
            self.auth.allow_delegation("bob", under=upper, delegator="stock", recipients={"audit"}, grants=1,
                                       resource="order-1", duration=1, reads=1, action="metadata.read",
                                       capability=ORDER.reference, request_key="bob", task=self.task)
        self.assertEqual(self.states(upper, lower, grant), ["active"] * 3)
        # The owner finds that the upper allowance is over while it adds one below it.
        with self.assertRaises(PermissionError):
            self.below(upper, reads=1)
        self.now = 0
        self.assertEqual(self.states(upper, lower, grant), ["expired"] * 3)
        self.assertEqual([event["phase"] for event in self.auth.events[-3:]], ["expired"] * 3)

    def test_a_failure_that_awaits_review_stops_new_grants_of_the_whole_chain(self):
        for failed in ("below", "above"):
            for policy in ("review", "retry"):
                with self.subTest(failed=failed, policy=policy):
                    self.setUp()
                    self.auth.recovery = {"order-1": policy}
                    upper, another = self.allow(reads=9), self.allow()
                    lower = self.below(upper)
                    down, up = self.third(lower), self.delegate(upper, reads=1)
                    failing, sibling = ((down, self.audit), (up, self.stock))[::1 if failed == "below" else -1]
                    self.ask("mode", fails=True)
                    self.assertEqual(self.read(failing[0], worker=failing[1]), "lost")
                    self.ask("mode")
                    late = self.below(upper, reads=1)  # The owner may, and it steps around nothing.

                    def ask():
                        return [self.delegate(upper, reads=1), self.delegate(upper, worker="audit", reads=1),
                                self.third(lower), self.third(late)]

                    if policy == "review":
                        issued = self.issued()
                        self.assertEqual(ask(), [None] * 4)
                        self.assertEqual(self.issued(), issued)
                        # It was issued before, so it stays usable. A chain of its own is not stopped for other workers.
                        self.assertEqual(self.read(sibling[0], worker=sibling[1]), PAID)
                        free = "stock" if failed == "below" else "audit"
                        self.assertIsNotNone(self.send(self.message(another, worker=free, reads=1)))
                        self.assertEqual(self.counts(), Counts(2, 0, 0, 0, 1))
                        self.auth.review("ann", failing[0])
                    granted = ask()
                    self.assertNotIn(None, granted)
                    for handle, worker in zip(granted, (self.stock, self.audit, self.audit, self.audit)):
                        self.assertEqual(self.read(handle, worker=worker), PAID)
                    before = 2 if policy == "review" else 1
                    self.assertEqual(self.counts(), Counts(before + 4, 0, 0, 0, before + 3))

    def test_ending_the_lower_allowance_does_not_step_around_a_review(self):
        self.auth.recovery = {"order-1": "review"}
        upper = self.allow()
        lower = self.below(upper, reads=2)
        failing, beside = self.third(lower), self.delegate(upper, reads=1)
        self.ask("mode", fails=True)
        self.assertEqual(self.read(failing, worker=self.audit), "lost")
        self.ask("mode")
        self.auth.close("ann", lower, "cancelled")
        with self.assertRaises(PermissionError):  # As before, nobody can review a grant that ended.
            self.auth.review("ann", failing)
        late = self.below(upper, reads=1)
        self.assertEqual([self.send(self.message(upper, reads=1)), self.third(late)], [None] * 2)
        self.assertEqual(self.read(beside, worker=self.stock), PAID)
        self.assertEqual((self.issued(), self.counts()), (4, Counts(2, 0, 0, 0, 1)))

    def test_a_suspension_of_the_upper_allowance_stops_new_grants_at_both_levels(self):
        upper = self.allow()
        lower = self.below(upper)
        grant = self.third(lower)
        self.auth.suspend(*self.STEWARD)
        self.auth.lift(*self.STEWARD)
        for handle in (lower, grant):
            self.auth.resume("ann", handle)
        self.assertIsNone(self.third(lower))
        self.assertIsNone(self.send(self.message(upper, reads=1)))
        with self.assertRaises(PermissionError):
            self.below(upper, reads=1)
        self.assertEqual(self.issued(), 2)
        self.assertEqual(self.read(grant, worker=self.audit), PAID)  # The owner resumed this one itself.
        self.auth.resume("ann", upper)
        self.assertEqual(self.read(self.third(lower), worker=self.audit), PAID)
        self.assertEqual((self.issued(), self.counts()), (3, Counts(2, 0, 0, 0, 2)))
        self.auth.suspend(*self.STEWARD)
        self.auth.lift(*self.STEWARD)
        self.auth.resume("ann", upper)  # The lower one stays suspended, and that stops only what goes under it.
        self.assertIsNone(self.third(lower))
        self.assertIsNotNone(self.delegate(upper, reads=1))
        self.assertEqual((self.states(upper, lower), self.issued()), (["active", "suspended"], 4))

    def test_a_request_that_races_with_an_ending_above_leaves_nothing_usable(self):
        for case in range(30):
            task = self.auth.task("ann")
            upper, both = self.allow(task=task), Barrier(3)
            lower = self.below(upper, task=task, reads=1)
            message = self.message(lower, worker="audit", reads=1)

            def ask():
                both.wait(5)
                return self.send(message, self.stock)

            def add():
                both.wait(5)
                try:
                    return self.below(upper, task=task, reads=1)
                except PermissionError:
                    return None

            with ThreadPoolExecutor(2) as pool:
                asked, added = pool.submit(ask), pool.submit(add)
                both.wait(5)
                if case % 3 == 0:
                    self.auth.end_task("ann", task)
                else:
                    self.auth.close("ann", upper if case % 3 == 1 else lower, "cancelled")
                asked.result(5)
                late = added.result(5)
            self.assertIsNone(self.send({**message, "request_key": f"late-{case}"}, self.stock))
            if late and case % 3 != 2:
                self.assertEqual(self.states(late), ["cancelled"])
                self.assertIsNone(self.third(late))
        for grant in self.auth.delegated("ann"):
            if grant["worker"] == "audit":
                self.assertEqual(self.read(grant["handle"], worker=self.audit), "cancelled")
        self.assertEqual(self.counts(), NOTHING)

    def test_the_records_of_a_chain_can_be_read_back(self):
        upper = self.allow()
        events = self.auth.events
        self.auth.events = RefusingLog(events, lambda event: event["phase"] == "allow")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.below(upper, request_key="one")
        self.auth.events = events
        self.assertEqual(self.issued(), 0)
        lower = self.below(upper, request_key="one")
        grant = self.third(lower)
        self.read(grant, worker=self.audit)
        self.auth.close("ann", upper, "cancelled")
        links = self.auth.delegated("ann")
        self.assertEqual([(link["handle"], link["worker"]) for link in links], [(lower, "stock"), (grant, "audit")])
        top = events[0]["assignment"]
        middle, bottom = (link["reference"] for link in links)
        self.assertEqual([link["upstream"] for link in links], [top, middle])
        above = {top: None, middle: top, bottom: middle}
        self.assertEqual({event["assignment"]: event.get("upstream") for event in events}, above)
        for event in events:
            self.assertEqual(event.get("upstream"), above[event["assignment"]])
            self.assertEqual(event["requester"], {top: "ann", middle: "ann", bottom: "stock"}[event["assignment"]])
        self.assertEqual([event["assignment"] for event in events if event["phase"] == "cancelled"],
                         [top, middle, bottom])
        text = json.dumps(events)
        for private in (upper, lower, grant, "private-region"):
            self.assertNotIn(private, text)

    def test_the_python_engine_delegates_nothing(self):
        auth = Authority({("ann", "stock", "order-1")}, lambda: 0)
        tool = MetadataTool(auth, self.host.verify, self.order)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.lead.invoke(tool, self.message("any"), "delegate")
        self.assertEqual([(event["phase"], event["decision"]) for event in auth.events], [("delegate", "deny")])
        self.assertFalse(hasattr(auth, "allow_delegation"))
