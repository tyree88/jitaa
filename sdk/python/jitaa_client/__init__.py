"""Small blocking MCP client for the EA gateway: its JSON response mode over HTTPS or loopback, or the channel this process inherited."""
from http.client import HTTPConnection, HTTPSConnection
from contextlib import suppress
import json
import os
import socket
from threading import Lock
from urllib.parse import urlsplit
from uuid import uuid4


class ToolFailed(PermissionError):
    """The tool did not answer, or not in the approved form. The access of this execution still stands.

    `reference` names the call in the owner's Activity. This is a PermissionError so that an agent that catches only
    that one keeps running. Catch ToolFailed first to tell the two apart."""

    def __init__(self, reference):
        super().__init__(f"The tool failed. Your access still stands. Reference: {reference}")
        self.reference = reference


class Agent:
    """One execution per instance. No cached decisions, retries or provider credentials.

    `channel` is the connected socket, or its descriptor, that the host gave this process when it started it. The
    channel is the execution, so it takes no endpoint and no key.

    `user`, `purpose` and `parent` are shown to the owner of the dashboard, who can end all processes of one user.
    They are what your app says, and they give no access. `parent` is the `process` of the agent that started this one."""

    def __init__(self, endpoint=None, token=None, *, channel=None, timeout=90,
                 name="ea-python", version="0.1.0", user=None, purpose=None, parent=None):
        self.process = None  # The gateway's name for this execution, once it is open.
        claims = {"user": user, "purpose": purpose, "parent": parent}
        self._about = {"clientInfo": {"name": name, "version": version}}
        if claims := {key: value for key, value in claims.items() if value is not None}:
            self._about["_meta"] = {"jitaa": claims}
        self._timeout = timeout
        self._session = self._key = self._channel = None
        self._version = "2025-11-25"
        if channel is not None:
            if endpoint is not None or token is not None:
                raise ValueError("A channel takes no endpoint and no key")
            self._channel = channel if isinstance(channel, socket.socket) else socket.socket(fileno=channel)
            self._channel.set_inheritable(False)  # A program that this process starts is not this execution.
            self._channel.settimeout(timeout)
            self._replies = self._channel.makefile("rb")
            self._lock = Lock()
            return
        url = urlsplit(endpoint or os.environ["EA_MCP_GATEWAY"])
        # The key and every result travel in the clear over HTTP, so only this machine can use it.
        local = url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost") and url.port
        if (not local and not (url.scheme == "https" and url.hostname)
                or url.path != "/ops/mcp" or url.username is not None or url.query or url.fragment):
            raise ValueError("Expected the https:// address of the gateway, or http://127.0.0.1 on the same machine")
        self._connect = HTTPConnection if local else HTTPSConnection
        self._address = url.hostname, url.port
        self._key = token or os.environ["EA_MCP_KEY"]

    def _send(self, method, params=None):
        if not self._session and method != "initialize":
            raise RuntimeError("Open the agent with a with statement")
        req = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not method.startswith("notifications/"):
            req["id"] = uuid4().hex
        # A workspace can hold multiple 500-object watches or MCP directories.
        limit = 16 * 1024 * 1024 if method == "tools/list" or req["params"].get("name") == "discover_workloads" else 1024 * 1024
        payload = (self._frame if self._channel else self._post)(req, limit)
        if payload is None:
            return
        if "result" not in payload:
            raise RuntimeError("MCP request failed")
        if method == "initialize":
            self._version = payload["result"]["protocolVersion"]
        return payload["result"]

    @staticmethod
    def _answer(req, raw, limit):
        if len(raw) > limit:
            raise RuntimeError("Gateway response exceeds the client limit")
        payload = json.loads(raw)
        if type(payload) is not dict or payload.get("id") != req["id"]:
            raise RuntimeError("MCP request failed")
        return payload

    def _frame(self, req, limit):
        """One request on the channel at a time, also between threads."""
        frame = json.dumps(req, allow_nan=False).encode() + b"\n"
        with self._lock:
            if not self._channel:  # Another thread's request ended it meanwhile.
                raise ConnectionError("The gateway ended the channel")
            try:
                self._channel.sendall(frame)
                if "id" not in req:
                    return
                raw = self._replies.readline(limit + 1)
                if not raw:
                    if req["method"] == "close":
                        return
                    raise ConnectionError("The gateway ended the channel")
                if not raw.endswith(b"\n"):  # A frame that was cut short.
                    raise RuntimeError("MCP request failed")
                payload = self._answer(req, raw, limit)
            except BaseException:
                # A late answer must never be read as the next one, so anything but a clear answer is the end.
                self._end()
                raise
            self._session = True
            return payload

    def _post(self, req, limit):
        method = req["method"]
        headers = {"Authorization": "Bearer " + self._key, "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if self._session:
            headers.update({"Mcp-Session-Id": self._session, "MCP-Protocol-Version": self._version})
        conn = self._connect(*self._address, timeout=self._timeout)
        try:
            conn.request("DELETE" if method == "close" else "POST", "/ops/mcp",
                         None if method == "close" else json.dumps(req, allow_nan=False).encode(), headers)
            res = conn.getresponse()
            if res.status in (401, 403, 404):
                raise PermissionError("Gateway session refused")
            if res.status not in (200, 202, 204):
                raise RuntimeError(f"Gateway returned HTTP {res.status}")
            if method == "close" or "id" not in req:
                return
            payload = self._answer(req, res.read(limit + 1), limit)
            if method == "initialize" and "result" in payload:
                self._session = res.getheader("Mcp-Session-Id")
                self.process = res.getheader("Jitaa-Process")
                if not self._session:
                    raise RuntimeError("Missing MCP session")
            return payload
        finally:
            conn.close()

    def __enter__(self):
        if self._session or not (self._key or self._channel):
            raise RuntimeError("Use a fresh execution")
        try:
            self._send("initialize", {"protocolVersion": self._version, "capabilities": {}, **self._about})
            self._send("notifications/initialized")
        except BaseException:
            with suppress(Exception):  # __exit__ never runs, so release the channel or the session here.
                self.close()
            raise
        return self

    def list_tools(self):
        return self._send("tools/list")["tools"]

    def discover_workloads(self, kind):
        """Return public workload identities for this execution, without granting reads."""
        return self.call_tool("discover_workloads", {"kind": kind})["workloads"]

    def call_tool(self, name, arguments=None):
        result = self._send("tools/call", {"name": name, "arguments": {} if arguments is None else arguments})
        if result.get("isError"):
            error = result.get("_meta", {}).get("jitaa/error", {})
            if error.get("code") == "tool_failed":
                raise ToolFailed(error.get("reference"))
            raise PermissionError("Gateway withheld the result. Check the live graph.")
        return result["structuredContent"]

    def close(self):
        try:
            if self._session:
                self._send("close")
        finally:
            self._end()

    def _end(self):
        self._session = self._key = None
        if self._channel:
            self._replies.close()
            self._channel.close()
            self._channel = None

    def __exit__(self, exc_type, *_):
        try:
            self.close()
        except (OSError, RuntimeError):
            if exc_type is None:
                raise
