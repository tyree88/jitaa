"""P36: an agent may propose a less restricted output. Only the host's policy may approve it."""

import hashlib
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from threading import Barrier

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Authority, Conversations, Declassifier
from scenario import LocalWorker, Scenario
from workers import Host


class DeclassificationTests(unittest.TestCase):
    engine = "python"  # The Rust binding suite runs the same cases with "rust".

    def setUp(self):
        self.lab = Scenario()
        self.specialist, self.sales, self.other = "specialist", "sales", "worker-c"
        self.host = Host(lambda alias: LocalWorker())
        self.addCleanup(self.host.close)
        for alias in (self.specialist, self.sales, self.other):
            self.host.start(alias)
        # The specialist may tell sales whether the stock count covers order-1001's three units. Nothing more.
        self.policy = {(self.specialist, self.sales, "order-1001", "stock-alpha", "at-least", 3)}
        self.gate = Declassifier(self.policy, self.lab.clock, self.host.verify, engine=self.engine)
        # The host's own record of the count the specialist read. The agent never supplies it.
        self.evidence = self.gate.record("stock-alpha", 5, self.specialist)

    def send(self, caller, method, **message):
        return self.host.worker(caller).invoke(self.gate, message, method)

    def propose(self, output="true", caller=None, **changes):
        message = dict(evidence=self.evidence, transform="at-least", recipient=self.sales,
                       purpose="order-1001", output=output)
        message.update(changes)
        return self.send(caller or self.specialist, "propose", **message)["decision"]

    def collect(self, decision, caller=None):
        return self.send(caller or self.sales, "collect", decision=decision)

    def refused(self, caller, method, reason, **message):
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.send(caller, method, **message)
        self.assertEqual(self.gate.events[-1]["reason"], reason)

    # principle P36.1
    def test_only_the_approved_boolean_reaches_the_authorized_recipient(self):
        decision = self.propose()
        self.assertEqual(self.collect(decision), {"output": True, "provenance": {
            "evidence": hashlib.sha256(self.evidence.encode()).hexdigest(), "source": "stock-alpha",
            "observed_at": 0, "transform": "at-least", "proposer": self.specialist, "purpose": "order-1001"}})
        # Delivered once, and only to the bound recipient.
        self.refused(self.sales, "collect", "already_collected", decision=decision)
        self.refused(self.other, "collect", "not_recipient", decision=self.propose())

    # principle P10.1 P36.2
    def test_the_output_must_be_exactly_what_the_host_computes(self):
        for output in ("false", "5", json.dumps({"available": True, "count": 5}), "1", '"true"', "true "):
            with self.subTest(output=output):
                self.refused(self.specialist, "propose", "output_mismatch", evidence=self.evidence,
                             transform="at-least", recipient=self.sales, purpose="order-1001", output=output)

    # principle P36.2
    def test_a_self_declared_label_or_other_use_is_refused(self):
        self.refused(self.specialist, "propose", "malformed_request", evidence=self.evidence, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true", label="public")
        for changes in ({"purpose": "order-2002"}, {"recipient": self.other}, {"transform": "exact"},
                        {"caller": self.sales}):
            caller = changes.pop("caller", self.specialist)
            message = dict(evidence=self.evidence, transform="at-least", recipient=self.sales,
                           purpose="order-1001", output="true")
            message.update(changes)
            with self.subTest(changes=changes, caller=caller):
                self.refused(caller, "propose", "not_permitted", **message)

    # principle P36
    def test_unknown_or_withdrawn_evidence_releases_nothing(self):
        self.refused(self.specialist, "propose", "unknown_evidence", evidence="0" * 24, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")
        # Policy is checked before evidence, so an unpermitted caller learns nothing about it.
        self.refused(self.other, "propose", "not_permitted", evidence="0" * 24, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")
        decision = self.propose()
        self.gate.forget(self.evidence)
        self.refused(self.sales, "collect", "unknown_evidence", decision=decision)

    # principle P36.3
    def test_withdrawing_permission_after_verification_withholds_the_answer(self):
        decision = self.propose()
        self.gate.policy = frozenset()
        self.refused(self.sales, "collect", "not_permitted", decision=decision)
        # Restoring policy later does not revive a decision that was withheld.
        self.gate.policy = frozenset(self.policy)
        self.refused(self.sales, "collect", "withheld", decision=decision)

    # principle P14.1 P36
    def test_a_clock_fault_withholds_and_audit_never_holds_the_output_or_count(self):
        decision = self.propose()
        self.lab.now = float("nan")
        self.refused(self.sales, "collect", "invalid_time", decision=decision)
        self.lab.now = 1
        self.refused(self.sales, "collect", "withheld", decision=decision)
        # Decisions are recorded, never the answer or the confidential count.
        self.assertTrue(all("output" not in event and 5 not in event.values()
                            and not any(value is True or value is False for value in event.values())
                            for event in self.gate.events))
        approved = next(e for e in self.gate.events if e["phase"] == "propose" and e["verdict"] == "allow")
        self.assertEqual((approved["recipient"], approved["purpose"], approved["source"]),
                         (self.sales, "order-1001", "stock-alpha"))
        self.assertEqual({e["principal"] for e in self.gate.events}, {self.specialist, self.sales})

    # principle P36
    def test_unverified_or_malformed_calls_are_refused(self):
        def outage(channel):
            raise OSError("verifier down")

        self.gate.verify = outage
        self.refused(self.specialist, "propose", "unverified", evidence=self.evidence, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")
        self.assertIsNone(self.gate.events[-1]["principal"])

    # principle P14.1
    def test_any_verifier_fault_refuses_without_identity(self):
        for error in (RuntimeError("down"), ValueError("bad"), KeyError("channel")):
            def broken(channel, error=error):
                raise error

            with self.subTest(error=error):
                self.gate.verify = broken
                self.refused(self.specialist, "propose", "unverified", evidence=self.evidence, transform="at-least",
                             recipient=self.sales, purpose="order-1001", output="true")
                self.assertIsNone(self.gate.events[-1]["principal"])

    # principle P36
    def test_a_release_that_changes_what_it_releases_delivers_nothing(self):
        delivered = []
        nested = []

        def nest(decision):
            if nested:  # The inner call releases its own decision.
                return True
            nested.append(decision)
            with suppress(Exception):  # The compiled gate refuses a call back into itself.
                delivered.append(gate.collect(self.host.worker(self.sales).channel, {"decision": ref[0]}))
            return bool(delivered)

        def forget(decision):
            gate.forget(decision.evidence)
            return True

        def withdraw(decision):
            gate.policy = frozenset()
            return True

        for name, release in (("forget", forget), ("policy", withdraw), ("nested collect", nest)):
            with self.subTest(callback=name):
                ref, delivered[:], nested[:] = [], [], []
                gate = Declassifier(self.policy, self.lab.clock, self.host.verify, release=release, engine=self.engine)
                gate.reuse = {(self.other, "order-1001", "stock-alpha", "at-least", 3)}
                self.gate, self.evidence = gate, gate.record("stock-alpha", 5, self.specialist)
                ref.append(self.propose())
                with self.assertRaises(PermissionError):
                    self.collect(ref[0])
                self.assertEqual(gate.events[-1]["reason"], "release_refused")
                self.assertLessEqual(len(delivered), 1)
                if not delivered:
                    self.refused(self.other, "recall", "not_established", source="stock-alpha",
                                 transform="at-least", threshold="3", purpose="order-1001")

    # principle P14.1
    def test_a_clock_too_large_to_count_seconds_refuses_evidence(self):
        for self.lab.now in (2 ** 53, -2 ** 53):
            with self.subTest(now=self.lab.now), self.assertRaises(ValueError):
                self.gate.record("stock-alpha", 5, self.specialist)

    def protect(self, value=3):
        """Two specialists read the same stock count; its exact value is confidential for sales."""
        self.host.start("specialist-b")
        self.gate.policy = {(self.specialist, self.sales, "order-1001", "stock-alpha", "at-least", 3),
                            ("specialist-b", self.sales, "order-1002", "stock-alpha", "at-least", 4),
                            ("specialist-b", self.sales, "order-1003", "stock-beta", "at-least", 4)}
        # Counts are never below zero; that floor is part of what the recipient could know.
        self.gate.protected = {"stock-alpha": (0, None)}
        return (self.gate.record("stock-alpha", value, self.specialist),
                self.gate.record("stock-alpha", value, "specialist-b"))

    def answer(self, which, evidence, collect=True):
        caller, purpose, output = ((self.specialist, "order-1001", "true") if which == "three"
                                   else ("specialist-b", "order-1002", "false"))
        decision = self.propose(output, caller, evidence=evidence, purpose=purpose)
        return self.collect(decision)["output"] if collect else decision

    # principle P33.1
    def test_a_recipient_never_learns_a_protected_exact_value(self):
        # P33: "at least three" and "not at least four" together reveal the count is exactly three.
        for first, second in (("three", "four"), ("four", "three")):
            with self.subTest(first=first):
                self.setUp()
                evidence = dict(zip(("three", "four"), self.protect()))
                self.answer(first, evidence[first])
                caller = self.specialist if second == "three" else "specialist-b"
                purpose = "order-1001" if second == "three" else "order-1002"
                self.refused(caller, "propose", "inference_limit", evidence=evidence[second], transform="at-least",
                             recipient=self.sales, purpose=purpose, output="true" if second == "three" else "false")

    # principle P33.2
    def test_a_pending_decision_counts_and_concurrent_proposals_admit_one(self):
        three, four = self.protect()
        self.answer("three", three, collect=False)
        self.refused("specialist-b", "propose", "inference_limit", evidence=four, transform="at-least",
                     recipient=self.sales, purpose="order-1002", output="false")
        self.setUp()
        three, four = self.protect()
        start = Barrier(2)

        def race(which, evidence):
            start.wait(5)
            try:
                return self.answer(which, evidence, collect=False)
            except PermissionError:
                return None

        with ThreadPoolExecutor(2) as executor:
            decisions = list(executor.map(race, ("three", "four"), (three, four)))
        self.assertEqual(sum(decision is not None for decision in decisions), 1)

    # principle P33
    def test_only_what_the_recipient_could_learn_counts(self):
        three, four = self.protect()
        first = self.answer("three", three, collect=False)
        self.lab.now = Declassifier.LIFETIME
        # The first answer expired undelivered, so sales learned nothing from it.
        self.refused(self.sales, "collect", "expired", decision=first)
        self.assertIs(self.answer("four", four), False)
        # Another source is not protected, so its answers are not combined.
        beta = self.gate.record("stock-beta", 3, "specialist-b")
        self.assertIs(self.collect(self.propose("false", "specialist-b", evidence=beta, purpose="order-1003"))["output"],
                      False)

    # principle P34.1
    def test_a_relay_to_the_same_recipient_shares_its_limit(self):
        # P34: two reviews with no contact; one answer reaches sales through a relay the host knows serves sales.
        three, four = self.protect()
        self.host.start("relay")
        self.gate.policy = self.gate.policy | {("specialist-b", "relay", "order-1002", "stock-alpha", "at-least", 4)}
        self.answer("three", three)
        message = dict(evidence=four, transform="at-least", recipient="relay", purpose="order-1002", output="false")
        self.gate.audiences = {"relay": self.sales}
        self.refused("specialist-b", "propose", "inference_limit", **message)
        # The relay's own answers count toward sales too, in the other direction.
        self.setUp()
        three, four = self.protect()
        self.host.start("relay")
        self.gate.policy = self.gate.policy | {("specialist-b", "relay", "order-1002", "stock-alpha", "at-least", 4)}
        self.gate.audiences = {"relay": self.sales}
        self.assertIs(self.collect(self.propose("false", "specialist-b", evidence=four, recipient="relay",
                                                purpose="order-1002"), caller="relay")["output"], False)
        self.refused(self.specialist, "propose", "inference_limit", evidence=three, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")

    # principle P34.2
    def test_a_relay_limit_applies_only_to_its_protected_fact(self):
        three, _ = self.protect()
        self.host.start("relay")
        self.gate.policy = self.gate.policy | {("specialist-b", "relay", "order-1003", "stock-beta", "at-least", 4)}
        self.gate.audiences = {"relay": self.sales}
        self.answer("three", three)
        # Another product is not limited by stock-alpha's answers, even through the relay.
        beta = self.gate.record("stock-beta", 3, "specialist-b")
        self.assertIs(self.collect(self.propose("false", "specialist-b", evidence=beta, recipient="relay",
                                                purpose="order-1003"), caller="relay")["output"], False)

    def recall(self, caller, threshold, purpose="order-1001", source="stock-alpha"):
        return self.send(caller, "recall", source=source, transform="at-least", threshold=str(threshold),
                         purpose=purpose)

    # principle P09.1
    def test_a_retained_finding_answers_later_after_its_worker_exits(self):
        # P09: sales collected "at least three"; the specialist then exits. Worker C may reuse the finding.
        self.collect(self.propose())
        self.host.retire(self.specialist)
        self.gate.reuse = {(self.other, "order-1001", "stock-alpha", "at-least", 3),
                           (self.other, "order-1001", "stock-alpha", "at-least", 2),
                           (self.other, "order-1001", "stock-alpha", "at-least", 5)}
        self.assertEqual(self.recall(self.other, 3), {"output": True, "provenance": {
            "source": "stock-alpha", "observed_at": 0, "transform": "at-least"}})
        # At least three implies at least two, but cannot establish five.
        self.assertIs(self.recall(self.other, 2)["output"], True)
        self.refused(self.other, "recall", "not_established", source="stock-alpha", transform="at-least",
                     threshold="5", purpose="order-1001")

    # principle P09.2 P09.3
    def test_reuse_is_withheld_after_a_purpose_change_or_withdrawal_or_when_stale(self):
        self.collect(self.propose())
        self.gate.reuse = {(self.other, "order-1001", "stock-alpha", "at-least", 3)}
        self.refused(self.other, "recall", "not_permitted", source="stock-alpha", transform="at-least",
                     threshold="3", purpose="order-2002")
        self.refused(self.sales, "recall", "not_permitted", source="stock-alpha", transform="at-least",
                     threshold="3", purpose="order-1001")
        self.lab.now = Declassifier.MAX_AGE + 1
        self.refused(self.other, "recall", "stale_evidence", source="stock-alpha", transform="at-least",
                     threshold="3", purpose="order-1001")
        self.lab.now = 1
        self.gate.reuse = frozenset()
        # The finding is still accurate, but permission was withdrawn.
        self.refused(self.other, "recall", "not_permitted", source="stock-alpha", transform="at-least",
                     threshold="3", purpose="order-1001")

    # principle P09
    def test_reuse_counts_toward_a_protected_limit_and_reveals_no_count(self):
        three, four = self.protect()
        # Worker C received "not at least four"; the host retains that finding.
        self.gate.policy = self.gate.policy | {("specialist-b", self.other, "order-1002", "stock-alpha", "at-least", 4)}
        self.collect(self.propose("false", "specialist-b", evidence=four, recipient=self.other, purpose="order-1002"),
                     caller=self.other)
        self.answer("three", three)
        # Reusing it for sales would pin the protected count with sales' own "at least three".
        self.gate.reuse = {(self.sales, "order-1002", "stock-alpha", "at-least", 4)}
        self.refused(self.sales, "recall", "inference_limit", source="stock-alpha", transform="at-least",
                     threshold="4", purpose="order-1002")
        self.assertTrue(all(3 not in event.values() and 4 not in event.values() for event in self.gate.events
                            if event["phase"] == "recall"))
        for message in ({}, {"source": "stock-alpha", "transform": "at-least", "threshold": "x", "purpose": "p"},
                        {"source": "stock-alpha", "transform": "at-least", "threshold": "-1", "purpose": "p"}):
            with self.subTest(message=message), self.assertRaises(PermissionError):
                self.send(self.other, "recall", **message)
            self.assertEqual(self.gate.events[-1]["reason"], "malformed_request")

    # principle P34 P36
    def test_policy_and_evidence_are_validated(self):
        for entry in (("specialist", "sales", "order-1001", "stock-alpha", "unknown", 3),
                      ("specialist", "sales", "order-1001", "stock-alpha", "at-least", True),
                      ("specialist", "specialist", "order-1001", "stock-alpha", "at-least", 3),
                      ("specialist", "sales", "order-1001", "at-least", 3), ("x",)):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                Declassifier({entry}, self.lab.clock, self.host.verify, engine=self.engine)
        for source, value, reader in (("Bad", 1, "specialist"), ("stock-beta", True, "specialist"),
                                      ("stock-beta", float("nan"), "specialist"), ("stock-beta", "5", "specialist"),
                                      ("stock-beta", 5, None), ("stock-beta", 5, "Bad")):
            with self.subTest(source=source, value=value, reader=reader), self.assertRaises(ValueError):
                self.gate.record(source, value, reader)
        with self.assertRaises(TypeError):
            Declassifier.TRANSFORMS["exact"] = lambda value, parameter: value
        for protected in ({"Bad": (0, None)}, {1: (0, None)}, {"": (0, None)}, {"stock-alpha"},
                          {"stock-alpha": (0,)}, {"stock-alpha": (5, 5)}, {"stock-alpha": ("0", None)},
                          {"stock-alpha": (True, None)}):
            with self.subTest(protected=protected), self.assertRaises(ValueError):
                self.gate.protected = protected
        for reuse in ({("sales", "order-1001", "stock-alpha", "exact", 3)}, {("sales", "order-1001", "stock-alpha")},
                      {("sales", "order-1001", "stock-alpha", "at-least", True)}):
            with self.subTest(reuse=reuse), self.assertRaises(ValueError):
                self.gate.reuse = reuse
        for audiences in ({"relay": "Bad"}, {1: "sales"}, {"relay": "relay"}, [("relay", "sales")],
                          {"relay-b": "relay", "relay": "sales"}, {"relay": "sales", "sales": "relay"}):
            with self.subTest(audiences=audiences), self.assertRaises(ValueError):
                self.gate.audiences = audiences
        self.gate.audiences = {"relay": self.sales}
        with self.assertRaises(TypeError):
            self.gate.audiences["other"] = self.sales

    def test_a_refusal_does_not_depend_on_the_protected_value(self):
        # Sales holds "at least three". Whether "at least four" is answered must not tell sales the count.
        for value in (3, 5):
            with self.subTest(value=value):
                self.setUp()
                three, four = self.protect(value)
                self.answer("three", three)
                self.refused("specialist-b", "propose", "inference_limit", evidence=four, transform="at-least",
                             recipient=self.sales, purpose="order-1002", output=json.dumps(value >= 4))

    def test_the_lowest_possible_value_counts(self):
        # A count of zero is pinned by "not at least one" alone, so that question is never answered.
        for value in (0, 5):
            with self.subTest(value=value):
                self.setUp()
                self.protect()
                self.gate.policy = self.gate.policy | {(self.specialist, self.sales, "order-1005", "stock-alpha",
                                                        "at-least", 1)}
                evidence = self.gate.record("stock-alpha", value, self.specialist)
                self.refused(self.specialist, "propose", "inference_limit", evidence=evidence, transform="at-least",
                             recipient=self.sales, purpose="order-1005", output=json.dumps(value >= 1))

    def test_release_rechecks_the_limit_with_current_policy(self):
        for change in ("protected", "audiences"):
            with self.subTest(change=change):
                self.setUp()
                three, four = self.protect()
                self.gate.protected = {}
                self.host.start("relay")
                self.gate.policy = self.gate.policy | {("specialist-b", "relay", "order-1002", "stock-alpha",
                                                        "at-least", 4)}
                first = self.answer("three", three, collect=False)
                if change == "protected":
                    second = self.answer("four", four, collect=False)
                    self.gate.protected = {"stock-alpha": (0, None)}
                    caller = self.sales
                else:
                    self.gate.protected = {"stock-alpha": (0, None)}
                    second = self.propose("false", "specialist-b", evidence=four, recipient="relay",
                                          purpose="order-1002")
                    self.gate.audiences = {"relay": self.sales}
                    caller = "relay"
                delivered = []
                for decision, who in ((first, self.sales), (second, caller)):
                    try:
                        delivered.append(self.collect(decision, caller=who)["output"])
                    except PermissionError:
                        pass
                self.assertLessEqual(len(delivered), 1)

    def test_an_expired_decision_never_returns_when_the_clock_steps_back(self):
        three, four = self.protect()
        first = self.answer("three", three, collect=False)
        self.lab.now = Declassifier.LIFETIME
        # Nobody touched the expired answer, so it no longer counts and "not at least four" is released.
        self.assertIs(self.answer("four", four), False)
        self.lab.now = 1
        self.refused(self.sales, "collect", "expired", decision=first)

    def test_a_contradicting_answer_is_refused(self):
        three, _ = self.protect()
        self.answer("three", three)
        # The count later falls to one; "not at least two" would contradict "at least three".
        self.gate.policy = self.gate.policy | {("specialist-b", self.sales, "order-1004", "stock-alpha", "at-least", 2)}
        lower = self.gate.record("stock-alpha", 1, "specialist-b")
        self.refused("specialist-b", "propose", "inference_limit", evidence=lower, transform="at-least",
                     recipient=self.sales, purpose="order-1004", output="false")

    def test_unprotected_answers_are_not_combined(self):
        three, four = self.protect()
        self.gate.protected = {}
        self.assertEqual((self.answer("three", three), self.answer("four", four)), (True, False))

    def test_a_recalled_answer_counts_toward_later_proposals(self):
        three, four = self.protect()
        self.gate.policy = self.gate.policy | {("specialist-b", self.other, "order-1002", "stock-alpha", "at-least", 4)}
        self.collect(self.propose("false", "specialist-b", evidence=four, recipient=self.other, purpose="order-1002"),
                     caller=self.other)
        self.gate.reuse = {(self.sales, "order-1002", "stock-alpha", "at-least", 4)}
        self.assertIs(self.recall(self.sales, 4, purpose="order-1002")["output"], False)
        self.refused(self.specialist, "propose", "inference_limit", evidence=three, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")
        # Permission is checked before findings: no permission and no finding still reads as not permitted.
        self.refused(self.sales, "recall", "not_permitted", source="stock-unknown", transform="at-least",
                     threshold="1", purpose="order-1001")

    def test_recall_answers_only_from_the_newest_unwithdrawn_findings(self):
        self.collect(self.propose())
        self.gate.reuse = {(self.other, "order-1001", "stock-alpha", "at-least", 3)}
        self.gate.forget(self.evidence)
        self.refused(self.other, "recall", "not_established", source="stock-alpha", transform="at-least",
                     threshold="3", purpose="order-1001")
        # A newer observation replaces an older one, even when it answers a different question.
        self.setUp()
        self.collect(self.propose())
        self.host.start("specialist-b")
        self.gate.policy = self.gate.policy | {("specialist-b", self.sales, "order-1002", "stock-alpha", "at-least", 4)}
        self.lab.now = 100
        empty = self.gate.record("stock-alpha", 0, "specialist-b")
        self.collect(self.propose("false", "specialist-b", evidence=empty, purpose="order-1002"))
        self.gate.reuse = {(self.other, "order-1001", "stock-alpha", "at-least", 3)}
        self.refused(self.other, "recall", "not_established", source="stock-alpha", transform="at-least",
                     threshold="3", purpose="order-1001")
        # Two observations from the same moment that disagree establish nothing.
        self.setUp()
        self.collect(self.propose())
        self.host.start("specialist-b")
        self.gate.policy = self.gate.policy | {("specialist-b", self.sales, "order-1002", "stock-alpha", "at-least", 2)}
        low = self.gate.record("stock-alpha", 1, "specialist-b")
        self.collect(self.propose("false", "specialist-b", evidence=low, purpose="order-1002"))
        self.gate.reuse = {(self.other, "order-1001", "stock-alpha", "at-least", 3)}
        self.refused(self.other, "recall", "not_established", source="stock-alpha", transform="at-least",
                     threshold="3", purpose="order-1001")

    def test_a_relayed_answer_stays_with_its_recipient_after_the_mapping_changes(self):
        three, four = self.protect()
        self.host.start("relay")
        self.gate.policy = self.gate.policy | {("specialist-b", "relay", "order-1002", "stock-alpha", "at-least", 4)}
        self.gate.audiences = {"relay": self.sales}
        self.collect(self.propose("false", "specialist-b", evidence=four, recipient="relay", purpose="order-1002"),
                     caller="relay")
        self.gate.audiences = {}
        self.refused(self.specialist, "propose", "inference_limit", evidence=three, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")

    # principle P36
    def test_policy_binds_the_source_and_the_reader(self):
        # Evidence from another source, even one the specialist read, does not fit this policy.
        salary = self.gate.record("salary-ceo", 250000, self.specialist)
        self.refused(self.specialist, "propose", "not_permitted", evidence=salary, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")
        # A permitted proposer that did not read the evidence cannot use it.
        self.gate.policy = self.policy | {(self.sales, self.other, "order-9", "stock-alpha", "at-least", 6)}
        self.refused(self.sales, "propose", "unknown_evidence", evidence=self.evidence, transform="at-least",
                     recipient=self.other, purpose="order-9", output="false")

    # principle P36
    def test_provenance_cannot_be_used_as_evidence(self):
        provenance = self.collect(self.propose())["provenance"]["evidence"]
        self.assertNotEqual(provenance, self.evidence)
        self.refused(self.specialist, "propose", "malformed_request", evidence=provenance, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")

    # principle P36
    def test_one_live_decision_per_question_and_a_bounded_output(self):
        first = self.propose()
        self.refused(self.specialist, "propose", "already_decided", evidence=self.evidence, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")
        self.collect(first)
        # Once collected, a new proposal replaces the old decision instead of adding to it.
        for _ in range(5):
            replaced, first = first, self.propose()
            self.refused(self.sales, "collect", "unknown_decision", decision=replaced)
            self.collect(first)
        self.refused(self.specialist, "propose", "malformed_request", evidence=self.evidence, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="t" * 300)

    # principle P36
    def test_decisions_expire_and_evidence_has_a_maximum_age(self):
        decision = self.propose()
        self.lab.now = Declassifier.LIFETIME
        self.refused(self.sales, "collect", "expired", decision=decision)
        # Expiry is final: the decision stays expired even if the clock steps back.
        self.lab.now = 1
        self.refused(self.sales, "collect", "expired", decision=decision)
        # The age is checked again at collection: an answer approved in time rests on evidence that has grown too old.
        self.lab.now = Declassifier.MAX_AGE
        late = self.propose()
        self.lab.now = Declassifier.MAX_AGE + 1
        self.refused(self.sales, "collect", "stale_evidence", decision=late)
        self.refused(self.specialist, "propose", "stale_evidence", evidence=self.evidence, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")

    # principle P36
    def test_release_rechecks_the_hosts_restrictions(self):
        authority = Authority(set(), self.lab.clock)
        authority.stewards = {("organization", "organization", "alpha")}

        def releasable(decision):
            return not any(resource == decision.source for _, resource in authority._restrictions)

        gate = Declassifier({(self.specialist, self.sales, "order-1001", "alpha", "at-least", 3)},
                            self.lab.clock, self.host.verify, release=releasable, engine=self.engine)
        evidence = gate.record("alpha", 5, self.specialist)
        decision = self.host.worker(self.specialist).invoke(gate, dict(
            evidence=evidence, transform="at-least", recipient=self.sales, purpose="order-1001", output="true"),
            "propose")["decision"]
        authority.restrict("organization", "organization", "alpha")
        with self.assertRaises(PermissionError):
            self.host.worker(self.sales).invoke(gate, {"decision": decision}, "collect")
        self.assertEqual(gate.events[-1]["reason"], "release_refused")
        authority.lift("organization", "organization", "alpha")
        with self.assertRaises(PermissionError):
            self.host.worker(self.sales).invoke(gate, {"decision": decision}, "collect")
        self.assertEqual(gate.events[-1]["reason"], "withheld")

    # principle P36.1
    def test_another_worker_cannot_spoil_a_decision(self):
        decision = self.propose()
        self.refused(self.other, "collect", "not_recipient", decision=decision)
        self.refused(self.specialist, "collect", "not_recipient", decision=decision)
        self.assertEqual(self.collect(decision)["output"], True)

    # principle P36.3
    def test_a_changed_threshold_withholds_the_answer(self):
        decision = self.propose()
        self.gate.policy = {(self.specialist, self.sales, "order-1001", "stock-alpha", "at-least", 4)}
        self.refused(self.sales, "collect", "not_permitted", decision=decision)

    # principle P36
    def test_any_clock_fault_refuses_proposals_and_withholds_releases(self):
        for fault in (RuntimeError, 10 ** 400, float("inf")):
            with self.subTest(fault=fault):
                def broken():
                    if isinstance(fault, type):
                        raise fault("clock")
                    return fault
                self.gate.clock = broken
                self.refused(self.specialist, "propose", "invalid_time", evidence=self.evidence, transform="at-least",
                             recipient=self.sales, purpose="order-1001", output="true")
        self.gate.clock = self.lab.clock
        decision = self.propose()
        self.gate.clock = broken
        self.refused(self.sales, "collect", "invalid_time", decision=decision)
        self.gate.clock = self.lab.clock
        self.refused(self.sales, "collect", "withheld", decision=decision)


class CollaborationTests(unittest.TestCase):
    """P41: sales asks finance for a bounded determination instead of reading credit records."""

    engine = "python"

    def setUp(self):
        self.lab = Scenario()
        self.owner = self.lab.owner
        self.host = Host(lambda alias: LocalWorker())
        self.addCleanup(self.host.close)
        for alias in ("finance", "sales", "assistant"):
            self.host.start(alias)
        # Net-60 terms are approved when the customer's credit score is at least 720. The score is protected.
        self.gate = Declassifier({("finance", "sales", "net-60", "credit-acme", "at-least", 720),
                                  ("finance", "assistant", "net-60-check", "credit-acme", "at-least", 721)},
                                 self.lab.clock, self.host.verify, engine=self.engine)
        self.gate.protected = {"credit-acme": (300, 850)}  # Scores fall in this published range.
        self.evidence = self.gate.record("credit-acme", 720, "finance")

    def send(self, caller, method, **message):
        return self.host.worker(caller).invoke(self.gate, message, method)

    def ask_finance(self, recipient, purpose, output):
        decision = self.send("finance", "propose", evidence=self.evidence, transform="at-least",
                             recipient=recipient, purpose=purpose, output=output)["decision"]
        return self.send(recipient, "collect", decision=decision)

    # principle P41.1
    def test_sales_gets_the_approved_option_without_credit_access(self):
        authority = Authority({(self.owner, "finance", "credit-acme")}, self.lab.clock)
        with self.assertRaises(PermissionError):
            authority.approve(self.owner, worker="sales", action="metadata.read", resource="credit-acme",
                              recipient="sales", duration=30, request_key="direct")
        answer = self.ask_finance("sales", "net-60", "true")
        self.assertIs(answer["output"], True)
        provenance = dict(answer["provenance"])
        # The evidence digest is random hex and can contain any digits (PFL-109). Nothing else may carry the score.
        self.assertRegex(provenance.pop("evidence"), "^[0-9a-f]{64}$")
        self.assertNotIn("720", json.dumps({**answer, "provenance": provenance}))

    # principle P41.2
    def test_finance_withholds_the_score_even_when_sales_asks_through_another_agent(self):
        self.ask_finance("sales", "net-60", "true")
        self.gate.audiences = {"assistant": "sales"}
        # "Not at least 721" after "at least 720" would pin the score, so the relayed question is refused.
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.ask_finance("assistant", "net-60-check", "false")
        self.assertEqual(self.gate.events[-1]["reason"], "inference_limit")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.send("finance", "propose", evidence=self.evidence, transform="exact", recipient="sales",
                      purpose="net-60", output="720")

    # principle P41.3
    def test_discussing_an_option_commits_nothing(self):
        talk = Conversations({(self.owner, "sales", "finance")}, self.lab.clock, self.host.verify)
        conversation = talk.permit(self.owner, "sales", "finance", "net-60", 30)
        self.host.worker("sales").invoke(talk, dict(conversation=conversation, text="Could we offer net-60?"), "ask")
        self.host.worker("finance").invoke(talk, {}, "receive")
        self.host.worker("finance").invoke(talk, dict(conversation=conversation, text="Probably."), "reply")
        # A message is not a decision: nothing was approved, retained or released for sales to rely on.
        self.gate.reuse = {("sales", "net-60", "credit-acme", "at-least", 720)}
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.send("sales", "recall", source="credit-acme", transform="at-least", threshold="720",
                      purpose="net-60")
        self.assertEqual(self.gate.events[-1]["reason"], "not_established")
        self.assertFalse(any(event["phase"] == "propose" for event in self.gate.events))

if __name__ == "__main__":
    unittest.main()
