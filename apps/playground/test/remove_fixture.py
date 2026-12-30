"""Remove only the disposable Deployment created by the live workload test."""
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from cluster_settings import local_api


def remove(apps, name, uid):
    from kubernetes.client.exceptions import ApiException
    if not re.fullmatch(r"ea-check-[0-9a-f]{8}-[0-9a-f]{3}", name) or not uid:
        raise ValueError("Missing fixture identity")
    try:
        apps.delete_namespaced_deployment(name, "default", body={"preconditions": {"uid": uid}},
                                          _request_timeout=6)
    except ApiException as error:
        if error.status == 404:
            return
        if error.status != 409:
            raise
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        try:
            current = apps.read_namespaced_deployment(name, "default", _request_timeout=3)
        except ApiException as error:
            if error.status == 404:
                return
            raise
        if current.metadata.uid and current.metadata.uid != uid:
            return
        time.sleep(0.25)
    raise TimeoutError("Fixture cleanup unconfirmed")


if __name__ == "__main__":
    from kubernetes.client import AppsV1Api
    with local_api() as api:
        remove(AppsV1Api(api), *sys.argv[1:])
