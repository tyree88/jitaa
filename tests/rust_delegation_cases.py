"""An allowance to delegate on the compiled Rust host (#262), with the worker processes and the provider process of
rust_chain_cases.py. rust_binding_suite.py collects these cases."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from time import monotonic, sleep
from unittest.mock import patch

from _rust_authority import RustAuthority
from authorization import Authority, Capability, MetadataTool, Unconfirmed
from rust_chain_cases import ORDER, ORDERS, REFUND, ROUTE_A, ROUTE_B, TWO_ROUTES, ChainLab, Counts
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

    def delegate(self, allowance, definition=ORDER, **more):
        """The handle that the host gives the recipient, or None when nothing was granted."""
        reference = self.send(self.message(allowance, definition, **more))
        return reference and next(grant["handle"] for grant in self.auth.delegated("ann")
                                  if grant["reference"] == reference)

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
            with patch("authorization.COMMIT_WAIT", 10), ThreadPoolExecutor(2) as pool:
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
                with patch("authorization.COMMIT_WAIT", 10), ThreadPoolExecutor(2) as pool:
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
        with self.assertRaises(TypeError):  # No call puts one allowance under another.
            self.allow(delegator="stock", recipients={"audit"}, upstream=allowance)
        self.assertEqual((self.issued(), self.counts()), (1, NOTHING))

    def test_the_python_engine_delegates_nothing(self):
        auth = Authority({("ann", "stock", "order-1")}, lambda: 0)
        tool = MetadataTool(auth, self.host.verify, self.order)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.lead.invoke(tool, self.message("any"), "delegate")
        self.assertEqual([(event["phase"], event["decision"]) for event in auth.events], [("delegate", "deny")])
        self.assertFalse(hasattr(auth, "allow_delegation"))
