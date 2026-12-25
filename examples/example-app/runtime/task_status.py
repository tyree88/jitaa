"""Read the ready and desired counts of approved Deployments for a task, through the compiled engine (#265).

The host keeps the token. Kubernetes knows only the adapter's service account and no task, so the engine and this file
decide which worker, task and object a read is for. The token stays valid after a task ends."""

import hashlib
import http.client
import json
import re
import ssl
from urllib.parse import urlsplit

from authorization import Capability, MetadataTool, binding
from cluster import TargetChanged, collection, identity, project

TIMEOUT = 6  # Seconds for each wait on the socket.
LIMIT = 2 << 20  # Bytes of one answer. A longer one is no longer JSON when it is cut, so it is refused.
DEFINITION = Capability("deployment-readiness", 1, ("status",))


class TaskStatus:
    """The provider. Its configuration is a copy, and the approval names that copy, with the certificate it trusts."""

    def __init__(self, api, authority_certificate, targets, token):
        at = urlsplit(api)
        if at.scheme != "https" or not at.hostname or api != f"https://{at.netloc}" or "@" in at.netloc:
            raise ValueError("Use an https:// address without a path")
        for target in targets.values():
            if identity("Deployment", target) != target:
                raise ValueError("Name the kind, namespace, name and uid of one Deployment")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", token):
            raise ValueError("Not a service account token")  # http.client would show a token that is no header value.
        self.configuration = json.loads(json.dumps(dict(
            api=api, certificate=hashlib.sha256(authority_certificate.encode()).hexdigest(), targets=targets)))
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # It checks the name and trusts nothing by default.
        self._tls.load_verify_locations(cadata=authority_certificate)
        self._token = token

    def read(self, resource, _request_id):
        """One GET. No retry, no redirect and no proxy, so one approved read is at most one provider call."""
        target = self.configuration["targets"][resource]  # An alias that nobody configured stops here.
        at = urlsplit(self.configuration["api"])
        link = http.client.HTTPSConnection(at.hostname, at.port, timeout=TIMEOUT, context=self._tls)
        try:
            link.request("GET", f"{collection(target['kind'], target['namespace'])}/{target['name']}/status",
                         headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"})
            answer = link.getresponse()
            if answer.status != 200:
                raise RuntimeError(f"Kubernetes answered {answer.status}")
            found = json.loads(answer.read(LIMIT))
        finally:
            link.close()
        if identity(found["kind"], found["metadata"]) != target:
            raise TargetChanged  # Another object has the name now. Kubernetes was asked, and the worker gets nothing.
        return {"status": project(found, "a")}


def status_tool(authority, verify, provider):
    """The tool and its provider share one configuration, so what the owner approves is what the provider uses."""
    return MetadataTool(authority, verify, provider.read, field="status", adapter="deployment-status",
                        configuration=provider.configuration)


def approve_status(authority, owner, tool, worker, resource, *, duration, request_key, task):
    """A read of one alias for one task. It always pins the definition and the adapter."""
    return authority.approve(
        owner, worker=worker, recipient=worker, action="metadata.read", resource=resource, duration=duration,
        request_key=request_key, capability=DEFINITION.reference, adapter=binding(tool.adapter, tool.configuration),
        task=task)
