"""The Rust host behind `Authority(..., engine="rust")`. Rust decides, counts and records every call.

Python checks the shape of what a developer passes and keeps the policy it was given for reading back. It holds no
assignment, state or count, so no check here can stand in for one that Rust lacks."""

import logging
from contextlib import contextmanager
from dataclasses import astuple
from threading import RLock, Thread
from types import MappingProxyType
from weakref import ref

import authorization
from _ephemeral_authorization import BUILD as EXTENSION
from authorization import _RUST, Authority, Request, Unconfirmed, _only_rust, _uncopied, binding

# rust/package.sh builds from `git archive`, which writes the commit here, in authorization.py and in the extension
# (PFL-198). An authorization.py that a host loaded before this build was installed may have none.
BUILD = "$Format:%H$"
if not EXTENSION == BUILD == getattr(authorization, "BUILD", None):
    raise ImportError("The Rust extension is from another build than this package. Install both from one build.")
# Only after the check, so that an older extension is refused as another build. authorization.py takes the compiled
# mediator and gate from here, so every Rust class passes the check.
from _ephemeral_authorization import Conversations, Declassifier, Host, Task  # noqa: E402, F401


def _pushed(name, push):
    """A policy that Python validates and Rust applies. One that Rust refuses changes neither."""
    checked = getattr(Authority, name)

    def change(self, value):
        self._host.state("")  # Refused here while the log or clock runs, or it would wait for its own caller.
        with self._lock:
            before = self.__dict__.get(f"_{name}")
            checked.fset(self, value)
            try:
                push(self, checked.fget(self))
            except BaseException:
                setattr(self, f"_{name}", before)
                raise

    return checked.setter(change)


def _status(answer):
    """The reply to a worker in the shape of the Python engine. Rust chose what it holds."""
    active, ended = answer
    return {"active": active, **({"reason": ended} if ended else {})}


def _listing(found):
    return {"capabilities": [{"capability": reference, "fields": fields} for reference, fields in found]}


@contextmanager
def _ending():
    try:
        yield
    except RuntimeError as error:
        raise Unconfirmed(str(error)) from None


# Rust runs a worker's whole call and never asks these, so a check added to one would be skipped silently. It never
# reads a limit of a subclass either, and `_host` is where each call asks whether that still holds.
_DECIDED = ("authorize", "status", "surrender", "discover", "request", "escalate", "take",
            "mediate_read", "mediate_write", "mediate_status", "mediate_surrender",
            "mediate_discover", "mediate_request", "mediate_escalate", "mediate_take", "mediate_delegate",
            "QUESTION_LIMIT", "ESCALATION_LIMIT", "_host")


class RustAuthority(Authority):
    _assignments = _issued = MappingProxyType({})  # Rust holds every assignment. The checked setters find none here.
    # Rust copies these when the host is built. A change here would decide nothing, so neither can be set (PFL-226).
    permissions = property(lambda self: self._permissions)
    resources = property(lambda self: self._resources)
    # Rust has its own limits for a case, and these read them back. The Python engine reads those of `Authority`, so
    # neither can be set here, and one changed on `Authority` stops this authority.
    QUESTION_LIMIT = property(lambda self: _RUST[Authority]["QUESTION_LIMIT"])
    ESCALATION_LIMIT = property(lambda self: _RUST[Authority]["ESCALATION_LIMIT"])
    __reduce_ex__ = _uncopied

    def __init_subclass__(cls, **options):
        super().__init_subclass__(**options)
        for name in _DECIDED:
            if getattr(cls, name) is not getattr(RustAuthority, name):
                raise TypeError(f"Rust decides {name}, so a subclass cannot replace it")

    @property
    def _host(self):
        """The compiled host, for one call. A changed limit of a case, and a call that a subclass got past the check
        above, stop here as they stop the construction."""
        _only_rust(self, "authority", Authority, RustAuthority, _DECIDED)
        return self._compiled

    @_host.setter
    def _host(self, compiled):
        self._compiled = compiled

    def __init__(self, permissions, clock, *, engine="rust", disclosed=(), stewards=(), organization_reads=None,
                 owner_reads=None, preapproved=None, capabilities=(), adapters=None, projection=None):
        if engine != "rust":
            raise ValueError("This authority has only the Rust engine")
        _only_rust(self, "authority", Authority, RustAuthority, _DECIDED)
        me = ref(self)  # The garbage collector cannot see into the host, so it must not keep this object alive.
        self._permissions = frozenset(permissions)
        self._host = Host(self._permissions, lambda event: me()._write(event), lambda: me().clock())
        self._resources = frozenset(resource for _, _, resource in self._permissions)
        self.clock, self.events = clock, []
        self._lock = RLock()  # Guards the policy kept here for reading back. Rust has its own.
        self.disclosed = disclosed
        self._defined, self._owner_reads, self._projection = {}, {}, None
        self.stewards = stewards
        self.organization_reads, self.owner_reads = organization_reads, owner_reads
        self.capabilities, self.adapters = capabilities, adapters
        self.discoverable, self.recovery, self.narrower = (), {}, {}
        if projection is not None:
            self.projection = projection
        self.preapproved = preapproved

    def _write(self, event):
        try:
            self.events.append(event)
        except Exception:
            logging.getLogger("authorization").error("Audit record not written: phase=%s reason=%s request=%s",
                                                     event["phase"], event["reason"], event["request_id"])
            raise

    disclosed = _pushed("disclosed", lambda self, endings: self._host.reveal(endings))
    stewards = _pushed("stewards", lambda self, entries: self._host.govern(entries))
    organization_reads = _pushed("organization_reads", lambda self, _: self._pool())
    owner_reads = _pushed("owner_reads", lambda self, _: self._pool())
    capabilities = _pushed("capabilities", lambda self, definitions: self._host.define(
        [(entry.reference, entry.digest, entry.fields) for entry in definitions]))
    adapters = _pushed("adapters", lambda self, policy: self._host.adapt(
        {(adapter, digest) for adapter, digests in policy.items() for digest in digests}))
    recovery = _pushed("recovery", lambda self, policy: self._host.require_review(
        {resource for resource, mode in policy.items() if mode == "review"}))
    narrower = _pushed("narrower", lambda self, policy: self._host.require_narrower(
        {resource for resource, mode in policy.items() if mode == "require"}))
    discoverable = _pushed("discoverable", lambda self, entries: self._host.disclose(entries))
    preapproved = _pushed("preapproved", lambda self, policy: self._host.preapprove(dict(policy)))
    projection = _pushed("projection", lambda self, field: self._host.project(field))

    def _pool(self):
        self._host.pool(self._organization_reads, self._owner_reads)

    def _no_unbudgeted_assignments(self):
        """Rust refuses a pool while an unbudgeted assignment is live. Python holds none to look at."""

    def record_denial(self, phase, reason, request_id, actor=None, target=None):
        self._host.refuse(phase, reason, request_id, actor, target)

    def task(self, owner, parent=None):
        """Start an empty local task. Only Rust holds its live flag. One made under the owner's live `parent` ends with
        it and gets no access from it."""
        return Task(owner, parent)

    def end_task(self, owner, task):
        with _ending():
            self._host.end_task(owner, task, authorization.COMMIT_WAIT)

    def approve_read(self, owner, *, worker, resource, duration, request_key, task=None):
        return self.approve(owner, worker=worker, recipient=worker, action="metadata.read",
                            resource=resource, duration=duration, request_key=request_key, task=task)

    def approve(self, owner, *, requester=None, preapproved=False, task=None, effect=None, **fields):
        """effect: the owner's name for the one external effect of a write. Every grant that names it on this
        resource shares one attempt at a time, and none may write once it landed."""
        request = Request(**fields)
        self._requester(owner, requester)
        return self._host.approve(owner, requester, astuple(request), preapproved, task, effect)[0]

    def allow_delegation(self, owner, *, delegator, recipients, grants, task, effect=None, under=None, **fields):
        """The owner lets `delegator` ask for up to `grants` grants for these workers, a set, within this action,
        resource, definition, route, duration, read limit and task. Returns the handle that `delegator` names in each
        request. It permits no use, and ending it stops every grant under it. `under` is the handle of an allowance
        of the same owner that lists `delegator`: this one must fit in it, counts as one of its grants and ends with
        it. Nothing goes under an allowance that is itself under another."""
        request = Request(worker=delegator, recipient=delegator, **fields)
        return self._host.allow_delegation(owner, astuple(request), task, recipients, grants, effect, under)

    def delegated(self, owner):
        """Everything below an allowance of this owner, oldest first: each grant, and each allowance put `under`
        another. The host gives each worker its handle. `close` with that handle ends that link alone, and what is
        below it."""
        return [dict(zip(("handle", "reference", "upstream", "worker"), grant))
                for grant in self._host.delegated(owner)]

    def close(self, owner, handle, outcome):
        with _ending():
            return self._host.close(owner, handle, outcome, authorization.COMMIT_WAIT)

    def retire(self, abandon=()):
        if isinstance(abandon, str):
            raise TypeError("abandon takes a collection of request IDs")  # As the Python engine refuses it.
        with _ending():
            self._host.retire(list(abandon))

    def unsettled(self):
        return self._host.pending()

    def restrict(self, actor, level, resource):
        with _ending():
            self._host.restrict(actor, level, resource, authorization.COMMIT_WAIT)

    def suspend(self, actor, level, resource):
        with _ending():
            self._host.suspend(actor, level, resource, authorization.COMMIT_WAIT)

    def lift(self, actor, level, resource):
        self._host.lift(actor, level, resource)

    def resume(self, owner, handle):
        if self._host.resume(owner, handle) != "active":
            raise PermissionError("Resumption denied")

    def surrender(self, worker, handle, request_id):
        self._host.surrender(worker, handle, request_id, authorization.COMMIT_WAIT)

    def status(self, worker, handle, request_id):
        return _status(self._host.status(worker, handle, request_id))

    def authorize(self, worker, handle, action, resource, request_id, phase, adapter=None):
        """Decide one use. An approved one returns the fields it may release."""
        if self._host.authorize(phase, worker, handle, action, resource, request_id, adapter) != "approved":
            raise PermissionError("Access denied")
        return tuple(self._host.fields(handle))

    def settle(self, owner, resource):
        if type(owner) is not str:
            raise ValueError("Invalid context")
        self._host.settle(owner, resource)

    def review(self, owner, handle):
        self._host.review(owner, handle)

    def fail(self, handle, request_id):
        self._host.fail(handle, request_id)

    def discover(self, worker, resource, request_id):
        return _listing(self._host.discover(worker, resource, request_id))

    def fence(self, request_id, revoke):
        self._host.fence(request_id, revoke and self._asks(revoke))

    def committed(self, request_id):
        return self._host.committed(request_id)

    def commit_failed(self, handle, request_id):
        return self._host.commit_failed(handle, request_id, authorization.COMMIT_WAIT)

    def _asks(self, revoke):
        """How Rust starts to ask a store about a write: on a thread, so a hung store holds nothing."""
        host = ref(self)

        def question(request_id):
            outcome = None  # Unknown, unless the store answers.
            try:
                outcome = revoke(request_id)
            finally:  # Even when interrupted, or no later question about this write could start.
                if authority := host():
                    try:
                        compiled = authority._host
                    except ValueError:
                        # A limit is not Rust's own just now (PFL-238). The answer is not taken, and the question
                        # still ends, or the write could never be retired once the limit is back (#142).
                        compiled, outcome = authority._compiled, None
                    compiled.answered(request_id, outcome if type(outcome) is str else None)

        def quiet(request_id):
            try:
                question(request_id)
            except BaseException:  # The store's error stays here. The outcome is unknown.
                pass

        return lambda request_id: Thread(target=quiet, args=(request_id,), daemon=True).start()

    def mediate_read(self, tool, channel, message):
        """Rust runs the whole read: proof, decision, provider, new proof, decision, approved fields."""
        self._configure(tool)
        return self._host.read(lambda: tool.verify(channel), lambda: binding(tool.adapter, tool.configuration),
                               message, tool.provider)

    # A worker's own requests. Rust reads the message, proves the worker and decides.
    def mediate_status(self, tool, channel, message):
        return _status(self._host.worker_status(lambda: tool.verify(channel), message))

    def mediate_surrender(self, tool, channel, message):
        self._host.worker_surrender(lambda: tool.verify(channel), message, authorization.COMMIT_WAIT)
        return {"active": False}

    def mediate_discover(self, tool, channel, message):
        return _listing(self._host.worker_discover(lambda: tool.verify(channel), message))

    def mediate_request(self, tool, channel, message):
        return {"handle": self._host.worker_request(lambda: tool.verify(channel), message)}

    def mediate_escalate(self, tool, channel, message):
        return {"reference": self._host.worker_escalate(lambda: tool.verify(channel), message)}

    def mediate_take(self, tool, channel, message):
        return {"handle": self._host.worker_take(lambda: tool.verify(channel), message)}

    def mediate_delegate(self, tool, channel, message):
        return {"reference": self._host.worker_delegate(lambda: tool.verify(channel), message)}

    def mediate_write(self, tool, channel, message):
        self._configure(tool)
        revoke = getattr(tool.store, "revoke", None)
        self._host.write(lambda: tool.verify(channel), lambda: binding(tool.adapter, tool.configuration),
                         message, tool.store, revoke and self._asks(revoke), authorization.COMMIT_WAIT)
        return {"committed": True}

    def _configure(self, tool):
        if self._projection is None:  # A tool moved to a new authority configures it, as when it was built.
            self.projection = tool.field

    def request(self, worker, resource, request_key, request_id):
        return {"handle": self._host.request(worker, resource, request_key, request_id)}

    def escalate(self, worker, resource, question, request_id):
        return {"reference": self._host.escalate(worker, resource, question, request_id)}

    def escalations(self, owner):
        return [dict(zip(("reference", "worker", "resource", "question"), case))
                for case in self._host.escalations(owner)]

    def offer(self, owner, reference, *, duration, reads):
        self._host.offer(owner, reference, duration, reads)

    def decline(self, owner, reference):
        self._host.decline(owner, reference)

    def take(self, worker, reference, request_key, request_id):
        return {"handle": self._host.take(worker, reference, request_key, request_id)}

    # A commissioned specialist. Only the trusted host calls these. The restricted reason is in the log.
    def route(self, roles):
        """roles: {role: (requester, recipient)}. Rust approves no other proposal for a role."""
        self._host.route(roles)

    def commission(self, owner, request_key, proposal, *, allow, seconds):
        """proposal: (requester, specialist, resource, recipient, action). Returns (worker, handle, reference,
        deadline), or None when the owner said no."""
        return self._host.commission(owner or "", request_key, proposal, allow, seconds)

    def _allow(self, reason):
        if reason != "approved":
            raise PermissionError("Access denied")

    def launch(self, owner, handle):
        self._allow(self._host.launch(owner, handle))

    def claim(self, handle, channel):
        self._allow(self._host.claim(handle, channel))

    def bind(self, handle, worker):
        self._allow(self._host.bind(handle, worker))

    def addressed(self, handle, recipient):
        """Ask before the read, so a finding for anyone else spends none."""
        self._allow(self._host.addressed(handle, recipient))

    def publish(self, handle, worker, recipient, request_id, claim, computed, adapter=None):
        self._allow(self._host.publish(handle, worker, recipient, request_id, adapter, claim, computed))
