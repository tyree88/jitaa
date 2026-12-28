"""Access a worker asks for, decided by the compiled host alone. rust_binding_suite.py loads these cases."""

import copy
import logging
import pickle
import random
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from threading import Barrier, Event
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

import sys
from pathlib import Path

_src = str(Path(__file__).resolve().parents[1] / "src")
if _src not in sys.path:
    sys.path.append(_src)

import _ephemeral_authorization


class RustRequestTests(unittest.TestCase):
    """#131: preapproved requests, cases and offers. No Python check stands behind these answers."""

    PAIRS = (("worker-a", "alpha"), ("worker-a", "beta"), ("worker-b", "alpha"), ("worker-a", "gamma"))

    def setUp(self):
        from rust_binding_suite import RustHostTests  # That suite loads this one.

        self.uses = RustHostTests()  # The same two hosts, policy and random calls as for reads.
        self.uses.setUp()
        self.lab = self.uses.lab
        logging.disable(logging.ERROR)  # Python reports each refused record to the operator.
        self.addCleanup(logging.disable, logging.NOTSET)
        # Questions to a store wait here until a step answers them, so both hosts hear the same answer.
        uses = self.uses
        thread = lambda target, args, daemon: SimpleNamespace(
            start=lambda: uses.questions.update({args[0]: lambda: target(*args)}))
        for changed in (patch("authorization.Thread", thread), patch("authorization.COMMIT_WAIT", 0)):
            changed.start()
            self.addCleanup(changed.stop)

    def step(self, pick, python, rust, pairs, calls, cases, flood):
        """One random call, made to both. Returns what it was and the two answers."""
        act = "escalate" if flood else pick((
            *("request",) * 6, *("escalate",) * 5, *("offer",) * 6, *("take",) * 9, "decline", "preapproved", *("use",) * 9))
        if act == "use":
            return self.uses.step(pick, python, rust, pairs, calls)
        owner, resource = pick(("operator",) * 3 + ("backup", "stranger")), pick(("alpha",) * 3 + ("beta",))
        worker, key = pick(("worker-a",) * 6 + ("worker-b", None)), pick(("k0",) * 4 + ("k1", "any text\n"))
        ours, theirs = pick(cases[-4:]) if cases else ("unknown", "unknown")
        calls.append(f"call-{len(calls)}")
        used = calls[-1]
        if act == "preapproved":
            policy = {pair: (pick(("operator", "operator", "backup")), pick((5, 10)), pick((1, 2)))
                      for pair in self.PAIRS if pick(range(4))}
            both = lambda: setattr(python, act, policy), lambda: rust.preapprove(policy)
        elif act == "request":
            resource = pick((resource,) * 7 + ("gamma", "raw message"))
            both = (lambda: python.request(worker, resource, key, used)["handle"],
                    lambda: rust.request(worker, resource, key, used))
        elif act == "escalate":
            worker = "worker-a" if flood else worker
            resource = pick((resource,) * 7 + ("gamma", "raw message"))
            question = pick(("May I?",) * 8 + ("é" * 200, "é" * 201, ""))
            both = (lambda: python.escalate(worker, resource, question, used)["reference"],
                    lambda: rust.escalate(worker, resource, question, used))
        elif act == "offer":
            terms = pick((5, 10, 10, 10, 0, 301)), pick((1, 1, 2, None, 0))
            both = (lambda: python.offer(owner, ours, duration=terms[0], reads=terms[1]),
                    lambda: rust.offer(owner, theirs, *terms))
        elif act == "decline":
            both = lambda: python.decline(owner, ours), lambda: rust.decline(owner, theirs)
        else:
            both = (lambda: python.take(worker, ours, key, used)["handle"],
                    lambda: rust.take(worker, theirs, key, used))
        answers = []
        for call in both:
            try:
                answers.append(call())
            except (PermissionError, ValueError) as error:
                if act in ("request", "escalate", "take"):
                    self.assertEqual((type(error), str(error)), (PermissionError, "Access denied"))
                answers.append(ValueError if isinstance(error, ValueError) else PermissionError)
        return act, answers

    def test_the_compiled_host_alone_decides_and_records_like_python(self):
        choose, seen, lost = random.Random(131), set(), set()
        for round_ in range(5000):
            self.lab.now, pairs, calls, cases, ids = 0, [], [], [], ({}, {})
            self.uses.questions, self.uses.asked = {}, []
            python, rust, records = self.uses.pair()
            logs = python.events, records
            flood = not round_ % 40
            for step in range(80 if flood else 40):
                self.lab.now = choose.choice(self.uses.TIMES[:3] * 12 + self.uses.TIMES)
                for log in logs:
                    log.refuses = False
                python.events.refuses = records.refuses = refuses = not choose.randrange(12)
                act, answers = self.step(choose.choice, python, rust, pairs, calls, cases, flood and step < 70)
                where = (round_, step, act, self.lab.now, refuses)
                if act in ("approve", "request", "take", "escalate") and all(type(answer) is str for answer in answers):
                    known = cases if act == "escalate" else pairs
                    if answers not in known:  # A retry returns the same handle on both sides.
                        self.assertFalse({name for pair in known for name in pair} & set(answers), where)
                        known.append(answers)
                    answers = ["given"] * 2
                self.assertEqual(*answers, where)
                events, others = map(self.uses.told, logs, ids)
                self.assertEqual(events, others, where)
                if refuses:
                    lost.add((act, answers[0]))
                seen |= {(event["phase"], event["reason"], event["time"] is None) for event in events}
                for ours, theirs in pairs:
                    self.assertEqual(rust.state(theirs), python._assignments[ours].state, where)
                for owner in ("operator", "backup", "stranger"):
                    named = dict(cases)
                    self.assertEqual([(named[case["reference"]], case["worker"], case["resource"], case["question"])
                                      for case in python.escalations(owner)], rust.escalations(owner), where)
        # Guard against a run that never reaches a rule. A call without a usable time is recorded without one.
        rules = {(phase, reason, untimed) for phase, reasons in {
            "request": ("approved", "not_preapproved", "already_issued", "approval_denied"),
            "escalate": ("pending", "unverified", "malformed_request", "limit"),
            "take": ("approved", "unknown_case", "pending", "already_taken", "approval_denied", "ended"),
        }.items() for reason in reasons for untimed in (True, False)}
        rules |= {("offer", "approved", False), ("decline", "approved", False)}
        self.assertEqual(rules - seen, set())
        # Without its record nothing is granted. A case stands, and its record is owed.
        self.assertLessEqual({("request", PermissionError), ("take", PermissionError), ("offer", PermissionError),
                              ("decline", PermissionError), ("escalate", "given")}, lost)

    def test_terms_that_are_no_numbers_tell_a_stranger_nothing(self):
        # Python checks who may answer a case before it reads the terms. Rust answers in the same order.
        python, rust, _ = self.uses.pair()
        ours = python.escalate("worker-a", "alpha", "May I?", "r")["reference"]
        theirs = rust.escalate("worker-a", "alpha", "May I?", "r")
        for owner, cases, expected in (("stranger", (ours, theirs), PermissionError),
                                       ("operator", ("0" * 24,) * 2, PermissionError),
                                       ("operator", (ours, theirs), ValueError)):
            for terms in (("ten", 1), (10, "one"), (True, 1), (2 ** 70, 1), (10, 1.5)):
                with self.subTest(owner=owner, terms=terms, known=cases[0] == ours):
                    with self.assertRaises(expected):
                        python.offer(owner, cases[0], duration=terms[0], reads=terms[1])
                    with self.assertRaises(expected):
                        rust.offer(owner, cases[1], *terms)
        self.assertEqual(len(python.escalations("operator")), 1)  # Still open: no bad term became an offer.
        self.assertEqual(len(rust.escalations("operator")), 1)

    def test_the_limits_of_a_case_are_those_of_rust_alone(self):
        # PFL-208, PFL-226: the Python engine reads both limits from the class or the object. Rust has its own, so a
        # subclass or an object that changed one would get an engine that ignores it.
        from _rust_authority import RustAuthority
        from authorization import Authority

        authority = Authority(self.uses.permissions, self.lab.clock, engine="rust")
        for name in ("QUESTION_LIMIT", "ESCALATION_LIMIT"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(TypeError, f"^Rust decides {name}, "):
                    type("Extra", (RustAuthority,), {name: 1})
                with self.assertRaises(AttributeError):
                    setattr(authority, name, 1)
                self.assertEqual(getattr(authority, name), getattr(Authority, name))
                with patch.object(Authority, name, 1):  # Changed on the class itself, which the Python engine reads.
                    self.assertEqual(getattr(Authority(self.uses.permissions, self.lab.clock), name), 1)
                    with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
                        Authority(self.uses.permissions, self.lab.clock, engine="rust")
        # Unchanged, both engines hold the same two limits, to the character and to the reference.
        for engine in ("python", "rust"):
            authority = Authority({("owner", "worker-a", "alpha")}, lambda: 0, engine=engine)
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                authority.escalate("worker-a", "alpha", "é" * (Authority.QUESTION_LIMIT + 1), "r")
            for _ in range(Authority.ESCALATION_LIMIT + 1):
                authority.escalate("worker-a", "alpha", "é" * Authority.QUESTION_LIMIT, "r")
            self.assertEqual([event["reason"] for event in authority.events],
                             ["malformed_request", *["pending"] * Authority.ESCALATION_LIMIT, "limit"], engine)

    def flooded(self, engine, change=lambda authority: None, base=None):
        """Four cases of one worker, made once the authority exists and `change` was made. The reason of each."""
        from authorization import Authority

        authority = (base or Authority)({("owner", "worker-a", "alpha")}, lambda: 0, engine=engine)
        change(authority)
        for case in range(4):
            with suppress(PermissionError):
                authority.escalate("worker-a", "alpha", "May I?", f"r{case}")
        return [event["reason"] for event in authority.events]

    def test_a_limit_of_a_case_changed_after_a_rust_authority_was_built_stops_its_calls(self):
        # PFL-238: the authority asked only when it was built, and it read both limits back from the class. One changed
        # afterwards was reported by the authority and ignored by Rust. Now it asks again at each call.
        from _rust_authority import RustAuthority
        from authorization import Authority, MetadataTool

        self.assertEqual(self.flooded("python"), self.flooded("rust"))
        for owner in (Authority, RustAuthority):
            with self.subTest(owner=owner.__name__), ExitStack() as undo:
                change = lambda authority: undo.enter_context(patch.object(owner, "ESCALATION_LIMIT", 2))
                if owner is Authority:
                    self.assertEqual(self.flooded("python", change), ["pending", "pending", "limit", "limit"])
                    undo.close()
                with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
                    self.flooded("rust", change)
        # A value in the object's own dictionary decides nothing and reads back as nothing.
        written = lambda authority: vars(authority).update(ESCALATION_LIMIT=2)
        self.assertEqual(self.flooded("rust", written), ["pending"] * 4)
        # Every kind of call of an authority that exists, and what it reads back while the class differs.
        authority = Authority({("owner", "worker-a", "alpha")}, lambda: 0, engine="rust")
        tool = MetadataTool(authority, lambda channel: channel, lambda *args, **options: {})
        case = authority.escalate("worker-a", "alpha", "May I?", "r")["reference"]
        calls = {"a worker's case": lambda: authority.escalate("worker-a", "alpha", "May I?", "r"),
                 "an owner's offer": lambda: authority.offer("owner", case, duration=10, reads=1),
                 "an approval": lambda: authority.approve("owner", worker="worker-a", action="metadata.read",
                                                          resource="alpha", recipient="worker-a", duration=10,
                                                          request_key="k"),
                 "a use": lambda: authority.authorize("worker-a", "0" * 24, "metadata.read", "alpha", "r", "invoke"),
                 "a worker's message": lambda: tool.escalate("worker-a", {"resource": "alpha", "question": "May I?"}),
                 "a denial to record": lambda: authority.record_denial("invoke", "malformed_request", "r"),
                 "a policy": lambda: setattr(authority, "stewards", ()),
                 "a route": lambda: authority.route({})}
        records = len(authority.events)
        for name in ("QUESTION_LIMIT", "ESCALATION_LIMIT"):
            shipped = getattr(Authority, name)
            with patch.object(Authority, name, 1):
                self.assertEqual(getattr(authority, name), shipped)  # Rust's own, not what the class says now.
                for call, make in calls.items():
                    with self.subTest(name=name, call=call):
                        with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
                            make()
        self.assertEqual(len(authority.events), records)  # Nothing was decided or recorded.
        authority.offer("owner", case, duration=10, reads=1)  # As shipped again, the authority decides again.

    def test_a_value_that_only_says_it_is_the_shipped_one_builds_no_rust_authority(self):
        # PFL-238: the rule compared with `==` and read its table through the class. A value whose `__eq__` always
        # agrees passed it, and a replaced table turned it off: the authority read 2 back and Rust enforced 32.
        from authorization import Authority

        lax = type("Lax", (int,), {"__eq__": lambda self, other: True, "__hash__": int.__hash__})(2)
        for value in (lax, 32.0):
            with self.subTest(value=type(value)), patch.object(Authority, "ESCALATION_LIMIT", value):
                with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
                    self.flooded("rust")
        with (patch.object(Authority, "_RUST", MappingProxyType({}), create=True),
              patch.object(Authority, "ESCALATION_LIMIT", 2)):
            self.assertEqual(self.flooded("python"), ["pending", "pending", "limit", "limit"])
            with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
                self.flooded("rust")

    def test_a_rule_that_skips_the_class_statement_stops_a_rust_authority(self):
        # PFL-238: the refusal of a replaced call ran when the class was made only. A parent whose own hook does not
        # pass the call on skipped it, and so did a call assigned after the class statement. Rust never asks either.
        from _rust_authority import RustAuthority

        class Quiet:
            def __init_subclass__(cls, **options):
                pass

        def denies(self, *args, **options):
            raise PermissionError("Access denied")

        late = type("Late", (RustAuthority,), {})
        late.escalate = denies
        for mine in (type("Narrow", (Quiet, RustAuthority), {"escalate": denies}), late):
            with self.subTest(mine=mine.__name__):
                with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
                    self.flooded("rust", base=mine)
        # Assigned once the authority exists: the next call that reaches Rust stops. And a subclass cannot replace the
        # accessor of the compiled host, which is where each call asks.
        after = lambda authority: setattr(type(authority), "authorize", denies)
        with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
            self.flooded("rust", after, type("Late", (RustAuthority,), {}))
        with self.assertRaisesRegex(TypeError, "^Rust decides _host, so a subclass cannot replace it$"):
            type("Open", (RustAuthority,), {"_host": property(lambda self: self._compiled)})
        self.assertEqual(self.flooded("rust", base=type("Plain", (RustAuthority,), {"label": "one"})), ["pending"] * 4)

    def test_a_rust_authority_cannot_be_copied(self):
        # PFL-238: a shallow copy shared the compiled host. A policy set on the copy decided for the first authority,
        # which read back its old one.
        from authorization import Authority

        authority = Authority({("owner", "worker-a", "alpha")}, lambda: 0, engine="rust")
        for copied in (copy.copy, copy.deepcopy, pickle.dumps):
            with self.subTest(copied=copied.__name__):
                with self.assertRaisesRegex(TypeError, "^A copy would share the compiled object$"):
                    copied(authority)

    def test_threads_get_one_assignment_from_a_preapproval_and_from_an_offer(self):
        host = _ephemeral_authorization.Host({("owner", "worker-a", "alpha")}, [].append, lambda: 0)
        host.preapprove({("worker-a", "alpha"): ("owner", 10, 1)})
        case = host.escalate("worker-a", "alpha", "May I?", "r")
        host.offer("owner", case, 10, 1)
        asks = {"request": lambda key: host.request("worker-a", "alpha", key, "r"),
                "take": lambda key: host.take("worker-a", case, key, "r")}
        for name, ask in asks.items():
            barrier = Barrier(8)

            def attempt(number):
                barrier.wait(5)
                try:
                    return ask(f"key-{number}")
                except PermissionError:
                    return None

            with self.subTest(name), ThreadPoolExecutor(8) as pool:
                given = [handle for handle in pool.map(attempt, range(8)) if handle]
                self.assertEqual(len(given), 1)
                self.assertEqual(host.state(given[0]), "active")

    def test_a_worker_that_asks_while_the_host_decides_hears_the_one_denial(self):
        # A log that makes a worker's call gets no decision. The worker hears what it hears for any refusal, not
        # that the host is busy. Each message is one the host grants a moment later.
        heard, armed = {}, []

        def log(event):
            if armed.pop() if armed else False:
                for name, message in asks.items():
                    try:
                        heard[name] = getattr(host, name)(lambda: "worker-a", message)
                    except Exception as error:
                        heard[name] = type(error), str(error)

        host = _ephemeral_authorization.Host(
            {("owner", "worker-a", name) for name in ("alpha", "beta")}, log, lambda: 0)
        host.preapprove({("worker-a", "alpha"): ("owner", 10, 1)})
        case = host.escalate("worker-a", "beta", "May I?", "r")
        host.offer("owner", case, 10, 1)
        asks = {"worker_request": {"resource": "alpha", "request_key": "ask"},
                "worker_escalate": {"resource": "beta", "question": "And now?"},
                "worker_take": {"reference": case, "request_key": "take"}}
        armed.append(True)
        host.refuse("invoke", "outside_assignment", "r", "worker-a", "alpha")
        for name, message in asks.items():
            with self.subTest(name=name):
                self.assertEqual(heard[name], (PermissionError, "Access denied"))
                self.assertIsInstance(getattr(host, name)(lambda: "worker-a", message), str)

    def test_a_withdrawal_waits_for_a_request_in_progress_and_stops_the_next(self):
        entered, release, withdrawn = Event(), Event(), Event()

        def log(event):
            if event["phase"] == "approve":
                entered.set()
                release.wait(5)

        # Two preapprovals. A request that asked again for the first would be denied with or without a withdrawal.
        host = _ephemeral_authorization.Host(
            {("owner", "worker-a", name) for name in ("alpha", "beta")}, log, lambda: 0)
        host.preapprove({("worker-a", name): ("owner", 10, 1) for name in ("alpha", "beta")})
        with ThreadPoolExecutor(2) as pool:
            asked = pool.submit(host.request, "worker-a", "alpha", "ask", "r")
            self.assertTrue(entered.wait(5))
            pool.submit(lambda: (host.preapprove({}), withdrawn.set()))
            self.assertFalse(withdrawn.wait(0.2))
            release.set()
            self.assertEqual(host.state(asked.result(5)), "active")
            self.assertTrue(withdrawn.wait(5))
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            host.request("worker-a", "beta", "later", "r")

    def test_one_reading_decides_and_dates_a_grant(self):
        # Python reads the clock again for the record of the worker's call. Here no fault can come between them.
        records, readings = [], []
        host = _ephemeral_authorization.Host(
            {("owner", "worker-a", "alpha")}, records.append, lambda: readings.append(None) or len(readings))
        host.preapprove({("worker-a", "alpha"): ("owner", 10, 1)})
        host.request("worker-a", "alpha", "ask", "r")
        case = host.escalate("worker-a", "alpha", "May I?", "r")
        host.offer("owner", case, 10, 1)
        host.take("worker-a", case, "take", "r")
        self.assertEqual([(event["phase"], event["time"]) for event in records], [
            ("approve", 1), ("request", 1), ("escalate", 2), ("offer", 3), ("approve", 4), ("take", 4)])

    def test_a_preapproval_rust_refuses_changes_nothing(self):
        host = _ephemeral_authorization.Host({("owner", "worker-a", "alpha")}, [].append, lambda: 0)
        host.preapprove({("worker-a", "alpha"): ("owner", 30, 1)})
        for terms in (("", 30, 1), ("owner", 301, 1), ("owner", 30, None), ("owner", 30, True), ("owner", 30, 0)):
            with self.subTest(terms=terms), self.assertRaises(ValueError):
                host.preapprove({("worker-a", "alpha"): terms})
        self.assertEqual(host.state(host.request("worker-a", "alpha", "ask", "r")), "active")
