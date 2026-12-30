"""Narrow, single-use Deployment repair for the dedicated local kind lab."""
import json
import time

from authorization import Authority, Capability, MetadataTool, binding
from cluster import TargetChanged, collection, identity, number, status_object
from health import related, ports, mismatch
from cluster_settings import CONTEXT
from workers import ENGINE

SAMPLES = 60
DURATION = 90
ROOT = "/spec/template/spec/containers/0"


def proposal(agent):
    """Require matching evidence from both approved scopes, independent of model claims."""
    if not agent.upstream or agent.goal != "diagnosis":
        return
    first = agent.upstream.workspace
    affected = {first.targets[r]["uid"]:v for r,v in first.evidence.get("replicas", {}).items()
                if v.get("probe") and v["count"] < v["desired"]}
    evidence = agent.workspace.evidence
    candidates = {}
    for ref, result in evidence.get("events", {}).items():
        status = evidence.get("containers", {}).get(ref, {})
        if status.get("ready") is not False or "Readiness probe failed" not in result["warnings"]:
            continue
        pod = agent.workspace.targets[ref]
        target = agent.owners[pod["uid"]][1]
        data = affected.get(target["uid"])
        if not data:
            continue
        probe = data["probe"]
        path = ROOT + "/readinessProbe/" + probe["method"] + "/port"
        candidates[target["uid"]] = dict(target=target, pod=pod, path=path, ready=data["count"],
                                          desired=data["desired"], **probe)
    # Do not silently select one of several independent broken workloads.
    if len(candidates) == 1:
        return next(iter(candidates.values()))


def rollout(obj, change):
    meta, spec = obj["metadata"], obj["spec"]
    status = obj.get("status", {})
    expected = change["generation"] + 1
    port = ports(spec["template"]["spec"])
    if (meta["generation"] != expected or spec["replicas"] != change["desired"] or not port
            or port["container"] != change["container"] or port["method"] != change["method"]
            or port["before"] != change["after"] or port["after"] != change["after"]):
        raise TargetChanged
    data = dict(generation=expected, observed=number(status.get("observedGeneration", 0)),
                desired=change["desired"], port=port["before"])
    for key in ("replicas", "readyReplicas", "updatedReplicas", "availableReplicas", "unavailableReplicas"):
        data[key] = number(status.get(key, 0))
    data["healthy"] = (data["observed"] == expected and data["unavailableReplicas"] == 0 and
                       all(data[k] == data["desired"] for k in
                           ("replicas","readyReplicas","updatedReplicas","availableReplicas")))
    return data


class ProbeStore:
    def __init__(self, api, change, emit):
        self.api, self.change, self.emit = api, change, emit
        self.dispatched = False

    def prepare(self, uid, value, request):
        change = self.change
        target, pod = change["target"], change["pod"]
        if target["uid"] != uid or value != str(change["after"]):
            raise PermissionError
        self.emit("preflight", request=request, tool="k8s.status", target=target)
        if related(self.api, [target]).get(pod["uid"]) != (pod, target):
            raise TargetChanged
        actual = status_object(self.api, pod)
        obj = status_object(self.api, target)
        probe = mismatch(obj)
        if (not probe or any(change[k] != v for k,v in probe.items())
                or obj["spec"]["replicas"] != change["desired"]
                or obj.get("status", {}).get("readyReplicas", 0) >= change["desired"]
                or ports(actual["spec"]) != {k:probe[k] for k in probe if k != "generation"}
                or not any(c["type"] == "Ready" and c["status"] == "False"
                           for c in actual.get("status", {}).get("conditions", []))):
            raise TargetChanged
        path = ROOT + "/readinessProbe/" + probe["method"] + "/port"
        if path != change["path"]:
            raise TargetChanged
        return request, [
            dict(op="test", path="/metadata/uid", value=uid),
            dict(op="test", path="/metadata/generation", value=probe["generation"]),
            dict(op="test", path="/metadata/resourceVersion", value=obj["metadata"]["resourceVersion"]),
            dict(op="test", path=ROOT+"/name", value=probe["container"]),
            dict(op="test", path=path, value=probe["before"]),
            dict(op="replace", path=path, value=probe["after"]),
        ]

    def abort(self, staged):
        # Only an in-memory document has been staged.
        pass

    def commit(self, staged):
        request, patch = staged
        target = self.change["target"]
        path = collection("Deployment",target["namespace"]) + "/" + target["name"]
        self.emit("applying", request=request, tool="k8s.patch", target=target)
        self.dispatched = True
        response = self.api.call_api(path, "PATCH", body=patch, auth_settings=["BearerToken"],
                                     header_params={"Content-Type":"application/json-patch+json",
                                                    "Accept":"application/json"},
                                     _preload_content=False, _return_http_data_only=True, _request_timeout=6)
        try:
            obj = json.loads(response.data)
            if identity(obj["kind"], obj["metadata"]) != target:
                raise TargetChanged
            rollout(obj, self.change)
        finally:
            response.close()
            response.release_conn()


def apply_and_verify(agent, change):
    """One decision funds two separate assignments. Only the write store can send a patch."""
    target = change["target"]
    uid, owner = target["uid"], agent.owner_ref
    execution = agent.execution_ref
    if not owner or not execution:
        raise PermissionError
    channel = agent.channel

    def verify(candidate):
        if (candidate is channel and agent.execution_ref == execution and agent.owner_ref == owner
                and agent.verify(candidate) == agent.alias):
            return execution
        return None

    config = dict(context=CONTEXT, change=change, samples=SAMPLES, seconds=DURATION)
    write = Capability("k8s-repair-probe", 1, ("status",))
    read = Capability("k8s-rollout", 1, ("status",))
    auth = Authority({(owner,execution,uid)}, time.monotonic, engine=ENGINE, capabilities=[write,read],
                     adapters={binding("probe",config):{write.digest}, binding("rollout",config):{read.digest}})
    store = ProbeStore(agent.api, change, agent.emit)
    writer = MetadataTool(auth, verify, None, field="status", adapter="probe",
                          configuration=config, store=store)

    def sample(resource, request):
        agent.emit("checking", tool="k8s.status", target=target, request=request)
        return {"status":rollout(status_object(agent.api,target), change)}

    reader = MetadataTool(auth, verify, sample, field="status", adapter="rollout", configuration=config)
    ticket = agent.wait_for_decision(tool="metadata.write", check="repair", ownerRef=owner,
                                     executionRef=execution, context=CONTEXT, items=[target], change=change,
                                     reason="Readiness failed on a different port from the container’s only declared TCP port.",
                                     fields=["readiness probe port", "rollout status"], limit=1)
    with agent.lock:
        agent.check()
        if verify(agent.channel) != execution:
            raise PermissionError
        agent.grant_owner = owner
        agent.auth = auth
        for name, cap, count in (("write",write,1), ("read",read,SAMPLES)):
            agent.handles[name] = auth.approve(
                owner, requester=execution, worker=execution, recipient=execution, resource=uid,
                action="metadata."+name, request_key=ticket+"-"+name, reads=count,
                duration=DURATION, capability=cap.reference)
        writing, reading = agent.handles["write"], agent.handles["read"]
        agent.gate.clear()
        agent.emit("granted", ticket=ticket, tool="approve", deadline=int((time.time()+DURATION)*1000))
    applied = False
    try:
        writer.write(agent.channel, dict(handle=writing, resource=uid, value=str(change["after"])))
        applied = True
        agent.emit("applied", target=target, tool="k8s.patch")
        for i in range(SAMPLES):
            agent.check()
            data = reader.invoke(agent.channel, dict(handle=reading, resource=uid, action="metadata.read"))["status"]
            with agent.lock:
                agent.check()
                agent.emit("verified" if data["healthy"] else "verifying", target=target,
                           tool="k8s.status", data=data)
            if data["healthy"]:
                return True
            if i+1 < SAMPLES:
                agent.gate.wait(1)
        reason = "Rollout did not converge within 60 checks. Inspect the Deployment before further changes."
    except Exception:
        if applied:
            reason = "Change applied. Verification stopped or the Deployment changed. Check the live rollout."
        elif store.dispatched:
            reason = "Patch outcome uncertain. Check the live Deployment before retrying."
        else:
            reason = "No patch sent. The target, evidence or authorization could not be confirmed."
    agent.emit("repairStopped", target=target, reason=reason)
    return False
