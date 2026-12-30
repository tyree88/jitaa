"""The commissioning example with every decision in the compiled Rust host. Only the trusted host calls this module.

Python starts the processes, relays messages and works out the claim a result supports. Rust approves, reserves the
launch, binds the worker, decides each read and publishes."""

import secrets
import time
from copy import copy
from weakref import WeakKeyDictionary

from _ephemeral_authorization import Workers
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[2] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
del _sys, _Path, _src
from authorization import Authority
from examples.delegation.review import Commissioner, Execution, PublicationDenied, Review, UnsupportedFinding
from workers import Host


class RustCommissioner(Commissioner):
    """One compiled host for every run, so a channel or an approval counts once across all of them."""

    def __init__(self, clock=time.monotonic):
        super().__init__(clock)
        # Approving a role lets its runs exist. Each run gets an alias of its own, which nothing else may use.
        permissions = {("owner", "region-check", resource) for resource in ("alpha", "beta")}
        self.authority = Authority(permissions, clock, engine="rust")
        self.authority.route({"region-check": ("discovery", "reviewer")})  # Who proposes a run, and who it is for
        self._reviews = {}
        self._names = WeakKeyDictionary()  # Private channel -> the one name Rust knows it by

    def decide(self, actor, key, proposal, *, allow, seconds=60):
        # Rust refuses a proposal that policy does not list. No Python check stands before it.
        scope = (proposal.requester, proposal.specialist, proposal.resource, proposal.recipient, proposal.action)
        run = self.authority.commission(actor, key, scope, allow=allow, seconds=seconds)
        if run is None:
            return None
        with self._lock:
            # Rust returns the same handle for a repeated decision.
            return self._reviews.setdefault(run[1], RustReview(self, proposal, *run[:3]))

    def name(self, channel):
        """The channel's name, and whether this call gave it one."""
        with self._lock:
            new = channel not in self._names
            return self._names.setdefault(channel, secrets.token_hex(12)), new


class RustReview(Review):
    def __init__(self, commissioner, proposal, alias, handle, reference):
        self._commissioner, self.authority = commissioner, commissioner.authority
        self.resource, self.recipient = proposal.resource, proposal.recipient
        self.alias, self._handle, self._reference = alias, handle, reference

    def releases(self):
        return [event["request_id"] for event in self.authority.events if event["assignment"] == self._reference
                and (event["phase"], event["decision"]) == ("release", "allow")]

    def _launch(self, actor):
        self.authority.launch(actor, self._handle)

    def _host(self, launch):
        return Host(lambda alias: self._claim(launch(alias)), bindings=Workers())

    def _claim(self, worker):
        new = True  # Until the channel has a name, no other run can own it.
        try:
            name, new = self._commissioner.name(worker.channel)
            self.authority.claim(self._handle, name)
        except BaseException:
            if new:  # Another run owns a known channel and still needs its worker.
                worker.close()
            raise
        return worker

    def _bind(self, worker):
        self.authority.bind(self._handle, worker)

    def _execution(self, worker, tool):
        return RustExecution(self, worker, tool)


class RustExecution(Execution):
    def _invoke(self, message):
        tool = copy(self.tool)

        def provider(resource, request_id):
            self._request = request_id  # The read whose result the specialist sees. One delivery runs at a time.
            return self.tool.provider(resource, request_id)

        tool.provider = provider
        return tool.invoke(self.worker.channel, message)

    def _supported(self, finding, computed):
        self._computed = computed  # Rust compares them, and an unsupported claim spends its evidence.
        return finding

    def deliver(self, recipient):
        authority, handle = self.review.authority, self.review._handle
        authority.addressed(handle, recipient)  # Rust refuses anyone else before a read is spent.
        with self._delivery:
            finding = self._assess()
            try:
                authority.publish(handle, self.tool.verify(self.worker.channel), recipient, self._request,
                                  str(finding), str(self._computed))
            except PermissionError:
                # Rust's record of this read says why, so a caller catches the same error as with the Python example.
                if any((event["request_id"], event["phase"], event["reason"]) ==
                       (self._request, "publish", "unsupported_finding") for event in authority.events):
                    raise UnsupportedFinding("Unsupported finding") from None
                raise PublicationDenied("Publication denied") from None
            return finding
