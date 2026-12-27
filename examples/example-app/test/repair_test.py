"""Exercise the real authority and store with a controlled local Kubernetes adapter."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cluster import TargetChanged, status_object as live_status
from engine import EngineProof
from diagnosis import Investigator, Stopped
from health import mismatch
from authorization import MetadataTool
from repair import ProbeStore, apply_and_verify, proposal, rollout


TARGET = dict(uid="service", namespace="default", name="cart", kind="Deployment")
POD = dict(TARGET,uid="instance",name="cart-123",kind="Pod")
SPEC = dict(containers=[dict(name="app",ports=[dict(containerPort=8080)],
                             readinessProbe=dict(httpGet=dict(port=8081)))])
DEPLOYMENT = dict(kind="Deployment",metadata=dict(TARGET,generation=4,resourceVersion="101"),
                  spec=dict(replicas=1,template=dict(spec=SPEC)),status=dict(readyReplicas=0))
POD_DATA = dict(spec=SPEC,status=dict(conditions=[dict(type="Ready",status="False")]))
CHANGE = dict(target=TARGET,pod=POD,desired=1,ready=0,**mismatch(DEPLOYMENT),
              path="/spec/template/spec/containers/0/readinessProbe/httpGet/port")


def fixed():
    obj=deepcopy(DEPLOYMENT)
    obj["metadata"]["generation"]=5
    obj["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"]["port"]=8080
    obj["status"]=dict(observedGeneration=5,replicas=1,updatedReplicas=1,readyReplicas=1,availableReplicas=1)
    return obj


class FixtureCleanupTests(unittest.TestCase):
    def test_replacement_cannot_be_deleted_by_name(self):
        from kubernetes.client.exceptions import ApiException
        from remove_fixture import remove
        apps=Mock()
        apps.delete_namespaced_deployment.side_effect=ApiException(status=409)
        apps.read_namespaced_deployment.return_value.metadata.uid="replacement"
        name="ea-check-12345678-abc"
        remove(apps,name,"original")
        apps.delete_namespaced_deployment.assert_called_once_with(
            name,"default",body={"preconditions":{"uid":"original"}},_request_timeout=6)
        apps.read_namespaced_deployment.assert_called_once_with(name,"default",_request_timeout=3)


class RepairTests(EngineProof, unittest.TestCase):
    def setUp(self):
        super().setUp()
        triage=Investigator("a","Why is cart down?",owner_ref="verified-one")
        self.agent=Investigator("b",upstream=triage)
        self.agent.execution_ref="pod-one"
        self.agent.channel=SimpleNamespace(poll=lambda:None)
        self.agent.api=Mock()
        self.agent.api.call_api.return_value.data=json.dumps(fixed())
        self.pending=Event()
        self.events=[]
        def emit(kind,**fields):
            self.events.append(kind)
            if kind=="repairStopped":
                self.stop_reason=fields["reason"]
            if kind=="requested":
                self.request=fields
                self.pending.set()
        self.agent.emit=emit
        self.enterContext(patch("repair.related",return_value={"instance":(POD,TARGET)}))
        self.status=self.enterContext(patch("repair.status_object",side_effect=[POD_DATA,DEPLOYMENT,fixed()]))
        self.pool=self.enterContext(ThreadPoolExecutor(1))

    def start(self,action="apply"):
        task=self.pool.submit(apply_and_verify,self.agent,CHANGE)
        self.assertTrue(self.pending.wait(3))
        ticket=self.agent.ticket
        self.agent.decide("apply","old-ticket")
        self.agent.decide("approve",ticket)
        self.assertFalse(self.agent.gate.is_set())
        self.agent.decide(action,ticket)
        return task

    def test_exact_change_after_explicit_approval(self):
        self.assertTrue(self.start().result(3))
        self.assertEqual(self.request["context"],"kind-ea-824c")
        self.assertEqual(self.request["ownerRef"],"verified-one")
        self.assertEqual(self.request["executionRef"],"pod-one")
        self.agent.close_handles("completed")
        call=self.agent.api.call_api
        call.assert_called_once()
        self.assertEqual(call.call_args.args,("/apis/apps/v1/namespaces/default/deployments/cart","PATCH"))
        operations=call.call_args.kwargs["body"]
        self.assertEqual([op["op"] for op in operations],["test"]*5+["replace"])
        self.assertEqual([op["value"] for op in operations],["service",4,"101","app",8081,8080])
        self.assertEqual(operations[-1]["path"],CHANGE["path"])
        self.assertEqual(self.events[-3:],["applied","checking","verified"])

    def test_replaced_execution_or_owner_cannot_use_pending_ticket(self):
        for field in ("execution_ref", "owner_ref", "_channel"):
            with self.subTest(field=field):
                self.pending.clear()
                task=self.pool.submit(apply_and_verify,self.agent,CHANGE)
                self.assertTrue(self.pending.wait(3))
                with patch.object(self.agent,field,SimpleNamespace(poll=lambda:None)):
                    self.agent.decide("apply",self.agent.ticket)
                    with self.assertRaises(PermissionError):
                        task.result(3)
                self.agent.api.call_api.assert_not_called()
                self.status.assert_not_called()

    def test_a_repair_without_an_owner_or_worker_reference_is_never_requested(self):
        for field in ("execution_ref", "owner_ref"):
            with self.subTest(field=field), patch.object(self.agent,field,None):
                task=self.pool.submit(apply_and_verify,self.agent,CHANGE)
                requested=self.pending.wait(.2)
                self.agent.cancel()
                with self.assertRaises(PermissionError):
                    task.result(3)
                self.assertFalse(requested)

    def test_denial_never_reads_or_writes(self):
        with self.assertRaises(Stopped):
            self.start("deny").result(3)
        self.status.assert_not_called()
        self.agent.api.call_api.assert_not_called()

    def test_revocation_while_staged_prevents_patch(self):
        entered,resume=Event(),Event()
        original=ProbeStore.prepare
        def pause(store,*args):
            staged=original(store,*args)
            entered.set()
            resume.wait(4)
            return staged
        with patch.object(ProbeStore,"prepare",pause):
            task=self.start()
            try:
                self.assertTrue(entered.wait(3))
                self.agent.cancel()
            finally:
                resume.set()
            self.assertFalse(task.result(3))
        self.agent.api.call_api.assert_not_called()

    def test_drift_before_commit_and_after_patch(self):
        changed=deepcopy(DEPLOYMENT)
        changed["metadata"]["generation"]+=1
        self.status.side_effect=[POD_DATA,changed]
        self.assertFalse(self.start().result(3))
        self.agent.api.call_api.assert_not_called()
        changed=fixed()
        changed["metadata"]["generation"]+=1
        with self.assertRaises(TargetChanged):
            rollout(changed,CHANGE)

    def test_revoke_after_dispatch_retains_effect_but_drops_verification(self):
        def fetch(api,target):
            if "applied" in self.events:
                self.agent.cancel()
                return fixed()
            return POD_DATA if target==POD else DEPLOYMENT
        self.status.side_effect=fetch
        self.assertFalse(self.start().result(3))
        self.agent.api.call_api.assert_called_once()
        self.assertNotIn("verified",self.events)
        self.assertIn("repairStopped",self.events)

    def test_inconclusive_patch_is_never_retried(self):
        self.agent.api.call_api.side_effect=TimeoutError()
        self.assertFalse(self.start().result(3))
        self.agent.api.call_api.assert_called_once()
        self.assertNotIn("verified",self.events)

        self.assertIn("outcome uncertain",self.stop_reason)
        self.assertNotIn("rollback"," ".join(self.events+[self.stop_reason]).lower())
        self.assertNotIn("applied",self.events)

    def pending_task(self):
        task=self.pool.submit(apply_and_verify,self.agent,CHANGE)
        self.assertTrue(self.pending.wait(3))
        return task

    def test_request_names_exact_change_and_read_approval_sends_nothing(self):
        task=self.pending_task()
        request=self.request
        self.assertEqual(request["context"],"kind-ea-824c")
        self.assertEqual(request["items"],[TARGET])
        self.assertEqual(request["change"],CHANGE)
        self.assertEqual((CHANGE["generation"],CHANGE["before"],CHANGE["after"]),(4,8081,8080))
        self.assertEqual(request["fields"],["readiness probe port","rollout status"])
        self.assertEqual(request["limit"],1)
        self.agent.decide("approve",self.agent.ticket)
        self.assertFalse(self.agent.gate.is_set())
        self.agent.cancel()
        with self.assertRaises(Stopped):
            task.result(3)
        self.agent.api.call_api.assert_not_called()

    def test_stale_ticket_sends_nothing(self):
        task=self.pending_task()
        self.agent.decide("apply","old-ticket")
        self.assertFalse(self.agent.gate.is_set())
        self.agent.cancel()
        with self.assertRaises(Stopped):
            task.result(3)
        self.agent.api.call_api.assert_not_called()

    def test_one_approval_cannot_send_a_second_patch(self):
        writers=[]
        class Recorder(MetadataTool):
            def __init__(tool,*args,**kwargs):
                super().__init__(*args,**kwargs)
                writers.append(tool)
        self.enterContext(patch("repair.MetadataTool",Recorder))
        task=self.start()
        self.assertTrue(task.result(3))
        write=self.agent.handles["write"]
        self.status.side_effect=lambda _,target:POD_DATA if target==POD else DEPLOYMENT
        with self.assertRaises(Exception):
            writers[0].write(self.agent.channel,dict(handle=write,resource=TARGET["uid"],value="8080"))
        self.agent.close_handles("completed")
        self.agent.api.call_api.assert_called_once()

    def test_failed_verification_sends_no_further_patch(self):
        unhealthy=fixed()
        unhealthy["status"].update(readyReplicas=0,availableReplicas=0,unavailableReplicas=1)
        self.status.side_effect=[POD_DATA,DEPLOYMENT,unhealthy,unhealthy]
        with patch("repair.SAMPLES",2):
            self.assertFalse(self.start().result(5))
        self.agent.api.call_api.assert_called_once()
        self.assertIn("applied",self.events)
        self.assertNotIn("verified",self.events)
        self.assertIn("did not converge",self.stop_reason)

    def test_verification_of_a_replaced_uid_never_reports_success(self):
        replaced=fixed()
        replaced["metadata"]["uid"]="replacement"
        api=Mock()
        api.call_api.return_value.data=json.dumps(replaced)
        earlier=iter([POD_DATA,DEPLOYMENT])
        self.status.side_effect=lambda _,target:next(earlier,None) or live_status(api,target)
        self.assertFalse(self.start().result(3))
        self.agent.api.call_api.assert_called_once()
        self.assertNotIn("verified",self.events)
        self.assertIn("Verification stopped",self.stop_reason)

    def test_replacement_before_dispatch_has_no_effect(self):
        self.status.side_effect=[POD_DATA,TargetChanged()]
        self.assertFalse(self.start().result(3))
        self.agent.api.call_api.assert_not_called()
        self.assertIn("No patch sent",self.stop_reason)

    def test_replacement_after_acknowledgement_never_reports_success(self):
        self.status.side_effect=[POD_DATA,DEPLOYMENT,TargetChanged()]
        self.assertFalse(self.start().result(3))
        self.agent.api.call_api.assert_called_once()
        self.assertIn("applied",self.events)
        self.assertNotIn("verified",self.events)
        self.assertIn("Verification stopped",self.stop_reason)

    def test_all_rollout_counters_must_agree(self):
        for key in ("observedGeneration","updatedReplicas","readyReplicas","availableReplicas",
                    "replicas","unavailableReplicas"):
            obj=fixed()
            obj["status"][key]=2
            self.assertFalse(rollout(obj,CHANGE)["healthy"])

    def test_system_and_ambiguous_targets_do_not_qualify(self):
        obj=deepcopy(DEPLOYMENT)
        obj["metadata"]["namespace"]="kube-system"
        self.assertIsNone(mismatch(obj))
        obj=deepcopy(DEPLOYMENT)
        obj["spec"]["template"]["spec"]["containers"][0]["ports"].append(dict(containerPort=9000))
        self.assertIsNone(mismatch(obj))
        self.assertIsNone(mismatch(fixed()))

    def test_only_observed_failure_on_the_affected_owner_can_qualify(self):
        a=self.agent
        a.goal="diagnosis"
        a.owners={"instance":(POD,TARGET)}
        a.upstream.workspace=SimpleNamespace(targets={"D1":TARGET},evidence={
            "replicas":{"D1":dict(count=0,desired=1,probe=mismatch(DEPLOYMENT))}})
        a.workspace=SimpleNamespace(targets={"P1":POD},evidence={
            "containers":{"P1":dict(ready=False)},"events":{"P1":dict(warnings=[])}})
        self.assertIsNone(proposal(a))
        a.workspace.evidence["events"]["P1"]["warnings"]=["Readiness probe failed"]
        self.assertEqual(proposal(a),CHANGE)
        a.workspace.evidence["containers"]["P1"]["ready"]=True
        self.assertIsNone(proposal(a))


if __name__=="__main__":
    unittest.main()
