"""Namespace-scoped metadata only. No workload credentials, actions or grants."""
from contextlib import contextmanager
import json
import sys
import time
from urllib.parse import urlparse

from kubernetes import config
from kubernetes.config.kube_config import KUBE_CONFIG_DEFAULT_LOCATION, KubeConfigMerger
from cluster import KINDS, LIMIT, META, collection, get
from cluster_settings import local_api, CONFIG, CONTEXT


def contexts():
    choices = {"lab": CONTEXT} if CONFIG.is_file() else {}
    namespaces = {}
    issue = None
    try:
        # No active context is required to list entries. Do not load credentials
        # or call exec plugins while showing the review list.
        merged = KubeConfigMerger(KUBE_CONFIG_DEFAULT_LOCATION).config
        for entry in merged.value["contexts"] if merged else []:
            item = entry.value
            key = "host/" + item["name"]
            choices[key] = item["name"]
            namespace = item["context"].get("namespace")
            if isinstance(namespace, str) and namespace:
                namespaces[key] = namespace
    except Exception:
        issue = "Could not read the host kubeconfig."
    return dict(contexts=choices, namespaces=namespaces, kinds=list(KINDS), issue=issue)


def emit(**row):
    print(json.dumps(row), flush=True)


def project(obj, namespace):
    if obj["kind"] != "PartialObjectMetadata":
        raise ValueError("Metadata required")
    m = obj["metadata"]
    if m["namespace"] != namespace:
        raise ValueError("Wrong namespace")
    return dict(name=m["name"], uid=m["uid"], version=m["resourceVersion"])


def observe(api, kind, namespace, cluster):
    path = collection(kind, namespace)
    with get(api, path, META.format("List"), limit=LIMIT) as response:
        data = json.loads(response.data)
    if data["kind"] != "PartialObjectMetadataList" or data["metadata"].get("continue"):
        raise ValueError("Incomplete snapshot")
    items = [project(item, namespace) for item in data["items"] or []]
    cursor = data["metadata"]["resourceVersion"]
    emit(snapshot=items, version=cursor, cluster=cluster)
    while True:
        started = time.monotonic()
        with get(api, path, META.format(""), watch="true", resourceVersion=cursor,
                 timeoutSeconds=4, allowWatchBookmarks="true") as response:
            for line in response:
                row = json.loads(line)
                if row["type"] == "BOOKMARK":
                    cursor = row["object"]["metadata"]["resourceVersion"]
                    continue
                if row["type"] not in ("ADDED", "MODIFIED", "DELETED"):
                    raise ValueError("Relist required")
                item = project(row["object"], namespace)
                cursor = item["version"]
                emit(event=row["type"], **item)
        if time.monotonic() - started < 1:
            raise ValueError("Watch interrupted")
        emit(heartbeat=True)


def main():
    available = contexts()
    if len(sys.argv) == 1:
        emit(**available)
        return
    key, kind, namespace = sys.argv[1:]
    with connected_api(key) as api:
        observe(api, kind, namespace, available["contexts"][key])


@contextmanager
def connected_api(key):
    """Open only the exact host context pinned by a saved connection."""
    if key == "lab":
        with local_api() as api:
            yield api
    elif key.startswith("host/") and key[5:]:
        with config.new_client_from_config(context=key[5:], persist_config=False) as api:
            if urlparse(api.configuration.host).scheme != "https" or not api.configuration.verify_ssl:
                raise ValueError("Verified HTTPS required")
            yield api
    else:
        raise ValueError("Unknown context")


if __name__ == "__main__":
    main()
