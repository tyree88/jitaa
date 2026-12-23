"""Synthetic identities and a provider that deliberately trusts the tool."""

import json
import multiprocessing
from dataclasses import dataclass, field

from authorization import Authority, METHODS


class RefusingLog(list):
    def append(self, event):
        raise OSError("log unavailable")


def outage(authority):
    """A host that cannot decide. Python cannot be reached. The compiled host cannot write the record it owes."""
    from unittest.mock import patch  # Not above: each worker process imports this file, and mock loads asyncio.
    if type(authority) is Authority:
        return patch.object(authority, "authorize", side_effect=ConnectionError)
    return patch.object(authority, "events", RefusingLog())


@dataclass
class Scenario:
    owner: str = "operator"
    workers: tuple[str, str] = ("worker-a", "worker-b")
    now: int = 0
    calls: list = field(default_factory=list)
    # A synthetic store whose writes stay invisible until committed.
    statuses: dict = field(default_factory=lambda: {"alpha": "ready", "beta": "ready"})
    staged: dict = field(default_factory=dict)
    writes: list = field(default_factory=list)  # (step, resource, request id)

    def clock(self):
        return self.now

    def prepare(self, resource, value, request_id):
        self.writes.append(("prepare", resource, request_id))
        self.staged[request_id] = (resource, value)
        return request_id

    def commit(self, staged):
        resource, value = self.staged.pop(staged)
        self.writes.append(("commit", resource, staged))
        self.statuses[resource] = value

    def abort(self, staged):
        resource, _ = self.staged.pop(staged)
        self.writes.append(("abort", resource, staged))

    def metadata(self, resource, request_id):
        self.calls.append((resource, request_id))
        return {
            "region": {"alpha": "east", "beta": "west"}[resource],
            "private": "synthetic-private-field",
        }


def run_worker(control, channel):
    """The test drives this process over a separate, test-only control pipe."""
    with control, channel:
        try:
            while True:
                channel.send_bytes(control.recv_bytes())
                control.send_bytes(channel.recv_bytes())
        except EOFError:
            return


class LocalWorker:
    """One private channel per spawned process, bound by the trusted parent."""

    def __init__(self, *, target=run_worker):
        ctx = multiprocessing.get_context("spawn")
        self.control, commands = ctx.Pipe()
        self.channel, worker = ctx.Pipe()
        self.process = ctx.Process(target=target, args=(commands, worker))
        self.process.start()
        self.instance_id = self.process.pid
        commands.close()
        worker.close()

    def proves(self, channel):
        return channel is self.channel and self.process.is_alive()

    def invoke(self, tool, message, method="invoke"):
        # The host, never the worker, selects the tool method. Check it before any exchange.
        if method not in METHODS or not callable(getattr(tool, method, None)):
            raise ValueError("Unknown tool method")
        self.control.send_bytes(json.dumps(message).encode())
        if not self.channel.poll(5):
            raise TimeoutError("Worker did not send a request")
        # Only the host selects the channel passed to the verifier.
        request = json.loads(self.channel.recv_bytes())
        failure = None
        try:
            result = getattr(tool, method)(self.channel, request)
        except PermissionError:
            result = None
        except BaseException as error:
            # Any tool failure, even a cancellation, reaches the worker as a denial, so the channel stays in step.
            result, failure = None, error
        self.channel.send_bytes(json.dumps(result).encode())
        if not self.control.poll(5):
            raise TimeoutError("Worker did not receive a decision")
        reply = json.loads(self.control.recv_bytes())
        if failure is not None:
            raise failure
        if reply is None:
            raise PermissionError("Access denied")
        return reply

    def close(self):
        self.control.close()
        self.channel.close()
        self.process.join(3)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join()


class IssuanceSnapshot:
    """Test control: check scope and expiry but never consult cancellation state."""

    def __init__(self, clock):
        self.clock = clock
        self.grants = {}

    def remember(self, handle, request):
        self.grants.setdefault(handle, (request, self.clock() + request.duration))

    def authorize(self, worker, handle, action, resource, request_id, phase, adapter=None):
        request, deadline = self.grants[handle]
        if self.clock() >= deadline or (worker, action, resource) != (
            request.worker, request.action, request.resource
        ):
            raise PermissionError("Access denied")
        return ("region",)
