"""Write one status property of one Notion page through the compiled engine (#264). No worker gets the token.

Nothing here has run against Notion yet: prove.py holds that run. Notion can neither recall nor look up a page update,
so an update that got no clear answer stays unknown until its host stops. A page that shows the value is no proof."""

import http.client
import json
import re
from urllib.parse import urlsplit
from uuid import UUID

from authorization import Capability, MetadataTool, binding

TIMEOUT = 65  # Seconds for each wait on the socket. Notion itself stops after 60.
DEFINITION = Capability("notion-page-status", 1, ("status",))
# The answers by which Notion refuses a request. After any other one, such as 409 or 503, the update may have landed.
REFUSALS = {
    400: ("invalid_json", "invalid_request_url", "invalid_request", "validation_error", "missing_version"),
    401: ("unauthorized",), 403: ("restricted_resource",), 404: ("object_not_found",),
    429: ("rate_limited",), 529: ("service_overload",)}


def connect(api):
    """An open connection, over TLS except to this machine. Nothing is sent yet."""
    at = urlsplit(api)
    kind = http.client.HTTPSConnection if at.scheme == "https" else http.client.HTTPConnection
    link = kind(at.hostname, at.port, timeout=TIMEOUT)
    link.connect()
    return link


def ask(link, token, version, method, path, body=None):
    """Send one request and return its status and body. No retry, no redirect and no proxy."""
    try:
        link.request(method, path, body, {"Authorization": f"Bearer {token}", "Notion-Version": version,
                                          "Content-Type": "application/json"})
        answer = link.getresponse()
        return answer.status, answer.read()
    finally:
        link.close()


def refusal(status, body):
    """The error code when Notion itself refused the request, else None."""
    try:
        code = json.loads(body)["code"]
    except (ValueError, KeyError, TypeError):
        return None
    return code if code in REFUSALS.get(status, ()) else None


class PageStatus:
    """The store of one page and one property. Its configuration is a copy, and the approval names that copy."""

    def __init__(self, configuration, token):
        at = self.configuration = json.loads(json.dumps(configuration))
        if set(at) != {"api", "version", "resource", "page", "property", "options"}:
            raise ValueError("Name the api, version, resource, page, property and options")
        base = urlsplit(at["api"])
        if at["api"] != f"{base.scheme}://{base.netloc}" or not (
                base.scheme == "https" or base.scheme == "http" and base.hostname in ("127.0.0.1", "::1")):
            raise ValueError("Use an https:// base without a path, or http:// to this machine")
        if str(UUID(at["page"])) != at["page"]:
            raise ValueError("Write the page ID in lower case with dashes")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", token):
            raise ValueError("Not a Notion token")  # http.client would show a token that is no header value.
        self._token, self._refused = token, set()

    def prepare(self, resource, value, request_id):
        """Build the whole request. The approval names the alias, so another one must not reach this page."""
        at = self.configuration
        if resource != at["resource"]:
            raise ValueError("This adapter serves another page")
        if value not in at["options"]:
            raise ValueError("This adapter does not map the value")
        change = {at["property"]: {"status": {"id": at["options"][value]}}}
        return request_id, at["api"], at["version"], f"/v1/pages/{at['page']}", json.dumps({"properties": change})

    def commit(self, staged):
        request_id, api, version, path, body = staged
        try:
            link = connect(api)
        except BaseException:
            self._refused.add(request_id)  # Nothing was sent, whatever stopped it.
            raise
        self.answered(request_id, *ask(link, self._token, version, "PATCH", path, body))

    def answered(self, request_id, status, body):
        if status == 200:
            return
        code = refusal(status, body)
        if code:
            self._refused.add(request_id)
        raise RuntimeError(f"Notion answered {status} {code or 'and the outcome is unknown'}")

    def abort(self, staged):
        """Nothing was sent."""

    def revoke(self, request_id):
        """"revoked" only for an update that cannot have landed. None leaves its outcome unknown."""
        return "revoked" if request_id in self._refused else None


def page_tool(authority, verify, configuration, token):
    """The tool and its store share one configuration, so what the owner approves is what the store uses."""
    store = PageStatus(configuration, token)
    return MetadataTool(authority, verify, None, field="status", adapter="notion-page-status",
                        configuration=store.configuration, store=store)


def approve_update(authority, owner, tool, worker, *, effect, duration, request_key, task=None):
    """One update of the tool's page. It always pins the definition and the adapter, and names the effect."""
    if effect is None:
        raise ValueError("Name the effect")
    return authority.approve(
        owner, worker=worker, recipient=worker, action="metadata.write", resource=tool.configuration["resource"],
        duration=duration, request_key=request_key, capability=DEFINITION.reference,
        adapter=binding(tool.adapter, tool.configuration), effect=effect, task=task)
