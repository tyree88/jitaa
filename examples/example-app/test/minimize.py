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

from host import Host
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
            host.channels[alias] = server
            self.workers[alias] = worker
        self.host = host
        return host

    def read(self, alias, key):
        """The worker asks for its own check; the host decides and replies on the worker's channel."""
        self.workers[alias].sendall(b'{"resource":"%s"}\n' % self.host.tasks[alias][0].encode())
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
        for mode, name, grants in [("recommend", "narrow", 0), ("require", "broad", 0), ("recommend", "broad", 1)]:
            with self.subTest(mode=mode, strategy=name):
                host = self.shortage(mode=mode, eligible=True)
                if name == "broad":
                    if grants:
                        self.assertEqual(host.command("request", alias="b", key="b1"), {"granted": True})
                        self.assertEqual(self.read("b", "b1")[1], {"status": 1})
                    else:
                        with self.assertRaises(PermissionError):
                            host.command("request", alias="b", key="b1")
                self.assertEqual(self.grants("pickup"), grants)
                self.assertEqual(self.report()["reads"]["pickup"], grants)

    def test_an_unused_pickup_grant_is_surrendered_before_expiry(self):
        host = self.shortage(mode="recommend")
        self.assertEqual(host.command("surrender", alias="b", key="b1"), {"active": False})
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
        # A's assignment and evidence stand on their own.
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
        # The sibling assignment survives and publishes on its own evidence.
        host.tool.provider = lookup
        request = host.evidence["a", "a1"][0]
        self.assertTrue(host.publish("a", "a1", False, request)["published"])


class MemoryOrderTests(OrderCases, unittest.TestCase):
    pass


class SQLiteOrderTests(OrderCases, unittest.TestCase):
    sqlite = True


if __name__ == "__main__":
    unittest.main()
