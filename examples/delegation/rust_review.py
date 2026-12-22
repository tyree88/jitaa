"""The commissioning example with every decision in the compiled Rust host. Only the trusted host calls this module.

Python starts the processes, relays messages and works out the claim a result supports. Rust approves, reserves the
launch, binds the worker, decides each read and publishes."""

import secrets
import time
from copy import copy
from weakref import WeakKeyDictionary

from _ephemeral_authorization import Workers
from authorization import Authority
from examples.delegation.review import Commissioner, Execution, PublicationDenied, Review
from workers import Host


class RustCommissioner(Commissioner):
    """One compiled host for every run, so a channel or an approval counts once across all of them."""

    def __init__(self, clock=time.monotonic):
        super().__init__(clock)
        # Approving a role lets its runs exist. Each run gets an alias of its own, which nothing else may use.
        permissions = {("owner", "region-check", resource) for resource in ("alpha", "beta")}
        self.authority = Authority(permissions, clock, engine="rust")
        self._reviews = {}
        self._names = WeakKeyDictionary()  # Private channel -> the one name Rust knows it by

    def decide(self, actor, key, proposal, *, allow, seconds=60):
        self._check(proposal, allow, seconds)
        run = self.authority.commission(
            actor, key, (proposal.requester, proposal.specialist, proposal.resource, proposal.recipient),
            allow=allow, seconds=seconds)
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
        name, new = self._commissioner.name(worker.channel)
        try:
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
        if recipient != self.review.recipient:
            raise PermissionError("Wrong recipient")  # Spares a read. Rust checks it again at publication.
        with self._delivery:
            finding = self._assess()
            try:
                self.review.authority.publish(self.review._handle, self.tool.verify(self.worker.channel), recipient,
                                              self._request, str(finding), str(self._computed))
            except PermissionError:
                raise PublicationDenied("Publication denied") from None
            return finding
