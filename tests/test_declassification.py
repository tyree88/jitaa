"""P36: an agent may propose a less restricted output. Only the host's policy may approve it."""

import json
import unittest

from authorization import Declassifier
from scenario import LocalWorker, Scenario
from workers import Host


class DeclassificationTests(unittest.TestCase):
    def setUp(self):
        self.lab = Scenario()
        self.specialist, self.sales, self.other = "specialist", "sales", "worker-c"
        self.host = Host(lambda alias: LocalWorker())
        self.addCleanup(self.host.close)
        for alias in (self.specialist, self.sales, self.other):
            self.host.start(alias)
        # The specialist may tell sales whether stock covers order-1001's three units. Nothing more.
        self.policy = {(self.specialist, self.sales, "order-1001", "at-least", 3)}
        self.gate = Declassifier(self.policy, self.lab.clock, self.host.verify)
        # The host's own read of the confidential count. The agent never supplies it.
        self.evidence = self.gate.record("stock-alpha", 5)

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

    def test_only_the_approved_boolean_reaches_the_authorized_recipient(self):
        decision = self.propose()
        self.assertEqual(self.collect(decision), {"output": True, "provenance": {
            "evidence": self.evidence, "source": "stock-alpha", "observed_at": 0, "transform": "at-least",
            "proposer": self.specialist, "purpose": "order-1001"}})
        # Delivered once, and only to the bound recipient.
        self.refused(self.sales, "collect", "already_collected", decision=decision)
        self.refused(self.other, "collect", "not_recipient", decision=self.propose())

    def test_the_output_must_be_exactly_what_the_host_computes(self):
        for output in ("false", "5", json.dumps({"available": True, "count": 5}), "1", '"true"', "true "):
            with self.subTest(output=output):
                self.refused(self.specialist, "propose", "output_mismatch", evidence=self.evidence,
                             transform="at-least", recipient=self.sales, purpose="order-1001", output=output)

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

    def test_unknown_or_withdrawn_evidence_releases_nothing(self):
        self.refused(self.specialist, "propose", "unknown_evidence", evidence="0" * 24, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")
        decision = self.propose()
        self.gate.forget(self.evidence)
        self.refused(self.sales, "collect", "unknown_evidence", decision=decision)

    def test_withdrawing_permission_after_verification_withholds_the_answer(self):
        decision = self.propose()
        self.gate.policy = frozenset()
        self.refused(self.sales, "collect", "not_permitted", decision=decision)
        # Restoring policy later does not revive a decision that was withheld.
        self.gate.policy = frozenset(self.policy)
        self.refused(self.sales, "collect", "withheld", decision=decision)

    def test_a_clock_fault_withholds_and_audit_never_holds_the_output_or_count(self):
        decision = self.propose()
        self.lab.now = float("nan")
        self.refused(self.sales, "collect", "invalid_time", decision=decision)
        self.lab.now = 1
        self.refused(self.sales, "collect", "withheld", decision=decision)
        # Decisions are recorded, never the answer or the confidential count.
        self.assertTrue(all("output" not in event and 5 not in event.values() for event in self.gate.events))
        self.assertEqual({e["principal"] for e in self.gate.events}, {self.specialist, self.sales})

    def test_unverified_or_malformed_calls_are_refused(self):
        def outage(channel):
            raise OSError("verifier down")

        self.gate.verify = outage
        self.refused(self.specialist, "propose", "unverified", evidence=self.evidence, transform="at-least",
                     recipient=self.sales, purpose="order-1001", output="true")
        self.assertIsNone(self.gate.events[-1]["principal"])

    def test_policy_and_evidence_are_validated(self):
        for entry in (("specialist", "sales", "order-1001", "unknown", 3), ("specialist", "sales", "order-1001",
                      "at-least", True), ("specialist", "specialist", "order-1001", "at-least", 3), ("x",)):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                Declassifier({entry}, self.lab.clock, self.host.verify)
        for source, value in (("Bad", 1), ("stock-beta", True), ("stock-beta", float("nan")), ("stock-beta", "5")):
            with self.subTest(source=source, value=value), self.assertRaises(ValueError):
                self.gate.record(source, value)


if __name__ == "__main__":
    unittest.main()
