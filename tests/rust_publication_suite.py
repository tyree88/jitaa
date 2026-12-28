"""Findings from ordinary approved reads, published by the compiled host alone. rust_binding_suite.py loads these cases."""

import unittest
from collections import Counter

import _ephemeral_authorization
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Authority, Capability, MetadataTool, binding
from scenario import LocalWorker, Scenario
from workers import Host

REGION = Capability("region", 1, ("region",))
CONFIGURATION = {"source": "synthetic"}
ADAPTER = binding("lab", CONFIGURATION)
STEWARD = ("steward", "owner", "alpha")
FIELDS = {"worker-a": ("alpha", "east"), "worker-b": ("beta", "west")}  # What each reads, and the finding it supports.


class RustPublicationTests(unittest.TestCase):
    """#132: a finding needs a decision of its own after its read. Two client processes send real requests, and no
    Python check stands behind the answers. The read of `worker-a` is pinned to a definition and its adapter. The
    independent `worker-b` publishes in every case."""

    def run(self, result=None):
        from rust_binding_suite import KEPT, stopped  # That suite collects this one.

        with stopped(self, Authority, KEPT):
            return super().run(result)

    def setUp(self):
        self.host = Host(lambda alias: LocalWorker(), bindings=_ephemeral_authorization.Workers())
        self.addCleanup(self.host.close)
        for alias in FIELDS:
            self.host.start(alias)

    def open(self):
        """A new authority for the same two processes, with one grant for each."""
        self.lab, self.counts = Scenario(), Counter()
        self.auth = Authority({(self.lab.owner, alias, resource) for alias, (resource, _) in FIELDS.items()},
                              self.lab.clock, engine="rust", stewards={STEWARD}, capabilities=[REGION],
                              adapters={ADAPTER: {REGION.digest}})
        self.assertIs(type(self.auth._host), _ephemeral_authorization.Host)
        self.tool = MetadataTool(self.auth, self.host.verify, self.provider, field="region", adapter="lab",
                                 configuration=CONFIGURATION, store=self.lab)
        self.interrupt = lambda: None
        self.task = self.auth.task(self.lab.owner)
        self.handles = {"worker-a": self.approve("worker-a", capability=REGION.reference, task=self.task),
                        "worker-b": self.approve("worker-b", duration=300)}

    def approve(self, alias, **changes):
        fields = dict(worker=alias, recipient=alias, resource=FIELDS[alias][0], action="metadata.read", duration=60,
                      request_key=alias)
        return self.auth.approve(self.lab.owner, **{**fields, **changes})

    def provider(self, resource, request_id):
        self.counts["worker-a" if resource == "alpha" else "worker-b", "read"] += 1
        result = self.lab.metadata(resource, request_id)
        self.interrupt()
        return result

    def read(self, alias):
        """The worker process asks on its own channel. Returns the ID that the provider was given for the read."""
        resource, region = FIELDS[alias]
        reply = self.host.worker(alias).invoke(
            self.tool, dict(action="metadata.read", resource=resource, handle=self.handles[alias]))
        self.assertEqual(reply, {"region": region})  # What the process itself received.
        self.counts[alias, "release"] += 1
        return self.lab.calls[-1][1]

    def publish(self, alias, request_id, **changes):
        finding = dict(handle=self.handles[alias], worker=self.host.verify(self.host.worker(alias).channel),
                       recipient=alias, request_id=request_id, claim=FIELDS[alias][1], computed=FIELDS[alias][1],
                       adapter=ADAPTER if alias == "worker-a" else None)
        self.auth.publish(**{**finding, **changes})
        self.counts[alias, "finding"] += 1

    def effects(self, alias="worker-a"):
        """Provider calls, results that reached the worker, and findings. The log must tell the same story."""
        counted = tuple(self.counts[alias, step] for step in ("read", "release", "finding"))
        allowed = Counter(event["phase"] for event in self.auth.events
                          if event["principal"] == alias and event["decision"] == "allow")
        self.assertEqual(tuple(allowed[phase] for phase in ("invoke", "release", "publish")), counted)
        return counted

    def refused(self, reason, request_id, **changes):
        before = len(self.auth.events)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.publish("worker-a", request_id, **changes)
        self.assertEqual([(event["phase"], event["reason"], event["request_id"]) for event in self.auth.events[before:]],
                         [("publish", reason, request_id)])

    def peer_publishes(self):
        self.publish("worker-b", self.read("worker-b"))
        self.assertEqual(self.effects("worker-b"), (1, 1, 1))
        self.assertEqual([(event["phase"], event["reason"], event["principal"]) for event in self.auth.events[-2:]],
                         [("publish", "approved", "worker-b"), ("completed", "approved", self.lab.owner)])

    def test_a_cancellation_stops_whatever_has_not_happened_yet(self):
        for step, expected in enumerate(((0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 1, 1))):
            with self.subTest(step=step):
                self.open()
                cancel = lambda: self.auth.close(self.lab.owner, self.handles["worker-a"], "cancelled")
                if step == 0:
                    cancel()
                self.interrupt = cancel if step == 1 else self.interrupt
                try:
                    request_id = self.read("worker-a")
                    if step == 2:
                        cancel()
                    self.publish("worker-a", request_id)
                except PermissionError:
                    self.assertLess(step, 3)
                self.interrupt = lambda: None
                self.assertEqual(cancel(), "completed" if step == 3 else "cancelled")  # The first ending stays.
                self.assertEqual(self.effects(), expected)
                self.peer_publishes()

    def test_a_change_after_the_release_stops_the_finding_and_not_its_peer(self):
        def resumed():
            self.auth.suspend(*STEWARD)
            self.auth.lift(*STEWARD)
            self.auth.resume(self.lab.owner, self.handles["worker-a"])

        def narrowed():
            self.auth.narrower = {"alpha": "require"}
            self.auth.settle(self.lab.owner, "alpha")

        def failed():
            self.auth.recovery = {"alpha": "review"}

            def broken():
                raise ConnectionError

            self.interrupt = broken
            with self.assertRaises(ConnectionError):
                self.read("worker-a")
            self.interrupt = lambda: None

        close = lambda outcome: self.auth.close(self.lab.owner, self.handles["worker-a"], outcome)
        for name, reason, change, reads in (
                ("withdrawn adapter", "adapter_unapproved", lambda: setattr(self.auth, "adapters", {}), 1),
                ("withdrawn definition", "capability_unverified", lambda: setattr(self.auth, "capabilities", ()), 1),
                ("suspension", "suspended", lambda: self.auth.suspend(*STEWARD), 1),
                ("resumed suspension", "suspended", resumed, 1),
                ("restriction", "revoked", lambda: self.auth.restrict(*STEWARD), 1),
                ("required narrower operation", "narrower_required", narrowed, 1),
                ("cancellation", "cancelled", lambda: close("cancelled"), 1),
                ("completion", "completed", lambda: close("completed"), 1),
                ("ended task", "cancelled", lambda: self.auth.end_task(self.lab.owner, self.task), 1),
                ("surrender", "surrendered", lambda: self.host.worker("worker-a").invoke(
                    self.tool, {"handle": self.handles["worker-a"]}, method="surrender"), 1),
                ("expiry", "expired", lambda: setattr(self.lab, "now", 60), 1),
                ("failure that waits for its review", "review_required", failed, 2)):
            with self.subTest(name):
                self.open()
                request_id = self.read("worker-a")
                change()
                self.refused(reason, request_id)
                self.refused(reason, request_id)  # The refusal stands, and asking again publishes nothing.
                self.assertEqual(self.effects(), (reads, 1, 0))
                self.peer_publishes()

    def test_a_restored_policy_lets_the_same_evidence_publish(self):
        # The refusal is about current authority. It neither ends the assignment nor spends the read.
        self.open()
        request_id, approved = self.read("worker-a"), self.auth.adapters
        self.auth.adapters = {}
        self.refused("adapter_unapproved", request_id)
        self.auth.adapters = approved
        self.publish("worker-a", request_id)
        self.assertEqual(self.effects(), (1, 1, 1))

    def test_evidence_is_bound_to_its_request_worker_recipient_adapter_and_claim(self):
        self.open()
        self.refused("unverified_evidence", "0" * 24)  # Nothing was read.
        request_id, peers = self.read("worker-a"), self.read("worker-b")
        for reason, changes in (("wrong_recipient", {"recipient": "worker-b"}),
                                ("wrong_recipient", {"recipient": self.lab.owner}),
                                ("wrong_worker", {"worker": self.host.verify(self.host.worker("worker-b").channel)}),
                                ("wrong_worker", {"worker": None}),
                                ("adapter_unapproved", {"adapter": None}),
                                ("adapter_unapproved", {"adapter": binding("lab", {"source": "other"})})):
            with self.subTest(reason=reason, changes=changes):
                self.refused(reason, request_id, **changes)
        for other in ("0" * 24, peers):
            self.refused("unverified_evidence", other)
        self.assertEqual(self.effects(), (1, 1, 0))
        self.publish("worker-a", request_id)  # A refusal of someone else's try spends nothing.
        self.refused("completed", request_id)  # A replay.
        self.assertEqual(self.effects(), (1, 1, 1))
        self.publish("worker-b", peers)
        self.assertEqual(self.effects("worker-b"), (1, 1, 1))

    def test_an_unsupported_claim_spends_the_read_and_only_a_new_read_supports_another(self):
        self.open()
        first = self.read("worker-a")
        self.refused("unsupported_finding", first, claim="west")
        self.refused("unverified_evidence", first)  # Or the opposite claim could follow the wrong one.
        second = self.read("worker-a")
        self.refused("unverified_evidence", first)
        self.publish("worker-a", second)
        self.assertEqual(self.effects(), (2, 2, 1))
        self.assertNotIn("west", str(self.auth.events))
        self.peer_publishes()

    def test_a_write_supports_no_finding(self):
        def late(staged):
            commit(staged)
            self.lab.now = 5  # The commit returns at the deadline of its grant, so its receipt is quarantined.

        def lost(staged):
            raise ConnectionError  # The outcome is unknown.

        for name, step, error, recorded in (("quarantined", late, PermissionError, ("commit", "quarantined")),
                                            ("unknown", lost, ConnectionError, ("commit", "outcome_unknown"))):
            with self.subTest(name):
                self.open()
                commit, self.lab.commit = self.lab.commit, step
                request_id = self.read("worker-a")
                writer = self.approve("worker-a", action="metadata.write", duration=5, request_key="write",
                                      **({"effect": "one-write"} if step is lost else {}))
                with self.assertRaises(error):
                    self.host.worker("worker-a").invoke(
                        self.tool, {"handle": writer, "resource": "alpha", "value": "held"}, method="write")
                written = self.lab.writes[-1][2]
                self.assertIn((*recorded, written), [(event["phase"], event["reason"], event["request_id"])
                                                     for event in self.auth.events])
                self.refused("not_commissioned", written, handle=writer)  # Nobody approved a finding for a write.
                self.refused("unverified_evidence", written)
                self.assertEqual(self.counts["worker-a", "finding"], 0)
                self.publish("worker-a", request_id)  # The read of another grant is its own evidence.
                self.assertEqual(self.counts["worker-a", "finding"], 1)
                self.peer_publishes()


if __name__ == "__main__":
    unittest.main()
