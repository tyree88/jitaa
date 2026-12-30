"""Provider side of the workload tools. Called by the private MCP server."""
import json
import sys

from health import confirm, ports
from observe import connected_api
from cluster import status_object, META, changed, collection, get, identity, read_status


def observe(api, target):
    path = collection("Deployment", target["namespace"])
    with get(api, path, META.format("List"), fieldSelector="metadata.name="+target["name"]) as response:
        data = json.loads(response.data)
    if len(data["items"]) != 1 or identity("Deployment", data["items"][0]["metadata"]) != target:
        raise ValueError("Deployment changed")
    return {"changed": changed(api, target, data["metadata"]["resourceVersion"])}


if __name__ == "__main__":
    tool, target = json.load(sys.stdin)
    with connected_api(target.pop("context")) as api:
        confirm(api, [target])
        if tool in ("deployment_readiness", "pod_readiness", "statefulset_readiness", "daemonset_readiness", "job_completions"):
            result, _ = read_status(api, target, "a")
        elif tool == "pod_restarts":
            result, _ = read_status(api, target, "b")
        elif tool == "deployment_probe":
            obj = status_object(api, target)
            pair = ports(obj["spec"]["template"]["spec"])
            result = ({"probePort": pair["before"], "declaredPort": pair["after"]} if pair
                      else {"probePort": "unknown", "declaredPort": "unknown"})
        elif tool == "watch_deployment":
            result = observe(api, target)
        else:
            raise ValueError
        print(json.dumps(result))
