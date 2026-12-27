"""A worker's client for the Rust host. It asks for protected reads. The host decides and releases.

It holds no provider credential, caches no decision and never retries: a second call is a second decision."""

import json
import socket
from contextlib import contextmanager
from threading import Lock

VERSION = 1
LIMIT = 64 * 1024  # Bytes in one reply. The host's provider cannot send it more.


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate field")
    return fields


def _refuse(value):
    raise ValueError("Not JSON")


def _finite(text):
    value = float(text)
    if value in (float("inf"), float("-inf")):  # 1e400 is JSON, and no number that this client can hand on.
        raise ValueError("Not finite")
    return value


class Worker:
    """One worker on the channel its supervisor passed down: a connected socket or its descriptor.

    The channel is the worker's identity, so there is no name to give."""

    def __init__(self, channel, *, timeout=15):
        self._channel = channel if isinstance(channel, socket.socket) else socket.socket(fileno=channel)
        self._channel.set_inheritable(False)  # A process this worker starts is not this worker.
        self._channel.settimeout(timeout)
        self._replies = self._channel.makefile("rb")
        self._lock = Lock()
        self._serial = 0
        with self._or_end():
            reply = self._exchange({"versions": [VERSION]})
            if type(reply.get("version")) is not int or reply != {"version": VERSION}:
                raise ValueError("No common version")

    def assignment(self, handle, *, task=None):
        """`task` is the reference of the task that the handle was approved in, if there is one."""
        return Assignment(self, handle, task)

    def close(self):
        self._replies.close()
        self._channel.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _invoke(self, handle, action, resource, task):
        request = {"handle": handle, "action": action, "resource": resource}
        if task is not None:
            request["task"] = task
        # A value that JSON cannot carry is the caller's error. It is raised here, before the channel is touched.
        json.dumps(request, allow_nan=False)
        # One request at a time. The host ends a channel that sends a second one before its answer.
        with self._lock, self._or_end():
            self._serial += 1
            reply = self._exchange({"serial": self._serial, **request})
            serial = reply.pop("serial", None)
            ours = type(serial) is int and serial == self._serial  # Not True or 1.0, which equal 1
            # The host may refuse a request without having read its serial. A result always names it.
            denied = reply == {"error": "Access denied"} and (ours or serial is None)
            if not denied and (not ours  # An answer to something else
                               or set(reply) != {"result"} or type(reply["result"]) is not dict):
                raise ValueError("Unexpected answer")
        if denied:
            raise PermissionError("Access denied")
        return reply["result"]

    def _exchange(self, message):
        self._channel.sendall(json.dumps(message).encode() + b"\n")
        line = self._replies.readline(LIMIT)
        # A frame is UTF-8. Given the bytes, json.loads would guess at UTF-16 and UTF-32, skip a byte order mark
        # and pass half a surrogate pair.
        reply = json.loads(line.decode(), object_pairs_hook=_unique, parse_constant=_refuse, parse_float=_finite)
        if not line.endswith(b"\n") or type(reply) is not dict:
            raise ValueError("Not a frame")
        return reply

    @contextmanager
    def _or_end(self):
        """End the channel on anything but a clear answer. A late one must never be read as the next."""
        try:
            yield
        except (OSError, ValueError, RecursionError):
            self.close()
            raise ConnectionError("Host unavailable") from None
        except BaseException:
            self.close()
            raise


class Assignment:
    """One approved handle. The host decides at every call whether it still allows anything."""

    def __init__(self, worker, handle, task):
        self._worker = worker
        self._handle = handle
        self._task = task

    def invoke(self, action, resource):
        """Ask the host for one protected call. PermissionError: denied. ConnectionError: no answer."""
        return self._worker._invoke(self._handle, action, resource, self._task)

    def storage(self, resource):
        return Storage(self, resource)


class Storage:
    """One resource of one assignment. A new approval needs a new object."""

    def __init__(self, assignment, resource):
        self._assignment = assignment
        self._resource = resource

    def read(self):
        return self._assignment.invoke("metadata.read", self._resource)
