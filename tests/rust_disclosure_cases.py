"""What one agent may disclose to another, decided by the compiled gate (#132). rust_binding_suite.py collects these."""

import copy
import json
import logging
import pickle
import random
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from inspect import isbuiltin
from threading import Barrier, Event, Thread
from types import MappingProxyType
from unittest.mock import patch

import _ephemeral_authorization
import test_declassification
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Declassifier
from rust_conversations_suite import Watched, both_end

FAULTS = float("nan"), float("inf"), None


# What the gate runs with Rust selected: construction, the refusal of a limit set on the object and of a copy, the
# helper of the policy setters, the checks of a message's shape, the release check and the calls that pass a message
# on. `_event` and `_now` are for the one record that
# Python writes itself: when the compiled call fails with anything but a denial, `_rust` refuses and records
# `authority_unavailable` at Python's own reading of the clock. Every other function of the class is a Python rule
# or record, so one added later is off without a change here.
KEPT = {"__init__", "__setattr__", "__reduce_ex__", "_log", "_adopt", "_rust", "_refuse", "_admit", "_releasable",
        "_delivery", "_finding", "_event", "_now", "record", "forget", "propose", "collect", "recall"}


class Compiled:
    """Run every shared case with Rust. A Python function that is not on the kept list fails the case that reaches it,
    also when a handler takes its error (PFL-209)."""

    engine = "rust"

    def setUp(self):
        from rust_binding_suite import stopped  # That suite collects this one.

        self.assertLessEqual(KEPT, set(vars(Declassifier)))  # A kept name that is gone could hide a renamed rule.
        # The tripwire turns functions off, not properties. These five stay on. Each setter of a policy checks it in
        # Python before Rust checks it again, and `_native` asks at each call whether the limits are still Rust's own.
        # Both can only refuse. A rule in a new property needs a reviewer.
        self.assertEqual({name for name, value in vars(Declassifier).items() if isinstance(value, property)},
                         {"policy", "protected", "audiences", "reuse", "_native"})
        self.enterContext(stopped(self, Declassifier, KEPT))
        super().setUp()
        self.assertIs(type(self.gate._native), _ephemeral_authorization.Declassifier)
        self.assertTrue(isbuiltin(self.gate._native.propose))
        # Python holds no evidence, decision or finding to decide from.
        self.assertFalse({"_evidence", "_decisions", "_latest", "_known", "_retained"} & set(vars(self.gate)))


class RustDeclassificationTests(Compiled, test_declassification.DeclassificationTests):
    pass


class RustCollaborationTests(Compiled, test_declassification.CollaborationTests):
    pass


class RustDisclosureTests(unittest.TestCase):
    """The compiled gate alone. No Python check stands behind these answers."""

    RULE = ("finance", "sales", "terms", "credit", "at-least", 3)

    def setUp(self):
        self.now = 0
        self.records = []
        self.rust = _ephemeral_authorization.Declassifier(self.records.append, lambda: self.now)
        self.rust.policy({self.RULE})

    def propose(self, evidence, output="true", worker="finance", recipient="sales", purpose="terms"):
        return self.rust.propose(worker, evidence, "at-least", recipient, purpose, output)

    def collect(self, decision, worker="sales", release=None):
        return self.rust.collect(worker, decision, release)[0]

    def refused(self, reason, call, *args, **terms):
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            call(*args, **terms)
        self.assertEqual(self.records[-1]["reason"], reason)

    # The random comparison.

    WORKERS = "finance", "audit", "sales", "relay"
    POLICY = {("finance", "sales", "p", "credit", "at-least", 3), ("finance", "relay", "p", "credit", "at-least", 4),
              ("audit", "sales", "q", "credit", "at-least", 4), ("audit", "relay", "q", "stock", "at-least", 4),
              ("audit", "sales", "p", "stock", "at-least", 3), ("sales", "finance", "q", "credit", "at-least", 3)}
    REUSE = {(worker, purpose, source, "at-least", threshold) for worker in ("sales", "relay", "audit")
             for purpose in "pq" for source in ("credit", "stock") for threshold in (2, 3, 4)}
    CHANGES = {
        "policy": (POLICY,) * 4 + ({rule for rule in POLICY if rule[0] != "audit"}, set(),
                                   {(*rule[:5], rule[5] + 1) for rule in POLICY}),
        "protected": ({"credit": (0, None)},) * 3 + ({}, {"credit": (0, 9), "stock": (2, 6)}),
        "audiences": ({"relay": "sales"}, {"relay": "sales"}, {}),
        "reuse": (REUSE, REUSE, {rule for rule in REUSE if rule[0] == "relay"}, set()),
    }

    def step(self, pick, python, rust, evidence, decisions):
        """One random call, made to both. Returns what it was, the two answers and what each release check was given."""
        act = pick(("record",) * 3 + ("propose",) * 12 + ("collect",) * 9 + ("recall",) * 5 + ("forget", *self.CHANGES))
        asked = [], []
        if act == "record":
            terms = pick(("credit", "credit", "stock")), pick((0, 2, 3, 3, 4, 6)), pick(("finance", "audit"))
            both = lambda: python.record(*terms), lambda: rust.record(*terms)
        elif act == "forget":
            ours, theirs = pick(evidence)
            both = lambda: python.forget(ours), lambda: rust.forget(theirs)
        elif act in self.CHANGES:
            value = pick(self.CHANGES[act])
            both = lambda: setattr(python, act, value), lambda: getattr(rust, act)(value)
        elif act == "propose":
            ours, theirs = pick(evidence[-4:])
            # Mostly a proposal that policy names, so the later rules decide too.
            held = python._evidence.get(ours, (None, 0, 0, "finance"))
            named = [rule for rule in self.POLICY if rule[0] == held[3] and rule[3] == held[0]] or [self.RULE]
            worker, recipient, purpose, _, transform, threshold = pick(named)
            worker, recipient = pick((worker,) * 15 + self.WORKERS), pick((recipient,) * 15 + self.WORKERS)
            transform = pick((transform,) * 30 + ("exact",))
            output = pick((json.dumps(held[1] >= threshold),) * 9 + ("true", "false", str(held[1])))
            both = (lambda: python.propose(worker, dict(evidence=ours, transform=transform, recipient=recipient,
                                                        purpose=purpose, output=output))["decision"],
                    lambda: rust.propose(worker, theirs, transform, recipient, purpose, output))
        elif act == "collect":
            ours, theirs = pick(decisions[-4:])
            held = python._decisions.get(ours)
            worker = pick(((held.recipient if held else "sales"),) * 12 + self.WORKERS)
            answer = pick((True,) * 9 + (False, 1, None, OSError))

            def check(given):
                def release(*terms):
                    given.append(terms)
                    if answer is OSError:
                        raise OSError("private-release-detail")
                    return answer
                return release

            python.release = lambda held: check(asked[0])(
                held.proposer, held.recipient, held.purpose, held.source, held.transform, held.parameter,
                held.evidence, held.output, held.deadline)

            def told():
                reply = python.collect(worker, {"decision": ours})
                facts = reply["provenance"]
                return (reply["output"], python._decisions[ours].evidence, facts["source"], facts["observed_at"],
                        facts["transform"], facts["proposer"], facts["purpose"])
            both = told, lambda: rust.collect(worker, theirs, check(asked[1]))
        else:
            worker, purpose, source = pick(self.WORKERS), pick("pq"), pick(("credit", "credit", "stock"))
            threshold = pick((2, 3, 4))

            def told():
                reply = python.recall(worker, dict(source=source, transform="at-least", threshold=str(threshold),
                                                   purpose=purpose))
                return reply["output"], reply["provenance"]["observed_at"]
            both = told, lambda: rust.recall(worker, source, "at-least", threshold, purpose)
        answers = []
        for call in both:
            try:
                answers.append(call())
            except (PermissionError, ValueError) as error:
                self.assertIn(str(error), ("Access denied", "Invalid evidence", "Invalid request",
                                           "Invalid authority time"))
                answers.append(type(error))
        return act, answers, asked

    def test_the_compiled_gate_alone_decides_and_records_like_python(self):
        choose, seen, untimed, released = random.Random(132), set(), set(), 0
        for round_ in range(6000):
            self.now, records, evidence, decisions = 0, [], [], []
            python = Declassifier(self.POLICY, lambda: self.now, lambda channel: channel)
            rust = _ephemeral_authorization.Declassifier(records.append, lambda: self.now)  # Both read this clock.
            rust.policy(self.POLICY)
            for name in ("protected", "audiences", "reuse"):
                value = choose.choice(self.CHANGES[name])
                setattr(python, name, value)
                getattr(rust, name)(value)
            names = {}  # Each random reference -> the order it first appeared in, the same on both sides
            clock = 0

            def named(value):
                if type(value) is dict:
                    return {key: names.get(item, item) for key, item in value.items()}
                return tuple(map(named, value)) if type(value) is tuple else names.get(value, value)

            for pair in range(2):
                terms = "credit", choose.choice((3, 4)), ("finance", "audit")[pair]
                evidence.append((python.record(*terms), rust.record(*terms)))
                names.update(dict.fromkeys(evidence[-1], f"evidence-{pair}"))
            decisions.append(("0" * 24,) * 2)
            for step in range(40):
                clock = max(0, clock + choose.choice((0,) * 12 + (1, 1, 5, 30, 59, 60, 240, 301, -1, -60, -300)))
                self.now = choose.choice((clock,) * 25 + FAULTS)
                act, answers, asked = self.step(choose.choice, python, rust, evidence, decisions)
                where = (round_, step, act, self.now)
                if act in ("record", "propose") and all(type(answer) is str for answer in answers):
                    kept = evidence if act == "record" else decisions
                    names.update(dict.fromkeys(answers, f"{act}-{len(kept)}"))
                    kept.append(tuple(answers))
                self.assertEqual(*map(named, answers), where)
                self.assertEqual(*([named(terms) for terms in given] for given in asked), where)
                self.assertEqual(*(list(map(named, log)) for log in (python.events, records)), where)
                released += act == "collect" and type(answers[1]) is tuple
                seen |= {(event["phase"], event["reason"]) for event in records}
                untimed |= {event["phase"] for event in records if event["time"] is None}
                self.assertFalse(any(value is True or value is False or type(value) is int
                                     for event in records for value in event.values()))
                python.events.clear()
                records.clear()
        # Guard against a run that never reaches a rule.
        both = "approved", "invalid_time", "not_permitted", "stale_evidence", "inference_limit"
        self.assertEqual(seen, {(phase, reason) for phase, reasons in {
            "propose": (*both, "unknown_evidence", "already_decided", "output_mismatch"),
            "collect": (*both, "unknown_evidence", "unknown_decision", "not_recipient", "already_collected", "expired",
                        "withheld", "release_refused"),
            "recall": (*both, "not_established"),
        }.items() for reason in reasons})
        self.assertEqual(untimed, {"propose", "collect", "recall"})
        self.assertGreater(released, 2000)

    def test_concurrent_proposals_that_together_reveal_the_value_admit_one(self):
        rules = {self.RULE, ("audit", "relay", "terms", "credit", "at-least", 4)}
        for _ in range(40):
            gate = Declassifier(rules, lambda: 0, lambda channel: channel, protected={"credit": (0, None)},
                                audiences={"relay": "sales"}, engine="rust")
            start = Barrier(2)

            def ask(worker, recipient, output):
                evidence = gate.record("credit", 3, worker)
                start.wait(5)
                try:
                    return gate.propose(worker, dict(evidence=evidence, transform="at-least", recipient=recipient,
                                                     purpose="terms", output=output))
                except PermissionError:
                    return None

            with ThreadPoolExecutor(2) as pool:
                admitted = pool.map(ask, ("finance", "audit"), ("sales", "relay"), ("true", "false"))
                self.assertEqual(sorted(map(bool, admitted)), [False, True])
            self.assertEqual(sorted(event["reason"] for event in gate.events), ["approved", "inference_limit"])

    def test_a_withdrawal_between_approval_and_collection_releases_nothing(self):
        def everything(evidence):
            self.rust.policy(set())
            self.rust.forget(evidence)

        for withdraw, reason in ((lambda evidence: self.rust.policy(set()), "not_permitted"),
                                 (self.rust.forget, "unknown_evidence"), (everything, "not_permitted")):
            with self.subTest(reason=reason):
                self.rust.policy({self.RULE})
                evidence = self.rust.record("credit", 5, "finance")
                decision, asked = self.propose(evidence), []
                withdraw(evidence)
                self.refused(reason, self.collect, decision, release=lambda *terms: asked.append(terms) or True)
                self.assertEqual(asked, [])
                self.rust.policy({self.RULE})
                self.refused("withheld", self.collect, decision)

    def test_a_refused_record_grants_nothing_and_an_ending_still_stands(self):
        log, refuses = [], []

        def write(event):
            if refuses:
                raise OSError("private-audit-detail")
            log.append(event)

        self.records, self.rust = log, _ephemeral_authorization.Declassifier(write, lambda: self.now)
        self.rust.policy({self.RULE})
        self.rust.reuse({("audit", "terms", "credit", "at-least", 3)})
        evidence = self.rust.record("credit", 5, "finance")
        denied = lambda: self.assertRaisesRegex(PermissionError, "^Access denied$")
        refuses.append(True)
        with denied():
            self.propose(evidence)
        refuses.clear()
        decision = self.propose(evidence)  # The refused one left no live answer behind.
        refuses.append(True)
        with denied():
            self.collect(decision)
        with denied():
            self.rust.recall("audit", "credit", "at-least", 3, "terms")
        refuses.clear()
        self.refused("not_established", self.rust.recall, "audit", "credit", "at-least", 3, "terms")
        self.assertIs(self.collect(decision), True)  # Nothing was delivered, so it still waited.
        # An ending is kept, and its record comes before any later one.
        decision = self.propose(evidence)
        refuses.append(True)
        self.now = 60
        with denied():
            self.collect(decision)
        refuses.clear()
        self.now = 1
        self.refused("expired", self.collect, decision)
        self.assertEqual([(event["phase"], event["reason"], event["time"]) for event in log[-2:]],
                         [("collect", "expired", 60), ("collect", "expired", 1)])

    def test_an_interrupt_reaches_the_caller_and_releases_nothing(self):
        def interrupt(*_):
            raise KeyboardInterrupt

        evidence = self.rust.record("credit", 5, "finance")
        decision = self.propose(evidence)
        with self.assertRaises(KeyboardInterrupt):
            self.collect(decision, release=interrupt)
        self.assertEqual(self.records[-1]["reason"], "release_refused")
        self.refused("withheld", self.collect, decision)
        rust = _ephemeral_authorization.Declassifier(interrupt, lambda: 0)
        rust.policy({self.RULE})
        with self.assertRaises(KeyboardInterrupt):
            rust.propose("finance", rust.record("credit", 5, "finance"), "at-least", "sales", "terms", "true")
        # The same for the clock: the gate had no reading, so it refused before the caller got the interrupt.
        rust = _ephemeral_authorization.Declassifier(self.records.append, interrupt)
        count = len(self.records)
        with self.assertRaises(KeyboardInterrupt):
            rust.refuse("finance", "propose")
        self.assertEqual([(event["reason"], event["time"]) for event in self.records[count:]],
                         [("malformed_request", None)])

    def test_a_release_check_or_log_that_calls_the_gate_back_releases_nothing(self):
        from rust_binding_suite import stopped

        self.enterContext(stopped(self, Declassifier, KEPT))  # What Python writes here itself is on the kept list.
        gate = Declassifier({self.RULE}, lambda: self.now, lambda channel: channel, engine="rust")
        evidence = gate.record("credit", 5, "finance")
        ask = dict(evidence=evidence, transform="at-least", recipient="sales", purpose="terms", output="true")
        gate.release = lambda held: gate.forget(held.evidence) or True
        decision = gate.propose("finance", ask)["decision"]
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            gate.collect("sales", {"decision": decision})
        self.assertEqual(gate.events[-1]["reason"], "release_refused")
        # A call from inside the check is denied and recorded, and names no internal error.
        gate.release = lambda held: gate.propose("finance", ask)
        decision = gate.propose("finance", ask)["decision"]
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            gate.collect("sales", {"decision": decision})
        self.assertEqual([event["reason"] for event in gate.events[-2:]], ["authority_unavailable", "release_refused"])
        # A policy change from inside the check is refused before it can wait for its own caller.
        gate.release = lambda held: setattr(gate, "policy", set())
        decision = gate.propose("finance", ask)["decision"]
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            gate.collect("sales", {"decision": decision})
        self.assertEqual((gate.events[-1]["reason"], len(gate.policy)), ("release_refused", 1))
        # A clock or a log that calls the gate back gets the same error, so the gate has no reading or no record.
        refused, bare = [], None

        def back(*event):
            try:
                bare.forget("0" * 24)
            except ConnectionError as error:
                refused.append(str(error))
                raise

        bare = _ephemeral_authorization.Declassifier(self.records.append, back)
        with self.assertRaisesRegex(ValueError, "^Invalid authority time$"):
            bare.record("credit", 5, "finance")
        bare = _ephemeral_authorization.Declassifier(back, lambda: 0)
        bare.policy({self.RULE})
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            bare.propose("finance", bare.record("credit", 5, "finance"), "at-least", "sales", "terms", "true")
        self.assertEqual(refused, ["The host cannot decide"] * 2)

    def test_the_gate_reads_its_own_clock_once_for_each_decision(self):
        ticks = iter(range(9))
        rust = _ephemeral_authorization.Declassifier(self.records.append, lambda: next(ticks))
        rust.policy({self.RULE})  # A change of policy is not dated.
        decision = rust.propose("finance", rust.record("credit", 5, "finance"), "at-least", "sales", "terms", "true")
        self.assertEqual(rust.collect("sales", decision, None)[3], 0)  # The value was read at the first reading.
        rust.refuse(None, "recall")
        self.assertEqual([(event["phase"], event["time"]) for event in self.records],
                         [("propose", 1), ("collect", 2), ("recall", 3)])

    def test_a_clock_too_large_to_count_seconds_is_refused(self):
        # Past 2^53 a float skips whole seconds, so an old value could round down to a fresh one.
        gate = Declassifier({self.RULE}, lambda: self.now, lambda channel: channel, engine="rust")
        for self.now in (2 ** 53, 2 ** 53 + 1, 2 ** 60, -2 ** 53, 1.8e308):
            with self.subTest(now=self.now), self.assertRaises(ValueError):
                gate.record("credit", 5, "finance")
        self.now = 2 ** 53 - 400
        evidence = gate.record("credit", 5, "finance")
        ask = dict(evidence=evidence, transform="at-least", recipient="sales", purpose="terms", output="true")
        self.now += 301
        with self.assertRaises(PermissionError):
            gate.propose("finance", ask)
        self.assertEqual(gate.events[-1]["reason"], "stale_evidence")
        self.now -= 1
        self.assertIs(gate.collect("sales", gate.propose("finance", ask))["output"], True)

    def test_policy_rust_cannot_hold_changes_neither(self):
        gate = Declassifier({self.RULE}, lambda: 0, lambda channel: channel, engine="rust")
        for name, value in {"policy": {(*self.RULE[:5], 2 ** 63)}, "protected": {"credit": (0, 2 ** 63)},
                            "reuse": {("sales", "terms", "credit", "at-least", -2 ** 63 - 1)}}.items():
            before = getattr(gate, name)
            with self.subTest(name=name), self.assertRaises(ValueError):
                setattr(gate, name, value)
            self.assertEqual(getattr(gate, name), before)
        with self.assertRaises(ValueError):
            gate.record("credit", 2 ** 63, "finance")
        # The gate checks policy itself too.
        rust, rule = self.rust, self.RULE
        for call, value in ((rust.policy, {("sales", *rule[1:])}), (rust.policy, {rule, (*rule[:5], 4)}),
                            (rust.policy, {("Finance", *rule[1:])}), (rust.policy, {(*rule[:4], "exact", 3)}),
                            (rust.policy, {(*rule[:5], True)}), (rust.protected, {"credit": (5, 5)}),
                            (rust.protected, {"Credit": (0, None)}), (rust.audiences, {"relay": "relay"}),
                            (rust.audiences, {"relay-b": "relay", "relay": "sales"}), (rust.audiences, {"relay": "Bad"}),
                            (rust.reuse, {("sales", "terms", "credit", "exact", 3)}),
                            (rust.reuse, {("Sales", "terms", "credit", "at-least", 3)})):
            with self.subTest(value=value), self.assertRaises(ValueError):
                call(value)
        for terms in (("Credit", 5, "finance"), ("credit", True, "finance"), ("credit", 5, "")):
            with self.subTest(terms=terms), self.assertRaises(ValueError):
                rust.record(*terms)
        self.assertIs(self.collect(self.propose(rust.record("credit", 5, "finance"))), True)

    def test_an_unknown_engine_is_refused(self):
        with self.assertRaisesRegex(ValueError, "Unknown authorization engine"):
            Declassifier(set(), lambda: 0, lambda channel: channel, engine="other")

    def test_a_subclass_cannot_select_rust(self):
        # PFL-208: the compiled gate has its own lifetime, age limit and rules. Those of a subclass would be ignored.
        class Short(Declassifier):
            LIFETIME, MAX_AGE = 10, 30

        class Forced(Declassifier):
            def __init__(self, *args, **options):
                super().__init__(*args, engine="rust", **options)

        quiet = set(), lambda: 0, lambda channel: channel
        for build in (lambda: Short(*quiet, engine="rust"), lambda: Forced(*quiet)):
            with self.assertRaisesRegex(ValueError, "^This declassifier has no Rust engine$"):
                build()
        self.assertEqual(Short(*quiet).LIFETIME, 10)  # The Python engine reads it.

    STRICTER = MappingProxyType({"at-least": lambda value, parameter: value >= parameter + 10})

    def disclosed(self, engine, proposed=0, collected=0, change=lambda gate: None):
        """One answer proposed and collected at these times, on a gate of this engine. The reason of the last record."""
        now = [0]
        gate = Declassifier({self.RULE}, lambda: now[0], lambda channel: channel, engine=engine)
        change(gate)
        evidence = gate.record("credit", 5, "finance")
        ask = dict(evidence=evidence, transform="at-least", recipient="sales", purpose="terms", output="true")
        with suppress(PermissionError):
            now[0] = proposed
            decision = gate.propose("finance", ask)["decision"]
            now[0] = collected
            gate.collect("sales", {"decision": decision})
        return gate.events[-1]["phase"], gate.events[-1]["reason"]

    def test_a_limit_or_a_rule_changed_on_the_class_builds_no_rust_gate(self):
        # PFL-226: the Python engine reads these from the class. Rust has its own and would ignore a changed one, so
        # it builds no gate then. Before, Rust released what the same class refused on Python.
        for name, value, times, reason in (("LIFETIME", 10, (0, 20), ("collect", "expired")),
                                           ("MAX_AGE", 30, (100, 100), ("propose", "stale_evidence")),
                                           ("TRANSFORMS", self.STRICTER, (0, 0), ("propose", "output_mismatch"))):
            with self.subTest(name=name), patch.object(Declassifier, name, value):
                self.assertEqual(self.disclosed("python", *times), reason)
                with self.assertRaisesRegex(ValueError, "^This declassifier has no Rust engine$"):
                    self.disclosed("rust", *times)
        # As shipped, both engines have the same two limits, to the second.
        for engine in ("python", "rust"):
            for times, reason in (((0, Declassifier.LIFETIME - 1), ("collect", "approved")),
                                  ((0, Declassifier.LIFETIME), ("collect", "expired")),
                                  ((Declassifier.MAX_AGE,) * 2, ("collect", "approved")),
                                  ((Declassifier.MAX_AGE + 1,) * 2, ("propose", "stale_evidence"))):
                with self.subTest(engine=engine, times=times):
                    self.assertEqual(self.disclosed(engine, *times), reason)

    def test_a_limit_or_a_rule_of_a_rust_gate_cannot_be_set(self):
        # PFL-226: the Python engine reads one set on the object. Rust has its own, so one set here decides nothing.
        quiet = set(), lambda: 0, lambda channel: channel
        gate = Declassifier(*quiet, engine="rust")
        for name, value in (("LIFETIME", 10), ("MAX_AGE", 10), ("TRANSFORMS", self.STRICTER),
                            ("TRANSFORMS", MappingProxyType({}))):
            with self.subTest(name=name), self.assertRaisesRegex(AttributeError, f"^Rust decides {name}, so it cannot be set$"):
                setattr(gate, name, value)
        python = Declassifier(*quiet)
        python.LIFETIME = 10
        self.assertEqual(python.LIFETIME, 10)  # The Python engine reads it.
        stricter = lambda gate: setattr(gate, "TRANSFORMS", self.STRICTER)
        self.assertEqual(self.disclosed("python", change=stricter), ("propose", "output_mismatch"))
        with self.assertRaises(AttributeError):
            self.disclosed("rust", change=stricter)

    def later(self, engine, name, value, route, *times):
        """As `disclosed`, with one limit changed once the gate exists: on the class, in the gate's own dictionary, or
        past its `__setattr__`."""
        with ExitStack() as undo:
            change = {"class": lambda gate: undo.enter_context(patch.object(Declassifier, name, value)),
                      "dictionary": lambda gate: vars(gate).update({name: value}),
                      "object": lambda gate: object.__setattr__(gate, name, value)}[route]
            return self.disclosed(engine, *times, change)

    def test_a_limit_or_a_rule_changed_after_a_rust_gate_was_built_stops_its_calls(self):
        # PFL-238: the gate asked only when it was built. One changed afterwards was read back by the gate and ignored
        # by Rust, which released what the same class refused on Python. Now the gate asks again at each call.
        changes = (("LIFETIME", 10, (0, 20), ("collect", "expired")),
                   ("MAX_AGE", 30, (100, 100), ("propose", "stale_evidence")),
                   ("TRANSFORMS", self.STRICTER, (0, 0), ("propose", "output_mismatch")))
        for name, value, times, reason in changes:
            for route in ("class", "dictionary", "object"):
                with self.subTest(name=name, route=route):
                    self.assertEqual(self.later("python", name, value, route, *times), reason)
                    with self.assertRaisesRegex(ValueError, "^This declassifier has no Rust engine$"):
                        self.later("rust", name, value, route, *times)
        # Every call of a gate that exists, and what it reads back while the class differs.
        gate = Declassifier({self.RULE}, lambda: 0, lambda channel: channel, engine="rust")
        evidence = gate.record("credit", 5, "finance")
        ask = dict(evidence=evidence, transform="at-least", recipient="sales", purpose="terms", output="true")
        decision = gate.propose("finance", ask)
        calls = {"record": lambda: gate.record("credit", 5, "finance"), "forget": lambda: gate.forget(evidence),
                 "propose": lambda: gate.propose("finance", ask), "collect": lambda: gate.collect("sales", decision),
                 "recall": lambda: gate.recall("sales", dict(source="credit", transform="at-least", threshold="3",
                                                             purpose="terms")),
                 "unverified": lambda: gate.propose(None, ask), "malformed": lambda: gate.collect("sales", {}),
                 "policy": lambda: setattr(gate, "policy", set()), "protected": lambda: setattr(gate, "protected", {}),
                 "audiences": lambda: setattr(gate, "audiences", {}), "reuse": lambda: setattr(gate, "reuse", ())}
        records = len(gate.events)
        for name, value, *_ in changes:
            shipped = getattr(Declassifier, name)
            with patch.object(Declassifier, name, value):
                self.assertIs(getattr(gate, name), shipped)  # Rust's own, not what the class says now.
                for call, make in calls.items():
                    with self.subTest(name=name, call=call):
                        with self.assertRaisesRegex(ValueError, "^This declassifier has no Rust engine$"):
                            make()
        # A subclass that the gate is given once it exists is refused as one that asks for Rust is.
        gate.__class__ = type("Stricter", (Declassifier,), {"_releasable": lambda self, decision: False})
        with self.assertRaisesRegex(ValueError, "^This declassifier has no Rust engine$"):
            gate.collect("sales", decision)
        gate.__class__ = Declassifier
        self.assertEqual((len(gate.events), gate.policy), (records, {self.RULE}))  # Nothing was decided or changed.
        self.assertIs(gate.collect("sales", decision)["output"], True)  # As shipped again, the gate decides again.

    def test_a_value_that_only_says_it_is_the_shipped_one_builds_no_rust_gate(self):
        # PFL-238: the rule compared with `==` and read its table through the class or the object. A value whose
        # `__eq__` always agrees passed it, and a replaced table turned it off.
        quiet = set(), lambda: 0, lambda channel: channel
        agrees = {"__eq__": lambda self, other: True, "__hash__": None}
        for name, value in (("LIFETIME", type("Lax", (int,), agrees)(10)), ("LIFETIME", 60.0),
                            ("TRANSFORMS", type("Lax", (dict,), agrees)(self.STRICTER)),
                            ("TRANSFORMS", MappingProxyType(type("Lax", (dict,), agrees)(self.STRICTER)))):
            with self.subTest(name=name, value=type(value)), patch.object(Declassifier, name, value):
                with self.assertRaisesRegex(ValueError, "^This declassifier has no Rust engine$"):
                    Declassifier(*quiet, engine="rust")
        with (patch.object(Declassifier, "_RUST", MappingProxyType({}), create=True),
              patch.object(Declassifier, "LIFETIME", 10)):
            with self.assertRaisesRegex(ValueError, "^This declassifier has no Rust engine$"):
                Declassifier(*quiet, engine="rust")
        gate = Declassifier(*quiet, engine="rust")
        gate._RUST = {}  # A table on the object decides nothing.
        with self.assertRaisesRegex(AttributeError, "^Rust decides LIFETIME, so it cannot be set$"):
            gate.LIFETIME = 10
        equal = patch.object(Declassifier, "MAX_AGE", int("300"))  # The same whole number in another object.
        with equal:
            self.assertEqual(Declassifier(*quiet, engine="rust").MAX_AGE, 300)

    def test_a_rust_gate_cannot_be_copied(self):
        # PFL-238: a shallow copy shared the compiled gate. A policy set on the copy decided for the first gate, which
        # read back its old one.
        quiet = set(), lambda: 0, lambda channel: channel
        gate = Declassifier(*quiet, engine="rust")
        for copied in (copy.copy, copy.deepcopy, pickle.dumps):
            with self.subTest(copied=copied.__name__):
                with self.assertRaisesRegex(TypeError, "^A copy would share the compiled object$"):
                    copied(gate)
        python = Declassifier({self.RULE}, *quiet[1:])
        twin = copy.copy(python)  # The Python engine has no compiled gate to share.
        twin.policy = set()
        self.assertEqual((python.policy, twin.policy), ({self.RULE}, set()))

    def test_a_policy_set_by_the_release_check_and_one_by_another_thread_do_not_wait_for_each_other(self):
        # As for the mediator: `_adopt` asks the gate before it takes the lock of the copy kept here. Without that, the
        # thread in the release check and the thread that changes the policy each held what the other needed.
        gate = Declassifier({self.RULE}, lambda: 0, lambda channel: channel, engine="rust")
        ask = dict(evidence=gate.record("credit", 5, "finance"), transform="at-least", recipient="sales",
                   purpose="terms", output="true")
        decision, arrived = gate.propose("finance", ask)["decision"], Event()
        other = Thread(target=setattr, args=(gate, "policy", set()), daemon=True)

        def release(held):
            other.start()
            arrived.wait(15)  # The other thread is at the compiled gate now.
            gate.policy = {self.RULE}
            return True

        def collect():
            gate._native = Watched(gate._native, arrived)
            gate.release = release
            with suppress(PermissionError):
                gate.collect("sales", {"decision": decision})

        self.assertTrue(both_end(collect, other), "the two threads wait for each other")
        self.assertEqual((gate.events[-1]["reason"], len(gate.policy)), ("release_refused", 0))

    def test_a_refused_record_never_shows_the_log_error(self):
        gate = Declassifier({self.RULE}, lambda: 0, lambda channel: channel or None, engine="rust")

        class Broken(list):
            def append(self, event):
                raise OSError("private-audit-detail")

        gate.events = Broken()
        evidence = gate.record("credit", 5, "finance")
        with self.assertLogs("authorization", logging.ERROR) as logged:
            for worker, message in ((None, {}), ("finance", {}), ("finance", dict(
                    evidence=evidence, transform="at-least", recipient="sales", purpose="terms", output="true"))):
                with self.assertRaisesRegex(PermissionError, "^Access denied$") as caught:
                    gate.propose(worker, message)
                self.assertTrue(caught.exception.__suppress_context__ or caught.exception.__context__ is None)
        self.assertNotIn("private", "".join(logged.output))
