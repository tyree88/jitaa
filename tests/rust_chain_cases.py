"""Chained actions on the compiled Rust host (#257). Workers are verified processes. Orders and refunds are held by a
provider in a process of its own, whose file says what landed. Run as a script, this file is that provider."""

import json
import sqlite3
import subprocess
import sys
import unittest
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock
from time import monotonic, sleep
from unittest.mock import patch


def provide(path):
    """Answer one JSON line per call. A refund and its ledger entry land together, or neither does."""
    db = sqlite3.connect(path, isolation_level=None)
    db.executescript("CREATE TABLE orders(resource PRIMARY KEY, status, region);"
                     "INSERT INTO orders VALUES('order-1', 'paid', 'private-region'), ('order-2', 'paid', 'private-region');"
                     "CREATE TABLE refunds(resource, amount, route, id);"
                     "CREATE TABLE ledger(id PRIMARY KEY, outcome)")
    calls, mode = dict.fromkeys(("order", "prepare", "commit", "lookup"), 0), {}
    for line in sys.stdin:
        ask = json.loads(line)
        call, answer = ask.pop("call"), {}
        if call == "mode":
            mode = ask
        elif call == "count":
            answer = calls
        else:
            calls[call] += 1
        if call == "order":
            row = db.execute("SELECT status, region FROM orders WHERE resource = :resource", ask).fetchone()
            answer = {"lost": True} if mode.get("fails") else dict(zip(("status", "region"), row or ()))
        elif call == "commit":
            if mode.get("fails"):
                answer = {"lost": True}
            else:
                db.execute("BEGIN IMMEDIATE")
                try:
                    db.execute("INSERT INTO ledger VALUES(:id, 'committed')", ask)
                    db.execute("INSERT INTO refunds VALUES(:resource, :amount, :route, :id)", ask)
                    db.execute("COMMIT")
                    answer = {"lost": bool(mode.get("loses"))}
                except sqlite3.IntegrityError:
                    db.execute("ROLLBACK")
                    answer = {"lost": True}
        elif call == "lookup" and not mode.get("silent"):
            # As a store that can refuse a write for good: the first of the two entries stays.
            db.execute("INSERT OR IGNORE INTO ledger VALUES(:id, 'revoked')", ask)
            answer = {"outcome": db.execute("SELECT outcome FROM ledger WHERE id = :id", ask).fetchone()[0]}
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    provide(sys.argv[1])
    sys.exit()

import _ephemeral_authorization  # noqa: E402 (the provider above needs none of these)
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
import workers  # noqa: E402
from _rust_authority import RustAuthority  # noqa: E402
from authorization import Capability, MetadataTool, Unconfirmed, binding  # noqa: E402
from scenario import LocalWorker  # noqa: E402
from test_authorization import RefusingLog  # noqa: E402

ORDER, REFUND = (Capability(name, 1, ("status",)) for name in ("order-status", "refund"))
ORDERS, ROUTE_A, ROUTE_B = (binding(name, {"account": 1}) for name in ("orders", "payments-a", "payments-b"))
ONE_ROUTE = {ORDERS: {ORDER.digest}, ROUTE_A: {REFUND.digest}}
TWO_ROUTES = {**ONE_ROUTE, ROUTE_B: {REFUND.digest}}
Counts = namedtuple("Counts", "orders prepares commits landed delivered")


class Refunds:
    """One payment route. The provider keeps what lands."""

    def __init__(self, provider, route):
        self.provider, self.route = provider, route

    def prepare(self, resource, value, request_id):
        self.provider("prepare")
        return dict(resource=resource, amount=value, route=self.route, id=request_id)

    def abort(self, staged):
        pass

    def commit(self, staged):
        if self.provider("commit", **staged)["lost"]:
            raise TimeoutError("private-provider-detail")

    def revoke(self, request_id):
        return self.provider("lookup", id=request_id)["outcome"]


class UnaskedRefunds(Refunds):
    revoke = None  # A store that cannot say what became of a write.


class ChainLab(unittest.TestCase):
    """Verified worker processes, the provider process and one authority over both. It has no cases of its own."""

    WORKERS = ("agent", "other")
    UNPERMITTED = ()  # Workers for whom no owner may approve a grant.

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "refunds.db")
        self.process = subprocess.Popen([sys.executable, "-B", __file__, str(self.path)], text=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.stop, self.process)
        self.line, self.keys, self.delivered = Lock(), 0, 0
        self.host = workers.Host(lambda alias: LocalWorker(), bindings=_ephemeral_authorization.Workers())
        self.addCleanup(self.host.close)
        self.agent, self.other, *_ = (self.host.start(name) for name in self.WORKERS)
        self.auth = RustAuthority({(owner, worker, resource) for owner in ("ann", "bob")
                                   for worker in {*self.WORKERS} - {*self.UNPERMITTED}
                                   for resource in ("order-1", "order-2")}, lambda: 0,
                                  capabilities=(ORDER, REFUND), adapters=ONE_ROUTE)
        self.held = None
        self.orders = self.tool("orders", None)
        self.a, self.b = (self.tool(name, Refunds(self.ask, name)) for name in ("payments-a", "payments-b"))
        waits = patch("authorization.COMMIT_WAIT", 0.3)
        waits.start()
        self.addCleanup(waits.stop)

    @staticmethod
    def stop(process):
        process.stdin.close()
        process.wait(5)
        process.stdout.close()

    def ask(self, call, **fields):
        with self.line:
            self.process.stdin.write(json.dumps({"call": call, **fields}) + "\n")
            self.process.stdin.flush()
            return json.loads(self.process.stdout.readline())

    def order(self, resource, request_id):
        answer = self.ask("order", resource=resource)
        if answer.get("lost"):
            raise TimeoutError("private-provider-detail")
        if self.held:
            entered, resume = self.held
            entered.set()
            resume.wait(5)
        return answer

    def tool(self, name, store):
        return MetadataTool(self.auth, self.host.verify, self.order, field="status", store=store, adapter=name,
                            configuration={"account": 1})

    def grant(self, definition, resource="order-1", *, owner="ann", worker="agent", action=None, **more):
        self.keys += 1
        action = action or ("metadata.read" if definition is ORDER else "metadata.write")
        return self.auth.approve(owner, worker=worker, recipient=worker, action=action, resource=resource, duration=60,
                                 **{"request_key": f"key-{self.keys}", "capability": definition.reference, **more})

    def attempt(self, worker, tool, method, message):
        """What the worker process received, or why it received nothing."""
        try:
            reply = worker.invoke(tool, message, method)
        except PermissionError:
            return self.auth.events[-1]["reason"]
        except TimeoutError:
            return "lost"
        self.delivered += 1
        return reply

    def read(self, handle, resource="order-1", worker=None):
        return self.attempt(worker or self.agent, self.orders, "invoke",
                            dict(handle=handle, action="metadata.read", resource=resource))

    def refund(self, handle, tool=None, resource="order-1", worker=None):
        return self.attempt(worker or self.agent, tool or self.a, "write",
                            dict(handle=handle, resource=resource, value="amount-10"))

    def landed(self):
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)) as db:
            return db.execute("SELECT route, count(*) FROM refunds GROUP BY route").fetchall()

    def counts(self):
        calls = self.ask("count")
        return Counts(calls["order"], calls["prepare"], calls["commit"], sum(n for _, n in self.landed()), self.delivered)

    def settle(self):
        """Wait until the store has answered every question it was asked."""
        until = monotonic() + 5
        while self.auth.unsettled()["asking"]:
            self.assertLess(monotonic(), until)
            sleep(0.005)

    def lose_a_refund(self, handle, worker=None):
        """The refund lands, its reply is lost, and the provider does not say what became of it."""
        self.ask("mode", loses=True, silent=True)
        self.assertEqual(self.refund(handle, worker=worker), "lost")
        self.settle()
        return self.auth.events[-1]["request_id"]

    def outcomes(self, request_id=None):
        return [event["reason"] for event in self.auth.events
                if event["phase"] == "commit" and request_id in (None, event["request_id"])]

    def held_commit(self):
        """A store that commits and then waits, so its reply comes when the test says so."""
        commit, returned, resume = self.a.store.commit, Event(), Event()
        self.addCleanup(resume.set)

        def waits(staged):
            commit(staged)
            returned.set()
            resume.wait(5)

        self.a.store.commit = waits
        return returned, resume


class RustChainTests(ChainLab):
    """An agent reads an order, then refunds it. Each action needs its own grant."""

    def test_a_downstream_action_needs_its_own_grant(self):
        read = self.grant(ORDER)
        self.assertEqual(self.read(read), {"status": "paid"})
        self.assertEqual(self.refund(read), "outside_assignment")
        # Its definition and route fit a refund, so only its action refuses one.
        self.assertEqual(self.refund(self.grant(REFUND, action="metadata.read")), "outside_assignment")
        self.assertEqual(self.counts(), Counts(1, 0, 0, 0, 1))
        self.assertEqual(self.refund(self.grant(REFUND)), {"committed": True})
        self.assertEqual(self.counts(), Counts(1, 1, 1, 1, 2))

    def test_an_action_grant_works_only_in_its_own_scope(self):
        refund = self.grant(REFUND)
        self.assertEqual(self.refund(refund, resource="order-2"), "outside_assignment")
        self.assertEqual(self.refund(refund, worker=self.other), "wrong_worker")
        self.assertEqual(self.read(refund), "outside_assignment")
        self.assertEqual(self.counts(), Counts(0, 0, 0, 0, 0))
        self.assertEqual(self.refund(refund), {"committed": True})
        self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 1))

    def test_a_later_route_gives_an_old_grant_nothing(self):
        old = self.grant(REFUND)
        self.assertEqual(self.refund(old, self.b), "adapter_unapproved")
        self.auth.adapters = TWO_ROUTES
        self.assertEqual(self.refund(old, self.b), "adapter_unapproved")
        self.assertEqual(self.counts(), Counts(0, 0, 0, 0, 0))
        self.assertEqual(self.refund(old), {"committed": True})
        fresh = self.grant(REFUND, adapter=ROUTE_B)
        self.assertEqual(self.refund(fresh), "adapter_unapproved")
        self.assertEqual(self.refund(fresh, self.b), {"committed": True})
        self.assertEqual((self.landed(), self.counts()),
                         ([("payments-a", 1), ("payments-b", 1)], Counts(0, 2, 2, 2, 2)))

    def test_a_route_cannot_change_between_the_two_checks(self):
        self.auth.adapters = TWO_ROUTES
        refund, store = self.grant(REFUND, adapter=ROUTE_A), self.a.store

        class Moves(Refunds):
            def prepare(moved, *staged):
                self.a.adapter = "payments-b"
                return store.prepare(*staged)

        self.a.store = Moves(self.ask, "payments-a")
        self.assertEqual(self.refund(refund), "adapter_unapproved")
        self.assertEqual(self.counts(), Counts(0, 1, 0, 0, 0))

    def test_no_grant_repeats_an_unknown_effect(self):
        for store in (Refunds, UnaskedRefunds):
            with self.subTest(store=store.__name__):
                self.setUp()
                self.a.store, self.b.store = store(self.ask, "payments-a"), store(self.ask, "payments-b")
                self.auth.adapters = TWO_ROUTES
                one, two = self.auth.task("ann"), self.auth.task("ann")
                same = dict(effect="refund-1", adapter=ROUTE_A)
                first = self.grant(REFUND, task=one, **same)
                lost = self.lose_a_refund(first)
                self.assertEqual(self.outcomes(lost), ["outcome_unknown"])
                self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 0))
                self.ask("mode", silent=True)  # From here a commit would succeed, so only the host stops one.
                for handle, tool, worker in (
                        (first, self.a, self.agent),
                        (self.grant(REFUND, task=one, **same), self.a, self.agent),
                        (self.grant(REFUND, task=two, **same), self.a, self.agent),
                        (self.grant(REFUND, effect="refund-1", adapter=ROUTE_B), self.b, self.agent),
                        (self.grant(REFUND, worker="other", **same), self.a, self.other),
                        (self.grant(REFUND, owner="bob", **same), self.a, self.agent)):
                    self.assertEqual(self.refund(handle, tool, worker=worker), "outcome_unknown")
                    self.settle()
                self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 0))
                # Another effect, and the same name on another order, are independent.
                self.assertEqual(self.refund(self.grant(REFUND, **{**same, "effect": "refund-2"})), {"committed": True})
                other = self.grant(REFUND, "order-2", **same)
                self.assertEqual(self.refund(other, resource="order-2"), {"committed": True})
                self.assertEqual(self.counts(), Counts(0, 3, 3, 3, 2))

    def test_a_landed_effect_is_not_repeated(self):
        first = self.grant(REFUND, effect="refund-1")
        self.assertEqual(self.refund(first), {"committed": True})
        for handle in (first, self.grant(REFUND, effect="refund-1"), self.grant(REFUND, owner="bob", effect="refund-1")):
            self.assertEqual(self.refund(handle), "effect_committed")
        self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 1))
        self.assertEqual(self.outcomes(), ["committed"])

    def test_two_staged_writes_cause_one_effect(self):
        both, prepare = Barrier(2), Refunds.prepare

        def together(store, *staged):
            staged = prepare(store, *staged)
            both.wait(5)
            return staged

        grants = [(self.grant(REFUND, worker=name, effect="refund-1"), worker)
                  for name, worker in (("agent", self.agent), ("other", self.other))]
        with patch.object(Refunds, "prepare", together), ThreadPoolExecutor(2) as pool:
            replies = [pool.submit(self.refund, handle, worker=worker) for handle, worker in grants]
            replies = [reply.result(5) for reply in replies]
        self.assertEqual(replies.count({"committed": True}), 1)
        self.assertEqual(self.counts(), Counts(0, 2, 1, 1, 1))

    def test_a_refused_or_unrecorded_write_leaves_its_effect_free(self):
        # The provider lost the commit itself, then refuses it for good, so nothing landed.
        first, second = self.grant(REFUND, effect="refund-1"), self.grant(REFUND, effect="refund-1")
        self.ask("mode", fails=True, silent=True)
        self.assertEqual(self.refund(first), "lost")
        self.settle()
        self.ask("mode")
        self.assertEqual(self.refund(second), "outcome_unknown")
        self.settle()
        self.assertEqual((self.outcomes(), self.counts()), (["outcome_unknown", "revoked"], Counts(0, 1, 1, 0, 0)))
        self.assertEqual(self.refund(second), {"committed": True})
        # A release that could not be recorded never reached the commit.
        third, events = self.grant(REFUND, effect="refund-3"), self.auth.events
        self.auth.events = RefusingLog(events, lambda event: event["phase"] == "release")
        self.assertEqual(self.refund(third), "approved")  # The invoke was recorded. Its release was not.
        self.auth.events = events
        self.assertEqual(self.counts(), Counts(0, 3, 2, 1, 1))
        self.assertEqual(self.refund(third), {"committed": True})

    def test_an_ended_task_starts_no_unused_write(self):
        one, two = self.auth.task("ann"), self.auth.task("ann")
        read, used, unused = self.grant(ORDER, task=one), *(
            self.grant(REFUND, task=one, effect=effect) for effect in ("refund-1", "refund-2"))
        other_read = self.grant(ORDER, "order-2", worker="other", task=two)
        other_refund = self.grant(REFUND, "order-2", worker="other", task=two, effect="refund-1")
        self.lose_a_refund(used)
        self.held = entered, resume = Event(), Event()
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.read, read)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(Unconfirmed):  # Access has ended. The refund's outcome is still unknown.
                    self.auth.end_task("ann", one)
            finally:
                resume.set()
            self.assertEqual(pending.result(5), "cancelled")
        self.held = None
        self.assertEqual(self.counts(), Counts(1, 1, 1, 1, 0))
        self.ask("mode", silent=True)
        for handle in (used, unused):
            self.assertEqual(self.refund(handle), "cancelled")
        self.assertEqual(self.read(read), "cancelled")
        self.assertEqual(self.counts(), Counts(1, 1, 1, 1, 0))
        self.assertEqual(self.read(other_read, "order-2", self.other), {"status": "paid"})
        self.assertEqual(self.refund(other_refund, resource="order-2", worker=self.other), {"committed": True})
        self.assertEqual(self.counts(), Counts(2, 2, 2, 2, 2))

    def test_late_evidence_reopens_nothing(self):
        task = self.auth.task("ann")
        first, outside = self.grant(REFUND, task=task, effect="refund-1"), self.grant(REFUND, effect="refund-1")
        lost = self.lose_a_refund(first)
        with self.assertRaises(Unconfirmed):
            self.auth.end_task("ann", task)
        self.settle()
        with self.assertRaises(PermissionError):
            self.auth.end_task("bob", task)
        self.assertEqual(self.outcomes(lost), ["outcome_unknown"])
        self.ask("mode")
        self.auth.end_task("ann", task)  # The store answers now, so the ending is confirmed.
        self.assertEqual(self.outcomes(lost), ["outcome_unknown", "committed"])
        self.assertEqual(self.refund(first), "cancelled")
        with self.assertRaises(PermissionError):
            self.grant(REFUND, task=task)
        self.assertEqual(self.refund(outside), "effect_committed")
        self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 0))

    def test_a_lost_reply_still_requires_its_review(self):
        # Also when the store says at once that the refund landed.
        for silent, outcome in ((True, "outcome_unknown"), (False, "committed")):
            with self.subTest(outcome):
                self.setUp()
                self.auth.recovery = {"order-1": "review"}
                self.auth.preapproved = {("agent", "order-1"): ("ann", 30, 1)}
                self.ask("mode", loses=True, silent=silent)
                handle = self.grant(REFUND, effect="refund-1")
                self.assertEqual(self.refund(handle), "lost")
                self.settle()
                self.assertEqual(self.outcomes(), [outcome])
                again = dict(resource="order-1", request_key="again")
                with self.assertRaises(PermissionError):
                    self.agent.invoke(self.a, again, "request")
                self.auth.review("ann", handle)
                self.assertIn("handle", self.agent.invoke(self.a, again, "request"))

    def test_a_running_commit_is_waited_for_and_not_asked_about(self):
        first, second = (self.grant(REFUND, worker=name, effect="refund-1") for name in ("agent", "other"))
        returned, resume = self.held_commit()
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(self.refund, first)
            try:
                self.assertTrue(returned.wait(5))
                self.assertEqual(self.refund(second, worker=self.other), "outcome_unknown")
                self.settle()
                self.assertEqual(self.ask("count")["lookup"], 0)
            finally:
                resume.set()
            self.assertEqual(running.result(5), {"committed": True})
        self.assertEqual(self.refund(second, worker=self.other), "effect_committed")
        self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 1))

    def test_a_refund_that_lands_after_its_task_ended_is_kept_for_review(self):
        self.auth.recovery = {"order-1": "review"}
        self.auth.preapproved = {("agent", "order-1"): ("ann", 30, 1)}
        self.a.store = UnaskedRefunds(self.ask, "payments-a")
        task = self.auth.task("ann")
        handle = self.grant(REFUND, task=task, effect="refund-1")
        returned, resume = self.held_commit()
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(self.refund, handle)
            try:
                self.assertTrue(returned.wait(5))
                self.auth.end_task("ann", task)  # It waits, then gives the commit up.
                self.assertEqual(self.outcomes(), ["outcome_unknown"])
            finally:
                resume.set()
            self.assertNotEqual(running.result(5), {"committed": True})
        self.assertEqual(sorted(self.outcomes()), ["committed", "outcome_unknown", "quarantined"])
        self.assertEqual(self.refund(self.grant(REFUND, effect="refund-1")), "effect_committed")
        with self.assertRaises(PermissionError):
            self.agent.invoke(self.a, dict(resource="order-1", request_key="again"), "request")
        self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 0))

    def test_an_effect_name_belongs_to_a_write_and_its_request(self):
        for definition, name in ((ORDER, "refund-1"), (REFUND, "Refund 1"), (REFUND, "")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.grant(definition, effect=name)
        handle = self.grant(REFUND, request_key="one", effect="refund-1")
        self.assertEqual(self.grant(REFUND, request_key="one", effect="refund-1"), handle)
        for other in ("refund-2", None):
            with self.subTest(other=other), self.assertRaises(ValueError):
                self.grant(REFUND, request_key="one", effect=other)

    def test_the_records_of_a_chain_join(self):
        self.auth.adapters = TWO_ROUTES
        one, two = self.auth.task("ann"), self.auth.task("ann")
        grants = {"read": self.grant(ORDER, task=one),
                  "refund": self.grant(REFUND, task=one, adapter=ROUTE_A, effect="refund-1"),
                  "other": self.grant(REFUND, "order-2", task=two, adapter=ROUTE_B, effect="refund-1")}
        self.read(grants["read"])
        lost = self.lose_a_refund(grants["refund"])
        self.ask("mode")
        self.refund(grants["other"], self.b, "order-2")
        self.refund(self.grant(REFUND, adapter=ROUTE_A, effect="refund-1"))
        self.settle()
        read, refund, other, *_ = (event for event in self.auth.events if event["phase"] == "approve")
        self.assertEqual(read["task"], refund["task"])
        self.assertNotEqual(refund["task"], other["task"])
        self.assertEqual([(event["phase"], event["reason"]) for event in self.auth.events if event["request_id"] == lost],
                         [("invoke", "approved"), ("release", "approved"), ("commit", "outcome_unknown"),
                          ("commit", "committed")])
        newer = Capability("refund", 2, ("status",)).digest
        for approved, route, definition, effect in ((read, ORDERS, ORDER, None), (refund, ROUTE_A, REFUND, "refund-1"),
                                                    (other, ROUTE_B, REFUND, "refund-1")):
            chain = [event for event in self.auth.events if event["assignment"] == approved["assignment"]]
            self.assertGreaterEqual(len(chain), 3)
            for event in chain:
                self.assertEqual((event["task"], event["worker"], event["capability"], event.get("effect")),
                                 (approved["task"], "agent", definition.digest, effect))
                self.assertNotEqual(event["capability"], newer)
                # The approval names the bound route, and each decision the route that asked.
                if event["phase"] in ("approve", "invoke", "release"):
                    self.assertEqual(event["adapter"], route)
        text = json.dumps(self.auth.events)
        for private in (*grants.values(), "amount-10", "private-provider-detail", "private-region", "paid"):
            self.assertNotIn(private, text)
