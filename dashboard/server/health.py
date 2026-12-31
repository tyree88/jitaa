"""Host-only Kubernetes projections for local workload diagnosis."""
import json
from collections import defaultdict

from cluster import (TargetChanged, collection, get, identity, inventory, metadata_list, number,
                     project, status_object)

FIELDS = {
    "replicas": ["ready / desired replicas", "updated replicas", "available replicas",
                 "Unready Deployment only · generation, container, readiness and declared TCP ports"],
    "restarts": ["regular container restart count"],
    "containers": ["phase", "Pod Ready", "ready / total containers", "restart count",
                   "current and previous failure reasons", "scheduling condition"],
    "events": ["warning categories for this Pod UID (up to 50 events)"],
}

REASONS = {"CrashLoopBackOff", "OOMKilled", "ErrImagePull", "ErrImageNeverPull", "ImagePullBackOff",
           "InvalidImageName", "CreateContainerConfigError", "CreateContainerError", "RunContainerError",
           "Error", "ContainerCannotRun", "StartError", "Evicted"}
WARNINGS = {"FailedScheduling", "FailedMount", "FailedAttachVolume", "FailedCreatePodSandBox",
            "BackOff", "FailedToRetrieveImagePullSecret"}


def ports(spec):
    """Never infer a port from arbitrary text, commands, environment or probe headers."""
    containers = spec.get("containers", [])
    if len(containers) != 1 or spec.get("hostNetwork"):
        return
    container = containers[0]
    declared = container.get("ports", [])
    if len(declared) != 1 or declared[0].get("protocol", "TCP") != "TCP":
        return
    probe = container.get("readinessProbe", {})
    for method in ("httpGet", "tcpSocket"):
        endpoint = probe.get(method, {})
        old, new = endpoint.get("port"), declared[0].get("containerPort")
        if (not endpoint.get("host") and all(type(p) is int and 1 <= p <= 65535 for p in (old,new))):
            return dict(container=container["name"], method=method, before=old, after=new)


def mismatch(obj):
    meta, spec = obj["metadata"], obj["spec"]
    if (obj["kind"] != "Deployment" or meta["namespace"] not in ("default", "ea-lab")
            or spec.get("paused") or spec.get("replicas", 0) < 1):
        return
    probe = ports(spec["template"]["spec"])
    if probe and probe["before"] != probe["after"]:
        return dict(probe, generation=number(meta["generation"]))


def controller(meta):
    for ref in meta.get("ownerReferences", []):
        if ref.get("controller") is True:
            return ref["kind"], ref["uid"]


def related(api, targets):
    """Resolve only controlling owner references within the same namespace."""
    groups = defaultdict(dict)
    for item in targets:
        groups[item["namespace"]][item["kind"], item["uid"]] = item
    result = {}
    for namespace, owners in groups.items():
        if any(kind == "Deployment" for kind, _ in owners):
            path = "/apis/apps/v1/namespaces/" + namespace + "/replicasets"
            for meta in metadata_list(api, path):
                parent = owners.get(controller(meta))
                if parent and parent["kind"] == "Deployment" and meta["namespace"] == namespace:
                    owners["ReplicaSet", identity("ReplicaSet", meta)["uid"]] = parent
        for meta in metadata_list(api, collection("Pod", namespace)):
            if meta["namespace"] != namespace:
                continue
            pod = identity("Pod", meta)
            parent = owners.get(("Pod", pod["uid"])) or owners.get(controller(meta))
            if parent:
                result[pod["uid"]] = (pod, parent)
    return result


def confirm(api, targets):
    groups = defaultdict(list)
    for target in targets:
        groups[target["kind"], target["namespace"]].append(target)
    for group in groups.values():
        actual = inventory(api, group[0])
        if any(target not in actual for target in group):
            raise TargetChanged


def warnings(api, target):
    path = "/api/v1/namespaces/" + target["namespace"] + "/events"
    selector = "involvedObject.uid=" + target["uid"] + ",type=Warning"
    with get(api, path, "application/json", fieldSelector=selector, limit=50) as response:
        body = json.loads(response.data)
    if body["kind"] != "EventList":
        raise ValueError
    found = set()
    for event in body["items"] or []:
        obj = event["involvedObject"]
        if any(obj.get(key) != value for key, value in target.items()) or event["type"] != "Warning":
            raise TargetChanged
        reason = event["reason"]
        if reason in WARNINGS:
            found.add(reason)
        if reason == "Unhealthy":
            for probe in ("Readiness", "Liveness", "Startup"):
                if event.get("message", "").startswith(probe + " probe failed"):
                    found.add(probe + " probe failed")
    confirm(api, [target])
    return {"warnings": sorted(found)}, body["metadata"]["resourceVersion"]


def health(api, target, check):
    if check == "events":
        return warnings(api, target)
    obj = status_object(api, target)
    status = obj.get("status") or {}
    if check == "restarts":
        return project(obj, "b"), obj["metadata"]["resourceVersion"]
    data = project(obj, "a")
    if check == "replicas":
        if data["count"] < data["desired"] and (probe := mismatch(obj)):
            data["probe"] = probe
        field = "numberAvailable" if target["kind"] == "DaemonSet" else "availableReplicas"
        data.update(updated=project(obj, "b")["count"], available=number(status.get(field, 0)))
    elif check == "containers":
        conditions = status.get("conditions", [])
        reasons, previous = set(), set()
        if any(c["type"] == "PodScheduled" and c.get("reason") == "Unschedulable"
               and c["status"] == "False" for c in conditions):
            reasons.add("Unschedulable")
        if status.get("reason") == "Evicted":
            reasons.add("Evicted")
        for container in status.get("containerStatuses", []) + status.get("initContainerStatuses", []):
            for state in ("state", "lastState"):
                for kind in ("waiting", "terminated"):
                    reason = container.get(state, {}).get(kind, {}).get("reason")
                    if reason in REASONS:
                        (reasons if state == "state" else previous).add(reason)
        phase = status.get("phase")
        data.update(project(obj, "b"), ready=any(c["type"] == "Ready" and c["status"] == "True"
                                                for c in conditions),
                    phase=phase if phase in ("Pending", "Running", "Succeeded", "Failed") else "Unknown",
                    reasons=sorted(reasons), previous=sorted(previous))
    else:
        raise ValueError
    return data, obj["metadata"]["resourceVersion"]
