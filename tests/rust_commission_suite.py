"""Commissioned specialists, decided by the compiled host alone. rust_binding_suite.py loads these cases."""

import random
import unittest
from types import SimpleNamespace

import _ephemeral_authorization
from examples.delegation.review import Commissioner, Proposal

ROLE = "region-check"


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
        if reason != "approved":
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
            theirs = lambda: rust.commission(actor or "", key, ("discovery", ROLE, resource, "reviewer"), allow, seconds)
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
        answers = []
        for call in both:
            self.now = now
            try:
                answers.append(call())
            except (PermissionError, ValueError) as error:
                answers.append(ValueError if isinstance(error, ValueError) else PermissionError)
        return act, answers

    def test_a_bool_is_no_number_of_seconds(self):
        self.now = 0  # With no clock every answer here would be a `ValueError`, also for 10 seconds.
        _, rust, _ = self.pair()
        proposal = "discovery", ROLE, "alpha", "reviewer"
        for seconds in (True, 10.0, "10", None):
            with self.subTest(seconds=seconds), self.assertRaisesRegex(ValueError, "^Invalid request$"):
                rust.commission("owner", "k", proposal, True, seconds)
        self.assertEqual(len(rust.commission("owner", "k", proposal, True, 10)), 4)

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
                        rust.commission(actor, "k", ("discovery", ROLE, "alpha", "reviewer"), True, seconds)
        self.assertEqual(records, [])

    def told(self, events, alias):
        """Records with this run's random names replaced."""
        return [{key: "alias" if value == alias else value for key, value in event.items()
                 if key not in ("request_id", "assignment")} for event in events]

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
