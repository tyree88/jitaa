"""Read-only projections for the dedicated local kind context."""
from contextlib import contextmanager
import json
import re
from urllib.parse import urlparse

from pod import CONFIG, CONTEXT, NAMESPACE

# No API paths or selectors come from a task, worker, or browser.
KINDS = {
    "Deployment": ("/apis/apps/v1", "deployments"),
    "StatefulSet": ("/apis/apps/v1", "statefulsets"),
    "DaemonSet": ("/apis/apps/v1", "daemonsets"),
    "Job": ("/apis/batch/v1", "jobs"),
    "Pod": ("/api/v1", "pods"),
}
META = "application/json;as=PartialObjectMetadata{};g=meta.k8s.io;v=v1"
NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,252}")
LIMIT = 500


class TargetChanged(Exception):
    pass


@contextmanager
def local_api():
    from kubernetes import config
    with config.new_client_from_config(config_file=str(CONFIG), context=CONTEXT, persist_config=False) as api:
        endpoint = urlparse(api.configuration.host)
        if endpoint.scheme != "https" or endpoint.hostname != "127.0.0.1":
            raise ValueError("Expected the local kind endpoint")
        yield api


@contextmanager
def get(api, path, accept, **params):
    response = api.call_api(path, "GET", query_params=list(params.items()), header_params={"Accept": accept},
                            auth_settings=["BearerToken"], _preload_content=False,
                            _return_http_data_only=True, _request_timeout=6)
    try:
        yield response
    finally:
        response.close()
        response.release_conn()


def identity(kind, metadata):
    fields = {k: metadata[k] for k in ("namespace", "name", "uid")}
    if not all(NAME.fullmatch(v) for v in fields.values()) or metadata.get("deletionTimestamp"):
        raise TargetChanged
    return {"kind": kind, **fields}


def collection(kind, namespace=None):
    prefix, plural = KINDS[kind]
    return prefix + ("/namespaces/"+namespace if namespace else "") + "/" + plural


def metadata_list(api, path):
    with get(api, path, META.format("List"), limit=LIMIT) as response:
        data = json.loads(response.data)
    if data.get("kind") != "PartialObjectMetadataList" or data["metadata"].get("continue"):
        raise ValueError("Unexpected or oversized catalog")
    for item in data["items"] or []:
        meta = item["metadata"]
        if meta.get("namespace") != NAMESPACE and not meta.get("deletionTimestamp"):
            yield meta


def inventory(api, scope=None):
    """Request partial metadata, then discard everything except public identity."""
    items = []
    for kind in ([scope["kind"]] if scope else KINDS):
        path = collection(kind, scope["namespace"] if scope else None)
        items.extend(identity(kind, meta) for meta in metadata_list(api, path))
        if len(items) > LIMIT:
            raise ValueError("Oversized catalog")
    return items


def checks(kind):
    if kind == "Pod":
        return {"a": ("readiness", ["status.containerStatuses[].ready", "count(spec.containers)"]),
                "b": ("restarts", ["status.containerStatuses[].restartCount"])}
    if kind == "Job":
        return {"a": ("completions", ["status.succeeded", "spec.completions"]),
                "b": ("failures", ["status.failed"])}
    if kind == "DaemonSet":
        return {"a": ("readiness", ["status.numberReady", "status.desiredNumberScheduled"]),
                "b": ("rollout", ["status.updatedNumberScheduled", "status.desiredNumberScheduled"])}
    return {"a": ("readiness", ["status.readyReplicas", "spec.replicas"]),
            "b": ("rollout", ["status.updatedReplicas", "spec.replicas"])}


def number(value):
    if type(value) is not int or value < 0:
        raise ValueError("Missing or invalid workload counter")
    return value


def project(obj, alias):
    status = obj.get("status") or {}
    kind = obj["kind"]
    if kind == "Pod":
        containers = status.get("containerStatuses") or []
        if alias == "b":
            return {"restarts": sum(number(c["restartCount"]) for c in containers)}
        return {"count": sum(c["ready"] is True for c in containers), "desired": len(obj["spec"]["containers"])}
    if kind == "Job":
        if alias == "b":
            return {"failed": number(status.get("failed", 0))}
        desired = obj["spec"].get("completions")
        return {"count": number(status.get("succeeded", 0)), "desired": number(desired) if desired is not None else None}
    _, fields = checks(kind)[alias]
    count = status.get(fields[0].split(".")[1], 0)
    desired = status["desiredNumberScheduled"] if kind == "DaemonSet" else obj["spec"]["replicas"]
    return {"count": number(count), "desired": number(desired)}


def status_object(api, target):
    path = collection(target["kind"], target["namespace"]) + "/" + target["name"] + "/status"
    with get(api, path, "application/json") as response:
        obj = json.loads(response.data)
    if identity(obj["kind"], obj["metadata"]) != target:
        raise TargetChanged
    return obj


def read_status(api, target, alias):
    obj = status_object(api, target)
    return project(obj, alias), obj["metadata"]["resourceVersion"]


class WatchExpired(Exception):
    pass


def watch_cursor(api, target, observed):
    """An old object's own version can predate the server's retained history."""
    kind = target["kind"]
    path = collection(kind, target["namespace"])
    with get(api, path, META.format("List"), fieldSelector="metadata.name="+target["name"]) as response:
        data = json.loads(response.data)
    if data["kind"] != "PartialObjectMetadataList" or data["metadata"].get("continue"):
        raise ValueError("Invalid watch snapshot")
    items = data["items"] or []
    if len(items) != 1 or identity(kind, items[0]["metadata"]) != target:
        raise TargetChanged
    # A different object version warrants a new authorized read. Otherwise watch
    # from the list snapshot, which includes every change through that position.
    if items[0]["metadata"]["resourceVersion"] != observed:
        return None
    return data["metadata"]["resourceVersion"]


def changed(api, target, version):
    # The watch receives metadata only. A change triggers another guarded status
    # request. Short server-side watch leases bound cleanup of an idle connection.
    kind = target["kind"]
    path = collection(kind, target["namespace"])
    try:
        with get(api, path, META.format(""), watch="true", resourceVersion=version,
                 fieldSelector="metadata.name="+target["name"], timeoutSeconds=3) as response:
            for line in response:
                event = json.loads(line)
                obj = event["object"]
                if event["type"] == "ERROR" and obj.get("code") == 410:
                    raise WatchExpired
                if event["type"] == "DELETED":
                    raise TargetChanged
                if event["type"] not in ("ADDED", "MODIFIED") or obj.get("kind") != "PartialObjectMetadata":
                    raise ValueError("Unexpected watch event")
                if identity(kind, obj["metadata"]) != target:
                    raise TargetChanged
                return True
    except Exception as exc:
        if getattr(exc, "status", None) == 410:
            raise WatchExpired from exc
        raise
    return False
