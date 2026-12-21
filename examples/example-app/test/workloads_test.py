"""Checks for Kubernetes projections and revocation without a running cluster."""
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import json
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cluster import TargetChanged, WatchExpired, changed, inventory, project, read_status, watch_cursor
from workloads import Monitor, Stopped


TARGET = dict(kind="Deployment", namespace="default", name="reports", uid="abc-123")


class WorkloadTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.agent = w = Monitor("a", TARGET, "watch")
        w.api = Mock()
        w.channel = SimpleNamespace(stdin=StringIO(), poll=lambda: None)
        w.emit = lambda kind, **details: self.events.append((kind, details))
        w.receive = Mock(side_effect=[{"tool":"discover"},
                                     {"tool":"request", "uid":TARGET["uid"], "check":"readiness"}])
        self.listing = patch("workloads.inventory", return_value=[TARGET]).start()
        self.addCleanup(patch.stopall)
        w.discover()
        w.channel.stdin.seek(0)
        w.channel.stdin.truncate()

    def test_discovery_and_denial_never_read_status(self):
        w = self.agent
        self.assertEqual([k for k,_ in self.events], ["catalog","requested"])
        self.assertIsNone(w.handle)
        w.decide("deny")
        w.decide("approve")
        with self.assertRaises(Stopped):
            w.await_grant()
        with self.assertRaises(Stopped):
            w.read()
        w.api.call_api.assert_not_called()
        self.assertEqual(w.channel.stdin.getvalue(), "")

    def test_pending_replacement_gets_no_grant(self):
        w = self.agent
        self.listing.return_value = [dict(TARGET, uid="replacement")]
        w.decide("approve")
        with self.assertRaises(TargetChanged):
            w.await_grant()
        self.assertIsNone(w.handle)

    def test_expired_request_cannot_be_approved(self):
        w = self.agent
        w.decision_deadline = 0
        w.decide("approve")
        self.assertEqual(self.events[-1][0], "expired")
        with self.assertRaises(Stopped):
            w.await_grant()

    def test_inflight_cancellation_withholds_the_projection(self):
        w = self.agent
        w.decide("approve")
        w.await_grant()
        entered, resume = Event(), Event()
        def lookup(api, target, alias):
            entered.set()
            self.assertTrue(resume.wait(5))
            return {"count":1,"desired":1}, "17"
        with patch("workloads.read_status", lookup), ThreadPoolExecutor(1) as pool:
            result = pool.submit(w.read)
            try:
                self.assertTrue(entered.wait(5))
                w.cancel()
            finally:
                resume.set()
            with self.assertRaises(Stopped):
                result.result(5)
        self.assertEqual([k for k,_ in self.events][-4:], ["opening","revoked","lookup","blockedRelease"])
        self.assertEqual(self.events[-2][1]["request"], self.events[-1][1]["request"])
        self.assertEqual(w.channel.stdin.getvalue(), "true\n")

    def test_discovery_projects_only_identity_and_checks_returned_uid(self):
        api = Mock()
        body = api.call_api.return_value
        meta = dict(TARGET, labels={"private":"x"}, annotations={"private":"x"})
        body.data = json.dumps({"kind":"PartialObjectMetadataList", "metadata":{}, "items":[
            {"metadata":meta}, {"metadata":dict(meta,namespace="ea-research")}]})
        self.assertEqual(inventory(api,TARGET), [TARGET])
        self.assertIn("as=PartialObjectMetadataList", api.call_api.call_args.kwargs["header_params"]["Accept"])
        body.data = json.dumps({"kind":"Deployment","metadata":dict(meta,uid="replacement")})
        with self.assertRaises(TargetChanged):
            read_status(api,TARGET,"a")

    def test_expired_watch_uses_fresh_list_cursor_without_reading_status(self):
        api = Mock()
        response = api.call_api.return_value
        response.__iter__ = Mock(return_value=iter([json.dumps({"type":"ERROR","object":{"code":410}})]))
        with self.assertRaises(WatchExpired):
            changed(api,TARGET,"11")
        obj = dict(TARGET,resourceVersion="11")
        catalog = {"kind":"PartialObjectMetadataList","metadata":{"resourceVersion":"2498"},
                   "items":[{"metadata":obj}]}
        response.data = json.dumps(catalog)
        self.assertEqual(watch_cursor(api,TARGET,"11"),"2498")
        self.assertIsNone(watch_cursor(api,TARGET,"10"))
        obj["uid"] = "replacement"
        response.data = json.dumps(catalog)
        with self.assertRaises(TargetChanged):
            watch_cursor(api,TARGET,"11")
        catalog["items"] = []
        response.data = json.dumps(catalog)
        with self.assertRaises(TargetChanged):
            watch_cursor(api,TARGET,"11")
        for call in api.call_api.call_args_list:
            self.assertNotIn("/status",call.args[0])
            self.assertIn("PartialObjectMetadata",call.kwargs["header_params"]["Accept"])

    def test_only_requested_counters_are_released(self):
        pod = {"kind":"Pod","spec":{"containers":[{"name":"private"}]},
               "status":{"containerStatuses":[{"ready":True,"restartCount":4,"image":"private"}]}}
        self.assertEqual(project(pod,"a"), {"count":1,"desired":1})
        self.assertEqual(project(pod,"b"), {"restarts":4})
        job = {"kind":"Job","spec":{},"status":{"failed":2,"succeeded":3}}
        self.assertEqual(project(job,"a"), {"count":3,"desired":None})
        self.assertEqual(project(job,"b"), {"failed":2})
        daemon = {"kind":"DaemonSet","status":{"numberReady":2,"desiredNumberScheduled":3,"updatedNumberScheduled":1}}
        self.assertEqual(project(daemon,"a"), {"count":2,"desired":3})
        self.assertEqual(project(daemon,"b"), {"count":1,"desired":3})
        for kind in ["Deployment","StatefulSet"]:
            obj = {"kind":kind,"status":{"readyReplicas":1,"updatedReplicas":2},"spec":{"replicas":3}}
            self.assertEqual(project(obj,"a"), {"count":1,"desired":3})
            self.assertEqual(project(obj,"b"), {"count":2,"desired":3})


if __name__ == "__main__":
    unittest.main()
