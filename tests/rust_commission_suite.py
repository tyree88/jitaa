"""Commissioned specialists and their findings, decided by the compiled host alone. rust_binding_suite.py loads these cases."""

import contextlib
import random
import unittest
from inspect import isfunction
from types import SimpleNamespace
from unittest.mock import patch

import _ephemeral_authorization
import test_delegation
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Authority
from examples.delegation import rust_review
from examples.delegation.review import Commissioner, Execution, Finding, Proposal, Review, commissioner
from examples.delegation.rust_review import RustCommissioner, RustExecution, RustReview
from scenario import Scenario

ROLE = "region-check"
LISTED = ("discovery", ROLE, "alpha", "reviewer", "metadata.read")  # The proposal that policy lets an owner approve.


class Channel:
    """One private channel. Only its identity counts."""


class Worker:
    """Stands for a started process, so thousands of starts can be compared. Real ones run in test_delegation.py."""

    instance_id = 1

    def __init__(self, channel, lives, reply):
        self.channel, self.lives, self.reply = channel, lives, reply

    def proves(self, channel):
        return channel is self.channel and self.lives

    def exchange(self, value, *, limit):
        return self.reply

    def close(self):
        self.lives = False


class RustCommissionTests(unittest.TestCase):
    """#131: approval, launch and binding. No Python check stands behind these answers."""

    TIMES = (0,) * 9 + (1, 5, 9, 10, 11, float("nan"), None)
    # Python refuses these without a record. Rust records every one.
    ONLY_RUST = {"declined", "not_owner", "already_launched", "channel_reused"}

    def clock(self):
        if self.now is None:
            raise OSError
        return self.now

    def pair(self):
        records = []
        rust = _ephemeral_authorization.Host({("owner", ROLE, name) for name in ("alpha", "beta")}, records.append, self.clock)
        rust.route({ROLE: ("discovery", "reviewer")})
        return Commissioner(self.clock), rust, records

    def start(self, rust, run, actor, mode, name):
        """The calls a trusted host makes to start one run, with the same faults as the Python one gets."""
        handle = run.handle
        self.allowed(rust.launch(actor, handle))
        try:
            self.interfere(mode, lambda: rust.close("owner", handle, "cancelled", 0))
            self.allowed(rust.claim(handle, name))
            if mode == "failed":
                raise PermissionError
            self.allowed(rust.bind(handle, None if mode == "exited" else run.worker))
        except BaseException:
            rust.close("owner", handle, "cancelled", 0)
            raise

    def interfere(self, mode, cancel):
        if mode == "cancel":
            cancel()
        elif mode == "expire":
            self.now = 10
        elif mode == "clock":
            self.now = None

    @staticmethod
    def allowed(reason):
        if reason not in ("approved", "active"):  # A resumption answers with the state.
            raise PermissionError

    def step(self, pick, python, rust, runs, channels, calls):
        """One random call, made to both. Returns what it was and the two answers."""
        now, act = self.now, pick(("decide",) * 5 + ("start",) * 6 + ("read",) * 4 + ("cancelled", "completed", "exit"))
        run = pick(runs) if runs else None
        if act == "decide" or run is None:
            actor = pick(("owner",) * 9 + ("discovery", ROLE, None))
            key, resource, allow, seconds = pick(("k0", "k1", "k2")), pick(("alpha", "alpha", "beta")), pick(
                (True,) * 5 + (False,)), pick((10, 10, 10, 11, 0, 301))
            ours = lambda: python.decide(actor, key, Proposal(resource), allow=allow, seconds=seconds)
            theirs = lambda: rust.commission(actor or "", key, LISTED[:2] + (resource,) + LISTED[3:], allow, seconds)
            both, act = (ours, theirs), "decide"
        elif act == "start":
            actor, mode = pick(("owner",) * 9 + ("discovery",)), pick(
                ("runs",) * 6 + ("cancel", "expire", "failed", "exited", "clock", "reused"))
            channel, name = pick(channels) if channels and mode == "reused" else (Channel(), f"c{len(channels)}")
            channels.append((channel, name))

            def launch(alias):
                self.interfere(mode, lambda: run.review.cancel("owner"))
                return Worker(channel, mode != "exited", "ready" if mode != "failed" else "no")

            context = run.review.start(actor, None, launch)

            def ours():
                context.__enter__()
                run.context = context

            both = ours, lambda: self.start(rust, run, actor, mode, name)
        elif act == "read" and run.context:  # Without a bound worker the Python host never gets this far.
            worker = pick((run.worker,) * 9 + (None,))
            calls.append(f"call-{len(calls)}")
            used, phase, scope = calls[-1], pick(("invoke", "release")), pick((run.resource,) * 9 + ("gamma",))
            alias = worker and run.review.alias
            both = (lambda: run.review.authority.authorize(alias, run.review._handle, "metadata.read", scope, used, phase)
                    and None, lambda: self.allowed(rust.authorize(phase, worker, run.handle, "metadata.read", scope, used, None)))
        elif act == "exit" and run.context:
            context, run.context = run.context, None
            both = lambda: context.__exit__(None, None, None) or None, lambda: rust.close(
                "owner", run.handle, "cancelled", 0) and None
        else:
            act = act if act in ("cancelled", "completed") else "cancelled"
            actor = pick(("owner", "owner", "discovery"))
            both = (lambda: run.review.authority.close(actor, run.review._handle, act),
                    lambda: rust.close(actor, run.handle, act, 0))
        return act, self.answers(now, *both)

    def test_a_bool_is_no_number_of_seconds(self):
        self.now = 0  # With no clock every answer here would be a `ValueError`, also for 10 seconds.
        _, rust, _ = self.pair()
        for seconds in (True, 10.0, "10", None):
            with self.subTest(seconds=seconds), self.assertRaisesRegex(ValueError, "^Invalid request$"):
                rust.commission("owner", "k", LISTED, True, seconds)
        self.assertEqual(len(rust.commission("owner", "k", LISTED, True, 10)), 4)

    def test_seconds_that_are_no_number_tell_a_stranger_nothing(self):
        # Python checks who may approve before it reads the seconds. Rust answers in the same order.
        self.now = 0
        python, rust, records = self.pair()
        for seconds in (True, "ten", 10.5, 2 ** 70):
            for actor, expected in (("discovery", PermissionError), ("owner", ValueError)):
                with self.subTest(seconds=seconds, actor=actor):
                    with self.assertRaises(expected):
                        python.decide(actor, "k", Proposal("alpha"), allow=True, seconds=seconds)
                    with self.assertRaises(expected):
                        rust.commission(actor, "k", LISTED, True, seconds)
        self.assertEqual(records, [])

    def test_the_compiled_host_refuses_a_proposal_that_policy_does_not_list(self):
        # The Python example refuses these in `Commissioner._check`. Here nothing stands before the compiled host.
        self.now = 0
        _, rust, records = self.pair()
        for at, other in enumerate(("worker", "shell", "other", "peer", "metadata.write")):
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "^Invalid request$"):
                rust.commission("owner", "k", LISTED[:at] + (other,) + LISTED[at + 1:], True, 10)
        rust.route({})
        with self.assertRaisesRegex(ValueError, "^Invalid request$"):
            rust.commission("owner", "k", LISTED, True, 10)
        rust.route({ROLE: ("discovery", "reviewer")})
        self.assertEqual(len(rust.commission("owner", "k", LISTED, True, 10)), 4)
        self.assertEqual([(event["phase"], event["reason"]) for event in records], [("approve", "approved")])

    def test_the_rust_example_has_only_these_functions_of_its_own(self):
        # PFL-209: the delegation cases turn the functions of the Python example off, not these: they are the Rust
        # path. Each starts a process, relays a message or asks the host. A new one needs a reviewer.
        own = lambda owner: {name for name, value in vars(owner).items() if not name.startswith("__") or isfunction(value)}
        self.assertEqual({owner.__name__: own(owner) for owner in (RustCommissioner, RustReview, RustExecution)}, {
            "RustCommissioner": {"__init__", "decide", "name"},
            "RustReview": {"__init__", "releases", "_launch", "_host", "_claim", "_bind", "_execution"},
            "RustExecution": {"_invoke", "_supported", "deliver"}})
        # A function of the module, or of a new parent, would decide where those three sets do not look.
        self.assertEqual({name for name in vars(rust_review) if not name.startswith("__")}, {
            "secrets", "time", "copy", "WeakKeyDictionary", "Workers", "Authority", "Commissioner", "Execution",
            "PublicationDenied", "UnsupportedFinding", "Review", "Host", "RustCommissioner", "RustReview",
            "RustExecution"})
        self.assertEqual([owner.__mro__[1:] for owner in (RustCommissioner, RustReview, RustExecution)],
                         [(Commissioner, object), (Review, object), (Execution, object)])
        for owner, kept in PYTHON:  # A kept name that is gone could hide a renamed rule.
            self.assertLessEqual(kept, set(vars(owner)), owner.__name__)

    def told(self, events, alias):
        """Records with this run's random names replaced."""
        return [{key: "alias" if value == alias else value for key, value in event.items()
                 if key not in ("request_id", "assignment")} for event in events]

    def test_the_compiled_host_alone_publishes_like_python(self):
        """#132: a random change between the release and the finding, with the same answers and records."""
        choose, seen, counts = random.Random(132), set(), set()
        steward = ("steward", "owner", "alpha")
        for round_ in range(4000):
            self.now, runs, calls = 0, [], []
            python, rust, records = self.pair()
            rust.govern({steward})
            for key in ("one", "peer"):
                review = python.decide("owner", key, Proposal("alpha"), allow=True, seconds=10)
                review.authority.stewards = {steward}
                worker, handle, reference, _ = rust.commission("owner", key, LISTED, True, 10)
                run = SimpleNamespace(review=review, worker=worker, handle=handle, reference=reference,
                                      resource="alpha", context=None, since=0, held=None, read=None)
                context = review.start("owner", None, lambda alias, c=Channel(): Worker(c, True, "ready"))
                context.__enter__()
                run.context = context
                self.start(rust, run, "owner", "runs", key)
                runs.append(run)

            for step in range(choose.randint(4, 14)):
                self.now = choose.choice((0,) * 12 + (1, 9, 10, float("nan"), None))
                run, act = choose.choice(runs), choose.choice(("read",) * 6 + ("publish",) * 5 + (
                    "suspend", "restrict", "lift", "resume", "settle", "require", "fail", "review", "mandatory",
                    "cancelled", "completed"))
                if act not in ("read", "publish") and self.now not in (0, 1, 9, 10):
                    self.now = 0  # RustHostTests compares the other calls on a broken clock.
                now, authority, own = self.now, run.review.authority, run.review._handle
                everyone = [peer.review.authority for peer in runs]
                both = {
                    # One policy covers every run in Rust. The Python example keeps one authority per run.
                    "suspend": (lambda: [a.suspend(*steward) for a in everyone] and None, lambda: rust.suspend(*steward, 0)),
                    "restrict": (lambda: [a.restrict(*steward) for a in everyone] and None, lambda: rust.restrict(*steward, 0)),
                    "lift": (lambda: [a.lift(*steward) for a in everyone] and None, lambda: rust.lift(*steward)),
                    "resume": (lambda: authority.resume("owner", own), lambda: self.allowed(rust.resume("owner", run.handle))),
                    "review": (lambda: authority.review("owner", own), lambda: rust.review("owner", run.handle)),
                    "settle": (lambda: [a.settle("owner", "alpha") for a in everyone] and None,
                               lambda: rust.settle("owner", "alpha")),
                    "require": (lambda: [setattr(a, "narrower", {"alpha": "require"}) for a in everyone] and None,
                                lambda: rust.require_narrower({"alpha"})),
                    "mandatory": (lambda: [setattr(a, "recovery", {"alpha": "review"}) for a in everyone] and None,
                                  lambda: rust.require_review({"alpha"})),
                    "cancelled": (lambda: authority.close("owner", own, "cancelled"),
                                  lambda: rust.close("owner", run.handle, "cancelled", 0)),
                    "completed": (lambda: authority.close("owner", own, "completed"),
                                  lambda: rust.close("owner", run.handle, "completed", 0)),
                }.get(act)
                if act == "read":
                    calls.append(f"call-{len(calls)}")
                    used, since = calls[-1], run.review.suspensions()
                    both = [lambda phase=phase: authority.authorize(
                        run.review.alias, own, "metadata.read", "alpha", used, phase) and None
                        for phase in ("invoke", "release")]
                    theirs = [lambda phase=phase: self.allowed(rust.authorize(
                        phase, run.worker, run.handle, "metadata.read", "alpha", used, None))
                        for phase in ("invoke", "release")]
                    for ours, other in zip(both, theirs):
                        answers = self.answers(now, ours, other)
                        self.assertEqual(*answers, (round_, step, act))
                        if answers[0]:
                            break
                    else:
                        run.read, run.since = used, since
                    continue
                if act == "fail":
                    calls.append(f"call-{len(calls)}")
                    used = calls[-1]
                    both = (lambda: (authority.authorize(run.review.alias, own, "metadata.read", "alpha", used, "invoke"),
                                     authority.fail(own, used)) and None,
                            lambda: (self.allowed(rust.authorize("invoke", run.worker, run.handle, "metadata.read",
                                                                 "alpha", used, None)),
                                     rust.fail(run.handle, used)) and None)
                elif act == "publish":
                    if run.read is None:
                        continue  # Python cannot ask without a release. commission_tests.rs asks Rust.
                    since, used = run.since, run.read
                    both = (lambda: run.review.complete(since),
                            lambda: self.allowed(rust.publish(run.handle, run.worker, "reviewer", used, None, "e", "e")))
                answers = self.answers(now, *both)
                self.assertEqual(*answers, (round_, step, act, now))
                for peer in runs:
                    mine = [event for event in records if event["assignment"] == peer.reference]
                    theirs = [event for event in peer.review.authority.events if event["assignment"]]
                    self.assertEqual(self.told(theirs, peer.review.alias), self.told(mine, peer.worker),
                                     (round_, step, act, now))
                    seen |= {(event["phase"], event["reason"]) for event in theirs}
                    counts.add(tuple(sum((event["phase"], event["decision"]) == (phase, "allow") for event in mine) > 0
                                     for phase in ("invoke", "release", "publish")))
            self.now = 0
            for run in runs:
                run.context.__exit__(None, None, None)
        self.assertEqual({("publish", reason) for reason in (
            "approved", "suspended", "revoked", "cancelled", "completed", "expired", "narrower_required",
            "review_required", "clock_unavailable", "invalid_time")} - seen, set())
        # Reads, releases and findings: nothing, a read only, a release only, all three. Never a finding alone.
        self.assertEqual(counts, {(False, False, False), (True, False, False), (True, True, False), (True, True, True)})

    def answers(self, now, *calls):
        answers = []
        for call in calls:
            self.now = now
            try:
                answers.append(call())
            except (PermissionError, ValueError) as error:
                answers.append(ValueError if isinstance(error, ValueError) else PermissionError)
        self.now = now
        return answers

    def test_the_compiled_host_alone_starts_like_python(self):
        choose, seen, only = random.Random(131), set(), set()
        for round_ in range(3000):
            self.now, runs, channels, calls = 0, [], [], []
            python, rust, records = self.pair()
            for step in range(25):
                self.now = choose.choice(self.TIMES)
                act, answers = self.step(choose.choice, python, rust, runs, channels, calls)
                where = (round_, step, act, self.now)
                if act == "decide" and not isinstance(answers[0], type) and None not in answers:
                    review, (worker, handle, reference, deadline) = answers
                    known = [run for run in runs if run.review is review]
                    if not known:
                        known = [SimpleNamespace(review=review, worker=worker, handle=handle, reference=reference,
                                                 resource=review.resource, context=None)]
                        runs += known
                    self.assertEqual(known[0].handle, handle, where)
                    self.assertEqual(review.authority._assignments[review._handle].deadline, deadline, where)
                    answers = ["approved"] * 2
                self.assertEqual(*answers, where)
                only |= {event["reason"] for event in records if event["reason"] in self.ONLY_RUST}
                for run in runs:
                    mine = [event for event in records if event["assignment"] == run.reference
                            and event["reason"] not in self.ONLY_RUST]
                    self.assertEqual(self.told(run.review.authority.events, run.review.alias),
                                     self.told(mine, run.worker), where)
                    seen |= {(event["phase"], event["reason"]) for event in mine}
                self.assertEqual(sum(event["phase"] == "approve" and event["reason"] == "approved" for event in records),
                                 len(runs), where)
            self.now = 0
            for run in runs:
                if run.context:
                    run.context.__exit__(None, None, None)
        self.assertEqual(only, self.ONLY_RUST)
        self.assertEqual({(phase, reason) for phase, reasons in {
            "launch": ("approved", "cancelled", "completed", "expired", "clock_unavailable", "invalid_time"),
            "bind": ("approved", "cancelled", "expired", "wrong_worker", "clock_unavailable"),
            "invoke": ("approved", "cancelled", "completed", "expired", "wrong_worker", "outside_assignment"),
            "release": ("approved", "cancelled", "completed", "expired", "wrong_recipient"),
            "cancelled": ("approved",), "completed": ("approved",), "expired": ("approved",),
        }.items() for reason in reasons} - seen, set())

    def test_the_walkthrough_commissions_on_the_selected_engine(self):
        for engine, expected in (("python", Commissioner), ("rust", RustCommissioner)):
            with patch("examples.delegation.review.ENGINE", engine):
                self.assertIs(type(commissioner()), expected)


# Kept: construction, and what only starts a process, relays a message and checks its shape, or asks the host. Every
# other function of these classes decides something or is a step of a decision, so one added later is off without a
# change here.
PYTHON = (
    (Authority, {"__new__", "__init__", "_requester"}),  # Its approve checks the shape of a requester with it.
    (Commissioner, {"__init__"}),
    (Review, {"start", "cancel"}),
    (Execution, {"__init__", "_read", "_assess"}),
)


class RustDelegationTests:
    """The shared cases with real worker processes. Rust decides, and Python makes no decision behind it."""

    commissioner = RustCommissioner

    def run(self, result=None):  # Here, not in setUp: the shared setUp approves a run.
        from rust_binding_suite import stopped  # That suite collects this one.

        # A function that ran while it was off fails its case, also when a handler took its error (PFL-209).
        with contextlib.ExitStack() as python:
            for owner, kept in PYTHON:
                python.enter_context(stopped(self, owner, kept))
            return super().run(result)


class RustApprovalTests(RustDelegationTests, test_delegation.ApprovalTests):
    pass


class RustLaunchTests(RustDelegationTests, test_delegation.LaunchTests):
    # It breaks the Python decision to show that an outage denies. The compiled host has no such call to break.
    test_independent_reviews = None

    def test_a_cancellation_stops_whatever_has_not_happened_yet(self):
        for step, expected in enumerate(((0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 1, 1))):
            review, peer = self.approve(f"run-{step}"), self.approve(f"peer-{step}")
            lab, published = Scenario(), []

            def reached(at):
                if at == step:
                    review.cancel("owner")

            def provider(resource, request_id):
                result = lab.metadata(resource, request_id)
                reached(1)
                return result

            with self.subTest(step=step), peer.start("owner", self.lab.metadata) as other:
                with contextlib.suppress(PermissionError), review.start("owner", provider) as run:
                    assess = run._assess

                    def then_cancel():
                        finding = assess()
                        reached(2)
                        return finding

                    run._assess = then_cancel
                    reached(0)
                    published.append(run.deliver("reviewer"))
                    reached(3)
                self.assertEqual((len(lab.calls), len(review.releases()), len(published)), expected)
                self.assertEqual(review.cancel("owner"), "completed" if step == 3 else "cancelled")
                self.assertIsNotNone(run.worker.process.poll())
                self.assertEqual(other.deliver("reviewer"), Finding(True))  # Independently approved.

    def test_rust_refuses_a_claim_the_result_does_not_support(self):
        with self.review.start("owner", self.lab.metadata) as run:
            exchange = run.worker.exchange
            run.worker.exchange = lambda value, *, limit: (
                {"matches_east": False} if "region" in value else exchange(value, limit=limit))
            with self.assertRaises(PermissionError):
                run.deliver("reviewer")
        self.assertIn(("publish", "unsupported_finding"),
                      [(event["phase"], event["reason"]) for event in self.review.authority.events])

    def test_a_run_reads_nothing_before_its_channel_is_bound(self):
        authority, handle = self.review.authority, self.review._handle
        authority.launch("owner", handle)
        with self.assertRaises(PermissionError):
            authority.authorize(self.review.alias, handle, "metadata.read", "alpha", "early", "invoke")
        self.assertEqual(authority.events[-1]["reason"], "unbound")

    def test_rust_refuses_a_wrong_recipient_before_the_read(self):
        with self.review.start("owner", self.lab.metadata) as run:
            for recipient in ("discovery", "owner", None):
                with self.subTest(recipient=recipient), self.assertRaises(PermissionError):
                    run.deliver(recipient)
                last = self.review.authority.events[-1]
                self.assertEqual([last[key] for key in ("phase", "reason", "decision")],
                                 ["publish", "wrong_recipient", "deny"])
            self.assertEqual((self.lab.calls, self.review.releases()), ([], []))
            self.assertEqual(run.deliver("reviewer"), Finding(True))  # A refusal spends nothing.

    def test_a_value_changed_after_rust_took_its_copy_decides_nothing(self):
        # PFL-226: Rust has its own copy of a run's resource, recipient and alias. Python keeps one to relay messages,
        # and a change to it reads nothing and publishes nothing.
        for name, value, refusal in (("resource", "beta", ("invoke", "outside_assignment")),
                                     ("recipient", "peer", ("publish", "wrong_recipient")),
                                     ("alias", "0" * 24, ("bind", "wrong_worker"))):
            review, reads = self.approve(name), []

            def provider(resource, request_id):
                reads.append(resource)
                return self.lab.metadata(resource, request_id)

            with self.subTest(name=name):
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    if name == "alias":  # The start binds the worker under it.
                        review.alias = value
                    with review.start("owner", provider) as run:
                        setattr(review, name, value)
                        run.deliver(review.recipient)
                denied = [(event["phase"], event["reason"]) for event in review.authority.events
                          if event["decision"] == "deny"]
                self.assertEqual((reads, review.releases(), denied[-1]), ([], [], refusal))

    def test_a_host_that_cannot_answer_leaves_no_started_process(self):
        started = []

        def launch(alias):
            started.append(test_delegation.Specialist(alias))
            return started[0]

        with patch.object(self.review.authority, "claim", side_effect=ConnectionError), \
                self.assertRaises(ConnectionError), self.review.start("owner", self.lab.metadata, launch):
            self.fail()
        self.addCleanup(started[0].close)
        self.assertIsNotNone(started[0].process.poll())
        self.assertEqual(self.review.cancel("owner"), "cancelled")
