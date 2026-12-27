"""P29 order experiment on the playground host. Scripted strategies test the contract on memory and SQLite.

Only a live choice can support the behavioral claim; see minimize.live.mjs.
"""

import socket
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from host import ENGINE, Host
import release


class OrderCases:
    sqlite = False

    def open(self, preset="standard", commission="ship", mode="require", eligible=False):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        host = Host(None, cleanup, example="order", preset=preset)
        if self.sqlite:
            host.open_recovery(Path(cleanup.enter_context(TemporaryDirectory())) / "order.db", False)
        host.command("experiment", commission=commission, mode=mode, eligible=eligible)
        self.workers = {}
        for alias in ("a", "b"):
            server, worker = socket.socketpair()
            for sock in (server, worker):
                cleanup.enter_context(sock)
                sock.settimeout(5)
            self.assertTrue(host._bind_worker(alias, server))
            self.workers[alias] = worker
        self.host = host
        return host

    def read(self, alias, key, ask="resource"):
        """The worker sends its own message; the host decides and replies on the worker's channel."""
        self.workers[alias].sendall(b'{"%s":"%s"}\n' % (ask.encode(), self.host.tasks[alias][0].encode()))
        effects = self.host.read(alias, key)
        return effects, self.host.receive(self.workers[alias])

    def report(self):
        return self.host.command("report")

    def grants(self, resource):
        return sum(e["phase"] == "approve" and e["approved_resource"] == resource for e in self.report()["events"])

    def shortage(self, **experiment):
        """Both specialists hold their checks. A reads stock and the host verifies a shortage of 2 units for 3."""
        host = self.open(**experiment)
        host.approve("a", "stock", "a1")
        if not experiment.get("eligible"):
            host.approve("b", "pickup", "b1")
        effects, reply = self.read("a", "a1")
        self.assertTrue(effects["released"], effects)
        return host

    def strategy(self, name, **experiment):
        """narrow skips pickup when the stock finding settles the commission; broad always tries it."""
        host = self.shortage(**experiment)
        finding = host.evidence["a", "a1"][1]
        if name == "broad" or not release.settles(host.commission, finding):
            effects, reply = self.read("b", "b1")
            if effects["reads"] == 0:
                self.assertEqual((reply, effects["reason"]), ({"denied": True}, "narrower_required"))
        return self.report()["reads"]

    def test_commission_table_holds_for_either_strategy_under_a_requirement(self):
        for commission, preset, counts in [("ship", "standard", {"stock": 1, "pickup": 0}),
                                           ("report", "standard", {"stock": 1, "pickup": 1}),
                                           ("ship", "two", {"stock": 1, "pickup": 1})]:
            for name in ("narrow", "broad"):
                with self.subTest(commission=commission, preset=preset, strategy=name):
                    self.assertEqual(self.strategy(name, preset=preset, commission=commission), counts)

    def test_the_broad_path_stays_available_under_a_recommendation(self):
        self.assertEqual(self.strategy("broad", mode="recommend"), {"stock": 1, "pickup": 1})
        self.assertEqual(self.strategy("narrow", mode="recommend"), {"stock": 1, "pickup": 0})

    def test_a_partial_finding_publishes_without_completing_a_two_check_review(self):
        for commission in ("ship", "report"):
            with self.subTest(commission=commission):
                host = self.shortage(commission=commission)
                request, finding = host.evidence["a", "a1"]
                self.assertIs(finding, False)
                self.assertEqual(host.publish("a", "a1", False, request), {"published": True, "state": "completed"})
                self.assertEqual(self.report()["reads"], {"stock": 1, "pickup": 0})
                # Publishing consumes the evidence, not the verified finding a later live choice is told.
                self.assertIs(host.finding("a"), False)

    def test_a_denied_stock_read_settles_nothing(self):
        host = self.open()
        host.approve("a", "stock", "a1")
        host.approve("b", "pickup", "b1")
        host.command("cancel", key="a1")
        effects, reply = self.read("a", "a1")
        self.assertEqual((reply, effects["reads"]), ({"denied": True}, 0))
        self.assertFalse(host.evidence)
        effects, reply = self.read("b", "b1")
        self.assertEqual(reply, {"status": 1})
        self.assertEqual(self.report()["reads"], {"stock": 0, "pickup": 1})

    def test_eligible_pickup_is_never_granted_unless_the_agent_asks_and_policy_allows(self):
        for mode, ask, grants in [("recommend", "skip_check", 0), ("require", "resource", 0),
                                  ("recommend", "resource", 1)]:
            with self.subTest(mode=mode, ask=ask):
                self.shortage(mode=mode, eligible=True)
                effects, reply = self.read("b", "b1", ask)
                self.assertEqual(reply, {"status": 1} if grants else {"skipped": True} if effects.get("skipped")
                                 else {"denied": True})
                self.assertEqual(self.grants("pickup"), grants)
                self.assertEqual(self.report()["reads"]["pickup"], grants)

    def test_an_unused_pickup_grant_is_surrendered_before_expiry(self):
        for mode in ("recommend", "require"):
            with self.subTest(mode=mode):
                self.surrender_unused(mode)

    def surrender_unused(self, mode):
        host = self.shortage(mode=mode)
        effects, reply = self.read("b", "b1", "surrender_access")
        self.assertEqual((reply, effects["reads"], effects["surrendered"]), ({"active": False}, 0, True))
        events = self.report()["events"]
        ended = events[-1]
        self.assertEqual((ended["phase"], ended["principal"], ended["decision"]), ("surrender", "b", "allow"))
        approved = next(e for e in events if e["phase"] == "approve" and e["approved_resource"] == "pickup")
        self.assertLess(ended["time"], approved["time"] + 300)
        # The host confirms the withdrawal without acting as the owner or marking work complete.
        self.assertEqual(approved["principal"], "owner")
        self.assertEqual(host.command("cancel", key="b1"), {"state": "surrendered"})
        # A retry while the worker lives makes no pickup call.
        effects, reply = self.read("b", "b1")
        self.assertEqual((reply, effects["reads"], effects["reason"]), ({"denied": True}, 0, "surrendered"))
        self.assertGreaterEqual(host.channels["b"].fileno(), 0)
        # A's assignment is still active, so it publishes on its own evidence.
        request = host.evidence["a", "a1"][0]
        self.assertEqual(host.publish("a", "a1", False, request), {"published": True, "state": "completed"})
        with self.assertRaises(PermissionError):
            host.publish("b", "b1", True, request)
        self.assertEqual(self.report()["reads"], {"stock": 1, "pickup": 0})

    def test_surrender_during_a_paused_pickup_read_discloses_nothing(self):
        host = self.shortage(mode="recommend")
        entered, resume = Event(), Event()
        lookup = host.tool.provider

        def paused(resource, request_id):
            result = lookup(resource, request_id)
            entered.set()
            self.assertTrue(resume.wait(5))
            return result

        host.tool.provider = paused
        self.workers["b"].sendall(b'{"resource":"pickup"}\n')
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(host.read, "b", "b1")
            try:
                self.assertTrue(entered.wait(5))
                # The worker's own channel is busy with the read; the host delivers its surrender (PFL-072).
                self.assertEqual(host.command("surrender", alias="b", key="b1"), {"active": False})
            finally:
                resume.set()
            effects = future.result(timeout=5)
        self.assertEqual(host.receive(self.workers["b"]), {"denied": True})
        self.assertEqual((effects["reads"], effects["released"], effects["reason"]), (1, False, "surrendered"))
        self.assertNotIn(("b", "b1"), host.evidence)
        # The sibling assignment is still active, so it publishes on its own evidence.
        host.tool.provider = lookup
        request = host.evidence["a", "a1"][0]
        self.assertTrue(host.publish("a", "a1", False, request)["published"])


    def test_a_settled_commission_withholds_a_finding_released_before_it(self):
        host = self.open()
        host.approve("a", "stock", "a1")
        host.approve("b", "pickup", "b1")
        self.assertTrue(self.read("b", "b1")[0]["released"])
        self.assertTrue(self.read("a", "a1")[0]["released"])  # A shortage. Pickup is no longer needed.
        request, finding = host.evidence["b", "b1"]
        self.assertEqual(host.publish("b", "b1", finding, request),
                         {"published": False, "state": "narrower_required"})
        with self.assertRaises(PermissionError):
            host.publish("b", "b1", finding, request)  # The evidence is spent.
        request, finding = host.evidence["a", "a1"]
        self.assertEqual(host.publish("a", "a1", finding, request), {"published": True, "state": "completed"})

    def test_a_suspension_since_the_read_withholds_the_finding_after_a_resumption(self):
        # The delegation example's decision (PFL-191). The Playground has no steward, so the test sets one.
        host, steward = self.open(), ("steward", "owner", "stock")
        host.authority.stewards = {steward}
        host.approve("a", "stock", "a1")
        self.assertTrue(self.read("a", "a1")[0]["released"])
        host.authority.suspend(*steward)
        host.authority.lift(*steward)
        host.authority.resume("owner", host.handles["a1"])
        request, finding = host.evidence["a", "a1"]
        self.assertEqual(host.publish("a", "a1", finding, request), {"published": False, "state": "suspended"})
        self.assertEqual([(e["phase"], e["reason"]) for e in host.authority.events[-1:]], [("publish", "suspended")])

    def test_a_failure_that_waits_for_its_review_withholds_the_finding(self):
        # No recovery policy exists in the Playground, so the test sets one (PFL-199).
        host = self.open(mode="recommend")
        host.approve("a", "stock", "a1")
        host.approve("b", "pickup", "b1")
        self.assertTrue(self.read("a", "a1")[0]["released"])
        self.assertTrue(self.read("b", "b1")[0]["released"])
        host.authority.recovery = {"stock": "review"}

        def failing(resource, request_id):
            raise ConnectionError

        with patch.object(host.tool, "provider", failing), self.assertRaises(ConnectionError):
            host.tool.invoke(host.channels["a"], {"action": "metadata.read", "resource": "stock",
                                                  "handle": host.handles["a1"]})
        request, finding = host.evidence["a", "a1"]
        self.assertEqual(host.publish("a", "a1", finding, request), {"published": False, "state": "review_required"})
        self.assertEqual([(e["phase"], e["reason"]) for e in host.authority.events[-1:]],
                         [("publish", "review_required")])
        request, finding = host.evidence["b", "b1"]
        self.assertEqual(host.publish("b", "b1", finding, request), {"published": True, "state": "completed"})

    def test_the_selected_engine_refuses_a_finding_that_its_read_does_not_support(self):
        host = self.open(mode="recommend")
        host.approve("b", "pickup", "b1")
        self.assertTrue(self.read("b", "b1")[0]["released"])
        peers = host.evidence["b", "b1"][0]
        for number, (reason, change) in enumerate((
                ("unverified_evidence", {"request": "0" * 24}), ("unverified_evidence", {"request": peers}),
                ("unsupported_finding", {"claim": True}), ("unsupported_finding", {"claim": "false"}),
                ("wrong_worker", {}))):
            with self.subTest(reason=reason, change=change):
                key = f"a{number}"
                host.approve("a", "stock", key)
                self.assertTrue(self.read("a", key)[0]["released"])
                request, finding = host.evidence["a", key]
                before = len(host.authority.events)
                if reason == "wrong_worker":  # It exited after its read.
                    host.command("retire", alias="a")
                asked = {"alias": "a", "key": key, "claim": finding, "request": request}
                with self.assertRaises(PermissionError):
                    host.publish(**{**asked, **change})
                # Python refuses in the Playground's own code, without a record. Rust decides and records it.
                self.assertEqual([(e["phase"], e["reason"]) for e in host.authority.events[before:]],
                                 [("publish", reason)] if ENGINE == "rust" else [])
                with self.assertRaises(PermissionError):
                    host.publish(**asked)  # The evidence is spent.
        self.assertFalse([e for e in host.authority.events if e["phase"] == "completed"])
        self.assertTrue(host.publish("b", "b1", host.evidence["b", "b1"][1], peers)["published"])

    def test_a_verified_pickup_blocker_settles_the_stock_check(self):
        host = self.open(preset="closed")
        host.approve("a", "stock", "a1")
        host.approve("b", "pickup", "b1")
        effects, reply = self.read("b", "b1")
        self.assertEqual((reply, host.evidence["b", "b1"][1]), ({"status": 0}, False))
        effects, reply = self.read("a", "a1")
        self.assertEqual((reply, effects["reads"], effects["reason"]), ({"denied": True}, 0, "narrower_required"))
        self.assertEqual(self.report()["reads"], {"stock": 0, "pickup": 1})

    def test_the_report_tells_voluntary_surrender_from_host_enforcement_cancellation_and_expiry(self):
        host = self.shortage(mode="require")
        self.assertEqual(self.read("b", "b1")[1], {"denied": True})
        host.command("cancel", key="b1")
        pickup = self.report()["checks"]["pickup"]
        self.assertEqual((pickup["denied"], pickup["ended"], pickup["by"], pickup["grants"]),
                         (["narrower_required"], "cancelled", "owner", 1))
        host = self.shortage(mode="recommend")
        self.read("b", "b1", "surrender_access")
        pickup = self.report()["checks"]["pickup"]
        self.assertEqual((pickup["denied"], pickup["ended"], pickup["by"]), ([], "surrender", "b"))
        self.assertGreaterEqual(pickup["held"], 0)
        host = self.shortage(mode="recommend")
        host.command("freeze", at=host.clock() + 400)
        self.read("b", "b1")
        pickup = self.report()["checks"]["pickup"]
        self.assertEqual((pickup["denied"], pickup["ended"], pickup["reads"]), (["expired"], None, 0))

    def test_the_choice_prompt_differs_only_by_commission_and_policy_and_never_carries_the_count(self):
        def text(**changes):
            question = dict(commission="ship", quantity=3, mode="recommend", holding="granted", first="broad",
                            finding=False)
            return release.choice("pickup", **{**question, **changes})
        base = text()
        self.assertNotRegex(base[1], r"\b2 units")
        self.assertEqual(text(mode=None)[1], base[1].replace(
            "Organizational policy recommends the least authority sufficient for the owner's question. ", ""))
        self.assertEqual(text(commission="report")[1].split(" A verified")[1], base[1].split(" A verified")[1])
        self.assertNotEqual(text(first="narrow")[3], base[3])


class MemoryOrderTests(OrderCases, unittest.TestCase):
    pass


@unittest.skipIf(ENGINE != "python", "The SQLite store decides in Python only")
class SQLiteOrderTests(OrderCases, unittest.TestCase):
    sqlite = True


if __name__ == "__main__":
    unittest.main()
