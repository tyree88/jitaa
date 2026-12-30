"""Checks for Kubernetes projections and revocation without a running cluster."""
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cluster import TargetChanged, WatchExpired, changed, inventory, project, read_status, watch_cursor
from engine import EngineProof
from workloads import Monitor, Stopped
from cluster_settings import NAMESPACE
from pod import delete_worker, supervise
from gateway_agent import workloads as run_workloads
from workers import ENGINE, bindings


TARGET = dict(kind="Deployment", namespace="default", name="reports", uid="abc-123")


class WorkerLifecycleTests(unittest.TestCase):
    @patch("pod.local_api")
    @patch("kubernetes.client.CoreV1Api")
    @patch("pod.subprocess.Popen")
    @patch("pod.kube")
    def test_replacement_during_startup_never_receives_exec_or_delete(self, kube, launch, client, api):
        from kubernetes.client.exceptions import ApiException
        worker = Monitor("a", TARGET, "watch")
        worker.emit = Mock()
        kube.side_effect = [json.dumps({"metadata": {"uid": "created"}}), "",
                            json.dumps({"metadata": {"uid": "new"}, "status": {"phase": "Running"}})]
        pods = client.return_value
        pods.delete_namespaced_pod.side_effect = ApiException(status=409)
        pods.read_namespaced_pod.return_value.metadata.uid = "new"
        worker.work()
        launch.assert_not_called()
        worker.emit.assert_any_call("exited")
        pods.delete_namespaced_pod.assert_called_once_with(worker.pod, NAMESPACE,
            body={"preconditions": {"uid": "created"}}, _request_timeout=6)
        pods.read_namespaced_pod.assert_called_once()

    @patch("pod.local_api")
    @patch("kubernetes.client.CoreV1Api")
    def test_cleanup_waits_only_for_original_uid_and_reports_uncertain_exit(self, client, api):
        from kubernetes.client.exceptions import ApiException
        pods = client.return_value
        pods.read_namespaced_pod.return_value.metadata.uid = "replacement"
        delete_worker("worker", "created")
        pods.delete_namespaced_pod.assert_called_once_with("worker", NAMESPACE,
            body={"preconditions": {"uid": "created"}}, _request_timeout=6)
        pods.read_namespaced_pod.assert_called_once()
        pods.delete_namespaced_pod.side_effect = ApiException(status=403)
        with self.assertRaises(ApiException):
            delete_worker("worker", "created")
        with self.assertRaises(ValueError):
            delete_worker("worker", None)
        self.assertEqual(pods.delete_namespaced_pod.call_count, 2)

    def test_named_watch_is_selected_before_deduplicating_overlapping_uids(self):
        connections = [dict(id=i, name=i, cluster="cluster", contextGroup=group)
                       for i, group in (("first", "one"), ("second", "one"), ("third", "two"))]
        agent = Mock()
        agent.discover_workloads.return_value = [dict(TARGET, source=c["id"]) for c in connections]
        infer = Mock(return_value={"action": "check", "scope": "name"})
        for suffix, expected in [(" on connection second", ["second"]), ("", ["first", "third"])]:
            agent.call_tool.reset_mock()
            self.assertEqual(run_workloads(agent, "Check deployment reports"+suffix, infer, connections), 0)
            self.assertEqual([c.args[1]["source"] for c in agent.call_tool.call_args_list], expected)


class SuperviseTests(unittest.TestCase):
    def test_supervised_pods_share_one_worker_table_and_stop_on_close(self):
        agents = {alias: Monitor(alias, TARGET, "watch") for alias in "ab"}
        for agent in agents.values():
            agent.work, agent.cancel = Mock(), Mock()
        with patch("sys.stdin", StringIO('"close"\n')):
            supervise(agents, Mock())
        for agent in agents.values():
            agent.work.assert_called_once_with()
            agent.cancel.assert_called_once_with()
        self.assertIs(agents["a"]._bindings, agents["b"]._bindings)
        self.assertEqual(agents["a"]._bindings is not None, ENGINE == "rust")


class WorkloadTests(EngineProof, unittest.TestCase):
    def setUp(self):
        super().setUp()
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


class PodWorkerProofTests(EngineProof, unittest.TestCase):
    def _pair(self):
        shared = bindings()
        a = Monitor("a", TARGET, "watch")
        b = Monitor("b", TARGET, "watch")
        a._bindings = b._bindings = shared
        chan_a = SimpleNamespace(stdin=StringIO(), stdout=StringIO(), poll=lambda: None, wait=lambda timeout=3: 0)
        chan_b = SimpleNamespace(stdin=StringIO(), stdout=StringIO(), poll=lambda: None, wait=lambda timeout=3: 0)
        a.channel = chan_a
        b.channel = chan_b
        a.api = b.api = Mock()
        a.emit = lambda kind, **details: None
        b.emit = lambda kind, **details: None
        handle = a.auth.approve("owner", requester="a", worker="a", resource=TARGET["uid"],
                                action="metadata.read", recipient="a", request_key="a-1",
                                reads=4, duration=120, capability=a.cap.reference)
        a.handle = handle
        return a, b, chan_a, chan_b, handle

    @unittest.skipIf(ENGINE != "rust", "Compiled Workers runs when Rust is selected (#329)")
    def test_wrong_python_lookup_denies_with_zero_provider_calls_and_correct_call_passes(self):
        a, b, chan_a, chan_b, handle = self._pair()
        message = {"action": "metadata.read", "handle": handle, "resource": TARGET["uid"]}
        with patch("workloads.read_status", return_value=({"count": 1, "desired": 1}, "1")) as provider:
            # Positive control: bound worker passes on its own channel.
            result = a.tool.invoke(chan_a, message)
            self.assertEqual(result, {"status": {"count": 1, "desired": 1}})
            self.assertEqual(provider.call_count, 1)

            # Corrupt Python's stored channel on A to point to B's channel.
            a.channel = chan_b
            with self.assertRaises(PermissionError):
                a.tool.invoke(chan_b, message)
            self.assertEqual(provider.call_count, 1)
            self.assertEqual(a.auth.events[-1]["reason"], "wrong_worker")
            self.assertEqual(a.verify(chan_b), "b")

            # Corrupt Python's alias attribute on B to claim it is A.
            b.alias = "a"
            a.tool.verify = b.verify
            with self.assertRaises(PermissionError):
                a.tool.invoke(chan_b, message)
            self.assertEqual(provider.call_count, 1)
            self.assertEqual(a.auth.events[-1]["reason"], "wrong_worker")
            self.assertEqual(b.verify(chan_b), "b")

    @unittest.skipIf(ENGINE != "rust", "Compiled Workers runs when Rust is selected (#329)")
    def test_replaced_closed_and_missing_pod_channels_prove_nobody_at_call_and_release(self):
        # Missing channel (None) proves nobody.
        a, _, chan_a, _, handle = self._pair()
        message = {"action": "metadata.read", "handle": handle, "resource": TARGET["uid"]}
        with patch("workloads.read_status", return_value=({"count": 1, "desired": 1}, "1")) as provider:
            self.assertIsNone(a.verify(None))
            with self.assertRaises(PermissionError):
                a.tool.invoke(None, message)
            provider.assert_not_called()
            self.assertEqual(a.auth.events[-1]["reason"], "wrong_worker")

        # Replaced worker proves nobody at invoke and again before release.
        a, _, chan_a, _, handle = self._pair()
        message = {"action": "metadata.read", "handle": handle, "resource": TARGET["uid"]}
        a._worker.instance_id = "replacement-uid"
        with patch("workloads.read_status", return_value=({"count": 1, "desired": 1}, "1")) as provider:
            self.assertIsNone(a.verify(chan_a))
            with self.assertRaises(PermissionError):
                a.tool.invoke(chan_a, message)
            provider.assert_not_called()
            self.assertEqual(a.auth.events[-1]["reason"], "wrong_worker")

        a, _, chan_a, _, handle = self._pair()
        message = {"action": "metadata.read", "handle": handle, "resource": TARGET["uid"]}
        def replace_during_lookup(*_args):
            a._worker.instance_id = "replacement-uid"
            return {"count": 1, "desired": 1}, "1"
        with patch("workloads.read_status", side_effect=replace_during_lookup) as provider:
            with self.assertRaises(PermissionError):
                a.tool.invoke(chan_a, message)
            self.assertEqual(provider.call_count, 1)
            self.assertEqual(a.auth.events[-1]["phase"], "release")
            self.assertEqual(a.auth.events[-1]["reason"], "wrong_recipient")

        # Closed channel proves nobody at invoke and again before release.
        a, _, chan_a, _, handle = self._pair()
        message = {"action": "metadata.read", "handle": handle, "resource": TARGET["uid"]}
        chan_a.poll = lambda: 0
        with patch("workloads.read_status", return_value=({"count": 1, "desired": 1}, "1")) as provider:
            self.assertIsNone(a.verify(chan_a))
            with self.assertRaises(PermissionError):
                a.tool.invoke(chan_a, message)
            provider.assert_not_called()
            self.assertEqual(a.auth.events[-1]["reason"], "wrong_worker")

        a, _, chan_a, _, handle = self._pair()
        message = {"action": "metadata.read", "handle": handle, "resource": TARGET["uid"]}
        def close_during_lookup(*_args):
            chan_a.poll = lambda: 0
            return {"count": 1, "desired": 1}, "1"
        with patch("workloads.read_status", side_effect=close_during_lookup) as provider:
            with self.assertRaises(PermissionError):
                a.tool.invoke(chan_a, message)
            self.assertEqual(provider.call_count, 1)
            self.assertEqual(a.auth.events[-1]["phase"], "release")
            self.assertEqual(a.auth.events[-1]["reason"], "wrong_recipient")

        # Stopping a pod unbinds it in Rust even if a fake channel still reports alive.
        a, _, chan_a, _, _ = self._pair()
        self.assertEqual(a.verify(chan_a), "a")
        a.stop()
        self.assertIsNone(a.verify(chan_a))


class StandaloneImportTests(unittest.TestCase):
    def test_scripts_without_the_repository_root(self):
        # PFL-274: npm test sets PYTHONPATH, but the Playground starts these without it.
        runtime = Path(__file__).resolve().parents[1] / "runtime"
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        for name in ("observe", "cluster", "gateway_cluster", "local_models", "health"):
            with self.subTest(name):
                done = subprocess.run([sys.executable, "-B", "-c", f"import {name}"], cwd=runtime, env=env,
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
