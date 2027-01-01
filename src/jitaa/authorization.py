"""Task-scoped metadata access. Only the trusted host calls this module."""

import hashlib
import json
import logging
import re
import secrets
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from math import isfinite
from threading import Condition, RLock, Thread
from types import MappingProxyType
from weakref import proxy, ref

IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
CAPABILITY = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}@[1-9][0-9]{0,2}")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
# An approved adapter: its ID and the digest of its configuration (P46.5).
BINDING = re.compile(IDENTIFIER.pattern + "@" + DIGEST.pattern)
FIELDS = ("region", "status")
# rust/package.sh builds from `git archive`, which writes the commit here, in _rust_authority.py and in the Rust
# extension. _rust_authority.py loads only when all three are the same (PFL-198).
BUILD = "$Format:%H$"
# Seconds an ending waits for writes already past their commit check (P07). Real time: it bounds I/O.
COMMIT_WAIT = 2.0
# Seconds that others may take an authority's lock before a thread that waits for it, such as an ending (PFL-288).
PASSED_OVER = 0.02
# The only tool methods a host may route from a worker channel. The worker never names one.
METHODS = frozenset({"invoke", "request", "surrender", "status", "ask", "reply", "receive", "invite", "accept", "leave", "discover",
                     "propose", "collect", "recall", "escalate", "take", "write", "delegate"})


class _FairLock(type(RLock())):
    """An RLock on which a thread waits for a few others, not for as long as they keep coming.

    Whoever waited PASSED_OVER seconds holds `_next` while it waits on. A thread that comes then queues behind it."""

    if not hasattr(RLock(), "_recursion_count"):  # Python 3.12.0 tells the count only in the lock's text.
        def _recursion_count(self):
            return int(repr(self).split(" count=")[1].split()[0]) if self._is_owned() else 0

    def __init__(self):
        self._next = RLock()  # Reentrant: a signal handler can use the lock while its own thread waits in `_first`.
        self._waited = False  # Whether a thread holds `_next`. Before Python 3.14 an RLock does not tell.

    def _first(self, take, *state):
        """Take the lock before every thread that comes later."""
        nested = self._next._is_owned()
        try:
            with self._next:
                self._waited = True
                try:
                    return take(*state)
                finally:
                    self._waited = nested
        except BaseException:
            while not nested and self._next._is_owned():
                self._next.release()
            raise

    def __enter__(self):
        held = self._recursion_count()
        try:
            if held or self._next._is_owned():
                return self.acquire()
            if not self._waited and self.acquire(timeout=PASSED_OVER):
                return True
            return self._first(self.acquire)
        except BaseException:  # An interrupt may come once the lock is taken, and then no `with` gives it back.
            while self._recursion_count() > held:
                self.release()
            raise

    def _release_save(self):
        """A wait on the Condition lets others decide, also in a signal handler whose own thread holds `_next`."""
        ahead = self._next._release_save() if self._next._is_owned() else None
        return super()._release_save(), ahead

    def _acquire_restore(self, state):
        """Take the lock again after a wait on its Condition. That wait was long enough, so it goes first."""
        state, ahead = state
        try:
            if ahead:
                self._next._acquire_restore(ahead)
            self._first(super()._acquire_restore, state)
        finally:
            if not self._is_owned():  # An interrupt came first. The caller's `with` still gives the lock back.
                super()._acquire_restore(state)


def _plain(value, depth=0):
    """A copy of a value made only of JSON's own types, with text keys and no surrogates, at most 64 deep.

    Anything else could encode like a different value (a number key, a tuple, a subclass that reads otherwise, a
    surrogate pair that escapes like the character it spells), so it raises ValueError. Each dict's items are copied
    in one step, so a host editing its keys in place cannot break the walk or change what is named.
    shortcut: the one-step copy relies on the GIL; on free-threaded Python, catch RuntimeError around it."""
    kind = type(value)
    if depth > 64:
        raise ValueError("Configuration too deep")
    if kind is dict:
        return {_text(key): _plain(item, depth + 1) for key, item in list(value.items())}
    if kind is list:
        return [_plain(item, depth + 1) for item in value]
    if kind is str:
        return _text(value)
    if value is None or kind in (int, float, bool):
        return value
    raise ValueError("Not a JSON value")


def _text(value):
    if type(value) is not str or re.search(r"[\ud800-\udfff]", value):
        raise ValueError("Not JSON text")
    return value


def binding(adapter, configuration):
    """The name an approval gives an adapter as configured, or None when either part cannot be named.

    A changed configuration is a different adapter, so it needs its own approval (P46.5)."""
    if type(adapter) is not str or not IDENTIFIER.fullmatch(adapter):
        return None
    try:
        canonical = json.dumps(_plain(configuration), separators=(",", ":"), sort_keys=True)
    except ValueError:  # Not plain, or an integer too long to print.
        return None
    return f"{adapter}@sha256:{hashlib.sha256(canonical.encode()).hexdigest()}"


@dataclass(frozen=True)
class Capability:
    """An immutable, versioned definition of the fields one operation may release."""
    name: str
    version: int
    fields: tuple

    def __post_init__(self):
        if (type(self.name) is not str or not IDENTIFIER.fullmatch(self.name)
                or type(self.version) is not int or not 1 <= self.version <= 999
                or type(self.fields) is not tuple or not self.fields
                or not all(type(field) is str for field in self.fields)
                # One canonical form: sorted, unique, known fields.
                or self.fields != tuple(sorted(set(self.fields))) or not set(self.fields) <= set(FIELDS)):
            raise ValueError("Invalid capability")

    @property
    def reference(self):
        return f"{self.name}@{self.version}"

    @property
    def digest(self):
        canonical = json.dumps({"fields": self.fields, "name": self.name, "version": self.version},
                               separators=(",", ":"), sort_keys=True)
        return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class Request:
    worker: str
    action: str
    resource: str
    recipient: str
    duration: int
    request_key: str
    reads: int | None = None  # Provider reads this assignment may spend; None means no limit
    capability: str | None = None  # name@version of a registered definition; None uses the host's projection
    adapter: str | None = None  # The configured adapter that serves it; None takes the only approved one

    def __post_init__(self):
        # Reject ambiguous names instead of rewriting them before the provider call.
        for value in (self.worker, self.resource, self.recipient, self.request_key):
            if type(value) is not str or not IDENTIFIER.fullmatch(value):
                raise ValueError("Invalid identifier")
        if self.action not in ("metadata.read", "metadata.write"):
            raise ValueError("Unsupported operation")
        if type(self.duration) is not int or not 1 <= self.duration <= 300:
            raise ValueError("Expected 1 to 300 seconds")
        if self.reads is not None and (type(self.reads) is not int or not 1 <= self.reads <= 1000):
            raise ValueError("Expected 1 to 1000 reads")
        if self.capability is not None and (type(self.capability) is not str
                                            or not CAPABILITY.fullmatch(self.capability)):
            raise ValueError("Invalid capability")
        if self.adapter is not None and (self.capability is None or type(self.adapter) is not str
                                         or not BINDING.fullmatch(self.adapter)):
            raise ValueError("Invalid adapter")


@dataclass
class Assignment:
    owner: str
    request: Request
    reference: str
    deadline: float
    state: str = "active"
    charges: int = 0  # Reads charged before the provider call, confirmed or uncertain
    suspensions: int = 0  # A release whose invoke came before a suspension stays withheld
    definition: str | None = None  # Digest of the capability definition pinned at approval
    unreviewed: bool = False  # A provider failure the owner has not reviewed yet (P30)
    requester: str | None = None  # Who asked for it, recorded apart from the approving owner (P23.3)
    projection: str | None = None  # Host default at approval, or the first one configured after it
    adapter: str | None = None  # The one configured adapter that may serve the definition (P46)

    def status(self, now):
        if self.state in OPEN and now >= self.deadline:
            self.state = "expired"
        return self.state


# A worker that surrenders after any of these changes nothing and still gets success.
TERMINAL = ("cancelled", "completed", "expired", "revoked", "surrendered")
# States that can still end, by time or by a decision. Only the owner resumes a suspended one.
OPEN = ("active", "suspended")


# A denial whose one reading failed: recorded with no time, without reading the clock again.
UNDATED = float("nan")


def usable(now):
    """True for an int or float that dates a decision. Not bool, text, NaN, infinity or an int a float cannot hold."""
    try:
        return type(now) in (int, float) and isfinite(now)
    except OverflowError:
        return False


def _reading(clock):
    """One sample for a decision. None for a fault or a reading from 2**53, where a float skips whole seconds (PFL-132)."""
    try:
        now = clock()
        return now if usable(now) and abs(now) < 1 << 53 else None
    except Exception:
        return None


def _texts(message, keys):
    """True for a dict with exactly these keys whose values are all text that JSON can carry."""
    return (isinstance(message, dict) and set(message) == keys
            and all(type(value) is str and not re.search(r"[\ud800-\udfff]", value) for value in message.values()))
# P29 modes. No policy-defined exception exists yet, so a requirement has none.
NARROWING = ("recommend", "require")


class Unconfirmed(RuntimeError):
    """The ending holds on this host, but a write it covers may still land or its record is not written yet.
    End it again to ask the store, and write the record, again."""


class Authority:
    """The host authenticates owners and workers. Workers can only call the protected tool."""

    def __new__(cls, *args, engine="python", **policy):
        if engine == "rust":
            from ._rust_authority import RustAuthority  # A missing extension stops here, never a fallback to Python.
            if cls is Authority:
                cls = RustAuthority
            elif not issubclass(cls, RustAuthority):
                raise ValueError("This authority has no Rust engine")
        elif engine != "python":
            raise ValueError("Unknown authorization engine")
        return super().__new__(cls)

    def __init__(self, permissions, clock, *, engine="python", disclosed=(), stewards=(),
                 organization_reads=None, owner_reads=None, preapproved=None, capabilities=(), adapters=None,
                 projection=None):
        if engine != "python":  # Only __new__ selects an engine, so a subclass that passes one on gets no silent Python.
            raise ValueError("This authority has no Rust engine" if engine == "rust" else "Unknown authorization engine")
        # Reentrant: a preapproved request approves while holding it.
        self._lock = _FairLock()
        self._issued = {}  # (worker, resource) -> derived key of the one assignment its preapproval issued
        self._escalations = {}  # P39: case reference -> a worker's case for broader authority and the owner's answer
        self._references = {}   # P39: every reference a worker was given -> its case reference
        self._invoked = {}  # request id -> (suspensions, reference) when its invoke was approved
        self._committing = {}  # request id -> reference of a write past its commit check, until committed or failed
        self._commits_done = Condition(self._lock)
        self._fences = {}  # request id -> its store's revoke, from the commit check until the outcome is known
        self._asking = set()  # request ids a store is being asked to refuse now
        self._stopping = {}  # an ending that waits -> references that start nothing new until it is over (PFL-254)
        self._ending = set()  # request ids of commits still running that an ending asked their store to refuse
        self._failing = {}  # request id -> reference of a failed commit whose store is being asked what became of it
        # request id -> reference of a write no longer waited for, outcome still unknown. One with no fence only
        # holds up a retirement, until its store call reports.
        self._late = {}
        self.permissions = frozenset(permissions)
        self.resources = {resource for _, _, resource in self.permissions}
        self.clock = clock
        self.disclosed = disclosed
        self.stewards = stewards
        # Retry history contains no bearer handles. Both live indexes belong
        # to this host generation only. Worker aliases are never recycled.
        self._requests = {}      # (owner, request key) -> assignment
        self._handles = {}       # public reference -> live handle
        self._assignments = {}   # live handle -> assignment
        self._projection = None
        if projection is not None:
            self.projection = projection
        self._owner_reads = {}
        self.organization_reads = organization_reads  # Shared read pool, or None for no limit
        self.owner_reads = owner_reads                # Owner -> read pool for that owner's approvals
        self.preapproved = preapproved                # (worker, resource) -> (owner, duration, reads)
        self._capabilities = {}
        self._defined = {}  # Every reference ever registered -> its digest. Never forgotten.
        self.capabilities = capabilities              # Registered Capability definitions
        self.adapters = adapters                      # Adapter id -> digests it is approved to implement
        self.discoverable = ()                        # (worker, resource, capability) a worker may discover
        self.recovery = {}                            # Resource -> "retry" or "review" after a provider failure
        self.narrower = {}                            # P29: resource -> a mode in NARROWING
        # P29: (owner, resource) the host found settled. shortcut: owner-wide and in memory only (PFL-121).
        self._settled = set()
        self._restrictions = set()  # (level, resource)
        self.events = []
        self._owed = []  # Records of changes that stand but that the log has not taken yet, oldest first
        self._retired = False  # Set for good by `retire`. Nothing is approved here again.

    def _record(self, assignment, actor, phase, reason, request_id, target=None, *, now=None, adapter=None,
                stands=False):
        if reason == "approved" and not usable(now):
            # A grant is dated by the sample that decided it, read before the change (PFL-054).
            raise TypeError("An approved record needs its decision's time")
        if now is None:
            # A denial still needs an event when the clock fails, so it is recorded without a time.
            now = self._sample()
        # These phases record a change that ended access or kept a failure, so it stands whatever the log does.
        self._audit(self._event(assignment, actor, phase, reason, request_id, target, now, adapter),
                    stands=stands or phase in (*TERMINAL, "suspended", "failed", "commit")
                    or reason == "approved" and phase in ("restrict", "suspend"))

    def _audit(self, event, *, stands=False):
        """The one way into the log. A log that fails never shows its error to a caller (EA-REV-001).

        The record of a change that stands is kept and written before any later one (EA-REV-010). Any other
        allow needs its record, so without it the caller is denied. A denial stays the caller's own denial."""
        with self._lock:
            if stands:
                self._owed.append(event)
            if self._settled_log() and (stands or self._logged(event)):
                return
            logging.getLogger(__name__).error("Audit record not written: phase=%s reason=%s request=%s",
                                              event["phase"], event["reason"], event["request_id"])
            if stands:
                return
            self._forget(event["request_id"])
            if self._committing.pop(event["request_id"], None):
                self._commits_done.notify_all()
            if event["decision"] == "allow":
                raise PermissionError("Access denied")

    def _logged(self, event):
        try:
            self.events.append(event)
        except Exception:
            return False
        return True

    def _settled_log(self):
        """Write the records still owed, in order. False while the log refuses one."""
        while self._owed:
            event = self._owed.pop(0)  # Taken out first: a log may call back into this host while it appends.
            logged = False  # An interrupt before the `try` below loses this one record (PFL-184).
            try:
                logged = self._logged(event)
            finally:  # An interrupt inside the log leaves the record owed.
                if not logged:
                    self._owed.insert(0, event)
            if not logged:
                return False
        return True

    def _event(self, assignment, actor, phase, reason, request_id, target, now, adapter=None):
        # Only copy approved aliases. Raw messages and handles can contain secrets.
        request = assignment.request if assignment else None
        return {
            "time": now if usable(now) else None,
            "request_id": request_id,
            "assignment": assignment.reference if assignment else None,
            "principal": actor,
            "worker": request.worker if request else None,
            "operation": request.action if request else None,
            "approved_resource": request.resource if request else None,
            "requested_resource": target if target in self.resources else None,
            "phase": phase,
            "decision": "allow" if reason == "approved" else "deny",
            "reason": reason,
            # Which definition and implementation governed the decision.
            "capability": assignment.definition if assignment else None,
            "adapter": adapter,
            "requester": assignment.requester if assignment else None,
        }

    def record_denial(self, phase, reason, request_id, actor=None, target=None, *, now=None):
        with self._lock:
            if phase == "release":
                self._forget(request_id)
            self._record(None, actor, phase, reason, request_id, target, now=now)

    def _sample(self):
        """One clock reading, or None when the clock fails or returns something no comparison can use.

        Any fault counts, not only OSError: a clock that raises RuntimeError or returns 10**400 or text
        must still be denied and recorded (EA-REV-001). NaN and infinity are returned for the caller to refuse."""
        try:
            now = self.clock()
            isfinite(now)  # Raises for text and for an int a float cannot hold.
        except Exception:
            return None
        return now if type(now) in (int, float) else None

    def _decision_time(self):
        """The one reading that decides and dates an owner's change. A reading that cannot date it refuses the
        change before anything moves."""
        now = self._sample()
        if not usable(now):
            raise ValueError("Invalid authority time")
        return now

    @staticmethod
    def _requester(owner, requester):
        """The name an assignment records as its requester: the owner's, unless another agent asked (P23.3).

        A trusted caller supplies it, never an agent's message. It is recorded, never trusted, so it grants nothing."""
        if requester is None:
            return owner
        if type(requester) is not str or not IDENTIFIER.fullmatch(requester):
            raise ValueError("Invalid requester")
        return requester

    def approve(self, owner, *, requester=None, preapproved=False, **fields):
        """requester names the agent that asked: a worker under a preapproval, or a commissioning agent.
        preapproved marks a request the host approves for the owner under a preapproval."""
        request = Request(**fields)
        asked = self._requester(owner, requester)
        # The tool returns a finding or a write receipt directly to the calling worker.
        scope = (owner, request.worker, request.resource)
        if scope not in self.permissions or request.recipient != request.worker:
            raise PermissionError("Approval denied")
        key = (owner, request.request_key)
        with self._lock:
            # A retired authority and a restricted resource refuse new approvals and retries alike.
            if self._retired or any(resource == request.resource for _, resource in self._restrictions):
                raise PermissionError("Approval denied")
            # P29: a required narrower operation refuses new approvals and retries alike.
            if self._narrower_required(owner, request.resource):
                raise PermissionError("Approval denied")
            # A preapproved request cannot step around an unreviewed failure under mandatory review (P30).
            if preapproved and any(
                    held.unreviewed and (held.request.worker, held.request.resource) == (request.worker, request.resource)
                    and self._mandatory_review(held) for held in self._assignments.values()):
                raise PermissionError("Approval denied")
            if key in self._requests:
                assignment = self._requests[key]
                if assignment.request != request or assignment.requester != asked:
                    raise ValueError("Request key already used with different inputs")
                # A historical receipt can never mint a replacement binding.
                handle = self._handles.get(assignment.reference)
                if handle is None or self._assignments.get(handle) is not assignment:
                    raise PermissionError("Approval denied")
                return handle

            definition = self._definition(request)
            adapter = self._serving(request, definition)
            now = self._decision_time()
            if not usable(now + request.duration) or now + request.duration <= now:
                # A deadline no reading can be compared with, or one already past (PFL-132), as SQLite refuses.
                raise ValueError("Invalid authority time")
            self._reserve(owner, request, now, self._memory_holdings(owner, now))
            handle, reference, deadline = secrets.token_urlsafe(), secrets.token_hex(12), now + request.duration
            assignment = Assignment(owner, request, reference, deadline, definition=definition, requester=asked,
                                    projection=self._projection, adapter=adapter)
            # The sample that set the deadline also dates the record, so no clock read follows the change (PFL-054).
            try:
                # Registered first, so a restriction the log makes as it takes the record finds this assignment.
                self._assignments[handle] = assignment
                self._handles[assignment.reference] = handle
                self._requests[key] = assignment
                self._record(assignment, owner, "approve", "approved", secrets.token_hex(12), now=now, adapter=adapter)
            except BaseException:  # No record, no approval, and nothing for a retry to duplicate (EA-REV-010).
                self._assignments.pop(handle, None)  # An interrupt can come before any of the three (PFL-184).
                self._handles.pop(assignment.reference, None)
                self._requests.pop(key, None)
                raise
            return handle

    def _forget(self, request_id):
        """No release will follow this invoke."""
        self._invoked.pop(request_id, None)

    def close(self, owner, handle, outcome):
        if outcome not in ("cancelled", "completed"):
            raise ValueError("Invalid outcome")
        with self._lock:
            assignment = self._assignments.get(handle)
            if not assignment or assignment.owner != owner:
                raise PermissionError("Closure denied")
            self._drain(lambda: {assignment.reference})
            before = assignment.state
            if before not in OPEN:
                self._confirm({assignment.reference})
                return before  # Nothing left to decide, so no reading is needed.
            now = self._decision_time()
            if assignment.status(now) in OPEN:
                assignment.state = outcome
                self._record(assignment, owner, outcome, "approved", secrets.token_hex(12), now=now)
            else:
                # The close found it lapsed. Record the expiry, as SQLite does.
                self._record(assignment, owner, assignment.state, "approved", secrets.token_hex(12), now=now)
            self._confirm({assignment.reference})
            return assignment.state

    def retire(self, abandon=()):
        """Stop this authority for good, before another one takes its place (#142). One reading ends every open
        assignment, and nothing is approved, read, released or committed here again. Start no other authority until
        this returns.

        It raises Unconfirmed while a call that this authority admitted is still in flight, a store call that it
        allowed has not reported, a store has not answered whether a write landed, or a record is owed. Retire again
        to ask the stores, and write the records, again. `abandon` is a collection of the request IDs of calls that
        will never return: each is kept as a failure. A commit that was already allowed is never abandoned, because
        only its store knows whether it landed.

        Limit: when a commit fails on a store that has no `revoke`, the write is kept as `failed` and nothing waits for
        it, though that store may still apply it. Before another authority starts, have the store finish or refuse
        each `failed` write: a check that finds no effect yet does not show that none will come. No code does."""
        if self._lock._is_owned():
            # Its own log or clock called. That call could confirm while the record that called it is unwritten.
            raise ConnectionError("The host cannot decide")
        if isinstance(abandon, str):  # Its letters would each be taken as a request ID.
            raise TypeError("abandon takes a collection of request IDs")
        abandon = list(abandon)
        if not all(isinstance(request_id, str) for request_id in abandon):
            raise TypeError("A request ID is text")  # Before anything ends, as the Rust host refuses it.
        for request_id in abandon:
            request_id.encode()  # UnicodeEncodeError for a lone surrogate, which the Rust host cannot take either.
        with self._lock:
            if not self._retired or any(held.state in OPEN for held in self._assignments.values()):
                now = self._decision_time()
                if not self._retired:
                    # The record that marks the retirement is owed with the flag, so an interrupt later in this call
                    # cannot leave a retired authority without it.
                    self._owed.append(self._event(None, None, "retire", "approved", secrets.token_hex(12), None, now))
                    self._retired = True
                # Every change comes before the first record, and each record is owed before the next change, as for
                # a restriction. An interrupt in this loop leaves the rest open, so retiring again ends them (PFL-184).
                event = None
                for assignment in self._assignments.values():
                    state = self._narrowed(assignment, now, "revoked")
                    if state:
                        if event:
                            self._owed.append(event)
                        event = self._event(assignment, None, state, "approved", secrets.token_hex(12), None, now)
                        self._apply(assignment, state)
                if event:
                    self._audit(event, stands=True)
            for request_id in abandon:
                reference = self._invoked.get(request_id, (None, None))[1]
                if reference is not None and request_id not in self._committing:
                    self.fail(self._handles.get(reference), request_id)
            for request_id in self._unknown(set(self._handles)):
                if request_id in self._committing:
                    self._ending.add(request_id)
                self._ask(request_id)
            settled = self._settled_log()
            if self._committing or self._late:
                raise Unconfirmed("Access ended, but a write may still land")
            if self._invoked:
                raise Unconfirmed("Access ended, but a call is still in flight")
            if not settled:
                raise Unconfirmed("Access ended, but its record is not written yet")

    def unsettled(self):
        """What is not settled yet: the request IDs of calls and writes by what each waits for, the phases of the
        records that are owed, and the restrictions in force as level/resource. It holds no handle."""
        with self._lock:
            waiting = {name: list(getattr(self, f"_{name}"))
                       for name in ("invoked", "committing", "late", "failing", "fences", "asking", "ending")}
            return {**waiting, "owed": [event["phase"] for event in self._owed],
                    "restrictions": [f"{level}/{resource}" for level, resource in self._restrictions]}

    @property
    def disclosed(self):
        """Ended reasons that policy lets the assigned worker see. None by default."""
        return self._disclosed

    @disclosed.setter
    def disclosed(self, reasons):
        # A string would match its letters, and an unknown reason would never apply.
        if isinstance(reasons, str) or not set(reasons) <= set(TERMINAL):
            raise ValueError("Invalid disclosure policy")
        self._disclosed = frozenset(reasons)

    @property
    def stewards(self):
        """(actor, level, resource) the organization lets impose emergency restrictions."""
        return self._stewards

    @stewards.setter
    def stewards(self, entries):
        entries = frozenset(entries)
        if not all(type(e) is tuple and len(e) == 3 and type(e[0]) is str and e[0]
                   and e[1] in ("owner", "organization") and type(e[2]) is str
                   and IDENTIFIER.fullmatch(e[2]) for e in entries):
            raise ValueError("Invalid steward policy")
        with self._lock:
            self._stewards = entries

    @property
    def organization_reads(self):
        return self._organization_reads

    @organization_reads.setter
    def organization_reads(self, reads):
        if reads is not None and (type(reads) is not int or reads < 0):
            raise ValueError("Invalid read pool")
        with self._lock:
            if reads is not None:
                self._no_unbudgeted_assignments()
            self._organization_reads = reads

    @property
    def owner_reads(self):
        return MappingProxyType(self._owner_reads)  # A view: an edit in place would skip Rust (PFL-226).

    @owner_reads.setter
    def owner_reads(self, pools):
        pools = dict(pools or {})
        if not all(type(reads) is int and reads >= 0 for reads in pools.values()):
            raise ValueError("Invalid read pool")
        with self._lock:
            if pools:
                self._no_unbudgeted_assignments()
            self._owner_reads = pools

    def _no_unbudgeted_assignments(self):
        # A pool cannot count an assignment that has no read limit.
        if any(a.state in OPEN and a.request.reads is None for a in self._assignments.values()):
            raise ValueError("Unbudgeted assignments are still active")

    def _memory_holdings(self, actor, now):
        for held in self._requests.values():
            if held.request.reads is None:
                continue
            if held.state in OPEN and now >= held.deadline:
                # Record expiry before freeing reads, so a clock that steps back cannot reuse them.
                held.state = "expired"
                self._record(held, actor, "expired", "approved", secrets.token_hex(12), now=now)
            yield held.owner, self._held(held, now)

    @property
    def capabilities(self):
        return tuple(self._capabilities.values())

    @capabilities.setter
    def capabilities(self, definitions):
        with self._lock:
            registry, defined = {}, dict(self._defined)
            for definition in definitions or ():
                # A subclass can give any digest, so the digest is computed here, as the Rust host computes it.
                if not isinstance(definition, Capability) or definition.digest != Capability.digest.fget(definition):
                    raise ValueError("Invalid capability")
                # A version never changes meaning, even after removal. Removal makes pinned assignments deny.
                if defined.setdefault(definition.reference, definition.digest) != definition.digest:
                    raise ValueError("Capability definitions are immutable")
                registry[definition.reference] = definition
            self._capabilities, self._defined = registry, defined

    @property
    def recovery(self):
        return MappingProxyType(self._recovery)

    @recovery.setter
    def recovery(self, policy):
        checked = dict(policy or {})
        if not all(resource in self.resources and mode in ("retry", "review") for resource, mode in checked.items()):
            raise ValueError("Invalid recovery policy")
        with self._lock:
            self._recovery = checked

    @property
    def narrower(self):
        return MappingProxyType(self._narrower)

    @narrower.setter
    def narrower(self, policy):
        checked = dict(policy or {})
        if not all(resource in self.resources and mode in NARROWING for resource, mode in checked.items()):
            raise ValueError("Invalid narrowing policy")
        with self._lock:
            self._narrower = checked

    def settle(self, owner, resource):
        """P29: the trusted host found verified evidence that settles this owner's commission without another read
        of resource. Policy decides whether that is a recommendation or a requirement. Host memory only."""
        if type(owner) is not str or not owner or resource not in self.resources:
            raise ValueError("Invalid context")
        with self._lock:
            self._settled.add((owner, resource))
            now = self._sample()  # Settling only narrows, so a clock fault only loses the timestamp.
            self._audit(self._event(None, owner, "settle", "approved", None, resource, now))

    def _narrower_required(self, owner, resource):
        """P29: whether current policy requires the narrower operation for this owner's commission."""
        return (owner, resource) in self._settled and self._narrower.get(resource) == "require"

    def _mandatory_review(self, assignment):
        return assignment.unreviewed and self._recovery.get(assignment.request.resource) == "review"

    def _failed(self, handle, request_id):
        """The assignment whose approved invoke this host-issued request ID names, or None."""
        assignment, invoked = self._assignments.get(handle), self._invoked.pop(request_id, None)
        committing = self._committing.get(request_id)
        if committing:
            if request_id in self._fences:
                self._late[request_id] = committing  # A failed call does not show that nothing will land.
            del self._committing[request_id]  # Only once it is kept: an interrupt in between must not lose it.
            self._commits_done.notify_all()
        return assignment if assignment and invoked and invoked[1] == assignment.reference else None

    def _drain(self, covered):
        """Caller holds the lock once. An ending waits for the decided commits of the assignments `covered()` names,
        so none lands after it.

        Waiting releases the lock, so a hung store never blocks other decisions, and an assignment can be approved
        and start a commit meanwhile: `covered()` is read again at each wake and at the end, so that commit counts.
        What was approved before the wait starts nothing new during it (PFL-254), also when the ending is then refused.
        One still running after COMMIT_WAIT is kept as a failure: its effect may land late (P07). Keeping it drops its
        registration, so when it returns `committed` quarantines its receipt (P20.3). Until its store call reports,
        only a retirement still waits for it, also when an interrupt stops this ending while it keeps the failure
        (PFL-229). The lock is held from here until the ending is applied, so nothing registers in between.

        A store that offers `revoke` is asked to refuse each covered write instead of only being waited for, once per
        ending and on a thread, so a hung store holds neither the lock nor the ending."""
        asked, ending = set(), object()

        def settled():
            references = covered()
            for request_id in self._unknown(references) - asked:
                if request_id in self._committing:
                    self._ending.add(request_id)
                if request_id not in self._asking:  # An older question may still fail. Then this ending asks its own.
                    asked.add(request_id)
                    self._ask(request_id)
            return references.isdisjoint(self._committing.values()) and not self._unknown(references)

        try:
            self._stopping[ending] = covered()
            if not self._commits_done.wait_for(settled, COMMIT_WAIT):
                references = covered()
                for request_id, reference in list(self._committing.items()):
                    if reference in references:
                        # Kept as late before it leaves `_committing`: `fail` reads the clock and writes a record, and
                        # an interrupt in either must not leave a write that can still land in neither (PFL-229).
                        self._late[request_id] = reference  # Its store call has not reported, with a fence or without.
                        self.fail(self._handles.get(reference), request_id)
        finally:
            self._stopping.pop(ending, None)

    def _unknown(self, references):
        """Request ids of fenced writes under these assignments whose outcome the store has not confirmed."""
        return {request_id for writes in (self._committing, self._late) for request_id, reference in writes.items()
                if reference in references and request_id in self._fences}

    def _undecided(self, assignment):
        """Whether an earlier write of this assignment may still land. Asks its store again, so an outage does not
        lock the worker out for good. Unknown writes, and questions about them, stay bounded by the writes one
        assignment had running at once."""
        unknown = self._unknown({assignment.reference}) & self._late.keys()
        for request_id in unknown:
            self._ask(request_id)
        return bool(unknown) or assignment.reference in self._failing.values()  # A failed commit asks for itself.

    def _ask(self, request_id):
        """Caller holds the lock. One question per write at a time, so a worker cannot pile up threads."""
        if request_id in self._asking:
            return
        self._asking.add(request_id)
        try:
            Thread(target=self._revoke, args=(request_id, self._fences[request_id]), daemon=True).start()
        except RuntimeError:  # No thread to spare. The outcome stays unknown and the ending still applies.
            self._asking.discard(request_id)

    def _revoke(self, request_id, revoke):
        """Ask the store to refuse one write for good. It answers which came first, or raises if it cannot tell."""
        try:
            outcome = revoke(request_id)
        except BaseException:  # Even SystemExit: a question that never ends would block every later one.
            outcome = None  # Still unknown, so an ending stays unconfirmed.
        with self._lock:
            self._asking.discard(request_id)
            self._commits_done.notify_all()  # A failed commit may be waiting for this answer, known or not.
            if outcome not in ("revoked", "committed") or self._fences.pop(request_id, None) is None:
                return  # Unknown, or the write itself reported first.
            reference = self._late.pop(request_id, None) or self._committing.get(request_id)
            if outcome == "revoked":
                # Nothing landed, so there is no uncertain effect to review. A landed write is still waited for.
                self._committing.pop(request_id, None)
                self._invoked.pop(request_id, None)
                assignment = self._assignments.get(self._handles.get(reference))
                if assignment:
                    self._record(assignment, assignment.request.worker, "commit", "revoked", request_id,
                                 assignment.request.resource)

    def _confirm(self, references):
        """Caller holds the lock and has applied the ending. Never acknowledge one a write may still outrun."""
        if self._unknown(references):
            self._settled_log()  # The records of endings that took effect do not wait for that write.
            raise Unconfirmed("Access ended, but a write may still land")
        if not self._settled_log():
            raise Unconfirmed("Access ended, but its record is not written yet")

    def fence(self, request_id, revoke):
        """The tool registers how its store refuses this write before the commit check. None forgets it."""
        with self._lock:
            if revoke is None:
                self._fences.pop(request_id, None)
            else:
                self._fences[request_id] = revoke

    def commit_failed(self, handle, request_id):
        """Ask the store what became of a failed commit, and keep the failure unless it was refused in time.

        True if the assignment ended first, so the worker gets the same denial as for any ended write (P14)."""
        with self._lock:
            taken = request_id not in self._committing
            assignment = self._assignments.get(handle)
            self._failing[request_id] = assignment and assignment.reference  # No other write may start meanwhile.

            def answered():
                return request_id not in self._asking

            # An ending may have asked already. Ask again if that answer was lost. A refusal leaves nothing to review.
            try:
                if self._commits_done.wait_for(answered, COMMIT_WAIT) and request_id in self._fences:
                    self._ask(request_id)
                    self._commits_done.wait_for(answered, COMMIT_WAIT)
                return (taken or request_id in self._ending or assignment is None
                        or not self._receivable(assignment, self._sample()))
            finally:  # Even when interrupted, the failure is kept before another write may start.
                self._ending.discard(request_id)
                self.fail(handle, request_id)
                del self._failing[request_id]
                if request_id not in self._fences:
                    self._late.pop(request_id, None)  # Its store call reported, and no store can be asked more.

    def _on(self, resource):
        """References of every assignment on a resource, for an ending that applies to all of them."""
        return {assignment.reference for assignment in self._assignments.values()
                if assignment.request.resource == resource}

    def fail(self, handle, request_id):
        """The provider failed after an approved invoke. Keep the failure until the owner reviews it.

        The host's own request ID identifies the invoke, so the caller is not verified again: a worker
        whose credential lapses during the failure still has its failure kept."""
        with self._lock:
            assignment = self._failed(handle, request_id)
            if assignment:
                assignment.unreviewed = True
            now = self._sample() if assignment else None
            if assignment:
                self._record(assignment, assignment.request.worker, "failed",
                             "review_required" if self._mandatory_review(assignment) else "retry_permitted",
                             request_id, assignment.request.resource, now=UNDATED if now is None else now)

    def _reviewable(self, assignment, owner, now):
        return (assignment is not None and assignment.owner == owner and assignment.unreviewed
                and assignment.state in OPEN and now is not None and isfinite(now) and now < assignment.deadline)

    def review(self, owner, handle):
        """The owner confirms a failed read was reviewed. Review restores no deadline, budget or access."""
        with self._lock:
            assignment = self._assignments.get(handle)
            now = self._sample()
            if not self._reviewable(assignment, owner, now):
                # A failed reading still dates nothing; the denial does not read the clock again.
                self.record_denial("review", "nothing_to_review", secrets.token_hex(12), owner,
                                   now=UNDATED if now is None else now)
                raise PermissionError("Review denied")
            self._record(assignment, owner, "review", "approved", secrets.token_hex(12), now=now)
            assignment.unreviewed = False

    @property
    def discoverable(self):
        return self._discoverable

    @discoverable.setter
    def discoverable(self, entries):
        checked = frozenset(entries or ())
        for entry in checked:
            if (type(entry) is not tuple or len(entry) != 3 or not all(type(value) is str for value in entry)
                    or not all(IDENTIFIER.fullmatch(value) for value in entry[:2])
                    or not CAPABILITY.fullmatch(entry[2])):
                raise ValueError("Invalid discovery policy")
        with self._lock:
            self._discoverable = checked

    def discover(self, worker, resource, request_id):
        """List what policy lets this worker discover for this resource. Discovery grants and reads nothing."""
        if worker is None:
            self.record_denial("discover", "unverified", request_id)
            raise PermissionError("Access denied")
        with self._lock:
            found = sorted(reference for entry_worker, entry_resource, reference in self._discoverable
                           if (entry_worker, entry_resource) == (worker, resource) and reference in self._capabilities)
            listed = [{"capability": reference, "fields": list(self._capabilities[reference].fields)}
                      for reference in found]
        now = self._sample()  # Nothing is granted, so any clock fault only loses the timestamp.
        # P14: no permission, an unknown resource and nothing registered all look the same.
        reason = "approved" if listed else "nothing_discoverable"
        self._audit(self._event(None, worker, "discover", reason, request_id, resource if listed else None, now))
        return {"capabilities": listed}

    @property
    def adapters(self):
        # Read-only, so no caller can edit the policy around its validation.
        return MappingProxyType(self._adapters)

    @adapters.setter
    def adapters(self, policy):
        checked = {}
        for adapter, digests in dict(policy or {}).items():
            if (type(adapter) is not str or not BINDING.fullmatch(adapter)
                    or not isinstance(digests, (set, frozenset, list, tuple))
                    or not all(type(digest) is str and DIGEST.fullmatch(digest) for digest in digests)):
                raise ValueError("Invalid adapter approval")
            checked[adapter] = frozenset(digests)
        with self._lock:
            self._adapters = checked

    def _definition(self, request):
        """Resolve the definition an approval pins, or None for the host's own projection."""
        if request.capability is None:
            return None
        definition = self._capabilities.get(request.capability)
        if definition is None:
            raise ValueError("Unknown capability")
        return definition.digest

    def _serving(self, request, definition):
        """The one adapter that an approval covers. Policy says which adapters may serve a definition, never which one
        a grant takes when there are several."""
        if definition is None:
            return None
        approved = [adapter for adapter, digests in self._adapters.items()
                    if definition in digests and request.adapter in (None, adapter)]
        if not approved:
            raise PermissionError("Approval denied")
        if len(approved) > 1:
            raise ValueError("Name one of the approved adapters")
        return approved[0]

    def _implementation(self, assignment, adapter):
        """A pinned assignment reads only through an approved adapter for its unchanged definition."""
        if assignment.definition is None:
            return "approved"
        current = self._capabilities.get(assignment.request.capability)
        if current is None or current.digest != assignment.definition:
            return "capability_unverified"
        if (type(adapter) is not str or adapter != assignment.adapter
                or assignment.definition not in self._adapters.get(adapter, ())):
            return "adapter_unapproved"
        return "approved"

    def _released(self, assignment):
        if assignment.definition:
            return self._capabilities[assignment.request.capability].fields
        return None  # Preserve authorize's unpinned result for existing callers.

    @property
    def projection(self):
        return self._projection or "region"

    @projection.setter
    def projection(self, field):
        """Trusted host default for future unpinned approvals only."""
        if type(field) is not str or field not in FIELDS:
            raise ValueError("Unsupported metadata field")
        with self._lock:
            if self._projection is None:  # Approvals made before any default take the first one, once.
                for assignment in self._assignments.values():
                    assignment.projection = field
            self._projection = field

    def _projection_for(self, handle, field):
        with self._lock:
            if self._projection is None:  # A tool moved to a new authority configures it, as when it was built.
                self.projection = field
            assignment = self._assignments.get(handle)
            if not assignment or assignment.definition:
                raise PermissionError("Access denied")
            return (assignment.projection,)

    @property
    def preapproved(self):
        # Read-only: a withdrawal made in place would not reach the host that decides.
        return MappingProxyType(self._preapproved)

    @preapproved.setter
    def preapproved(self, policy):
        policy = dict(policy or {})
        for (worker, resource), (owner, duration, reads) in policy.items():
            # The terms must form a valid, bounded request for the worker itself.
            Request(worker, "metadata.read", resource, worker, duration, "check", reads)
            if type(owner) is not str or not owner or reads is None:
                raise ValueError("Invalid preapproval")
        with self._lock:
            # Withdrawal clears the issue record, so a later grant allows one more assignment.
            self._issued = {pair: key for pair, key in self._issued.items() if pair in policy}
            self._preapproved = policy

    def request(self, worker, resource, request_key, request_id):
        """The verified worker asks for access under preapproved policy. Eligibility is not a grant."""
        # Hold the lock throughout, so a withdrawal that returns stops every later issue.
        with self._lock:
            terms = self.preapproved.get((worker, resource))
            if terms is None:
                self.record_denial("request", "not_preapproved", request_id, worker, resource)
                raise PermissionError("Access denied")
            owner, duration, reads = terms
            # Derive the key, so a worker's retries never reach the owner's own request keys.
            key = "w" + hashlib.sha256(f"{worker}\0{request_key}".encode()).hexdigest()[:48]
            # One preapproval issues one assignment. A fresh key cannot chain deadlines or drain pools.
            if self._issued.get((worker, resource), key) != key:
                self.record_denial("request", "already_issued", request_id, worker, resource)
                raise PermissionError("Access denied")
            try:
                # Approval applies the owner's permissions, restrictions and read pools as usual.
                handle = self.approve(owner, requester=worker, preapproved=True, worker=worker, action="metadata.read",
                                      resource=resource, recipient=worker, duration=duration,
                                      request_key=key, reads=reads)
            except (PermissionError, ValueError):
                self.record_denial("request", "approval_denied", request_id, worker, resource)
                raise PermissionError("Access denied") from None
            self._issued[(worker, resource)] = key
            # The assignment is committed. A clock fault now must not lose the handle.
            self._audit(self._event(self._assignments.get(handle), worker, "request", "approved",
                                           request_id, resource, self._sample()))
            return {"handle": handle}

    QUESTION_LIMIT = 200
    ESCALATION_LIMIT = 32  # References a worker may hold at once, so it cannot flood owners or the host.

    def escalate(self, worker, resource, question, request_id):
        """P39: the verified worker makes its case for broader authority. It grants nothing, and every call
        returns a fresh reference, so no reply shows whether or how the owner has answered."""
        with self._lock:
            if worker is None or not IDENTIFIER.fullmatch(resource) or not 0 < len(question) <= self.QUESTION_LIMIT:
                self.record_denial("escalate", "unverified" if worker is None else "malformed_request",
                                   request_id, worker, resource)
                raise PermissionError("Access denied")
            reference = secrets.token_hex(12)
            now = self._sample()
            # Nothing sweeps a lapsed assignment, so its deadline ends it here. An unusable clock releases nothing.
            ended = {
                name for name, case in self._escalations.items()
                if case["state"] == "accepted"
                and (getattr(self._assignments.get(case["handle"]), "state", None) not in OPEN
                     or usable(now) and now >= self._assignments[case["handle"]].deadline)
            }
            for name in ended:
                del self._escalations[name]
            for given in [given for given, named in self._references.items() if named in ended]:
                del self._references[given]
            held = sum(self._escalations[case]["worker"] == worker for case in self._references.values())
            if held >= self.ESCALATION_LIMIT:
                # A reference that names no case. Taking it reads like any unanswered case.
                self.record_denial("escalate", "limit", request_id, worker, resource)
                return {"reference": reference}
            # Asking again joins the open case, so it does not multiply the owner's queue.
            case = next((case for case, open_case in self._escalations.items()
                         if (open_case["worker"], open_case["resource"], open_case["state"])
                         == (worker, resource, "pending")), reference)
            self._escalations.setdefault(case, {"worker": worker, "resource": resource, "question": question,
                                                "state": "pending", "offer": None, "key": None})
            self._references[reference] = case
            self._record(None, worker, "escalate", "pending", request_id, resource, stands=True)
            return {"reference": reference}

    def _governs(self, owner, case):
        # Nobody governs a case on a retired authority, so no offer is made or withdrawn there (#142).
        return (case is not None and not self._retired
                and (owner, case["worker"], case["resource"]) in self.permissions)

    def escalations(self, owner):
        """The open cases this owner could grant. Workers never see this list."""
        with self._lock:
            return [{"reference": reference, "worker": case["worker"], "resource": case["resource"],
                     "question": case["question"]}
                    for reference, case in self._escalations.items()
                    if case["state"] == "pending" and self._governs(owner, case)]

    def offer(self, owner, reference, *, duration, reads):
        """An owner who could grant the case answers it with terms of its choosing, often narrower than asked.
        Still no grant."""
        with self._lock:
            case = self._escalations.get(reference)
            if not self._governs(owner, case) or case["state"] != "pending":
                raise PermissionError("Offer denied")
            # Check the terms now; whether they may be granted is decided again when the worker takes them.
            Request(case["worker"], "metadata.read", case["resource"], case["worker"], duration, "check", reads)
            now = self._decision_time()
            self.record_denial("offer", "approved", None, owner, case["resource"], now=now)
            case["state"], case["offer"] = "offered", (owner, duration, reads)

    def decline(self, owner, reference):
        """An owner who could grant the case declines it, or withdraws its own offer. The worker is never told
        which, or why. The case and its references are forgotten; taking one then reads as unanswered."""
        with self._lock:
            case = self._escalations.get(reference)
            if not self._governs(owner, case) or case["state"] not in ("pending", "offered"):
                raise PermissionError("Decline denied")
            if case["offer"] and case["offer"][0] != owner:
                raise PermissionError("Decline denied")
            now = self._decision_time()
            self.record_denial("decline", "approved", None, owner, case["resource"], now=now)
            del self._escalations[reference]
            for given in [given for given, named in self._references.items() if named == reference]:
                del self._references[given]

    def take(self, worker, reference, request_key, request_id):
        """The worker takes an offer. A fresh approval under current policy decides; nothing carries over."""
        with self._lock:
            name = self._references.get(reference)
            case = self._escalations.get(name)
            key = case and "e" + hashlib.sha256(f"{worker}\0{name}\0{request_key}".encode()).hexdigest()[:48]
            if case is None or case["worker"] != worker:
                reason = "unknown_case"
            elif case["state"] not in ("offered", "accepted"):
                reason = case["state"]  # Pending and unknown read the same to the worker.
            elif case["state"] == "accepted" and case["key"] != key:
                reason = "already_taken"  # One offer issues one assignment; the same key may retry.
            else:
                reason = None
            if reason:
                self.record_denial("take", reason, request_id, worker, case and case["resource"])
                raise PermissionError("Access denied")
            owner, duration, reads = case["offer"]
            try:
                handle = self.approve(owner, requester=worker, preapproved=True, worker=worker, action="metadata.read",
                                      resource=case["resource"], recipient=worker, duration=duration,
                                      request_key=key, reads=reads)
            except (PermissionError, ValueError):
                self.record_denial("take", "approval_denied", request_id, worker, case["resource"])
                raise PermissionError("Access denied") from None
            assignment = self._assignments.get(handle)
            if assignment is None or assignment.state not in OPEN:
                # A retry after the assignment ended returns nothing and records no grant.
                self.record_denial("take", "ended", request_id, worker, case["resource"])
                raise PermissionError("Access denied")
            case["state"], case["key"], case["handle"] = "accepted", key, handle
            # The assignment is committed. A clock fault now must not lose the handle.
            self._audit(self._event(None, worker, "take", "approved", request_id, case["resource"],
                                           self._sample()))
            return {"handle": handle}

    @staticmethod
    def _held(assignment, now):
        """Reads an assignment keeps from the pools: its whole limit while it can still read."""
        live = assignment.state in OPEN and now < assignment.deadline
        return assignment.request.reads if live else assignment.charges

    def _reserve(self, owner, request, now, holdings):
        """Raise unless the request fits every pool. holdings: (owner, reads held) per budgeted assignment."""
        if self.organization_reads is None and not self.owner_reads:
            return
        if request.reads is None:
            raise ValueError("Expected a read budget")
        if not isfinite(now):
            # A live reservation looks ended under an invalid clock. Refuse instead.
            raise ValueError("Invalid authority time")
        holdings = list(holdings)
        shared = sum(held for _, held in holdings)
        own = sum(held for holder, held in holdings if holder == owner)
        if ((self.organization_reads is not None and shared + request.reads > self.organization_reads)
                or (owner in self.owner_reads and own + request.reads > self.owner_reads[owner])):
            raise PermissionError("Approval denied")

    def _steward(self, phase, actor, level, resource):
        if (actor, level, resource) not in self.stewards:
            self.record_denial(phase, "not_steward", secrets.token_hex(12), actor, resource)
            raise PermissionError("Restriction denied")

    def restrict(self, actor, level, resource):
        """A steward blocks a resource. Every active or suspended assignment on it ends at once."""
        self._narrow("restrict", actor, level, resource, "revoked")

    def suspend(self, actor, level, resource):
        """A steward blocks a resource and suspends its active assignments. Only their owner resumes them."""
        self._narrow("suspend", actor, level, resource, "suspended")

    @staticmethod
    def _apply(assignment, state):
        assignment.suspensions += state == "suspended"
        assignment.state = state

    def _since_invoke(self, assignment, phase, reason, request_id):
        """Withhold a release whose invoke came before a suspension, even once resumed."""
        if phase == "invoke" and reason == "approved":
            self._invoked[request_id] = (assignment.suspensions, assignment.reference)
        elif phase == "release":
            before = self._invoked.pop(request_id, None)
            # A suspension since the invoke outranks any later policy denial, as replay expects.
            if (reason in ("approved", "capability_unverified", "adapter_unapproved", "narrower_required",
                           "outcome_unknown")
                    and before is not None and before[0] != assignment.suspensions):
                return "suspended"
            if reason == "approved" and before is not None and assignment.request.action == "metadata.write":
                # A commit follows. Keep the invoke until `committed` or `fail` reports the outcome (P30).
                self._invoked[request_id] = before
                self._committing[request_id] = assignment.reference
                self._commits_done.notify_all()  # An ending already waiting must ask about this one too.
        return reason

    def _receivable(self, assignment, now):
        """Whether a returned commit came to an active assignment, on a reading before its deadline.

        Expiry does not wait for commits, so a committed expiry is checked by state: a clock that steps back after it
        must not make the commit look in time."""
        return usable(now) and assignment.state == "active" and now < assignment.deadline

    def committed(self, request_id):
        """The store committed an approved write. Return whether the worker may have its receipt.

        Nothing shows whether a commit came before its assignment ended or lapsed when an ending stopped waiting
        for it (it is no longer registered), or when it returns to a reading that is unusable or at or past the
        deadline. Its receipt is then quarantined, and the outcome is kept as a failure for review (P20.3).
        Every ending but expiry waits for registered commits, including ones started during its wait, so a registered
        one returns to a live assignment unless it expired, which the state shows."""
        with self._lock:
            reference = self._committing.pop(request_id, None)
            self._fences.pop(request_id, None)  # It landed, so nothing is unknown.
            self._late.pop(request_id, None)
            self._ending.discard(request_id)
            if reference is not None:
                self._commits_done.notify_all()
            handle = self._handles.get(reference)
            assignment = self._assignments.get(handle)
            now = self._sample()
            if assignment is not None and self._receivable(assignment, now):
                self._invoked.pop(request_id, None)
                return True
            # An ending that stopped waiting kept it already; this finds nothing left to keep then.
            self.fail(handle, request_id)
            self._record(assignment, assignment.request.worker if assignment else None, "commit", "quarantined",
                         request_id, assignment.request.resource if assignment else None,
                         now=now if usable(now) else UNDATED)
            return False

    @staticmethod
    def _narrowed(assignment, now, ending):
        """The state a restriction moves this assignment to, or None if it does not apply."""
        if assignment.state not in (("active",) if ending == "suspended" else OPEN):
            return None
        # End even a lapsed one, so a clock that steps back cannot revive it.
        return ending if now < assignment.deadline else "expired"

    def _narrow(self, phase, actor, level, resource, ending):
        self._steward(phase, actor, level, resource)
        with self._lock:
            self._drain(lambda: self._on(resource))
            self._steward(phase, actor, level, resource)  # The wait released the lock, so policy may have changed.
            now = self._restriction_time(phase, actor, resource)
            self._restrictions.add((level, resource))
            # Every change comes before the first record. The log can call back into this host as it takes one, and
            # an interrupt there must not leave the rest active. Each record is owed before the next change, so an
            # interrupt loses at most one record: in this loop that of the last ending it made, in `_settled_log` the
            # one it had just taken out (PFL-184).
            event = self._event(None, actor, phase, "approved", secrets.token_hex(12), resource, now)
            for assignment in self._assignments.values():
                state = assignment.request.resource == resource and self._narrowed(assignment, now, ending)
                if state:
                    self._owed.append(event)
                    event = self._event(assignment, actor, state, "approved", secrets.token_hex(12), None, now)
                    self._apply(assignment, state)
            self._audit(event, stands=True)
            self._confirm(self._on(resource))

    def resume(self, owner, handle):
        """The owner resumes a suspended assignment once no restriction applies. Deadline and budget stay."""
        with self._lock:
            assignment = self._assignments.get(handle)
            if not assignment or assignment.owner != owner or assignment.state != "suspended":
                self.record_denial("resume", "not_resumable", secrets.token_hex(12), owner)
                raise PermissionError("Resumption denied")
            now = self._restriction_time("resume", owner, assignment.request.resource)
            reason = self._resumption(assignment, now, any(
                resource == assignment.request.resource for _, resource in self._restrictions))
            if assignment.state == "expired":
                self._record(assignment, owner, "expired", "approved", secrets.token_hex(12), now=now)
            try:
                self._record(assignment, owner, "resume", reason, secrets.token_hex(12), now=now)
            except BaseException:
                if assignment.state == "active":
                    assignment.state = "suspended"  # No record, no resumption.
                raise
            if reason != "approved":
                raise PermissionError("Resumption denied")

    @staticmethod
    def _resumption(assignment, now, restricted):
        """Apply a resumption decision to the assignment in place and return its reason."""
        if now >= assignment.deadline:
            assignment.state = "expired"
            return "expired"
        if restricted:
            return "restricted"
        assignment.state = "active"
        return "approved"

    def lift(self, actor, level, resource):
        """Remove one restriction. Others stay in force. Lifting grants and revives nothing."""
        self._steward("lift", actor, level, resource)
        with self._lock:
            now = self._restriction_time("lift", actor, resource)
            before = {(level, resource)} & self._restrictions
            self._restrictions -= before
            try:
                self._record(None, actor, "lift", "approved", secrets.token_hex(12), resource, now=now)
            except BaseException:
                self._restrictions |= before  # No record, no lift.
                raise

    def _restriction_time(self, phase, actor, resource):
        # A change that cannot be dated is refused without fencing, so both stores agree. See PFL-071.
        now = self._sample()
        if not usable(now):
            self.record_denial(phase, "invalid_time", secrets.token_hex(12), actor, resource, now=UNDATED)
            raise PermissionError("Restriction denied")
        return now

    def _own(self, phase, worker, handle, request_id, step):
        """One call by the assigned worker about its own assignment."""
        with self._lock:
            assignment = self._assignments.get(handle)
            before = assignment and assignment.state
            now = self._sample()
            # Compare time only after the handle and worker match, so a peer
            # cannot trigger lazy expiry. The sample itself is taken first.
            if not assignment:
                reason = "unknown_assignment"
            elif worker != assignment.request.worker:
                reason = "wrong_worker"
            elif now is None:
                reason = "clock_unavailable"
            else:
                reason, assignment.state = step(assignment, now)
            self._audit(self._event(assignment, worker, phase, reason, request_id, None, now),
                        stands=bool(assignment) and assignment.state != before)
            return reason

    @staticmethod
    def _live_state(assignment, now):
        if assignment.state not in OPEN:
            return assignment.state
        if not (isfinite(now) and isfinite(assignment.deadline)):
            return "invalid_time"
        return "expired" if now >= assignment.deadline else assignment.state

    def _surrender_step(self, assignment, now):
        current = self._live_state(assignment, now)
        if current in OPEN:
            return "approved", "surrendered"
        return current, assignment.state if current == "invalid_time" else current

    def _status_step(self, assignment, now):
        # Commit the expiry the worker is told of, so a clock that steps back cannot revive it (PFL-139).
        current = self._live_state(assignment, now)
        return ("approved" if current == "active" else current), (assignment.state if current == "invalid_time" else current)

    def surrender(self, worker, handle, request_id):
        """The assigned worker ends its own assignment early. Only the owner approves."""
        # For phase surrender, allow means this call ended the assignment.
        # A terminal reason means it had already ended. Both reply alike.
        with self._lock:
            bound = self._assignments.get(handle)
            # Only the assigned worker's own surrender waits, so no caller can stall on another's commit.
            own = {bound.reference} if bound and bound.request.worker == worker else set()
            self._drain(lambda: own)
            reason = self._own("surrender", worker, handle, request_id, self._surrender_step)
        if reason != "approved" and reason not in TERMINAL:
            raise PermissionError("Access denied")

    def status(self, worker, handle, request_id):
        """Tell the assigned worker whether its own assignment is active."""
        reason = self._own("status", worker, handle, request_id, self._status_step)
        if reason == "approved":
            return {"active": True}
        if reason not in (*TERMINAL, "suspended"):
            # Unverifiable status withholds access without claiming an end.
            raise PermissionError("Access denied")
        return {"active": False, **({"reason": reason} if reason in self.disclosed else {})}

    def _evaluate(self, assignment, worker, action, resource, phase, now, adapter=None):
        """Caller serializes the decision and any lazy expiry with its journal."""
        if not assignment:
            reason = "unknown_assignment"
        elif phase == "release" and worker != assignment.request.recipient:
            reason = "wrong_recipient"
        elif worker != assignment.request.worker:
            reason = "wrong_worker"
        elif assignment.state in OPEN and not (isfinite(now) and isfinite(assignment.deadline)):
            reason = "invalid_time"
        elif assignment.status(now) != "active":
            reason = assignment.state
        elif action != assignment.request.action or resource != assignment.request.resource:
            reason = "outside_assignment"
        elif phase != "bind" and any(assignment.reference in covered for covered in self._stopping.values()):
            # A bind reads nothing, and refusing it would end the run even if the ending is then refused.
            reason = "authority_unavailable"
        else:
            reason = "approved"
        if reason == "approved" and phase in ("invoke", "release"):
            # Before any charge: an unverified definition or adapter spends no read.
            reason = self._implementation(assignment, adapter)
        if reason == "approved" and phase in ("invoke", "release") and self._narrower_required(
                assignment.owner, assignment.request.resource):
            # P29: before any read is charged, and again before release (P06).
            reason = "narrower_required"
        if reason == "approved" and phase in ("invoke", "release") and self._undecided(assignment):
            # P07: one unknown outcome at a time, checked again for a write staged meanwhile (P06).
            reason = "outcome_unknown"
        if reason == "approved" and phase == "invoke" and self._mandatory_review(assignment):
            # A mandatory review blocks the retry before any read is charged or provider called.
            reason = "review_required"
        if reason == "approved" and phase == "invoke" and assignment.request.reads is not None:
            # Charge before the provider call. A withheld release still spent the read.
            if assignment.charges >= assignment.request.reads:
                reason = "budget_exhausted"
            else:
                assignment.charges += 1
        return reason

    def authorize(self, worker, handle, action, resource, request_id, phase, adapter=None):
        """Return pinned fields, or None for the approval-time host projection."""
        if type(phase) is not str or phase not in ("invoke", "release", "launch", "bind"):
            raise ValueError("Invalid metadata phase")
        with self._lock:
            assignment = self._assignments.get(handle)
            now = self._sample()
            if now is None:
                # EA-REV-001: deny a clock that cannot be read, and record it without sampling again.
                if phase == "release":
                    self._forget(request_id)
                self._audit(self._event(assignment, worker, phase, "clock_unavailable", request_id,
                                               resource, None, adapter))
                raise PermissionError("Access denied")
            before = assignment and assignment.state
            reason = self._evaluate(assignment, worker, action, resource, phase, now, adapter)
            reason = self._since_invoke(assignment, phase, reason, request_id)
            self._audit(self._event(assignment, worker, phase, reason, request_id, resource, now, adapter),
                        stands=bool(assignment) and assignment.state != before)  # Only an expiry changes it here.
            if reason != "approved":
                raise PermissionError("Access denied")
            # A launch or bind releases nothing, so it needs no definition.
            return self._released(assignment) if phase in ("invoke", "release") else None

    def approve_read(self, owner, *, worker, resource, duration, request_key):
        """Approve one host-defined read, returned only to the named worker."""
        return self.approve(owner, worker=worker, recipient=worker, action="metadata.read",
                            resource=resource, duration=duration, request_key=request_key)

    @contextmanager
    def bind_read(self, slot, handle, verify, *, resource=None, request_slot=None):
        """Install a task-local guard in a trusted ContextVar for a lexical scope.

        Pass the actual target at tool entry, or fix it here for a single-resource
        host. A copied context cannot start or release a read after this scope.
        Never hold it across a yield: a generator would read under its caller's binding.
        """
        active = True

        @contextmanager
        def guard(context, target=resource):
            def resolve():
                if not active or (resource is not None and target != resource):
                    raise PermissionError("Access denied")
                return verify(context)

            with self.reading(resolve, handle, target) as request_id:
                if request_slot is None:
                    yield request_id
                else:
                    marker = request_slot.set(request_id)
                    try:
                        yield request_id
                    finally:
                        request_slot.reset(marker)

        token = slot.set(guard)
        try:
            yield
        finally:
            active = False
            if slot.get(None) is guard:  # Closed out of order: leave the newer binding, never restore an outer one.
                slot.reset(token)

    def read_trace(self, *, request_id=None):
        """Trusted diagnostics only. Return detached records without handles or payloads."""
        with self._lock:
            return [{key: event[key] for key in ("assignment", "request_id", "phase", "decision", "reason")}
                    for event in self.events if event["phase"] in ("invoke", "release", "failed")
                    and event["request_id"] is not None
                    and (request_id is None or event["request_id"] == request_id)]

    @contextmanager
    def reading(self, verify, handle, resource):
        """Trusted host only. Use a dedicated authority for one existing read contract.

        Resolve the channel twice. Keep provider data inside the block until exit
        succeeds. The host owns validation and filtering. Pinned adapters use MetadataTool.
        """
        request_id = secrets.token_hex(12)
        if type(handle) is not str or type(resource) is not str or not IDENTIFIER.fullmatch(resource):
            self.record_denial("invoke", "malformed_request", request_id)
            raise PermissionError("Access denied")

        def check(phase):
            _decide(self, verify, phase, request_id, lambda worker: self.authorize(
                worker, handle, "metadata.read", resource, request_id, phase), resource)

        check("invoke")
        try:
            yield request_id
        except BaseException:
            self.fail(handle, request_id)
            raise
        check("release")


def _decide(authority, verify, phase, request_id, decide, target=None):
    try:
        worker = verify()
    except BaseException as error:  # An interrupted check must not leave its request pending either.
        authority.record_denial(phase, "verifier_unavailable", request_id)
        if not isinstance(error, Exception):
            raise
        raise PermissionError("Access denied") from None
    try:
        return decide(worker)
    except (ConnectionError, TimeoutError):
        authority.record_denial(phase, "authority_unavailable", request_id, worker, target)
        raise PermissionError("Access denied") from None


class MetadataTool:
    def __init__(self, authority, verify, provider, *, field=None, adapter=None, configuration=None, store=None):
        # Legacy hosts configure the first tool instead of Authority. Bind once,
        # including an omitted field. Later tools can only assert the same default.
        with authority._lock:
            if authority._projection is None:
                authority.projection = "region" if field is None else field
            elif field is not None and (type(field) is not str or field != authority.projection):
                raise ValueError("Tool field conflicts with Authority projection")
            self.field = authority.projection
        self.adapter = adapter  # The implementation the host approved for pinned capabilities
        # What the provider runs with. Each check names the adapter by it, so a change needs a new approval (P46.5).
        self.configuration = {} if configuration is None else configuration
        self.authority = authority
        self.verify = verify
        self.provider = provider
        self.store = store  # prepare, commit, abort and optionally revoke for metadata.write; None offers no writes

    def _admit(self, message, keys, phase, request_id):
        if not _texts(message, keys):
            self.authority.record_denial(phase, "malformed_request", request_id)
            raise PermissionError("Access denied")

    def _decide(self, channel, phase, request_id, decide, target=None):
        return _decide(self.authority, lambda: self.verify(channel), phase, request_id, decide, target)

    def discover(self, channel, message):
        """The verified worker lists the capabilities policy lets it discover for one resource."""
        if mediate := getattr(self.authority, "mediate_discover", None):
            return mediate(self, channel, message)
        request_id = secrets.token_hex(12)
        self._admit(message, {"resource"}, "discover", request_id)
        return self._decide(channel, "discover", request_id,
                            lambda worker: self.authority.discover(worker, message["resource"], request_id))

    def request(self, channel, message):
        """The verified worker asks for its own assignment under preapproved policy."""
        if mediate := getattr(self.authority, "mediate_request", None):
            return mediate(self, channel, message)
        request_id = secrets.token_hex(12)
        self._admit(message, {"resource", "request_key"}, "request", request_id)
        return self._decide(channel, "request", request_id, lambda worker: self.authority.request(
            worker, message["resource"], message["request_key"], request_id), message["resource"])

    def escalate(self, channel, message):
        """P39: the verified worker makes its case for broader authority. The reply never depends on the outcome."""
        if mediate := getattr(self.authority, "mediate_escalate", None):
            return mediate(self, channel, message)
        request_id = secrets.token_hex(12)
        self._admit(message, {"resource", "question"}, "escalate", request_id)
        return self._decide(channel, "escalate", request_id, lambda worker: self.authority.escalate(
            worker, message["resource"], message["question"], request_id), message["resource"])

    def take(self, channel, message):
        """The verified worker takes the owner's offer, decided afresh under current policy."""
        if mediate := getattr(self.authority, "mediate_take", None):
            return mediate(self, channel, message)
        request_id = secrets.token_hex(12)
        self._admit(message, {"reference", "request_key"}, "take", request_id)
        return self._decide(channel, "take", request_id, lambda worker: self.authority.take(
            worker, message["reference"], message["request_key"], request_id))

    def delegate(self, channel, message):
        """The verified worker asks for a grant for another worker under its allowance. Only the Rust engine has one."""
        if mediate := getattr(self.authority, "mediate_delegate", None):
            return mediate(self, channel, message)
        self.authority.record_denial("delegate", "not_delegable", secrets.token_hex(12))
        raise PermissionError("Access denied")

    def surrender(self, channel, message):
        """The verified worker gives up its own assignment. The reply never says why."""
        if mediate := getattr(self.authority, "mediate_surrender", None):
            return mediate(self, channel, message)
        request_id = secrets.token_hex(12)
        self._admit(message, {"handle"}, "surrender", request_id)
        self._decide(channel, "surrender", request_id,
                     lambda worker: self.authority.surrender(worker, message["handle"], request_id))
        return {"active": False}

    def status(self, channel, message):
        """The verified worker asks whether its own assignment is still active."""
        if mediate := getattr(self.authority, "mediate_status", None):
            return mediate(self, channel, message)
        request_id = secrets.token_hex(12)
        self._admit(message, {"handle"}, "status", request_id)
        return self._decide(channel, "status", request_id,
                            lambda worker: self.authority.status(worker, message["handle"], request_id))

    def invoke(self, channel, message):
        # One authority decides the whole request, even if the tool moves to another meanwhile (#142, PFL-185).
        authority = self.authority
        if mediate := getattr(authority, "mediate_read", None):
            return mediate(self, channel, message)
        request_id = secrets.token_hex(12)
        self._admit(message, {"handle", "action", "resource"}, "invoke", request_id)
        handle, action, resource = message["handle"], message["action"], message["resource"]
        if action == "metadata.write":
            # The method fixes the operation. A write assignment never reads through invoke.
            _decide(authority, lambda: self.verify(channel), "invoke", request_id, lambda worker:
                    authority.record_denial("invoke", "outside_assignment", request_id, worker, resource))
            raise PermissionError("Access denied")

        def check(phase):
            return _decide(authority, lambda: self.verify(channel), phase, request_id,
                           lambda worker: authority.authorize(worker, handle, action, resource, request_id, phase,
                                                              binding(self.adapter, self.configuration)), resource)

        fields = check("invoke") or authority._projection_for(handle, self.field)
        # Never hold the authority lock across I/O. Cancellation may win before release.
        try:
            metadata = self.provider(resource, request_id)
            if not isinstance(metadata, dict) or not all(field in metadata for field in fields):
                raise ValueError("Malformed provider result")
        except BaseException:
            # The read's outcome is uncertain. The host keeps the failure; policy decides the retry.
            authority.fail(handle, request_id)
            raise
        # A pinned definition fixes the fields. The adapter's extra output never passes.
        check("release")
        return {field: metadata[field] for field in fields}

    def write(self, channel, message):
        """P07: stage one status value, then commit it only if the assignment is still live."""
        authority = self.authority  # As for a read: one authority decides the whole request.
        if mediate := getattr(authority, "mediate_write", None):
            return mediate(self, channel, message)
        request_id = secrets.token_hex(12)
        self._admit(message, {"handle", "resource", "value"}, "invoke", request_id)
        handle, resource, value = message["handle"], message["resource"], message["value"]
        if self.store is None or not IDENTIFIER.fullmatch(value):
            authority.record_denial("invoke", "malformed_request", request_id)
            raise PermissionError("Access denied")

        def check(phase):
            return _decide(authority, lambda: self.verify(channel), phase, request_id,
                           lambda worker: authority.authorize(worker, handle, "metadata.write", resource, request_id,
                                                              phase, binding(self.adapter, self.configuration)),
                           resource)

        check("invoke")
        try:
            staged = self.store.prepare(resource, value, request_id)
        except BaseException:
            authority.fail(handle, request_id)
            raise
        # For a write, release is the commit decision. Nothing is visible before it passes.
        # A store with `revoke` can still refuse the write after it, so an ending need not trust this check.
        authority.fence(request_id, getattr(self.store, "revoke", None))
        try:
            check("release")
        except BaseException:
            authority.fence(request_id, None)
            try:
                self.store.abort(staged)
            except Exception:  # The denial stands, and never shows the worker the store's error (P14).
                authority.record_denial("abort", "abort_failed", request_id, target=resource)
            raise
        try:
            self.store.commit(staged)
        except BaseException as error:
            # Whether the effect landed is uncertain. The host keeps the failure for review.
            if authority.commit_failed(handle, request_id) and isinstance(error, Exception):
                raise PermissionError("Access denied") from None  # As for any write that ended (P14).
            raise
        if not authority.committed(request_id):
            raise PermissionError("Access denied")
        return {"committed": True}


@dataclass
class Conversation:
    owner: str
    sender: str
    recipient: str
    purpose: str
    deadline: float
    questions: int  # Questions the sender may still ask
    replies: int    # Replies the recipient may still send
    asked: int = 0  # Delivered questions not yet answered
    state: str = "open"  # invited until the recipient accepts a preapproved invitation
    preapproval: tuple = None  # The preapproval a worker opened it under; None when an owner permitted it


def _only_rust(gate, kind, python, rust, decided=()):
    """Stop unless Rust's limits and rules are the only ones that `gate` has. Rust has its own copy of each limit in
    `_RUST` and reads none from Python, and it never asks a rule that a subclass replaces, so a changed one would
    decide nothing (PFL-238). A Rust object asks when it is built and again before each call that reaches Rust: of
    itself, of the class that the Python engine reads, and of its own class when that is a subclass. Unchanged means
    the shipped object or the same whole number, never a value that only says it is equal."""
    shipped = all(found is kept or type(found) is int and found == kept
                  for holder in (gate, python) for name, kept in _RUST[python].items()
                  for found in [getattr(holder, name)])
    own = type(gate) is rust or decided and all(getattr(type(gate), name) is getattr(rust, name) for name in decided)
    if not (shipped and own):
        raise ValueError(f"This {kind} has no Rust engine")


def _uncopied(self, protocol):
    """`__reduce_ex__` of a Rust object. Its copy would share the compiled object: a policy set on one would decide for
    both, and the other would read back its old one (PFL-238)."""
    if vars(self).get("_compiled") is not None:
        raise TypeError("A copy would share the compiled object")
    return object.__reduce_ex__(self, protocol)


class Conversations:
    """The trusted host mediates every message between workers. Talking confers no other authority."""

    LIMIT = 2000  # Bytes of one message's JSON encoding, so a reply always fits one transport frame
    REFERENCE = re.compile(r"[a-f0-9]{24}")

    def __new__(cls, *args, engine="python", **kwargs):
        if engine == "rust":
            if cls is Conversations:
                cls = _RustConversations
            elif not issubclass(cls, _RustConversations):
                raise ValueError("This mediator has no Rust engine")
        elif engine != "python":
            raise ValueError("Unknown conversation engine")
        return super().__new__(cls)

    def __init__(self, policy, clock, verify, preapproved=(), *, engine="python"):
        if engine != "python":  # Only __new__ selects an engine, so a subclass that passes one on gets no silent Python.
            raise ValueError("This mediator has no Rust engine" if engine == "rust" else "Unknown conversation engine")
        self.policy = frozenset(policy)  # (owner, sender, recipient) the organization allows
        self.preapproved = preapproved
        self.clock = clock
        self.verify = verify
        self._lock = _FairLock()
        self._open = {}  # (sender, recipient, purpose) -> conversation opened under that preapproval
        self._conversations = {}
        self._inbox = {}  # worker -> [(conversation id, kind, sender, text)]
        self._held = {}   # P42: conversation id -> messages withheld at a handoff until the owner discloses them
        self._retired = set()  # P45: executions cleared to retire; they take no new place or conversation
        self.events = []

    @property
    def preapproved(self):
        return self._preapproved

    @preapproved.setter
    def preapproved(self, entries):
        """P40: (owner, sender, recipient, purpose, duration, questions, replies) a sender may open on its own."""
        checked = {}
        for entry in entries:
            if type(entry) is not tuple or len(entry) != 7:
                raise ValueError("Invalid preapproval")
            owner, sender, recipient, purpose, *limits = entry
            self._terms(owner, sender, recipient, purpose, *limits)
            if sender == recipient or (sender, recipient, purpose) in checked:
                raise ValueError("Invalid preapproval")  # Two entries for one key would be ambiguous.
            checked[(sender, recipient, purpose)] = entry
        self._preapproved = MappingProxyType(checked)

    def _allowed(self, conversation):
        """Policy must still allow the current pair, which a handoff may have changed. A relationship also
        lasts only while its preapproval stands."""
        entry = conversation.preapproval
        return ((conversation.owner, conversation.sender, conversation.recipient) in self.policy
                and (entry is None or (self.preapproved.get(entry[1:4]) == entry and entry[:3] in self.policy)))

    def _refusal(self, conversation):
        return "not_preapproved" if conversation.preapproval else "not_permitted"

    def _now(self):
        """One sample per decision. None when the clock cannot be trusted, however it fails."""
        return _reading(self.clock)

    def _record(self, conversation, actor, phase, reason, now, **terms):
        # Record decisions and permit terms, never message text.
        self.events.append({
            "time": now, "conversation": conversation, "principal": actor, "phase": phase,
            "decision": "allow" if reason == "approved" else "deny", "reason": reason, **terms,
        })

    @staticmethod
    def _terms(owner, sender, recipient, purpose, duration, questions, replies):
        if (not all(type(value) is str and IDENTIFIER.fullmatch(value) for value in (owner, sender, recipient, purpose))
                or type(duration) is not int or not 1 <= duration <= 300
                or type(questions) is not int or not 1 <= questions <= 10
                or type(replies) is not int or not 0 <= replies <= 10):
            raise ValueError("Invalid conversation")

    def permit(self, owner, sender, recipient, purpose, duration, questions=1, replies=1):
        """An owner opens one bounded, directed conversation that policy allows."""
        self._terms(owner, sender, recipient, purpose, duration, questions, replies)
        with self._lock:
            now = self._now()
            if now is None:
                raise ValueError("Invalid authority time")
            if (owner, sender, recipient) not in self.policy or sender == recipient or {sender, recipient} & self._retired:
                self._record(None, owner, "permit", "not_permitted", now)
                raise PermissionError("Conversation denied")
            reference = secrets.token_hex(12)
            if reference in self._conversations:
                raise RuntimeError("Duplicate conversation")
            conversation = Conversation(owner, sender, recipient, purpose, now + duration, questions, replies)
            self._conversations[reference] = conversation
            self._record(reference, owner, "permit", "approved", now, sender=sender, recipient=recipient,
                         purpose=purpose, deadline=conversation.deadline, questions=questions, replies=replies)
            return reference

    def revoke(self, owner, reference):
        """End a conversation at once and discard its undelivered messages."""
        with self._lock:
            now = self._now()
            conversation = self._conversations.get(reference)
            if not conversation or conversation.owner != owner:
                self._record(reference if conversation else None, owner, "revoke", "not_owner", now)
                raise PermissionError("Revocation denied")
            reason, withheld = self._end(reference, conversation, now)
            self._record(reference, owner, "revoke", reason, now, withheld=withheld)

    def _end(self, reference, conversation, now):
        """Close a live conversation and discard its undelivered messages."""
        # Ending only restricts, so a broken clock does not stop it.
        live = self._live(conversation, now)
        reason = "approved" if live in ("approved", "not_accepted", "invalid_time") else "already_ended"
        if reason == "approved":
            conversation.state = "closed"
        return reason, self._discard(reference)

    def _discard(self, reference):
        """Drop a conversation's undelivered messages and say how many, so the record keeps the obligation."""
        count = len(self._held.pop(reference, ()))
        for worker, queued in self._inbox.items():
            kept = [entry for entry in queued if entry[0] != reference]
            count += len(queued) - len(kept)
            self._inbox[worker] = kept
        return count

    def retire(self, worker):
        """P45: the host's check before a planned retirement. True only when the worker takes part in no live
        conversation and nothing waits for it or is held for its place. A message left in a lapsed conversation
        still counts until the owner closes it on the record. Once cleared, the worker takes no new place or
        conversation, so nothing reaches it between this check and its exit."""
        with self._lock:
            now = self._now()
            if now is None or self._inbox.get(worker):
                return False
            for reference, conversation in self._conversations.items():
                if worker in (conversation.sender, conversation.recipient) and (
                        self._held.get(reference) or self._live(conversation, now) in ("approved", "not_accepted")):
                    return False
            self._retired.add(worker)
            return True

    def handoff(self, owner, reference, previous, channel):
        """P42: the owner moves one participant's place to the execution verified on this channel (P03).

        Deadline and counts stay. Messages waiting for the previous execution are held for a fresh
        disclosure decision; the replacement inherits nothing else, not even an unanswered question."""
        try:
            replacement = self.verify(channel)
        except Exception:
            replacement = None
        with self._lock:
            now = self._now()
            conversation = self._conversations.get(reference)
            if conversation is None or conversation.owner != owner:
                reason = "not_owner"
            elif previous not in (conversation.sender, conversation.recipient):
                reason = "not_participant"
            else:
                live = self._live(conversation, now)
                pair = ((replacement, conversation.recipient) if previous == conversation.sender
                        else (conversation.sender, replacement))
                if live not in ("approved", "not_accepted"):
                    reason = live  # An ended conversation is never reopened by a handoff.
                elif replacement is None:
                    reason = "unverified"  # Never started, retired, or not this host's execution.
                elif replacement in self._retired:
                    reason = "retired"
                elif replacement == previous or pair[0] == pair[1] or (owner, *pair) not in self.policy:
                    reason = "not_permitted"
                else:
                    reason = "approved"
            self._record(reference if conversation else None, owner, "handoff", reason, now,
                         **({"previous": previous, "replacement": replacement} if reason == "approved" else {}))
            if reason != "approved":
                raise PermissionError("Handoff denied")
            if previous == conversation.recipient:
                conversation.asked = 0  # The replacement may answer only questions it is shown.
            conversation.sender, conversation.recipient = pair
            queued = self._inbox.get(previous, [])
            self._held.setdefault(reference, []).extend(entry for entry in queued if entry[0] == reference)
            self._inbox[previous] = [entry for entry in queued if entry[0] != reference]

    def disclose(self, owner, reference):
        """The owner's fresh decision to deliver held messages to the conversation's current participants."""
        with self._lock:
            now = self._now()
            conversation = self._conversations.get(reference)
            if conversation is None or conversation.owner != owner:
                reason = "not_owner"
            elif not self._held.get(reference):
                reason = "nothing_held"
            elif self._live(conversation, now) not in ("approved", "not_accepted"):
                reason = self._live(conversation, now)
            elif not self._allowed(conversation):
                reason = self._refusal(conversation)  # Policy must still allow the pair that would receive them.
            else:
                reason = "approved"
            self._record(reference if conversation else None, owner, "disclose", reason, now)
            if reason != "approved":
                raise PermissionError("Disclosure denied")
            for entry in self._held.pop(reference):
                # Replies go to the sender's place; questions and invitations to the recipient's.
                target = conversation.sender if entry[1] == "reply" else conversation.recipient
                self._inbox.setdefault(target, []).append(entry)

    @staticmethod
    def _live(conversation, now):
        if conversation.state in ("open", "invited"):
            if now is None:
                return "invalid_time"
            if now >= conversation.deadline:
                conversation.state = "expired"  # Final, even if the clock later steps back.
        return {"open": "approved", "invited": "not_accepted"}.get(conversation.state, conversation.state)

    def _admit(self, channel, message, keys, phase):
        try:
            worker = self.verify(channel)
        except Exception:
            worker = None
        if worker is None:
            self._record(None, None, phase, "unverified", self._now())
            raise PermissionError("Access denied")
        if (not _texts(message, keys)
                or ("conversation" in keys and not self.REFERENCE.fullmatch(message["conversation"]))
                or not all(IDENTIFIER.fullmatch(message[key]) for key in keys & {"recipient", "purpose"})
                or ("text" in keys and not 0 < len(json.dumps(message["text"])) - 2 <= self.LIMIT)):
            self._record(None, worker, phase, "malformed_request", self._now())
            raise PermissionError("Access denied")
        return worker

    def _check(self, conversation, worker, phase, now):
        if conversation is None:
            return "unknown_conversation"
        if worker not in (conversation.sender, conversation.recipient):
            return "not_participant"
        if worker != (conversation.sender if phase == "ask" else conversation.recipient):
            return "wrong_direction"
        live = self._live(conversation, now)
        if live != "approved":
            return live
        if not self._allowed(conversation):
            return self._refusal(conversation)
        if (conversation.questions if phase == "ask" else conversation.replies) < 1:
            return "exhausted"
        if phase == "reply" and conversation.asked < 1:
            return "nothing_to_answer"
        return "approved"

    def _send(self, channel, message, phase):
        worker = self._admit(channel, message, {"conversation", "text"}, phase)
        reference = message["conversation"]
        with self._lock:
            now = self._now()
            conversation = self._conversations.get(reference)
            reason = self._check(conversation, worker, phase, now)
            self._record(reference if conversation else None, worker, phase, reason, now)
            if reason != "approved":
                raise PermissionError("Access denied")
            if phase == "ask":
                conversation.questions -= 1
                target, kind = conversation.recipient, "question"
            else:
                conversation.replies -= 1
                conversation.asked -= 1
                target, kind = conversation.sender, "reply"
            self._inbox.setdefault(target, []).append((reference, kind, worker, message["text"]))
        return {"sent": True}

    def invite(self, channel, message):
        """A verified sender opens a conversation that policy preapproves. It waits for the recipient."""
        worker = self._admit(channel, message, {"recipient", "purpose"}, "invite")
        key = (worker, message["recipient"], message["purpose"])
        with self._lock:
            now = self._now()
            entry = self.preapproved.get(key)
            open_reference = self._open.get(key)
            if now is None:
                reason = "invalid_time"
            elif entry is None or entry[:3] not in self.policy:
                reason = "not_preapproved"
            elif {entry[1], entry[2]} & self._retired:
                reason = "retired"
            elif open_reference and self._live(self._conversations[open_reference], now) in ("approved", "not_accepted"):
                reason = "already_open"  # One relationship per preapproval at a time
            else:
                reason = "approved"
            if reason != "approved":
                self._record(None, worker, "invite", reason, now)
                raise PermissionError("Access denied")
            withheld = 0
            if open_reference:
                # Forget the ended relationship this one replaces, so cycles do not accumulate. Say how much
                # went undelivered, so no obligation disappears without a record.
                del self._conversations[open_reference]
                withheld = self._discard(open_reference)
            owner, sender, recipient, purpose, duration, questions, replies = entry
            reference = secrets.token_hex(12)
            if reference in self._conversations:
                raise RuntimeError("Duplicate conversation")
            conversation = Conversation(owner, sender, recipient, purpose, now + duration, questions, replies,
                                        state="invited", preapproval=entry)
            self._conversations[reference], self._open[key] = conversation, reference
            # Tell the recipient through the host. Delivery is checked like any message.
            self._inbox.setdefault(recipient, []).append((reference, "invitation", sender, purpose))
            self._record(reference, worker, "invite", "approved", now, sender=sender, recipient=recipient,
                         purpose=purpose, deadline=conversation.deadline, questions=questions, replies=replies,
                         withheld=withheld)
        return {"conversation": reference}

    def accept(self, channel, message):
        """The invited recipient opens the conversation. Accepting twice or after it ended is refused."""
        worker = self._admit(channel, message, {"conversation"}, "accept")
        reference = message["conversation"]
        with self._lock:
            now = self._now()
            conversation = self._conversations.get(reference)
            if conversation is None:
                reason = "unknown_conversation"
            elif worker != conversation.recipient or conversation.state == "open":
                reason = "not_invited"
            else:
                live = self._live(conversation, now)
                reason = "approved" if live == "not_accepted" else live
                if reason == "approved" and not self._allowed(conversation):
                    reason = "not_preapproved"
            self._record(reference if conversation else None, worker, "accept", reason, now)
            if reason != "approved":
                raise PermissionError("Access denied")
            conversation.state = "open"
            # Accepting answers the invitation, so it is no longer delivered.
            self._inbox[worker] = [e for e in self._inbox.get(worker, []) if e[:2] != (reference, "invitation")]
        return {"accepted": True}

    def leave(self, channel, message):
        """Either participant declines or ends a conversation. Its undelivered messages are discarded."""
        worker = self._admit(channel, message, {"conversation"}, "leave")
        reference = message["conversation"]
        with self._lock:
            now = self._now()
            conversation = self._conversations.get(reference)
            if conversation is None:
                reason = "unknown_conversation"
            elif worker not in (conversation.sender, conversation.recipient):
                reason = "not_participant"
            elif conversation.preapproval is None:
                reason = "owner_permitted"  # Only its owner ends a conversation the owner permitted.
            else:
                reason, withheld = self._end(reference, conversation, now)
            self._record(reference if conversation else None, worker, "leave", reason, now,
                         **({"withheld": withheld} if reason in ("approved", "already_ended") else {}))
            if reason != "approved":
                raise PermissionError("Access denied")
        return {"ended": True}

    def ask(self, channel, message):
        """The verified sender asks one question. Checked again before delivery."""
        return self._send(channel, message, "ask")

    def reply(self, channel, message):
        """The verified recipient answers a delivered question, within its reply limit."""
        return self._send(channel, message, "reply")

    def receive(self, channel, message):
        """Deliver this worker's next queued message whose conversation is still open. Withhold ended ones."""
        worker = self._admit(channel, message, set(), "receive")
        with self._lock:
            now = self._now()
            if now is None:
                # Take nothing from the inbox on a clock that cannot be trusted.
                self._record(None, worker, "receive", "invalid_time", now)
                raise PermissionError("Access denied")
            queued = self._inbox.get(worker, [])
            while queued:
                reference, kind, sender, text = queued.pop(0)
                conversation = self._conversations[reference]
                reason = self._live(conversation, now)
                if kind == "invitation" and reason == "not_accepted":
                    reason = "approved"  # An invitation is delivered while it waits for an answer.
                if reason == "approved" and not self._allowed(conversation):
                    reason = self._refusal(conversation)
                self._record(reference, worker, "deliver", reason, now)
                if reason == "approved":
                    conversation.asked += kind == "question"
                    return {"messages": [{"conversation": reference, "kind": kind, "from": sender, "text": text}]}
        return {"messages": []}


class _RustConversations(Conversations):
    """`Conversations(..., engine="rust")`: the compiled mediator alone decides and records. Python verifies the
    channel, checks a message's keys and types, and passes the data on. It keeps none of the state that the Python
    rules need, so a rule that did not reach Rust fails here instead of deciding. Replace `policy` or `preapproved`
    to change it: a set edited in place does not reach Rust."""

    def __init_subclass__(cls, **options):
        super().__init_subclass__(**options)
        # Rust decides with its own rules and limits. It would never ask one that a subclass replaces, and a replaced
        # call would never reach Rust. Each name is looked up as a call would find it, so a parent's counts too.
        for name in _MEDIATED:
            if getattr(cls, name) is not getattr(_RustConversations, name):
                raise TypeError(f"Rust decides {name}, so a subclass cannot replace it")

    __reduce_ex__ = _uncopied

    def __setattr__(self, name, value):
        if name in _RUST[Conversations]:  # Rust has its own. One set on this object would decide nothing (PFL-226).
            raise AttributeError(f"Rust decides {name}, so it cannot be set")
        super().__setattr__(name, value)

    @property
    def _native(self):
        """The compiled mediator, for one call. A changed limit, and a rule that a subclass got past the check above,
        stop here as they stop the construction."""
        _only_rust(self, "mediator", Conversations, _RustConversations, _MEDIATED)
        return self._compiled

    @_native.setter
    def _native(self, compiled):
        self._compiled = compiled

    def __init__(self, policy, clock, verify, preapproved=(), *, engine="rust"):
        if engine != "rust":
            raise ValueError("This mediator has only the Rust engine")
        _only_rust(self, "mediator", Conversations, _RustConversations, _MEDIATED)
        vars(self).update(_RUST[Conversations])  # It reads Rust's own limits back, whatever the class says later.
        from ._rust_authority import Conversations as Compiled  # It refuses an extension from another build.
        self.clock = clock
        self.verify = verify
        self.events = []
        self._lock = RLock()  # Guards the policy kept here for reading back. Rust has its own.
        talk = proxy(self)  # The compiled object cannot be collected in a cycle with this one.
        self._native = Compiled(lambda event: talk.events.append(event), lambda: talk.clock())
        self.policy = policy
        self.preapproved = preapproved

    @property
    def policy(self):
        return self._policy

    @policy.setter
    def policy(self, scopes):
        scopes = frozenset(scopes)
        self._native.sizes()  # Refused here while the log or clock runs, or it would wait for its own caller.
        with self._lock:
            self._native.allow(scopes)
            self._policy = scopes

    @property
    def preapproved(self):
        return self._preapproved

    @preapproved.setter
    def preapproved(self, entries):
        entries = list(entries)
        self._native.sizes()  # Refused here, as for `policy`.
        with self._lock:
            self._native.preapprove(entries)
            self._preapproved = MappingProxyType({entry[1:4]: entry for entry in entries})

    def _decided(self, act, *args):
        return getattr(self._native, act)(*args)

    def _proved(self, channel):
        try:
            return self.verify(channel)
        except Exception:
            return None

    def _heard(self, act, channel, message, *keys):
        worker = self._proved(channel)
        return self._decided(act, worker, tuple(message[key] for key in keys) if _texts(message, set(keys)) else None)

    def permit(self, owner, sender, recipient, purpose, duration, questions=1, replies=1, *, task=None):
        return self._decided("permit", (owner, sender, recipient, purpose, duration, questions, replies), task)

    def revoke(self, owner, reference):
        try:
            self._decided("revoke", owner, reference)
        except RuntimeError as error:  # It ended and its record is owed, as `Authority` says it.
            raise Unconfirmed(str(error)) from None

    def retire(self, worker):
        return self._decided("retire", worker)

    def handoff(self, owner, reference, previous, channel):
        self._decided("handoff", owner, reference, previous, self._proved(channel))

    def disclose(self, owner, reference):
        self._decided("disclose", owner, reference)

    def invite(self, channel, message):
        return {"conversation": self._heard("invite", channel, message, "recipient", "purpose")}

    def accept(self, channel, message):
        self._heard("accept", channel, message, "conversation")
        return {"accepted": True}

    def leave(self, channel, message):
        self._heard("leave", channel, message, "conversation")
        return {"ended": True}

    def ask(self, channel, message):
        self._heard("ask", channel, message, "conversation", "text")
        return {"sent": True}

    def reply(self, channel, message):
        self._heard("reply", channel, message, "conversation", "text")
        return {"sent": True}

    def receive(self, channel, message):
        delivered = self._heard("receive", channel, message)
        return {"messages": [dict(zip(("conversation", "kind", "from", "text"), delivered))] if delivered else []}


# Rust decides every one of these names, looked up as a call on a mediator finds them.
_MEDIATED = tuple(sorted(name for name in {*vars(Conversations), *vars(_RustConversations)}
                         if not name.startswith("__")))


@dataclass
class Disclosure:
    proposer: str
    recipient: str
    purpose: str
    source: str
    transform: str
    parameter: int
    evidence: str
    output: object
    deadline: float
    state: str = "approved"  # approved, collected or withheld


class Declassifier:
    """P36: an agent proposes a less restricted output. Only host policy over host evidence approves it."""

    # Approved transformations of a confidential value. Each yields less than its input.
    TRANSFORMS = MappingProxyType({"at-least": lambda value, parameter: value >= parameter})
    REFERENCE = re.compile(r"[a-f0-9]{24}")
    LIFETIME = 60    # Seconds an approved decision waits for its recipient
    MAX_AGE = 300    # Seconds after which recorded evidence is too old to declassify
    OUTPUT_LIMIT = 64

    def __init__(self, policy, clock, verify, release=None, protected=None, audiences=None, *, engine="python"):
        if engine == "rust":
            # Rust has its own rules and limits, not those of a subclass or of a class that was changed.
            _only_rust(self, "declassifier", Declassifier, Declassifier)
            vars(self).update(_RUST[Declassifier])  # It reads Rust's own back, whatever the class says later.
            from ._rust_authority import Declassifier as Native  # It refuses an extension from another build.
        elif engine != "python":
            raise ValueError("Unknown authorization engine")
        self._lock = RLock()  # With Rust, it guards only the policy kept here for reading back. Rust has its own.
        gate = ref(self)
        # With Rust, the compiled gate alone holds the evidence, decisions and findings, reads the clock and writes
        # every record.
        self._native = Native(self._log(), lambda: gate().clock()) if engine == "rust" else None
        self.policy = policy  # (proposer, recipient, purpose, source, transform, parameter)
        self.protected = protected or {}  # P33: source -> range of values it can take; no exact value is released
        self.audiences = audiences or {}  # P34: relay -> the verified recipient it serves
        self.reuse = ()  # P09: (recipient, purpose, source, transform, parameter) a retained finding may answer
        self.clock = clock
        self.verify = verify
        # Host check at release, such as the source's restrictions and whether the two may communicate.
        self.release = release
        self.events = []
        if self._native is not None:
            return
        self._evidence = {}    # reference -> (source, value, observed_at, reader), recorded by the host only
        self._decisions = {}
        self._latest = {}      # (proposer, recipient, purpose, evidence) -> its one decision
        self._known = {}       # (audience, source) -> (low, high) delivered so far, None where unbounded
        self._retained = {}    # P09: source -> (newest observation, {(evidence, transform, parameter, output)})

    def __setattr__(self, name, value):
        # Rust has its own limits and transformations. One set on a Rust gate would decide nothing (PFL-226).
        if name in _RUST[Declassifier] and vars(self).get("_compiled") is not None:
            raise AttributeError(f"Rust decides {name}, so it cannot be set")
        super().__setattr__(name, value)

    __reduce_ex__ = _uncopied

    @property
    def _native(self):
        """The compiled gate of the Rust engine, for one call, and None with the Python engine. A limit or a rule that
        is no longer Rust's own stops here, as it stops the construction."""
        if self._compiled is not None:
            _only_rust(self, "declassifier", Declassifier, Declassifier)
        return self._compiled

    @_native.setter
    def _native(self, compiled):
        self._compiled = compiled

    def _log(self):
        """What writes the compiled gate's records to the current `events`. It must not keep this gate alive."""
        gate = ref(self)

        def write(event):
            try:
                gate().events.append(event)
            except Exception:
                logging.getLogger(__name__).error("Audit record not written: phase=%s reason=%s",
                                                  event["phase"], event["reason"])
                raise
        return write

    def _adopt(self, name, checked, entries):
        """Take a checked policy. The compiled gate takes it first, so if it refuses, neither changes."""
        if self._native is None:
            setattr(self, "_" + name, checked)
            return
        # Refused here while the log, the clock or the release check runs, or it would wait for its own caller.
        self._native.forget("")
        with self._lock:
            getattr(self._native, name)(entries)
            setattr(self, "_" + name, checked)

    def _rust(self, phase, worker, *asked, call=None):
        """The compiled gate's answer to one call, at its own one reading of the clock. It has already recorded a
        denial."""
        try:
            return getattr(self._native, call or phase)(worker, *asked)
        except PermissionError:
            raise
        except Exception:  # Never decide in Python instead, or show a native error.
            with suppress(Exception):
                self._log()(self._event(None, worker, phase, "authority_unavailable", self._now()))
            raise PermissionError("Access denied") from None

    @property
    def reuse(self):
        return self._reuse

    @reuse.setter
    def reuse(self, entries):
        checked = frozenset(entries)
        if not all(type(entry) is tuple and len(entry) == 5
                   and all(type(value) is str and IDENTIFIER.fullmatch(value) for value in entry[:3])
                   and entry[3] in self.TRANSFORMS and type(entry[4]) is int for entry in checked):
            raise ValueError("Invalid reuse policy")
        self._adopt("reuse", checked, checked)

    @property
    def protected(self):
        return self._protected

    @protected.setter
    def protected(self, ranges):
        """source -> (lowest, highest) value it can take, None where unbounded. Any recipient may know the range."""
        def bound(end):
            return end is None or type(end) is int
        if not isinstance(ranges, dict) or not all(
                type(source) is str and IDENTIFIER.fullmatch(source) and type(span) is tuple and len(span) == 2
                and all(bound(end) for end in span) and (None in span or span[0] < span[1])
                for source, span in ranges.items()):
            raise ValueError("Invalid protected sources")
        checked = dict(ranges)
        self._adopt("protected", MappingProxyType(checked), checked)

    @property
    def audiences(self):
        return self._audiences

    @audiences.setter
    def audiences(self, mapping):
        # A relay serves a recipient that is not itself a relay: no chains, no cycles, no self-service.
        if not isinstance(mapping, dict) or not all(
                type(name) is str and IDENTIFIER.fullmatch(name) for name in mapping
        ) or not all(type(served) is str and IDENTIFIER.fullmatch(served) and served not in mapping
                     for served in mapping.values()):
            raise ValueError("Invalid audiences")
        checked = dict(mapping)
        self._adopt("audiences", MappingProxyType(checked), checked)

    def _audience(self, recipient):
        return self._audiences.get(recipient, recipient)

    @staticmethod
    def _intersect(first, second):
        return (max((end for end in (first[0], second[0]) if end is not None), default=None),
                min((end for end in (first[1], second[1]) if end is not None), default=None))

    @staticmethod
    def _answer_range(transform, parameter, output):
        """The values an answer leaves possible."""
        if transform != "at-least":
            return (0, 0)  # A meaning the limit cannot judge reads as pinning, so the limit fails closed.
        return (parameter, None) if output else (None, parameter - 1)

    def _learn(self, audience, source, transform, parameter, output):
        # One range per audience and source, kept for every source in case it is protected later.
        key = (audience, source)
        self._known[key] = self._intersect(self._known.get(key, (None, None)),
                                           self._answer_range(transform, parameter, output))

    def _pins(self, audience, source, now, transform, parameter, skip=None):
        """P33, P34: could either answer, with what the audience has or may still receive, pin or contradict the value?

        Judged on the question alone, so whether the host answers never depends on the value."""
        span = self._intersect(self._known.get((audience, source), (None, None)), self._protected[source])
        for reference, decision in self._decisions.items():
            if decision.state == "approved" and now >= decision.deadline:
                decision.state = "expired"  # Final, so a clock that steps back cannot revive it.
            if (reference != skip and decision.state == "approved" and decision.source == source
                    and self._audience(decision.recipient) == audience):
                span = self._intersect(span, self._answer_range(decision.transform, decision.parameter,
                                                                decision.output))
        return any(low is not None and high is not None and low >= high for low, high in (
            self._intersect(span, self._answer_range(transform, parameter, output)) for output in (True, False)))

    @property
    def policy(self):
        return frozenset(key + (parameter,) for key, parameter in self._policy.items())

    @policy.setter
    def policy(self, entries):
        checked = {}
        for entry in entries:
            if (type(entry) is not tuple or len(entry) != 6
                    or not all(type(value) is str and IDENTIFIER.fullmatch(value) for value in entry[:4])
                    or entry[4] not in self.TRANSFORMS or type(entry[5]) is not int or entry[0] == entry[1]
                    or checked.setdefault(entry[:5], entry[5]) != entry[5]):
                raise ValueError("Invalid declassification policy")
        self._adopt("policy", checked, [key + (parameter,) for key, parameter in checked.items()])

    def _now(self):
        return _reading(self.clock)  # Any clock fault refuses, however it fails.

    def record(self, source, value, reader, *, task=None):
        """The host records a confidential value that this worker read. Agents never supply evidence."""
        native = self._native is not None
        if task is not None and not native:
            raise ValueError("Tasks require the Rust engine")
        now = None if native else self._now()  # Rust reads the clock itself, and refuses without a reading.
        if (not all(type(name) is str and IDENTIFIER.fullmatch(name) for name in (source, reader))
                or type(value) is not int or not native and now is None):
            raise ValueError("Invalid evidence")
        if native:
            return self._native.record(source, value, reader, task)
        reference = secrets.token_hex(12)
        with self._lock:
            self._evidence[reference] = (source, value, now, reader)
        return reference

    def forget(self, reference):
        if self._native is not None:
            return self._native.forget(reference)
        with self._lock:
            self._evidence.pop(reference, None)
            # Findings resting on withdrawn evidence go too, so recall cannot answer from them.
            for source, (observed, findings) in list(self._retained.items()):
                kept = {finding for finding in findings if finding[0] != reference}
                if kept:
                    self._retained[source] = (observed, kept)
                else:
                    del self._retained[source]

    @staticmethod
    def _event(decision, actor, phase, reason, now, **terms):
        # The decision and its terms, never the output or the confidential value.
        return {"time": now, "decision": decision, "principal": actor, "phase": phase,
                "verdict": "allow" if reason == "approved" else "deny", "reason": reason, **terms}

    def _record(self, decision, actor, phase, reason, now, **terms):
        self.events.append(self._event(decision, actor, phase, reason, now, **terms))

    def _refuse(self, worker, phase):
        """Turn a call away before any rule: its channel proved no worker, or its message has the wrong shape."""
        if self._native is not None:
            self._rust(phase, worker, phase, call="refuse")
        else:
            self._record(None, worker, phase, "unverified" if worker is None else "malformed_request", self._now())
        raise PermissionError("Access denied")

    def _admit(self, channel, message, keys, phase):
        try:
            worker = self.verify(channel)
        except Exception:
            worker = None
        if worker is None:
            self._refuse(None, phase)
        references = keys & {"evidence", "decision"}
        if (not _texts(message, keys)
                or not all(self.REFERENCE.fullmatch(message[key]) for key in references)
                or len(message.get("output", "")) > self.OUTPUT_LIMIT):
            self._refuse(worker, phase)
        return worker

    def propose(self, channel, message):
        """Approve the proposal only if policy allows it and the output is exactly what the host computes."""
        worker = self._admit(channel, message, {"evidence", "transform", "recipient", "purpose", "output"}, "propose")
        if self._native is not None:
            return {"decision": self._rust("propose", worker, *(message[key] for key in (
                "evidence", "transform", "recipient", "purpose", "output")))}
        with self._lock:
            now = self._now()
            question = (worker, message["recipient"], message["purpose"])
            evidence = self._evidence.get(message["evidence"])
            latest = self._decisions.get(self._latest.get(question + (message["evidence"],)))
            key = evidence and question + (evidence[0], message["transform"])
            if now is None:
                reason = "invalid_time"
            elif not any(entry[:3] == question and entry[4] == message["transform"] for entry in self._policy):
                reason = "not_permitted"  # Checked first, so others learn nothing about the evidence.
            elif evidence is None or evidence[3] != worker:
                reason = "unknown_evidence"  # Only the worker that read the value may propose from it.
            elif key not in self._policy:
                reason = "not_permitted"  # Policy names the source, so other evidence never fits.
            elif now - evidence[2] > self.MAX_AGE:
                reason = "stale_evidence"
            elif latest and latest.state == "approved" and now < latest.deadline:
                reason = "already_decided"  # One live answer per question and evidence.
            else:
                output = self.TRANSFORMS[key[4]](evidence[1], self._policy[key])
                # Exact text only: a label, an added count or another encoding never passes.
                reason = "approved" if message["output"] == json.dumps(output) else "output_mismatch"
                if (reason == "approved" and key[3] in self._protected
                        and self._pins(self._audience(key[1]), key[3], now, key[4], self._policy[key])):
                    reason = "inference_limit"  # Combined with other answers, an answer could reveal the value.
            if reason != "approved":
                self._record(None, worker, "propose", reason, now)
                raise PermissionError("Access denied")
            reference = secrets.token_hex(12)
            if latest:
                del self._decisions[self._latest[question + (message["evidence"],)]]
            self._decisions[reference] = Disclosure(*key[:4], key[4], self._policy[key], message["evidence"],
                                                    output, now + self.LIFETIME)
            self._latest[question + (message["evidence"],)] = reference
            self._record(reference, worker, "propose", reason, now, recipient=key[1], purpose=key[2], source=key[3])
        return {"decision": reference}

    def _releasable(self, decision):
        try:
            return self.release is None or self.release(decision) is True
        except Exception:
            return False

    def collect(self, channel, message):
        """The bound recipient receives the approved output once, after every check passes again."""
        worker = self._admit(channel, message, {"decision"}, "collect")
        reference = message["decision"]
        if self._native is not None:
            return self._delivery(*self._rust("collect", worker, reference,
                                              lambda *terms: self._releasable(Disclosure(*terms))))
        with self._lock:
            now = self._now()
            decision = self._decisions.get(reference)
            evidence = decision and self._evidence.get(decision.evidence)
            if decision is None or worker != decision.recipient:
                # Another worker can neither learn about nor spoil someone else's decision.
                reason = "unknown_decision" if decision is None else "not_recipient"
            elif decision.state != "approved":
                reason = {"collected": "already_collected", "expired": "expired"}.get(decision.state, "withheld")
            elif now is None:
                reason = "invalid_time"
            elif now >= decision.deadline:
                reason = "expired"
            elif self._policy.get((decision.proposer, decision.recipient, decision.purpose, decision.source,
                                   decision.transform)) != decision.parameter:
                reason = "not_permitted"
            elif evidence is None:
                reason = "unknown_evidence"
            elif now - evidence[2] > self.MAX_AGE:
                reason = "stale_evidence"
            elif decision.source in self._protected and self._pins(
                    self._audience(worker), decision.source, now, decision.transform, decision.parameter, reference):
                reason = "inference_limit"  # Rechecked with current policy and everything delivered since.
            elif not self._releasable(decision) or not (
                    # The callback runs under this lock and could change what it was asked to release.
                    decision.state == "approved" and self._evidence.get(decision.evidence) is evidence
                    and self._policy.get((decision.proposer, decision.recipient, decision.purpose, decision.source,
                                          decision.transform)) == decision.parameter):
                reason = "release_refused"
            else:
                reason = "approved"
            if decision is not None and worker == decision.recipient and decision.state == "approved":
                # A failed release check withholds the decision for good. A new proposal is needed.
                decision.state = {"approved": "collected", "expired": "expired"}.get(reason, "withheld")
            self._record(reference if decision else None, worker, "collect", reason, now)
            if reason != "approved":
                raise PermissionError("Access denied")
            # Counted against the audience at delivery, so a later relay mapping cannot reset it.
            self._learn(self._audience(worker), decision.source, decision.transform, decision.parameter,
                        decision.output)
            # The organization keeps the finding, independently of any worker's memory. Only the newest
            # observation of a source answers later, so an older one cannot outvote a change.
            observed, findings = self._retained.get(decision.source, (evidence[2], set()))
            if evidence[2] > observed:
                observed, findings = evidence[2], set()
            if evidence[2] == observed:
                findings.add((decision.evidence, decision.transform, decision.parameter, decision.output))
                self._retained[decision.source] = (observed, findings)
            return self._delivery(decision.output, decision.evidence, decision.source, evidence[2],
                                  decision.transform, decision.proposer, decision.purpose)

    @staticmethod
    def _delivery(output, evidence, source, observed, transform, proposer, purpose):
        # A digest ties the answer to its evidence without handing out a usable reference.
        return {"output": output, "provenance": {
            "evidence": hashlib.sha256(evidence.encode()).hexdigest(), "source": source, "observed_at": observed,
            "transform": transform, "proposer": proposer, "purpose": purpose}}

    def recall(self, channel, message):
        """P09: answer from a retained finding, after checking current permission, purpose, fit and freshness."""
        worker = self._admit(channel, message, {"source", "transform", "threshold", "purpose"}, "recall")
        if (not all(IDENTIFIER.fullmatch(message[key]) for key in ("source", "purpose"))
                or not re.fullmatch(r"[0-9]{1,9}", message["threshold"])):
            self._refuse(worker, "recall")
        source, transform, purpose = message["source"], message["transform"], message["purpose"]
        threshold = int(message["threshold"])
        if self._native is not None:
            output, observed = self._rust("recall", worker, source, transform, threshold, purpose)
            return self._finding(output, source, observed, transform)
        with self._lock:
            now = self._now()
            observed = output = None
            if now is None:
                reason = "invalid_time"
            elif (worker, purpose, source, transform, threshold) not in self._reuse:
                reason = "not_permitted"  # Checked first, so others learn nothing about retained findings.
            elif source in self._protected and self._pins(self._audience(worker), source, now, transform, threshold):
                reason = "inference_limit"  # Judged before any finding is read, so it reveals none.
            else:
                observed, findings = self._retained.get(source, (None, ()))
                # At least k establishes at least any lower threshold; not at least k, any higher one.
                answers = {answer for _, name, parameter, answer in findings
                           if name == transform and (parameter >= threshold if answer else parameter <= threshold)}
                if len(answers) != 1:
                    reason = "not_established"  # No finding, or findings from one moment that disagree.
                elif now - observed > self.MAX_AGE:
                    reason = "stale_evidence"
                else:
                    reason, output = "approved", answers.pop()
            self._record(None, worker, "recall", reason, now,
                         **({"purpose": purpose, "source": source} if reason == "approved" else {}))
            if reason != "approved":
                raise PermissionError("Access denied")
            self._learn(self._audience(worker), source, transform, threshold, output)
        return self._finding(output, source, observed, transform)

    @staticmethod
    def _finding(output, source, observed, transform):
        return {"output": output, "provenance": {"source": source, "observed_at": observed, "transform": transform}}


# What Rust has its own copy of, with the value that this module shipped, by the class whose Python engine reads it.
# It is kept here and not on a class or an object, where a replaced table would turn `_only_rust` off.
_RUST = MappingProxyType({owner: MappingProxyType({name: getattr(owner, name) for name in names}) for owner, names in (
    (Authority, ("QUESTION_LIMIT", "ESCALATION_LIMIT")), (Conversations, ("LIMIT", "REFERENCE")),
    (Declassifier, ("LIFETIME", "MAX_AGE", "TRANSFORMS")))})
