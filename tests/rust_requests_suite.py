"""Access a worker asks for, decided by the compiled host alone. rust_binding_suite.py loads these cases."""

import logging
import random
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, RLock

import _ephemeral_authorization
from _rust_requests import RustRequests


class RustRequestTests(unittest.TestCase):
    """#131: preapproved requests, cases and offers. No Python check stands behind these answers."""

    PAIRS = (("worker-a", "alpha"), ("worker-a", "beta"), ("worker-b", "alpha"), ("worker-a", "gamma"))

    def setUp(self):
        from rust_binding_suite import RustUseTests  # That suite loads this one.

        self.uses = RustUseTests()  # The same two hosts, policy and random calls as for reads.
        self.uses.setUp()
        self.lab = self.uses.lab
        logging.disable(logging.ERROR)  # Python reports each refused record to the operator.
        self.addCleanup(logging.disable, logging.NOTSET)

    def step(self, pick, python, rust, pairs, calls, cases, flood):
        """One random call, made to both. Returns what it was and the two answers."""
        act = "escalate" if flood else pick((
            *("request",) * 6, *("escalate",) * 5, *("offer",) * 6, *("take",) * 9, "decline", "preapproved", *("use",) * 9))
        if act == "use":
            return self.uses.step(pick, python, rust, pairs, calls)
        now, owner, resource = self.lab.now, pick(("operator",) * 3 + ("backup", "stranger")), pick(("alpha",) * 3 + ("beta",))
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
                    lambda: rust.request(worker, resource, key, used, now))
        elif act == "escalate":
            worker = "worker-a" if flood else worker
            resource = pick((resource,) * 7 + ("gamma", "raw message"))
            question = pick(("May I?",) * 8 + ("é" * 200, "é" * 201, ""))
            both = (lambda: python.escalate(worker, resource, question, used)["reference"],
                    lambda: rust.escalate(worker, resource, question, used, now))
        elif act == "offer":
            terms = pick((5, 10, 10, 10, 0, 301)), pick((1, 1, 2, None, 0))
            both = (lambda: python.offer(owner, ours, duration=terms[0], reads=terms[1]),
                    lambda: rust.offer(owner, theirs, *terms, now))
        elif act == "decline":
            both = lambda: python.decline(owner, ours), lambda: rust.decline(owner, theirs, now)
        else:
            both = (lambda: python.take(worker, ours, key, used)["handle"],
                    lambda: rust.take(worker, theirs, key, used, now))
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

    def test_threads_get_one_assignment_from_a_preapproval_and_from_an_offer(self):
        host = _ephemeral_authorization.Host({("owner", "worker-a", "alpha")}, None)
        host.preapprove({("worker-a", "alpha"): ("owner", 10, 1)})
        case = host.escalate("worker-a", "alpha", "May I?", "r", 0)
        host.offer("owner", case, 10, 1, 0)
        asks = {"request": lambda key: host.request("worker-a", "alpha", key, "r", 0),
                "take": lambda key: host.take("worker-a", case, key, "r", 0)}
        for name, ask in asks.items():
            barrier = Barrier(8)

            def attempt(number):
                barrier.wait(5)
                while True:
                    try:
                        return ask(f"key-{number}")
                    except PermissionError:
                        return None
                    except RuntimeError as error:  # The bare object refuses a second borrow. Its caller holds a lock.
                        self.assertEqual(str(error), "Already borrowed")

            with self.subTest(name), ThreadPoolExecutor(8) as pool:
                given = [handle for handle in pool.map(attempt, range(8)) if handle]
                self.assertEqual(len(given), 1)
                self.assertEqual(host.state(given[0]), "active")

    def test_the_python_wiring_adds_no_decision(self):
        records = []

        class Wired(RustRequests):
            _lock = RLock()
            _native_host = _ephemeral_authorization.Host({("owner", "worker-a", "alpha")}, records.append)

            def _sample(self):
                return 0

        wired = Wired()
        for policy in ({("worker-a", "alpha"): ("", 30, 1)}, {("worker-a", "alpha"): ("owner", 301, 1)},
                       {("worker-a", "Alpha"): ("owner", 30, 1)}, {("worker-a", "alpha"): ("owner", 30, None)},
                       {("worker-a", "alpha"): ("owner", 30, True)}, {"worker-a": "owner"}):
            with self.subTest(policy=str(policy)), self.assertRaises(ValueError):
                wired.preapproved = policy
            self.assertEqual(dict(wired.preapproved), {})  # A refused policy changes nothing.
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            wired.request("worker-a", "alpha", "ask", "r1")
        wired.preapproved = {("worker-a", "alpha"): ("owner", 30, 1)}
        self.assertEqual(wired.request("worker-a", "alpha", "ask", "r2"), wired.request("worker-a", "alpha", "ask", "r3"))

        case = wired.escalate("worker-a", "alpha", "why", "r4")["reference"]
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            wired.take("worker-a", case, "take", "r5")
        self.assertEqual(wired.escalations("owner"),
                         [{"reference": case, "worker": "worker-a", "resource": "alpha", "question": "why"}])
        with self.assertRaises(PermissionError):
            wired.offer("mallory", case, duration=10, reads=1)
        with self.assertRaises(ValueError):
            wired.offer("owner", case, duration=0, reads=1)
        wired.offer("owner", case, duration=10, reads=1)
        self.assertEqual(set(wired.take("worker-a", case, "take", "r6")), {"handle"})
        other = wired.escalate("worker-a", "alpha", "again", "r7")["reference"]
        wired.decline("owner", other)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            wired.take("worker-a", other, "take", "r8")
        self.assertEqual([event["reason"] for event in records if event["request_id"] in ("r1", "r5", "r8")],
                         ["not_preapproved", "pending", "unknown_case"])  # A declined case is forgotten.
