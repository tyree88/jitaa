"""Rehearse a controlled cutover and rollback between the Python engine and the Rust candidate (#142).

Each direction retires the active authority, then starts the other engine on the same synthetic provider and store.
Real client processes carry every request. The name keeps this file out of the default discovery, because it needs
the Rust extension. From the repository root:

    python -B -m unittest discover -s tests -p cutover_rehearsal.py -v

See docs/rust-m10-cutover.md for the procedure and the recorded runs."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from inspect import isbuiltin
from threading import Event
from unittest.mock import patch

import _ephemeral_authorization
from authorization import TERMINAL, Authority, MetadataTool, Unconfirmed
from examples.delegation import review
from scenario import LocalWorker, Scenario
from workers import Host

# BUILD_PLAN M7: provider reads, releases and findings when it is cancelled before, during, after or never.
M7 = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 1, 1)]


class Side:
    """One engine as a trusted host runs it: its authority, its client processes and its protected tool."""

    def __init__(self, engine, lab, permissions):
        self.engine = engine
        self.authority = Authority(permissions, lab.clock, engine=engine)
        native = getattr(self.authority, "_host", None)
        if (engine == "rust") != (native is not None and isbuiltin(native.authorize)):
            raise RuntimeError("wrong engine")  # Not an `assert`: `python -O` would skip it.
        # The compiled host also decides which worker a channel proves.
        self.host = Host(lambda alias: LocalWorker(), bindings=native and _ephemeral_authorization.Workers())
        self.clients = {alias: self.host.start(alias) for alias in lab.workers}
        self.tool = MetadataTool(self.authority, self.host.verify, lab.metadata, store=lab)


def m7(engine):
    """The four M7 cases on one engine: what the provider, the specialist and the reviewer each saw."""
    rows = []
    # The example chooses no engine until #131, so the rehearsal chooses it here. Nothing else is replaced.
    with patch.object(review, "Authority", partial(Authority, engine=engine)):
        commissioner = review.Commissioner(lambda: 0)
        for case, cancel in enumerate(("before", "provider", "_assess", None)):
            calls = []

            def lookup(resource, request_id):
                calls.append(request_id)
                return {"region": "east"}

            decided = commissioner.decide("owner", f"case-{case}", review.Proposal("alpha"), allow=True)
            if (engine == "rust") != hasattr(decided.authority, "_host"):
                raise RuntimeError("wrong engine")
            with decided.start("owner", lookup) as run:
                if cancel == "before":
                    decided.cancel("owner")
                elif cancel:
                    target = run.tool if cancel == "provider" else run
                    step = getattr(target, cancel)

                    def then_cancel(*args, step=step, decided=decided):
                        value = step(*args)
                        decided.cancel("owner")
                        return value

                    setattr(target, cancel, then_cancel)
                try:
                    run.deliver("reviewer")
                    findings = 1
                except PermissionError:
                    findings = 0
            rows.append((len(calls), len(decided.releases()), findings))
    return rows


class CutoverCases:
    old = new = None

    def setUp(self):
        self.lab = Scenario()
        self.owner = self.lab.owner
        self.a, self.b = self.lab.workers
        self.permissions = {(self.owner, alias, "alpha") for alias in self.lab.workers}
        self.sides, self.handles = [], []
        self.live = self.start(self.old)

    def start(self, engine):
        side = Side(engine, self.lab, self.permissions)
        self.addCleanup(side.host.close)
        self.sides.append(side)
        return side

    def cutover(self):
        """The whole switch. An unconfirmed retirement raises in the first line, so no second authority starts."""
        self.live.authority.retire()
        self.live.host.close()  # Its clients go with it. The next engine binds new ones.
        self.live = self.start(self.new)
        return self.live

    def record(self, observed):
        """One redacted line for the run record: phases, reasons and counts, and no handle or request ID."""
        print(json.dumps({"direction": f"{self.old} -> {self.new}", **observed}), flush=True)

    def approve(self, side, worker, key, action="metadata.read"):
        handle = side.authority.approve(self.owner, worker=worker, recipient=worker, resource="alpha", action=action,
                                        duration=60, request_key=key)
        self.handles.append(handle)
        return handle

    def call(self, side, worker, handle, value=None):
        """One request through the worker's client process. Returns what the client got back, or None for a denial."""
        message = dict(handle=handle, resource="alpha", **({"value": value} if value else {"action": "metadata.read"}))
        try:
            return side.clients[worker].invoke(side.tool, message, method="write" if value else "invoke")
        except PermissionError:
            return None

    def reads(self, call):
        """What one call returned, and how many provider reads it caused."""
        before = len(self.lab.calls)
        return call(), len(self.lab.calls) - before

    def held(self, target, name, *, before=False):
        """Hold the next call of this provider or store step until the returned event is set."""
        entered, resume, step = Event(), Event(), getattr(target, name)
        self.addCleanup(resume.set)

        def paused(*args):
            value = None if before else step(*args)
            entered.set()
            self.assertTrue(resume.wait(10))
            return step(*args) if before else value

        self.enterContext(patch.object(target, name, paused))
        return entered, resume

    def correlated(self, old, new):
        """Every admitted call has its outcome with the engine that admitted it. No request has two engines, and the
        old engine allows nothing once it is retired. Returns each log as (phase, reason)."""
        logs = [side.authority.events for side in (old, new)]
        admitted = [[e["request_id"] for e in log if (e["phase"], e["decision"]) == ("invoke", "allow")]
                    for log in logs]
        self.assertFalse({e["request_id"] for e in logs[0]} & {e["request_id"] for e in logs[1]})
        for log, requests in zip(logs, admitted):
            for request_id in requests:
                outcome = [e["phase"] for e in log if e["request_id"] == request_id][1:]
                self.assertTrue(outcome and set(outcome) <= {"release", "failed", "commit"}, outcome)
        # Every provider read and store step belongs to one admitted call, and the old engine's all come first.
        for steps in ([request_id for _, request_id in self.lab.calls], [step[2] for step in self.lab.writes]):
            engines = [[request_id in requests for requests in admitted].index(True) for request_id in steps]
            self.assertEqual(engines, sorted(engines))
        retired = [e["phase"] for e in logs[0]].index("retire")
        after = [e for e in logs[0][retired + 1:] if e["decision"] == "allow" and e["phase"] not in TERMINAL]
        self.assertEqual((after, [e for e in logs[1] if e["time"] < logs[0][retired]["time"]]), ([], []))
        text = json.dumps(logs)
        self.assertFalse([handle for handle in self.handles if handle in text], "a record holds a handle")
        return [[(e["phase"], e["reason"]) for e in log] for log in logs]

    def test_a_held_read_and_a_held_commit_stay_with_the_engine_that_admitted_them(self):
        old, self.lab.now = self.live, 1
        reader, writer = self.approve(old, self.a, "read"), self.approve(old, self.b, "write", "metadata.write")
        first = self.reads(lambda: self.call(old, self.a, reader))
        in_read, release_read = self.held(old.tool, "provider")
        in_commit, release_commit = self.held(self.lab, "commit", before=True)
        with ThreadPoolExecutor(2) as pool:
            read = pool.submit(self.call, old, self.a, reader)
            write = pool.submit(self.call, old, self.b, writer, "held")
            try:
                self.assertTrue(in_read.wait(10) and in_commit.wait(10))
                read_id, write_id, self.lab.now = self.lab.calls[-1][1], self.lab.writes[-1][2], 2
                # The retirement is uncertain, so the switch stops. The old engine admits nothing meanwhile.
                with self.assertRaisesRegex(Unconfirmed, "a write may still land"):
                    self.cutover()
                unsettled = old.authority.unsettled()
                self.assertEqual((sorted(unsettled["invoked"]), unsettled["committing"]),
                                 (sorted([read_id, write_id]), [write_id]))
                self.assertEqual((self.lab.statuses["alpha"], len(self.sides)), ("ready", 1))
                release_commit.set()
                self.assertIsNone(write.result(timeout=10))  # It landed after the end, so its receipt is withheld.
                with self.assertRaisesRegex(Unconfirmed, "a call is still in flight"):
                    self.cutover()
                self.assertEqual((self.lab.statuses["alpha"], len(self.sides), self.live), ("held", 1, old))
            finally:
                release_commit.set()
                release_read.set()
            self.assertIsNone(read.result(timeout=10))
        self.lab.now = 3
        new = self.cutover()
        self.assertEqual((new.engine, len(self.sides)), (self.new, 2))
        # No old handle revives, and none reaches the provider or the store. Fresh approvals work.
        stale = self.reads(lambda: self.call(new, self.a, reader))
        steps = len(self.lab.writes)
        self.assertIsNone(self.call(new, self.b, writer, "stale"))
        self.assertEqual(len(self.lab.writes), steps)
        fresh = self.reads(lambda: self.call(new, self.a, self.approve(new, self.a, "read-2")))
        peer = self.reads(lambda: self.call(new, self.b, self.approve(new, self.b, "peer")))
        receipt = self.call(new, self.b, self.approve(new, self.b, "write-2", "metadata.write"), "next")
        self.assertEqual((receipt, self.lab.statuses["alpha"]), ({"committed": True}, "next"))
        # M3: one read before the end, none for a handle that ended, one each for a fresh approval and a peer.
        east = {"region": "east"}
        self.assertEqual([first, stale, fresh, peer], [(east, 1), (None, 0), (east, 1), (east, 1)])
        was, now = self.correlated(old, new)
        told = lambda side, request_id: [(e["phase"], e["reason"]) for e in side.authority.events
                                         if e["request_id"] == request_id]
        # The held read: one provider call and no release. The held commit: it landed, and its receipt was withheld.
        self.assertEqual(told(old, read_id), [("invoke", "approved"), ("release", "revoked")])
        self.assertEqual(told(old, write_id), [("invoke", "approved"), ("release", "approved"),
                                               ("failed", "retry_permitted"), ("commit", "quarantined")])
        self.assertEqual(now[:2], [("invoke", "unknown_assignment")] * 2)
        self.record({"provider reads": [first[1], stale[1], fresh[1], peer[1]],
                     "store": [step for step, _, _ in self.lab.writes], self.old: was, self.new: now})

    def test_a_commit_that_an_earlier_closure_stopped_waiting_for_stops_the_switch_until_its_store_reports(self):
        # Review of PR 242: the closure forgot the slow commit, the retirement was confirmed, the next engine wrote
        # "new", and the old commit then landed "old" over it.
        old, self.lab.now = self.live, 1
        writer = self.approve(old, self.b, "write", "metadata.write")
        in_commit, release_commit = self.held(self.lab, "commit", before=True)
        with patch("authorization.COMMIT_WAIT", 0.3), ThreadPoolExecutor(1) as pool:
            write = pool.submit(self.call, old, self.b, writer, "old")
            try:
                self.assertTrue(in_commit.wait(10))
                write_id, self.lab.now = self.lab.writes[-1][2], 2
                # The owner's closure stops waiting for the commit and is acknowledged. The retirement is not.
                self.assertEqual(old.authority.close(self.owner, writer, "cancelled"), "cancelled")
                for _ in range(2):
                    with self.assertRaisesRegex(Unconfirmed, "a write may still land"):
                        self.cutover()
                self.assertEqual((old.authority.unsettled()["late"], self.lab.statuses["alpha"], len(self.sides)),
                                 ([write_id], "ready", 1))
            finally:
                release_commit.set()
            self.assertIsNone(write.result(timeout=10))  # It landed after the end, so its receipt is withheld.
        self.lab.now = 3
        new = self.cutover()
        receipt = self.call(new, self.b, self.approve(new, self.b, "write-2", "metadata.write"), "new")
        # One writer at a time: the old commit landed before the next engine started, so the new value stays.
        self.assertEqual((receipt, self.lab.statuses["alpha"], [step for step, _, _ in self.lab.writes]),
                         ({"committed": True}, "new", ["prepare", "commit"] * 2))
        was, now = self.correlated(old, new)
        self.assertEqual(was[1:], [("invoke", "approved"), ("release", "approved"), ("failed", "retry_permitted"),
                                   ("cancelled", "approved"), ("retire", "approved"), ("commit", "quarantined")])
        self.record({"store": [step for step, _, _ in self.lab.writes], "value": self.lab.statuses["alpha"],
                     self.old: was, self.new: now})

    def test_a_restriction_in_force_is_applied_again_before_the_next_engine_approves(self):
        # Second review of PR 242: the next authority is new and knows no restriction or suspension of the retired
        # one. The switch does not carry them over, so step 5 of the page applies each again before any approval.
        stewards = {"owner": "alpha-owner", "organization": "organization"}
        policy = {(actor, level, "alpha") for level, actor in stewards.items()}
        old, self.lab.now = self.live, 1
        old.authority.stewards = policy
        first = self.reads(lambda: self.call(old, self.a, self.approve(old, self.a, "read")))
        old.authority.suspend("alpha-owner", "owner", "alpha")
        old.authority.restrict("organization", "organization", "alpha")
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
            self.approve(old, self.a, "read-2")
        self.lab.now = 2
        new = self.cutover()
        in_force = sorted(old.authority.unsettled()["restrictions"])
        self.assertEqual((in_force, new.authority.unsettled()["restrictions"]),
                         (["organization/alpha", "owner/alpha"], []))
        new.authority.stewards = policy
        for level, resource in (restriction.split("/", 1) for restriction in in_force):
            new.authority.restrict(stewards[level], level, resource)
        for lifted in ("organization", "owner"):  # Denied as before the switch, until every one is lifted here.
            with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
                self.approve(new, self.a, f"read-{lifted}")
            new.authority.lift(stewards[lifted], lifted, "alpha")
        fresh = self.reads(lambda: self.call(new, self.a, self.approve(new, self.a, "read-3")))
        self.assertEqual([first, fresh], [({"region": "east"}, 1)] * 2)
        was, now = self.correlated(old, new)
        self.assertEqual(now[:2], [("restrict", "approved")] * 2)
        self.record({"restrictions": in_force, self.old: was, self.new: now})

    def test_an_interrupted_request_in_flight_during_the_switch_stays_with_the_engine_that_admitted_it(self):
        class Interrupted(BaseException):
            pass

        old, self.lab.now = self.live, 1
        handle = self.approve(old, self.a, "read")
        entered, interrupt = Event(), Event()
        self.addCleanup(interrupt.set)

        def interrupted(resource, request_id):
            self.lab.metadata(resource, request_id)
            entered.set()
            self.assertTrue(interrupt.wait(10))
            raise Interrupted

        old.tool.provider = interrupted
        with ThreadPoolExecutor(1) as pool:
            read = pool.submit(self.call, old, self.a, handle)
            self.assertTrue(entered.wait(10))
            self.lab.now = 2
            with self.assertRaisesRegex(Unconfirmed, "a call is still in flight"):
                self.cutover()
            interrupt.set()
            with self.assertRaises(Interrupted):  # The interrupt reaches the host. The client got a denial.
                read.result(timeout=10)
        self.assertIsNone(self.call(old, self.a, handle))  # The channel is in step, and the retired engine denies.
        new = self.cutover()
        fresh = self.reads(lambda: self.call(new, self.a, self.approve(new, self.a, "read-2")))
        self.assertEqual((fresh, len(self.lab.calls)), (({"region": "east"}, 1), 2))
        was, now = self.correlated(old, new)
        self.assertEqual(was[1:], [("invoke", "approved"), ("retire", "approved"), ("revoked", "approved"),
                                   ("failed", "retry_permitted"), ("invoke", "revoked")])
        self.record({"interrupt": True, self.old: was, self.new: now})

    def test_the_m7_outcomes_hold_on_the_engine_that_takes_over(self):
        self.assertEqual(self.cutover().engine, self.new)
        rows = m7(self.new)
        self.assertEqual(rows, M7)
        self.record({"m7 reads, releases, findings": rows})


class PythonToRust(CutoverCases, unittest.TestCase):
    old, new = "python", "rust"


class RustToPython(CutoverCases, unittest.TestCase):
    old, new = "rust", "python"


if __name__ == "__main__":
    unittest.main()
