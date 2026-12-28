"""Tasks under a parent task on the compiled Rust host (#255), with the worker processes and the provider process of
rust_chain_cases.py. rust_binding_suite.py collects these cases."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Conversations, Declassifier, Unconfirmed
from rust_chain_cases import ORDER, ORDERS, REFUND, ChainLab, Counts
from test_authorization import RefusingLog

LIVE, ENDED = (True,) * 6, (False,) * 6


class RustNestedTaskTests(ChainLab):
    """A parent, two children for two specialists, a grandchild under the second child, and an unrelated task. One
    worker process does the work of each, and `other` receives their messages and answers."""

    BRANCHES = {"parent": "agent", "one": "stock", "two": "payments", "grandchild": "audit", "unrelated": "shipping"}
    WORKERS = ("agent", "other", "stock", "payments", "audit", "shipping")
    DESCENDANTS = ("one", "two", "grandchild")

    def setUp(self):
        super().setUp()
        names = self.BRANCHES.values()
        self.talk = Conversations({("ann", name, "other") for name in names}, lambda: 0, self.host.verify,
                                  engine="rust")
        self.facts = Declassifier({(name, "other", "order", name, "at-least", 3) for name in names}, lambda: 0,
                                  self.host.verify, engine="rust")

    def tree(self, nested=True):
        def under(task):
            return self.auth.task("ann", parent=task if nested else None)

        parent, unrelated = self.auth.task("ann"), self.auth.task("ann")
        one, two = under(parent), under(parent)
        self.tasks = dict(parent=parent, one=one, two=two, grandchild=under(two), unrelated=unrelated)
        self.reads = {branch: self.own(ORDER, branch) for branch in self.tasks}
        self.chats = {branch: self.talk.permit("ann", name, "other", "order", 60, questions=9, task=self.tasks[branch])
                      for branch, name in self.BRANCHES.items()}

    def own(self, definition, branch, **more):
        return self.grant(definition, worker=self.BRANCHES[branch], task=self.tasks[branch], **more)

    def worker(self, branch):
        return self.host.worker(self.BRANCHES[branch])

    def end(self, branch):
        self.auth.end_task("ann", self.tasks[branch])

    def until(self, call, count):
        """Wait until the provider has had `count` calls of this kind."""
        limit = monotonic() + 5
        while self.ask("count")[call] != count:
            self.assertLess(monotonic(), limit)
            sleep(0.005)

    def tries(self, call, *args):
        """What the call gave, or None when it was denied."""
        try:
            return call(*args)
        except PermissionError:
            return None

    def answer(self, branch):
        """A finding of this branch, approved for `other` and not collected yet."""
        name = self.BRANCHES[branch]
        evidence = self.facts.record(name, 5, name, task=self.tasks[branch])
        return self.worker(branch).invoke(self.facts, dict(
            evidence=evidence, transform="at-least", recipient="other", purpose="order", output="true"), "propose")

    def publishes(self, branch, handle, request_id):
        """The host's own check before a finding from a released read is published."""
        name = self.BRANCHES[branch]
        self.auth.publish(handle, name, name, request_id, "paid", "paid", ORDERS)
        return True

    def around(self, ended, working):
        """End one task while the provider is answering a read of each working branch. Returns what every branch
        still got: that read, a queued message, a waiting answer, a finding from an earlier read, a new read and a
        new message."""
        read = {branch: dict(handle=handle, action="metadata.read", resource="order-1")
                for branch, handle in self.reads.items()}
        text = {branch: dict(conversation=chat, text=branch) for branch, chat in self.chats.items()}
        findings, answers = {}, {}
        for branch in working:
            self.worker(branch).invoke(self.talk, text[branch], "ask")
            answers[branch] = self.answer(branch)
            handle = self.own(ORDER, branch)
            self.assertEqual(self.read(handle, worker=self.worker(branch)), {"status": "paid"})
            findings[branch] = handle, self.auth.events[-1]["request_id"]
        self.held = _, resume = Event(), Event()
        orders = self.ask("count")["order"]
        with ThreadPoolExecutor(len(working)) as pool:
            pending = {branch: pool.submit(self.tries, self.worker(branch).invoke, self.orders, read[branch])
                       for branch in working}
            try:
                self.until("order", orders + len(working))
                self.end(ended)
            finally:
                resume.set()
            pending = {branch: reply.result(5) for branch, reply in pending.items()}
        self.held, heard = None, set()
        while messages := self.other.invoke(self.talk, {}, "receive")["messages"]:
            heard.add(messages[0]["text"])
        return {branch: (
            pending.get(branch) == {"status": "paid"},
            branch in heard,
            branch in answers and self.tries(self.other.invoke, self.facts, answers[branch], "collect") is not None,
            branch in findings and self.tries(self.publishes, branch, *findings[branch]) is not None,
            self.tries(self.worker(branch).invoke, self.orders, read[branch]) == {"status": "paid"},
            self.tries(self.worker(branch).invoke, self.talk, text[branch], "ask") == {"sent": True},
        ) for branch in self.BRANCHES}

    def test_a_child_ends_alone_and_a_parent_ends_with_every_descendant(self):
        self.tree()
        rest = {"parent": LIVE, "two": LIVE, "grandchild": LIVE, "unrelated": LIVE}
        self.assertEqual(self.around("one", tuple(self.BRANCHES)), {"one": ENDED, **rest})
        # Each branch read twice before the ending, and the four that go on read once more.
        self.assertEqual(self.ask("count")["order"], 14)
        self.assertEqual(self.around("parent", tuple(rest)),
                         {**dict.fromkeys(("parent", *self.DESCENDANTS), ENDED), "unrelated": LIVE})
        self.assertEqual(self.ask("count")["order"], 14 + 4 + 4 + 1)
        # No worker process was stopped.
        for name in self.WORKERS:
            self.assertTrue(self.host.worker(name).process.is_alive())

    def test_the_same_tasks_without_a_parent_outlive_it(self):
        # Only the link stops the work above. An ending for each task in turn leaves the others live in between.
        self.tree(nested=False)
        rest = ("two", "grandchild", "unrelated")
        self.around("one", tuple(self.BRANCHES))
        self.assertEqual(self.around("parent", ("parent", *rest)),
                         {"one": ENDED, "parent": ENDED, **dict.fromkeys(rest, LIVE)})
        self.assertEqual(self.ask("count")["order"], 14 + 4 + 4 + 3)
        self.assertNotIn("parents", {key for event in self.auth.events for key in event})

    def test_a_parents_ending_reports_the_unknown_write_of_a_descendant(self):
        for first in ("parent", "two"):  # Also when the child ended before its parent, and its write was unknown then.
            with self.subTest(first=first):
                self.setUp()
                self.tree()
                refund = self.own(REFUND, "grandchild", effect="refund-1")
                lost = self.lose_a_refund(refund, self.worker("grandchild"))
                for branch in (first, "parent"):
                    asked = self.ask("count")["lookup"]
                    with self.assertRaises(Unconfirmed):
                        self.end(branch)
                    self.until("lookup", asked + 1)
                    self.settle()
                self.assertEqual((self.outcomes(lost), self.landed()), (["outcome_unknown"], [("payments-a", 1)]))
                for branch in self.DESCENDANTS:
                    self.assertEqual(self.read(self.reads[branch], worker=self.worker(branch)), "cancelled")
                self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 0))
                self.ask("mode")
                self.end("parent")  # The store answers now, so the ending is confirmed.
                self.assertEqual(self.outcomes(lost), ["outcome_unknown", "committed"])
                self.assertEqual(self.refund(refund, worker=self.worker("grandchild")), "cancelled")
                self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 0))

    def test_a_parents_ending_waits_for_the_running_commit_of_a_descendant(self):
        self.tree()
        refund = self.own(REFUND, "grandchild")
        returned, resume = self.held_commit()
        with patch("authorization.COMMIT_WAIT", 10), ThreadPoolExecutor(2) as pool:
            running = pool.submit(self.refund, refund, worker=self.worker("grandchild"))
            try:
                self.assertTrue(returned.wait(5))
                ending = pool.submit(self.end, "parent")
                self.until("lookup", 1)  # The ending asks the store what became of the write.
                self.assertEqual(self.read(self.reads["one"], worker=self.worker("one")), "cancelled")
                self.assertFalse(ending.done())
            finally:
                resume.set()
            self.assertEqual(running.result(5), {"committed": True})
            ending.result(5)
        self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 1))
        self.assertEqual({self.auth._host.state(self.reads[branch]) for branch in self.DESCENDANTS}, {"cancelled"})

    def test_a_failed_ending_leaves_every_descendant_stopped_and_a_retry_records_it(self):
        for fault, error in (("clock", ValueError), ("log", Unconfirmed)):
            with self.subTest(fault=fault):
                self.setUp()
                self.tree()
                clock, events = self.auth.clock, self.auth.events
                if fault == "clock":
                    self.auth.clock = lambda: None
                else:
                    self.auth.events = RefusingLog(events)
                with self.assertRaises(error):
                    self.end("parent")
                self.auth.clock, self.auth.events = clock, events
                for branch in ("parent", *self.DESCENDANTS):
                    self.assertEqual(self.read(self.reads[branch], worker=self.worker(branch)), "cancelled")
                    self.assertEqual(self.worker(branch).invoke(self.orders, {"handle": self.reads[branch]}, "status"),
                                     {"active": False})
                self.assertEqual(self.counts(), Counts(0, 0, 0, 0, 0))
                self.end("parent")
                approved, ended = ([event["assignment"] for event in events if event["phase"] == phase]
                                   for phase in ("approve", "cancelled"))
                self.assertEqual(ended, approved[:4])  # Each once. The fifth is the unrelated task's.
                self.assertEqual(self.read(self.reads["unrelated"], worker=self.worker("unrelated")),
                                 {"status": "paid"})

    def test_nothing_starts_under_a_parent_that_ended(self):
        self.tree()
        events = len(self.auth.events)
        with self.assertRaisesRegex(PermissionError, "^Task denied$"):
            self.auth.task("bob", parent=self.tasks["parent"])  # Only the owner of a task makes a child of it.
        self.end("parent")
        self.assertEqual(len(self.auth.events), events + 4)
        for branch in ("parent", *self.DESCENDANTS):
            with self.subTest(branch=branch):
                name = self.BRANCHES[branch]
                with self.assertRaisesRegex(PermissionError, "^Task denied$"):
                    self.auth.task("ann", parent=self.tasks[branch])
                with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
                    self.own(ORDER, branch)
                with self.assertRaisesRegex(PermissionError, "^Conversation denied$"):
                    self.talk.permit("ann", name, "other", "order", 60, task=self.tasks[branch])
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    self.facts.record(name, 5, name, task=self.tasks[branch])
        self.assertEqual(len(self.auth.events), events + 4)

    def test_a_child_gets_nothing_from_its_parent_and_no_limit_either(self):
        self.tree()
        self.assertEqual(self.read(self.reads["parent"], worker=self.worker("one")), "wrong_worker")
        self.assertEqual(self.refund(self.reads["one"], worker=self.worker("one")), "outside_assignment")
        self.assertEqual(self.counts(), Counts(0, 0, 0, 0, 0))
        # The parent has no grant for a refund or for this order. The owner may still approve both for the child.
        refund = self.own(REFUND, "one", resource="order-2")
        self.assertEqual(self.refund(refund, resource="order-2", worker=self.worker("one")), {"committed": True})
        self.assertEqual(self.counts(), Counts(0, 1, 1, 1, 1))

    def test_the_records_name_the_parents_of_a_child(self):
        self.tree()
        for branch in self.BRANCHES:
            self.read(self.reads[branch], worker=self.worker(branch))
        self.end("one")
        self.end("parent")
        by = {}
        for event in self.auth.events:
            by.setdefault(event["assignment"], []).append(event)
        branches = dict(zip(self.BRANCHES, by.values()))  # Approved in this order.
        label = {branch: events[0]["task"] for branch, events in branches.items()}
        self.assertEqual(len(set(label.values())), 5)
        above = {"one": ["parent"], "two": ["parent"], "grandchild": ["parent", "two"]}
        for branch, events in branches.items():
            self.assertEqual([event["phase"] for event in events],
                             ["approve", "invoke", "release"] + ["cancelled"] * (branch != "unrelated"))
            for event in events:
                self.assertEqual(event["task"], label[branch])
                if branch in above:
                    self.assertEqual(event["parents"], [label[task] for task in above[branch]])
                else:  # A task without a parent keeps the records it had.
                    self.assertEqual(list(event), [
                        "time", "request_id", "assignment", "principal", "worker", "operation", "approved_resource",
                        "requested_resource", "phase", "decision", "reason", "capability", "adapter", "requester",
                        "task"])
        endings = [(event["task"], event["principal"]) for event in self.auth.events if event["phase"] == "cancelled"]
        self.assertEqual(endings, [(label[branch], "ann") for branch in ("one", "parent", "two", "grandchild")])
