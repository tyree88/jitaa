"""Rehearse a controlled cutover and rollback between the Python engine and the Rust candidate (#142).

Each direction retires the active authority, then starts the other engine on the same synthetic provider and store.
Real client processes carry every request. The name keeps this file out of the default discovery, because it needs
the Rust extension. From the repository root:

    python -B -m unittest discover -s tests -p cutover_rehearsal.py -v

installed_switch.py runs one case of this file between two installed builds. See dev-docs/rust-m10-cutover.md for the
procedure and the recorded runs."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from inspect import isbuiltin
from threading import Event
from unittest.mock import patch

import _ephemeral_authorization
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import TERMINAL, Authority, Conversations, Declassifier, MetadataTool, Unconfirmed
from examples.delegation import review, rust_review
from scenario import LocalWorker, Scenario
from workers import Host

# BUILD_PLAN M7: provider reads, releases and findings when it is cancelled before, during, after or never.
M7 = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 1, 1)]
CANCELLED = [(where, lambda decided: decided.cancel("owner")) for where in ("before", "provider", "_assess", None)]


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
        self.tool = MetadataTool(self.authority, self.host.verify, lambda *read: lab.metadata(*read), store=lab)


def m7(engine, ends):
    """One commissioned run for each entry of `ends`: the step at which the run is ended, and how. Returns what the
    provider, the specialist and the reviewer each saw."""
    rows = []
    # The delegation example has a trusted host for each engine since #131. With Rust, one compiled host has every run.
    commissioner = (rust_review.RustCommissioner if engine == "rust" else review.Commissioner)(lambda: 0)
    for case, (where, end) in enumerate(ends):
        calls = []

        def lookup(resource, request_id):
            calls.append(request_id)
            return {"region": "east"}

        decided = commissioner.decide("owner", f"case-{case}", review.Proposal("alpha"), allow=True)
        if (engine == "rust") != hasattr(decided.authority, "_host"):
            raise RuntimeError("wrong engine")
        with decided.start("owner", lookup) as run:
            if where == "before":
                end(decided)
            elif where:
                target = run.tool if where == "provider" else run
                step = getattr(target, where)

                def then_end(*args, step=step, decided=decided):
                    value = step(*args)
                    end(decided)
                    return value

                setattr(target, where, then_end)
            try:
                run.deliver("reviewer")
                findings = 1
            except PermissionError:
                findings = 0
        rows.append((len(calls), len(decided.releases()), findings))
    return rows


class Switch:
    """The switch and its main case. tests/installed_switch.py runs both again between two installed builds."""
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
        in_read, release_read = self.held(self.lab, "metadata")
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


class CutoverCases(Switch):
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

    def test_a_restriction_that_an_interrupt_stopped_is_repeated_before_the_switch(self):
        self.repeated_after_an_interrupt("restrict", ("organization", "organization", "alpha"))

    def test_a_suspension_that_an_interrupt_stopped_is_repeated_before_the_switch(self):
        self.repeated_after_an_interrupt("suspend", ("alpha-owner", "owner", "alpha"))

    def repeated_after_an_interrupt(self, ending, steward):
        # Third review of PR 242: Ctrl-C reaches the host while a restriction or suspension gives a slow commit up.
        # The Rust host has applied it by then. The Python engine has not, and lists none for step 5. So the page
        # repeats the call before it retires.
        listed = [f"{steward[1]}/alpha"]
        old, self.lab.now = self.live, 1
        old.authority.stewards = {steward}
        writer = self.approve(old, self.b, "write", "metadata.write")
        in_commit, release_commit = self.held(self.lab, "commit", before=True)
        interrupts = [KeyboardInterrupt]

        def clock():
            if interrupts:
                raise interrupts.pop()
            return self.lab.now

        with patch("authorization.COMMIT_WAIT", 0.3), ThreadPoolExecutor(1) as pool:
            write = pool.submit(self.call, old, self.b, writer, "old")
            try:
                self.assertTrue(in_commit.wait(10))
                self.lab.now = 2
                old.authority.clock = clock
                try:
                    with self.assertRaises(KeyboardInterrupt):
                        getattr(old.authority, ending)(*steward)
                finally:
                    interrupts.clear()
                applied = old.authority.unsettled()["restrictions"]
                self.assertEqual(applied, [] if self.old == "python" else listed)
                getattr(old.authority, ending)(*steward)  # The step: repeat the call that the interrupt reached.
                with self.assertRaisesRegex(Unconfirmed, "a write may still land"):
                    self.cutover()
            finally:
                release_commit.set()
            self.assertIsNone(write.result(timeout=10))
        self.lab.now = 3
        new = self.cutover()
        in_force = old.authority.unsettled()["restrictions"]
        new.authority.stewards = {steward}
        for level, resource in (restriction.split("/", 1) for restriction in in_force):
            new.authority.restrict(steward[0], level, resource)
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
            self.approve(new, self.a, "read")
        new.authority.lift(*steward)
        fresh = self.reads(lambda: self.call(new, self.a, self.approve(new, self.a, "read-2")))
        self.assertEqual((fresh, in_force), (({"region": "east"}, 1), listed))
        was, now = self.correlated(old, new)
        self.record({"interrupted": ending, "listed after the interrupt": applied,
                     "listed after the repeat": in_force, self.old: was, self.new: now})

    def test_a_preapproval_that_issued_its_assignment_issues_no_other_on_the_next_engine(self):
        # One preapproval issues one assignment. The next authority is new and would issue one more, so step 5 leaves
        # out each preapproval that the retired log has a `request` approval for.
        policy = {(alias, "alpha"): (self.owner, 60, 1) for alias in self.lab.workers}
        old, self.lab.now = self.live, 1
        old.authority.preapproved = policy

        def ask(side, worker, key):
            handle = side.clients[worker].invoke(side.tool, {"resource": "alpha", "request_key": key}, "request")
            self.handles.append(handle["handle"])
            return handle["handle"]

        handle = ask(old, self.a, "first")
        first = self.reads(lambda: self.call(old, self.a, handle))
        self.assertEqual(old.authority.close(self.owner, handle, "cancelled"), "cancelled")
        with self.assertRaises(PermissionError):
            ask(old, self.a, "second")  # Its owner ended the one assignment. The worker gets no other by itself.
        refused = old.authority.events[-1]["reason"]
        self.lab.now = 2
        new = self.cutover()
        spent = {(e["principal"], e["requested_resource"]) for e in old.authority.events
                 if (e["phase"], e["reason"]) == ("request", "approved")}
        new.authority.preapproved = {pair: terms for pair, terms in policy.items() if pair not in spent}
        with self.assertRaises(PermissionError):
            ask(new, self.a, "third")
        peer = self.reads(lambda: self.call(new, self.b, ask(new, self.b, "peer")))
        self.assertEqual((first, peer, spent, refused), (({"region": "east"}, 1),) * 2 + ({(self.a, "alpha")},
                                                                                        "already_issued"))
        was, now = self.correlated(old, new)
        self.assertEqual(now[0], ("request", "not_preapproved"))
        self.record({"preapprovals left out": len(spent), self.old: was, self.new: now})

    def test_a_read_that_was_spent_from_a_pool_stays_spent_on_the_next_engine(self):
        # A read pool counts what the authority's own assignments spent. The next authority is new and has spent
        # nothing, so step 5 gives it what is left: the pool less the allowed invocations on the retired log.
        pool, old, self.lab.now = 2, self.live, 1
        old.authority.organization_reads = pool

        def approve(side, key):
            handle = side.authority.approve(self.owner, worker=self.a, recipient=self.a, resource="alpha",
                                            action="metadata.read", duration=60, request_key=key, reads=1)
            self.handles.append(handle)
            return handle

        first = self.reads(lambda: self.call(old, self.a, approve(old, "first")))
        self.lab.now = 2
        new = self.cutover()
        spent = sum((e["phase"], e["reason"]) == ("invoke", "approved") for e in old.authority.events)
        new.authority.organization_reads = pool - spent
        second = self.reads(lambda: self.call(new, self.a, approve(new, "second")))
        with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
            approve(new, "third")  # The pool had two reads, and the two engines have spent them.
        self.assertEqual((first, second, spent), (({"region": "east"}, 1),) * 2 + (1,))
        was, now = self.correlated(old, new)
        self.record({"reads left for the next engine": pool - spent, self.old: was, self.new: now})

    def test_an_open_conversation_ends_with_the_engine_that_permitted_it(self):
        # The mediator of messages is its own object with its own engine. A switch of the authority ends none of its
        # conversations, so their owner revokes each one first, and the record then says what went undelivered.
        policy = {(self.owner, self.a, self.b)}

        def mediator(side):
            talk = Conversations(policy, self.lab.clock, side.host.verify, engine=side.engine)
            if (side.engine == "rust") != hasattr(talk, "_native"):
                raise RuntimeError("wrong engine")
            return talk

        def send(side, talk, worker, method, **message):
            try:
                return side.clients[worker].invoke(talk, message, method)
            except PermissionError:
                return None

        old, self.lab.now = self.live, 1
        before = mediator(old)
        open_one = before.permit(self.owner, self.a, self.b, "handover", 60, 2, 2)
        question = dict(conversation=open_one, text="Is alpha in the east region?")
        self.assertEqual(send(old, before, self.a, "ask", **question), {"sent": True})
        # Retiring the authority ends no conversation: the mediator still takes a message. Its owner ends it.
        self.assertIsNone(old.authority.retire())
        self.assertEqual(send(old, before, self.a, "ask", **question), {"sent": True})
        before.revoke(self.owner, open_one)
        withheld, channel = before.events[-1]["withheld"], old.clients[self.a].channel
        self.lab.now = 2
        new = self.cutover()
        # A message that still arrives on a channel of the closed registry proves no worker to the old mediator.
        with self.assertRaises(PermissionError):
            before.ask(channel, question)
        late = before.events[-1]["reason"]
        after = mediator(new)
        self.assertIsNone(send(new, after, self.a, "ask", **question))
        unknown = after.events[-1]["reason"]
        self.assertEqual(send(new, after, self.b, "receive"), {"messages": []})
        again = after.permit(self.owner, self.a, self.b, "handover", 60, 1, 1)
        self.assertEqual(send(new, after, self.a, "ask", conversation=again, text="Is alpha in the east region?"),
                         {"sent": True})
        delivered = send(new, after, self.b, "receive")["messages"]
        self.assertEqual((withheld, late, unknown, [message["kind"] for message in delivered]),
                         (2, "unverified", "unknown_conversation", ["question"]))
        told = lambda talk: [(e["phase"], e["reason"]) for e in talk.events]
        self.assertNotIn(question["text"], json.dumps([before.events, after.events]))
        self.record({"withheld by the revocation": withheld, self.old: told(before), self.new: told(after)})

    def test_a_protected_source_that_was_answered_about_is_left_out_of_the_next_gate(self):
        # The disclosure gate is its own object too. It counts what each audience already knows about a protected
        # source, and the next gate is new and counts nothing. So step 5 gives the next gate no policy for a protected
        # source that the retired log has a delivered answer about.
        asks, answers = self.a, self.b
        policy = {(asks, answers, "order-1001", "stock-alpha", "at-least", 3),
                  (asks, answers, "order-2002", "stock-alpha", "at-least", 4),
                  (asks, answers, "order-3003", "stock-beta", "at-least", 1)}
        protected = {"stock-alpha": (0, 9)}

        def gate(side, entries):
            built = Declassifier(entries, self.lab.clock, side.host.verify, protected=protected, engine=side.engine)
            if (side.engine == "rust") != (built._native is not None):
                raise RuntimeError("wrong engine")
            return built

        def propose(side, built, evidence, purpose):
            message = dict(evidence=evidence, transform="at-least", recipient=answers, purpose=purpose, output="true")
            try:
                return side.clients[asks].invoke(built, message, "propose")["decision"]
            except PermissionError:
                return built.events[-1]["reason"]

        def collect(side, built, decision):
            try:
                return side.clients[answers].invoke(built, {"decision": decision}, "collect")["output"]
            except PermissionError:
                return built.events[-1]["reason"]

        old, self.lab.now = self.live, 1
        before = gate(old, policy)
        count, other = (before.record(source, 5, asks) for source in ("stock-alpha", "stock-beta"))
        first = propose(old, before, count, "order-1001")
        self.assertIsNone(old.authority.retire())  # It ends nothing of the gate: the recipient still collects.
        self.assertIs(collect(old, before, first), True)
        # With that answer, either answer to the second question could give the count away. The gate refuses it.
        self.assertEqual(propose(old, before, count, "order-2002"), "inference_limit")
        waiting, channel = propose(old, before, other, "order-3003"), old.clients[answers].channel
        self.lab.now = 2
        new = self.cutover()
        with self.assertRaises(PermissionError):
            before.collect(channel, {"decision": waiting})
        late = before.events[-1]["reason"]
        # The step: the sources that the retired log has a delivered answer about, from a decision or a kept finding.
        approved = lambda phase: [e for e in before.events if (e["phase"], e["reason"]) == (phase, "approved")]
        decided = {e["decision"]: e["source"] for e in approved("propose")}
        answered = {decided[e["decision"]] for e in approved("collect")} | {e["source"] for e in approved("recall")}
        after = gate(new, {entry for entry in policy if not (entry[3] in protected and entry[3] in answered)})
        self.assertEqual(collect(new, after, waiting), "unknown_decision")  # A decision that waited is not delivered.
        self.assertEqual(propose(new, after, count, "order-3003"), "unknown_evidence")
        count, other = (after.record(source, 5, asks) for source in ("stock-alpha", "stock-beta"))
        self.assertEqual(propose(new, after, count, "order-2002"), "not_permitted")
        self.assertIs(collect(new, after, propose(new, after, other, "order-3003")), True)
        self.assertEqual((late, answered), ("unverified", {"stock-alpha"}))
        told = lambda built: [(e["phase"], e["reason"]) for e in built.events]
        self.record({"sources left out": sorted(answered), self.old: told(before), self.new: told(after)})

    def test_a_limit_that_is_not_rusts_own_stops_the_switch_until_it_is_back(self):
        # PR 248: a Rust authority asks at each call whether its limits are still the ones that Rust has, and
        # refuses every call while they are not. So a Rust authority cannot be retired then, and none can be built.
        refusal, old, self.lab.now = "^This authority has no Rust engine$", self.live, 1
        handle = self.approve(old, self.a, "read")
        first = self.reads(lambda: self.call(old, self.a, handle))
        self.lab.now = 2
        with patch.object(Authority, "QUESTION_LIMIT", 100):
            with self.assertRaisesRegex(ValueError, refusal):
                self.cutover()
            self.assertEqual(len(self.sides), 1)  # No second authority was built.
            if self.old == "rust":  # Step 2 was refused. It ended nothing, and nothing can be read from it.
                with self.assertRaisesRegex(ValueError, refusal):
                    old.authority.unsettled()
                written = len(old.authority.events)
            else:  # Step 4 was refused. The Python authority is retired, so no engine is live.
                self.assertEqual(set(map(len, old.authority.unsettled().values())), {0})
                with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
                    self.approve(old, self.a, "read-2")
        if self.old == "rust":  # With the shipped value back it works as before, and it wrote nothing meanwhile.
            self.assertEqual((self.reads(lambda: self.call(old, self.a, handle)), len(old.authority.events) - written),
                             (({"region": "east"}, 1), 2))
        new = self.cutover()  # The same steps again.
        stale = self.reads(lambda: self.call(new, self.a, handle))
        fresh = self.reads(lambda: self.call(new, self.a, self.approve(new, self.a, "read-3")))
        self.assertEqual((first, stale, fresh), (({"region": "east"}, 1), (None, 0), ({"region": "east"}, 1)))
        was, now = self.correlated(old, new)
        self.record({"refused": "step 2" if self.old == "rust" else "step 4", self.old: was, self.new: now})

    def test_the_m7_outcomes_hold_on_the_engine_that_takes_over(self):
        # A commissioned run of the retiring engine, retired before its read and with its finding waiting for
        # publication. Each retirement confirms, because no call is in flight. Nothing is read or published after it.
        waiting = [row for where in ("before", "_assess")
                   for row in m7(self.old, [(where, lambda decided: decided.authority.retire())])]
        self.assertEqual(waiting, [(0, 0, 0), (1, 1, 0)])
        self.assertEqual(self.cutover().engine, self.new)
        rows = m7(self.new, CANCELLED)
        self.assertEqual(rows, M7)
        self.record({"retired before the read and before publication": waiting, "m7 reads, releases, findings": rows})


class PythonToRust(CutoverCases, unittest.TestCase):
    old, new = "python", "rust"


class RustToPython(CutoverCases, unittest.TestCase):
    old, new = "rust", "python"


if __name__ == "__main__":
    unittest.main()
