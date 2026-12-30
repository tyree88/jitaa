"""Local commissioning example. Only the trusted host calls this module."""

import secrets
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from weakref import WeakSet

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[2] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Authority, MetadataTool
from workers import ENGINE, Host, StreamWorker

MAX_REPLY = 128  # Fixed protocol messages fit inside this byte limit, including newline.
PROGRAM = Path(__file__).with_name("specialist.py")


class Specialist(StreamWorker):
    def __init__(self, alias):
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-S", str(PROGRAM)], env={},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        self.instance_id = self.process.pid
        self.channel = self.process.stdout

    def proves(self, channel):
        return channel is self.channel and self.process.poll() is None

    def close(self):
        with suppress(BrokenPipeError), self.process:
            self.process.kill()


@dataclass(frozen=True)
class Proposal:
    resource: str
    requester: str = "discovery"
    recipient: str = "reviewer"
    action: str = "metadata.read"
    specialist: str = "region-check"


def discover(inventory):
    """The list-only agent sees aliases. The host supplies every other field."""
    proposals = []
    for item in inventory:
        if (type(item) is not dict or set(item) != {"resource"}
                or item["resource"] not in ("alpha", "beta")):
            raise ValueError("Unknown inventory entry")
        proposals.append(Proposal(item["resource"]))
    return proposals


class Commissioner:
    """Fixture principals come from trusted callers, never from agent messages."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = Lock()
        self._decisions = {}
        self._channels = WeakSet()

    def _claim_channel(self, worker):
        # A liveness handshake can be repeated. A private channel cannot be reassigned.
        with self._lock:
            if worker.channel in self._channels:
                raise PermissionError("Channel already bound")
            try:
                self._channels.add(worker.channel)
            except BaseException:
                worker.close()  # No run owns a channel that cannot be kept, so its worker must not stay.
                raise
        return worker

    @staticmethod
    def _check(proposal, allow, seconds):
        if (type(proposal) is not Proposal or proposal.resource not in ("alpha", "beta")
                or proposal != Proposal(proposal.resource) or type(allow) is not bool
                or type(seconds) is not int or not 1 <= seconds <= 300):
            raise ValueError("Invalid review scope")

    def decide(self, actor, key, proposal, *, allow, seconds=60):
        if actor != "owner":
            raise PermissionError("Owner required")
        self._check(proposal, allow, seconds)
        scope = (proposal, allow, seconds)
        with self._lock:
            if key not in self._decisions:
                review = Review(self, key, proposal, seconds) if allow else None
                self._decisions[key] = scope, review
            original, review = self._decisions[key]
            if scope != original:
                raise ValueError("Conflicting owner request")
            return review


def commissioner(clock=time.monotonic):
    """The commissioner for the engine that `EPHEMERAL_ENGINE` selects. With Rust, the compiled host decides."""
    if ENGINE == "rust":
        from examples.delegation.rust_review import RustCommissioner  # Here: that module imports this one.
        return RustCommissioner(clock)
    return Commissioner(clock)


class PublicationDenied(PermissionError):
    """Current authority no longer supports publishing the released result."""


class UnsupportedFinding(PermissionError):
    """The finding contradicts the observed region."""


def publishable(authority, assignment, worker, resource, suspensions, now):
    """The Python engine's answer to publishing a released result, recorded as one `publish` decision (PFL-191).

    Every rule of a release applies again at `now`, to the assignment as given, which a rule may expire. The caller
    holds `authority._lock` and makes the change that an approval allows. The Playground calls this too (PFL-199)."""
    before, reason = assignment.state, "clock_unavailable"
    if now is not None:
        reason = authority._evaluate(assignment, worker, "metadata.read", resource, "release", now)
    # Resuming does not bring back what was released before it. As at a release (`Authority._since_invoke`),
    # the suspension outranks a later policy denial, so both engines record the same reason.
    if assignment.suspensions != suspensions and reason in (
            "approved", "capability_unverified", "adapter_unapproved", "narrower_required", "outcome_unknown"):
        reason = "suspended"
    elif reason == "approved" and authority._mandatory_review(assignment):
        reason = "review_required"
    authority._audit(authority._event(assignment, worker, "publish", reason, secrets.token_hex(12), resource, now),
                     stands=assignment.state != before)
    return reason


class Review:
    """Host-only state for a single owner decision."""

    def __init__(self, commissioner, key, proposal, seconds):
        self._commissioner = commissioner
        self.resource = proposal.resource
        self.recipient = proposal.recipient
        self.alias = secrets.token_hex(12)
        # Start the clock at approval. The reserved alias has no channel yet.
        self.authority = Authority({("owner", self.alias, self.resource)}, commissioner.clock)
        self._handle = self.authority.approve(
            "owner", worker=self.alias, recipient=self.alias, resource=self.resource,
            action=proposal.action, duration=seconds, request_key=key, requester=proposal.requester,
        )
        self._lock = Lock()
        self._claimed = False

    def releases(self):
        return [event["request_id"] for event in self.authority.events
                if event["phase"] == "release" and event["decision"] == "allow"]

    def cancel(self, actor):
        return self.authority.close(actor, self._handle, "cancelled")

    def suspensions(self):
        return self.authority._assignments[self._handle].suspensions

    def complete(self, suspensions):
        """Check every rule of a release again and complete the assignment, as one decision (PFL-191)."""
        authority = self.authority
        # The authority lock orders publication against cancellation, expiry and every other change.
        with authority._lock:
            assignment, now = authority._assignments[self._handle], authority._sample()
            if publishable(authority, assignment, self.alias, self.resource, suspensions, now) != "approved":
                raise PublicationDenied("Publication denied")
            # Dated by the reading that decided, so a deadline cannot pass in between.
            assignment.state = "completed"
            authority._record(assignment, "owner", "completed", "approved", secrets.token_hex(12), now=now)

    def _launch(self, actor):
        if actor != "owner":
            raise PermissionError("Owner required")
        with self._lock:
            if self._claimed:
                raise PermissionError("Already claimed")
            self.authority.authorize(self.alias, self._handle, "metadata.read",
                                     self.resource, self.alias, "launch")
            self._claimed = True

    def _host(self, launch):
        return Host(lambda alias: self._commissioner._claim_channel(launch(alias)))

    def _bind(self, worker):
        self.authority.authorize(worker, self._handle, "metadata.read", self.resource, self.alias, "bind")

    def _execution(self, worker, tool):
        return Execution(self, worker, tool)

    @contextmanager
    def start(self, actor, provider, launch=Specialist):
        self._launch(actor)
        # Cancellation must remain possible while the worker starts or waits for I/O.
        host = self._host(launch)
        try:
            worker = host.start(self.alias)
            if worker.exchange("ready", limit=MAX_REPLY) != "ready":
                raise PermissionError("Unexpected worker")
            self._bind(host.verify(worker.channel))
            yield self._execution(worker, MetadataTool(self.authority, host.verify, provider))
        finally:
            try:
                self.cancel("owner")
            finally:
                failure = sys.exception()
                try:
                    host.close()
                except Exception:
                    if failure is None:
                        raise
                    failure.add_note("Worker cleanup also failed. Check the local fixture.")


@dataclass
class Execution:
    """Trusted relay. The specialist can supply only the resource argument."""

    review: Review
    worker: StreamWorker
    tool: MetadataTool
    _delivery: Lock = field(default_factory=Lock, init=False)

    def _read(self):
        args = self.worker.exchange({"resource": self.review.resource}, limit=MAX_REPLY)
        if type(args) is not dict or set(args) != {"resource"}:
            raise PermissionError("Invalid specialist request")
        return self._invoke({"handle": self.review._handle, "action": "metadata.read", **args})

    def _invoke(self, message):
        return self.tool.invoke(self.worker.channel, message)

    def _assess(self):
        result = self._read()
        reply = self.worker.exchange(result, limit=MAX_REPLY)
        if (type(reply) is not dict or set(reply) != {"matches_east"}
                or type(reply["matches_east"]) is not bool):
            raise PermissionError("Invalid finding")
        return self._supported(Finding(**reply), Finding(result["region"] == "east"))

    def _supported(self, finding, computed):
        # Schema validation alone cannot catch a stale but well-formed answer.
        if finding != computed:
            raise UnsupportedFinding("Unsupported finding")
        return finding

    def deliver(self, recipient):
        if recipient != self.review.recipient:
            raise PermissionError("Wrong recipient")
        # Only one exchange at a time on this private stream.
        with self._delivery:
            suspensions = self.review.suspensions()  # Before the read, so no later suspension is missed.
            finding = self._assess()
            if self.tool.verify(self.worker.channel) != self.review.alias:
                raise PermissionError("Worker exited")
            self.review.complete(suspensions)
            return finding


@dataclass(frozen=True)
class Finding:
    matches_east: bool
