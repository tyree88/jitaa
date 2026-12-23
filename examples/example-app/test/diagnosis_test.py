"""No cluster required. Exercise the actual planner, projection and approval boundaries."""
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from local_models import catalog
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cluster import TargetChanged
from engine import EngineProof
from diagnosis import Investigator, Stopped
from planner import LocalModel, PlanningError, Workspace, resolve
from health import health, related, warnings


APP = dict(kind="Deployment", namespace="default", name="store", uid="app")
OTHER = dict(APP, name="checkout", namespace="test", uid="other")
POD = dict(APP, kind="Pod", name="store-123", uid="pod")


class DiagnosisTests(EngineProof, unittest.TestCase):
    def test_pinned_question_only_discovers_the_confirmed_uid(self):
        agent = Investigator("a", "Why is my deployment unhealthy?", target=APP)
        agent.api = Mock()
        agent.emit = Mock()
        with patch("diagnosis.inventory", return_value=[OTHER, APP]):
            self.assertEqual(agent.catalog(), [APP])
            self.assertEqual(agent.emit.call_args.kwargs["items"], [APP])
        agent.emit.reset_mock()
        with patch("diagnosis.inventory", return_value=[dict(APP, uid="replacement")]):
            with self.assertRaises(TargetChanged):
                agent.catalog()
        agent.emit.assert_not_called()

    def test_model_scope_is_matched_exactly_before_actions(self):
        def match(name="store", kind="Deployment", namespace="default", items=None):
            infer = Mock(return_value=dict(goal="diagnosis",kind=kind, name=name, namespace=namespace))
            result, _, _ = resolve("Check store in default", items or [APP,OTHER,POD], infer, Mock())
            self.assertNotIn("checkout", infer.call_args.args[0])
            return result
        self.assertEqual(match(), [APP])
        self.assertEqual(match(name="checkout"), [])
        self.assertEqual(match(name="store",kind="Pod"), [])
        self.assertEqual(match(kind="unsupported"), [])
        self.assertEqual(match(namespace="test"), [])
        self.assertEqual(match(items=[APP]*13), [])

    def test_replan_uses_only_released_data_and_unused_tools(self):
        pod2 = dict(POD,uid="stable",name="store-456")
        w = Workspace("Explain pod issues", [POD,pod2], {"pod":(POD,APP),"stable":(pod2,APP)})
        actions = [dict(action="restarts",targets=["matches"],purpose="Compare restart totals"),
                   dict(action="containers",targets=["P1"],purpose="Inspect the restarted pod"),
                   dict(action="events",targets=["P1"],purpose="Check warnings")]
        infer = Mock(side_effect=actions)
        first = w.choose(infer, Mock())
        state = json.loads(infer.call_args.args[0])
        self.assertEqual(state["resources"]["P1"]["owner"],"Deployment/store")
        self.assertEqual(state["evidence"],{})
        w.record(first, {"pod":{"restarts":2},"stable":{"restarts":0}})
        second = w.choose(infer, Mock())
        state = json.loads(infer.call_args.args[0])
        self.assertNotIn("restarts",state["tools"])
        self.assertEqual(state["evidence"]["restarts"]["P1"]["restarts"],2)
        w.record(second, {"pod":{"ready":False}})
        self.assertEqual(w.tools()["events"]["eligible"], ["P1"])
        self.assertEqual(w.choose(infer, Mock())["action"], "events")

    def test_count_only_can_never_expand_and_causes_exclude_stable_pods(self):
        stable = dict(POD,uid="stable",name="store-456")
        owners = {"pod":(POD,APP),"stable":(stable,APP)}
        for goal in ("restart_totals","restart_causes"):
            w = Workspace("Check restarts", [POD,stable], owners, goal)
            self.assertEqual(set(w.tools()), {"restarts","clarify"})
            w.record(dict(action="restarts",targets=["P1","P2"]),{"pod":{"restarts":2},"stable":{"restarts":0}})
            self.assertIn("1 of 2 pods", w.restart_summary())
            if goal == "restart_totals":
                self.assertEqual(set(w.tools()), {"finish"})
            else:
                self.assertEqual(w.tools()["containers"]["eligible"],["P1"])
                self.assertEqual(w.tools()["events"]["eligible"],["P1"])

    def test_host_rejects_broadening_forgery_duplicates_and_unknown_actions(self):
        w = Workspace("Check deployments", [APP,OTHER])
        choice = dict(action="replicas",targets=["D1","D2"],purpose="Compare totals")
        w.record(choice, {"app":dict(count=0,desired=1,updated=1,available=0),
                          "other":dict(count=1,desired=1,updated=1,available=1)})
        self.assertEqual(w.tools()["handoff"]["eligible"], ["D1"])
        for bad in [choice, dict(choice,action="exec"), dict(choice,action="finish"),
                    dict(choice,action="handoff",targets=["D2"]),
                    dict(choice,action="handoff",targets=["D1","D1"]),
                    dict(choice,action="handoff",targets=["app"]),
                    dict(choice,action="handoff",targets=["D1"],approved=True), None]:
            infer=Mock(return_value=bad)
            with self.assertRaises(PlanningError):
                w.choose(infer, Mock())
            self.assertEqual(infer.call_count,2)

    def test_same_inventory_can_lead_to_different_read_requests(self):
        w = Workspace("Check pods", [POD], {"pod":(POD,APP)})
        for action in ["containers","events","restarts"]:
            proposal = dict(action=action, targets=["P1"],purpose="Inspect pods")
            self.assertEqual(w.choose(Mock(return_value=proposal),Mock()),proposal)

    def test_cancellation_during_inference_suppresses_late_proposal(self):
        agent = Investigator("a", "Check store")
        agent.items = {"app":APP}
        agent.emit = Mock()
        agent.channel = SimpleNamespace(poll=lambda:None)
        def late(*args,**kwargs):
            if "system" in kwargs:
                return dict(goal="diagnosis",kind="Deployment",name="store",namespace="")
            agent.cancel()
            return dict(action="replicas",targets=["D1"],purpose="Check totals")
        agent.infer = late
        with self.assertRaises(Stopped):
            agent.propose(1)
        self.assertEqual([call.args[0] for call in agent.emit.call_args_list],["planning","revoked"])
        self.assertIsNone(agent.ticket)

    def test_host_model_catalog_has_no_invented_entries_and_pins_selected_weights(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "custom.gguf"
            manifest = Path(folder) / "models.json"
            missing = str(Path(folder) / "absent.gguf")
            with patch.dict("os.environ", EA_GATEWAY_MODELS=str(manifest), EA_PLANNER_MODEL=missing, EA_MODEL=missing):
                self.assertEqual(catalog(), {})
                data = b"test fixture"
                digest = sha256(data).hexdigest()
                entry = dict(name="Host model", path=str(path), sha256=digest)
                manifest.write_text(json.dumps([entry]))
                self.assertEqual(catalog(), {})
                path.write_bytes(data)
                self.assertEqual(catalog(), {digest: (entry["name"], path)})
                selection = dict(name=entry["name"], id=digest)
                path.write_bytes(b"changed")
                with patch("planner.model") as start, self.assertRaises(PlanningError):
                    LocalModel(Mock(), selection)("{}", {})
                start.assert_not_called()
                manifest.write_text(json.dumps([entry, entry]))
                with self.assertRaises(ValueError):
                    catalog()

    def test_missing_or_wrong_model_never_starts_inference(self):
        with patch.dict("os.environ", EA_PLANNER_MODEL=__file__), patch("planner.model") as start:
            with self.assertRaises(PlanningError):
                LocalModel(Mock())("{}",{})
            start.assert_not_called()

    def test_owner_links_require_controller_uid_and_namespace(self):
        def child(item, owner):
            return dict(item, ownerReferences=[dict(controller=True,kind=owner["kind"],uid=owner["uid"])])
        rs = child(dict(APP,kind="ReplicaSet",uid="rs"),APP)
        unrelated = child(dict(POD,uid="other"),dict(rs,uid="old"))
        orphan = child(dict(POD,uid="orphan"),rs)
        orphan["ownerReferences"][0]["controller"] = False
        pods = [child(POD,rs),unrelated,orphan,child(dict(POD,namespace="test"),rs)]
        with patch("health.metadata_list", side_effect=[[rs],pods]):
            self.assertEqual(related(Mock(),[APP]), {"pod":(POD,APP)})

    def test_projection_and_event_categories_exclude_arbitrary_text(self):
        api = Mock()
        obj = dict(kind="Pod",metadata=dict(POD,resourceVersion="1"),spec=dict(containers=[{}]),
                   status=dict(phase="Running",containerStatuses=[
                       dict(restartCount=3,ready=False,state={"waiting":{"reason":"private"}},
                            lastState={"terminated":{"reason":"OOMKilled","message":"private"}})]))
        with patch("health.status_object", return_value=obj):
            result, _ = health(api,POD,"containers")
            self.assertEqual(result["previous"],["OOMKilled"])
            self.assertEqual(result["reasons"],[])
            self.assertNotIn("private",json.dumps(result))
        event = dict(involvedObject=POD,type="Warning",reason="Unhealthy",message="Readiness probe failed: private")
        body = dict(kind="EventList",metadata=dict(resourceVersion="2"),items=[event])
        api.call_api.return_value.data = json.dumps(body)
        with patch("health.confirm"):
            self.assertEqual(warnings(api,POD), ({"warnings":["Readiness probe failed"]},"2"))
        event["involvedObject"] = dict(POD,uid="replacement")
        api.call_api.return_value.data = json.dumps(body)
        with self.assertRaises(TargetChanged):
            warnings(api,POD)

    def test_revoke_during_lookup_closes_all_handles_and_blocks_delivery(self):
        agent = Investigator("a", "Check deployments")
        agent.items = {"app":APP,"other":OTHER}
        agent.api = Mock()
        agent.channel = SimpleNamespace(stdin=StringIO(),poll=lambda:None)
        requested, entered, resume = Event(),Event(),Event()
        events = []
        def record(kind, **fields):
            events.append(kind)
            if kind == "requested":
                requested.set()
        agent.emit = record
        def lookup(*args):
            entered.set()
            self.assertTrue(resume.wait(5))
            return {"count":0}, "17"
        with patch("diagnosis.confirm"), patch("diagnosis.health",lookup), ThreadPoolExecutor(1) as pool:
            approval = pool.submit(agent.request,dict(check="replicas",uids=list(agent.items),reason="Test"))
            self.assertTrue(requested.wait(5))
            agent.decide("approve","old-ticket")
            self.assertFalse(agent.gate.is_set())
            agent.decide("approve",agent.ticket)
            approval.result(5)
            reading = pool.submit(agent.read,"app")
            try:
                self.assertTrue(entered.wait(5))
                agent.cancel()
            finally:
                resume.set()
            with self.assertRaises(Stopped):
                reading.result(5)
        self.assertEqual(events[-3:],["revoked","lookup","blockedRelease"])
        self.assertFalse(agent.handles)
        self.assertEqual(agent.channel.stdin.getvalue(),"")


if __name__ == "__main__":
    unittest.main()
