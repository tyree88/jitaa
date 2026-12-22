"""Small blocking MCP client for the EA loopback gateway's JSON response mode."""
from http.client import HTTPConnection
import json
import os
from urllib.parse import urlsplit
from uuid import uuid4


class Agent:
    """One execution per instance. No cached decisions, retries or provider credentials."""

    def __init__(self, endpoint=None, token=None, *, timeout=90):
        url = urlsplit(endpoint or os.environ["EA_MCP_GATEWAY"])
        if (url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port
                or url.path != "/ops/mcp" or url.username is not None or url.query or url.fragment):
            raise ValueError("Expected the loopback EA gateway")
        self._port = url.port
        self._timeout = timeout
        self._key = token or os.environ["EA_MCP_KEY"]
        self._session = None
        self._version = "2025-11-25"

    def _send(self, method, params=None):
        headers = {"Authorization": "Bearer " + self._key, "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if self._session:
            headers.update({"Mcp-Session-Id": self._session, "MCP-Protocol-Version": self._version})
        elif method != "initialize":
            raise RuntimeError("Open the agent with a with statement")
        req = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not method.startswith("notifications/"):
            req["id"] = uuid4().hex
        conn = HTTPConnection("127.0.0.1", self._port, timeout=self._timeout)
        try:
            conn.request("DELETE" if method == "close" else "POST", "/ops/mcp",
                         None if method == "close" else json.dumps(req).encode(), headers)
            res = conn.getresponse()
            if res.status in (401, 403, 404):
                raise PermissionError("Gateway session refused")
            if res.status not in (200, 202, 204):
                raise RuntimeError(f"Gateway returned HTTP {res.status}")
            if method == "close" or "id" not in req:
                return
            # A workspace can hold multiple 500-object watches or MCP directories.
            limit = 16 * 1024 * 1024 if method == "tools/list" or req["params"].get("name") == "discover_workloads" else 1024 * 1024
            raw = res.read(limit + 1)
            if len(raw) > limit:
                raise RuntimeError("Gateway response exceeds the client limit")
            payload = json.loads(raw)
            if payload.get("id") != req["id"] or "result" not in payload:
                raise RuntimeError("MCP request failed")
            if method == "initialize":
                self._session = res.getheader("Mcp-Session-Id")
                if not self._session:
                    raise RuntimeError("Missing MCP session")
                self._version = payload["result"]["protocolVersion"]
            return payload["result"]
        finally:
            conn.close()

    def __enter__(self):
        if self._session or not self._key:
            raise RuntimeError("Use a fresh execution")
        self._send("initialize", {"protocolVersion": self._version, "capabilities": {},
                                  "clientInfo": {"name": "ea-python", "version": "0.1.0"}})
        self._send("notifications/initialized")
        return self

    def list_tools(self):
        return self._send("tools/list")["tools"]

    def discover_workloads(self, kind):
        """Return public workload identities for this execution, without granting reads."""
        return self.call_tool("discover_workloads", {"kind": kind})["workloads"]

    def call_tool(self, name, arguments=None):
        result = self._send("tools/call", {"name": name, "arguments": {} if arguments is None else arguments})
        if result.get("isError"):
            raise PermissionError("Gateway withheld the result. Check the live graph.")
        return result["structuredContent"]

    def close(self):
        try:
            if self._session:
                self._send("close")
        finally:
            self._session = self._key = None

    def __exit__(self, exc_type, *_):
        try:
            self.close()
        except (OSError, RuntimeError):
            if exc_type is None:
                raise
