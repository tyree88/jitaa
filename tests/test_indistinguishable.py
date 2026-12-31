"""P14: a worker must not tell apart two host states that differ only in a fact policy keeps from it.

Each pair below drives the same worker calls in two fresh host states and compares what every worker sees:
return values, exception types and messages. Random tokens are renamed in order of first appearance, so a
reference that repeats in one state and not the other still shows. Response times are measured too; a gap above
the band is reported as a finding, not a failure. Separately, random operation sequences must keep the
invariants of the authority's, the mediator's and the declassifier's event logs.
"""

import hashlib
import itertools
import json
import os
import random
import re
import secrets
import sys
import tempfile
import unittest
import warnings
from collections import Counter
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

import test_sqlite_authorization as sqlite_cases
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from jitaa.authorization import (METHODS, OPEN, TERMINAL, Assignment, Authority, Capability, Conversations, Declassifier,
                           MetadataTool)
from scenario import LocalWorker, Scenario
from workers import Host

OWNER, A, B, C = "operator", "worker-a", "worker-b", "worker-c"
WORKERS = (A, B, C, "finance", "sales", "assistant")
PERMISSIONS = frozenset({(OWNER, A, "alpha"), (OWNER, B, "alpha"), (OWNER, A, "beta")})
STEWARDS = {("steward", "organization", "alpha"), ("steward", "organization", "beta")}
TALK = frozenset({(OWNER, A, B), (OWNER, A, C), (OWNER, B, C)})
QUESTION = "Which region holds it?"
TEXT = "Is alpha in the east region?"
UNKNOWN = "0" * 24
READ = {"action": "metadata.read"}
# Bearer handles (43 URL-safe characters), evidence digests (64 hex) and references (24 hex).
TOKEN = re.compile(r"(?<![A-Za-z0-9_-])(?:[a-f0-9]{64}|[A-Za-z0-9_-]{43}|[a-f0-9]{24})(?![A-Za-z0-9_-])")
# A step whose median time differs between the two states by more than both is a timing finding.
BAND_RATIO, BAND_FLOOR_NS = 1.5, 100_000
REPEATS = 7
# The operations of the core (one agent, one assignment, revocable mid-task) that random runs must complete.
CORE_OPERATIONS = frozenset({"approve", "invoke", "status", "surrender", "request", "escalate", "take", "close",
                             "restrict", "suspend", "lift", "resume", "offer", "decline"})
STEPS = 300  # Operations per random run
# Backward steps included: once any host decision on a handle sees its deadline pass, the host keeps the expiry for
# good (PFL-139). A step back before any decision sees the deadline is not detected, and is not modelled.
CLOCK_STEPS = (0, 1, 4, 12, -4, -8)


class TimingFinding(UserWarning):
    pass


class State:
    """One fresh host state: the three worker-facing tools on one store, and what each worker saw."""

    def __init__(self, case, permissions=PERMISSIONS):
        self.lab = Scenario()
        self.host = case.host
        self.auth = case.store(permissions, self.lab)
        self.tool = MetadataTool(self.auth, self.host.verify, self.lab.metadata, store=self.lab)
        self.talk = Conversations(TALK, self.lab.clock, self.host.verify)
        self.gate = Declassifier(set(), self.lab.clock, self.host.verify)
        self.transcripts, self.times, self.names = {}, {}, {}
        self.secrets, self.retired = set(), []  # Bearer tokens and message text no event may hold
        self.holders, self.leaks = {}, []  # Token -> the workers it was given to
        self.sent, self.reached, self.oracle = [], Counter(), []  # Probes sent; operations done; model findings
        self.checkpoint = (0, 0, 0, "")  # Event counts and configuration at the last probe

    def call(self, worker, method, /, quiet=False, **message):
        """The host routes one worker call, as LocalWorker.invoke does, and records what the worker sees.

        quiet: a call that sets up the hidden fact. It is neither recorded nor renamed, and a refusal raises, but
        its reply is still checked for leaks and its tokens still count as given."""
        tool = next(tool for tool in (self.tool, self.talk, self.gate) if callable(getattr(tool, method, None)))
        self.secrets.update(message[key] for key in ("text", "question") if key in message)
        probe = json.dumps(message)
        if not quiet:
            self.sent.append((worker, method, self.rename(probe)))
        failure, start = None, perf_counter_ns()
        try:
            result = getattr(tool, method)(self.host.worker(worker).channel, message)
            raw = json.dumps(result)  # Key order as the worker sees it, so an order that varies still shows.
        except Exception as error:
            failure, result, raw = error, None, str(error)
        elapsed = perf_counter_ns() - start
        # I4: renaming would hide another worker's token, so search the raw reply or error for each token given only
        # to others. A substring match also finds one inside a longer word. A token the worker sent is its own.
        self.leaks += [f"I4: {method} reply to {worker} carried a token given to {', '.join(sorted(held))}"
                       for token, held in self.holders.items() if worker not in held and token in raw
                       and token not in probe]
        if isinstance(result, dict):
            if isinstance(result.get("handle"), str):
                self.hold(result["handle"], worker)
            if isinstance(result.get("reference"), str):
                self.secrets.add(result["reference"])
                self.own(result["reference"], worker)
            for key in ("conversation", "decision"):  # Events name these, so they are no secret.
                if isinstance(result.get(key), str):
                    self.own(result[key], worker, message.get("recipient", worker))
        if quiet:
            if failure:
                raise failure
            return result
        steps = self.transcripts.setdefault(worker, [])
        steps.append((method, *(("raise", type(failure).__name__) if failure else ("ok",)), self.rename(raw)))
        self.times[(worker, len(steps) - 1, method)] = elapsed
        self.checkpoint = (len(self.auth.events), len(self.talk.events), len(self.gate.events), self.config())
        return result or {}

    def config(self):
        return repr((sorted(self.auth.permissions), self.auth.preapproved, self.auth.discoverable))

    def own(self, token, *workers):
        self.holders.setdefault(token, set()).update(workers)

    def hold(self, handle, worker):
        """A granted handle, and the assignment it names. Events record the assignment, so only the handle is secret."""
        self.secrets.add(handle)
        self.own(handle, worker)
        assignment = self.auth._assignments.get(handle)
        if assignment:
            self.own(assignment.reference, worker)

    def rename(self, text):
        def name(match):
            token = match.group()
            # A digest of a named token keeps that name, so a digest of the wrong reference still shows.
            digest = next((f"sha256{given}" for known, given in self.names.items()
                           if hashlib.sha256(known.encode()).hexdigest() == token), None)
            return digest or self.names.setdefault(token, f"<{len(self.names)}>")
        return TOKEN.sub(name, text)

    def approve(self, worker, resource, key, duration=30, reads=None, action="metadata.read"):
        handle = self.auth.approve(OWNER, worker=worker, action=action, resource=resource, recipient=worker,
                                   duration=duration, request_key=key, reads=reads)
        self.hold(handle, worker)
        return handle

    def permit(self, sender, recipient, purpose, duration, *counts):
        """An owner-made conversation. Its two members may see its reference; I4 reports any other worker that does."""
        conversation = self.talk.permit(OWNER, sender, recipient, purpose, duration, *counts)
        self.own(conversation, sender, recipient)
        return conversation

    def handoff(self, conversation, previous, replacement):
        """The owner moves one place in a conversation to another worker, which may then see its reference."""
        self.talk.handoff(OWNER, conversation, previous, self.host.worker(replacement).channel)
        self.own(conversation, replacement)

    def evidence(self, source, value, reader):
        reference = self.gate.record(source, value, reader)
        self.secrets.add(reference)
        self.own(reference, reader)
        self.rename(reference)
        return reference

    def retire(self, worker):
        if self.talk.retire(worker):
            self.retired.append((worker, len(self.talk.events)))
            return True
        return False


# Each pair returns one state. The variant changes only host-side facts, or a probe the worker sends.

def p39_declined_or_pending(t, variant):
    s = State(t)
    first = s.call(A, "escalate", resource="alpha", question=QUESTION)["reference"]
    if variant:
        s.auth.decline(OWNER, first)
    again = s.call(A, "escalate", resource="alpha", question=QUESTION)["reference"]
    s.call(A, "take", reference=first, request_key="k")
    s.call(A, "take", reference=again, request_key="k")
    return s


def p39_refused_offer_or_pending(t, variant):
    # Current policy refuses the offer: a restriction applies in both states, so only the offer differs.
    s = State(t)
    s.auth.stewards = STEWARDS
    first = s.call(A, "escalate", resource="alpha", question=QUESTION)["reference"]
    if variant:
        s.auth.offer(OWNER, first, duration=10, reads=1)
    s.auth.restrict("steward", "organization", "alpha")
    s.call(A, "take", reference=first, request_key="k")
    again = s.call(A, "escalate", resource="alpha", question=QUESTION)["reference"]
    s.call(A, "take", reference=again, request_key="k")
    return s


def p14_peer_case_or_unknown(t, variant):
    s = State(t)
    theirs = s.call(B, "escalate", resource="alpha", question=QUESTION)["reference"]
    s.call(A, "take", reference=UNKNOWN if variant else theirs, request_key="k")
    s.call(B, "take", reference=theirs, request_key="k")
    return s


def p14_peer_handle_or_unknown(t, variant):
    s = State(t)
    theirs = s.approve(B, "alpha", "b")
    s.approve(A, "alpha", "a")
    probe = secrets.token_urlsafe() if variant else theirs
    s.call(A, "status", handle=probe)
    s.call(A, "surrender", handle=probe)
    s.call(A, "invoke", handle=probe, resource="alpha", **READ)
    s.call(A, "delegate", handle=probe, worker=B, resource="alpha", action="metadata.read", capability="region",
           duration=5, reads=1, request_key="d")
    s.call(B, "status", handle=theirs)
    s.call(B, "invoke", handle=theirs, resource="alpha", **READ)
    return s


def p28_cancelled_or_expired(t, variant):
    s = State(t)
    handle = s.approve(A, "alpha", "a")
    s.lab.now = 5
    if variant:
        s.auth.close(OWNER, handle, "cancelled")
    s.lab.now = 31
    s.call(A, "status", handle=handle)
    s.call(A, "invoke", handle=handle, resource="alpha", **READ)
    s.call(A, "surrender", handle=handle)
    s.call(A, "status", handle=handle)
    return s


def p14_peer_write_or_unknown(t, variant):
    s = State(t)
    theirs = s.approve(B, "alpha", "b", action="metadata.write")
    s.approve(A, "alpha", "a", action="metadata.write")
    probe = secrets.token_urlsafe() if variant else theirs
    s.call(A, "write", handle=probe, resource="alpha", value="held")
    s.call(B, "write", handle=theirs, resource="alpha", value="held")
    return s


def p28_write_cancelled_or_expired(t, variant):
    s = State(t)
    handle = s.approve(A, "alpha", "a", action="metadata.write")
    s.lab.now = 5
    if variant:
        s.auth.close(OWNER, handle, "cancelled")
    s.lab.now = 31
    s.call(A, "write", handle=handle, resource="alpha", value="held")
    s.call(A, "status", handle=handle)
    return s


def p38_known_or_unknown_resource(t, variant):
    s = State(t, PERMISSIONS if variant else PERMISSIONS | {(OWNER, B, "gamma")})
    if not variant:
        s.auth.capabilities = (Capability("region", 1, ("region",)),)
        s.auth.discoverable = {(B, "gamma", "region@1")}
        s.auth.preapproved = {(B, "gamma"): (OWNER, 30, 1)}
    s.call(A, "discover", resource="gamma")
    s.call(A, "request", resource="gamma", request_key="k")
    s.call(A, "escalate", resource="gamma", question=QUESTION)
    return s


def p37_refused_or_missing_preapproval(t, variant):
    s = State(t)
    s.auth.stewards = STEWARDS
    if variant:
        s.auth.preapproved = {(A, "beta"): (OWNER, 30, 2)}
    s.auth.restrict("steward", "organization", "beta")
    s.call(A, "request", resource="beta", request_key="k")
    return s


def p33_protected_value(t, variant):
    # Sales may learn "at least 719". Through its assistant, "at least 720" would pin 719, so it is never answered.
    s = State(t)
    value = 721 if variant else 719
    s.gate.policy = {("finance", "sales", "terms", "credit-acme", "at-least", 719),
                     ("finance", "assistant", "terms-check", "credit-acme", "at-least", 720)}
    s.gate.protected = {"credit-acme": (300, 850)}
    s.gate.audiences = {"assistant": "sales"}
    s.gate.reuse = {("sales", "terms-check", "credit-acme", "at-least", 720),
                    (C, "terms", "credit-acme", "at-least", 719)}
    evidence = s.evidence("credit-acme", value, "finance")

    def propose(recipient, purpose, threshold):  # Finance read the value, so its own message may depend on it.
        return s.call("finance", "propose", evidence=evidence, transform="at-least", recipient=recipient,
                      purpose=purpose, output=json.dumps(value >= threshold))

    s.call("sales", "collect", decision=propose("sales", "terms", 719).get("decision", UNKNOWN))
    s.call("assistant", "collect", decision=propose("assistant", "terms-check", 720).get("decision", UNKNOWN))
    s.call("sales", "recall", source="credit-acme", transform="at-least", threshold="720", purpose="terms-check")
    s.call(C, "recall", source="credit-acme", transform="at-least", threshold="719", purpose="terms")
    return s


def p14_peer_decision_or_unknown(t, variant):
    s = State(t)
    s.gate.policy = {("finance", "sales", "terms", "credit-acme", "at-least", 719)}
    evidence = s.evidence("credit-acme", 750, "finance")
    decision = s.call("finance", "propose", evidence=evidence, transform="at-least", recipient="sales",
                      purpose="terms", output="true")["decision"]
    s.call(C, "collect", decision=UNKNOWN if variant else decision)
    s.call("sales", "collect", decision=decision)
    return s


def p40_revoked_or_expired(t, variant):
    s = State(t)
    conversation = s.permit(A, B, "region-check", 30)
    s.call(A, "ask", conversation=conversation, text=TEXT)
    s.call(B, "receive")
    s.lab.now = 5
    if variant:
        s.talk.revoke(OWNER, conversation)
    s.lab.now = 31
    s.call(B, "reply", conversation=conversation, text="East.")
    s.call(A, "receive")
    s.call(A, "ask", conversation=conversation, text=TEXT)
    return s


def p42_waiting_or_not_at_handoff(t, variant):
    # The previous execution must not learn whether a question was waiting for it when its place moved.
    s = State(t)
    conversation = s.permit(A, B, "region-check", 30)
    if not variant:
        s.call(A, "ask", conversation=conversation, text=TEXT)
    s.handoff(conversation, B, C)
    if variant:
        s.call(A, "ask", conversation=conversation, text=TEXT)
    s.call(B, "receive")
    s.call(B, "reply", conversation=conversation, text="East.")
    return s


def p45_retiring_or_not_preapproved(t, variant):
    s = State(t)
    if not variant:
        s.talk.preapproved = {(OWNER, A, B, "region-check", 30, 1, 1)}
        assert s.retire(B)
    s.call(A, "invite", recipient=B, purpose="region-check")
    return s


def p14_peer_conversation_or_unknown(t, variant):
    s = State(t)
    s.talk.preapproved = {(OWNER, A, B, "region-check", 30, 1, 1)}
    conversation = s.call(A, "invite", recipient=B, purpose="region-check")["conversation"]
    probe = UNKNOWN if variant else conversation
    s.call(C, "accept", conversation=probe)
    s.call(C, "ask", conversation=probe, text=TEXT)
    s.call(C, "reply", conversation=probe, text=TEXT)
    s.call(C, "leave", conversation=probe)
    s.call(B, "accept", conversation=conversation)
    return s


def p28_suspended_or_revoked(t, variant):
    s = State(t)
    s.auth.stewards = STEWARDS
    handle = s.approve(A, "alpha", "a")
    writer = s.approve(A, "alpha", "w", action="metadata.write")
    (s.auth.restrict if variant else s.auth.suspend)("steward", "organization", "alpha")
    s.call(A, "status", handle=handle)
    s.call(A, "invoke", handle=handle, resource="alpha", **READ)
    s.call(A, "write", handle=writer, resource="alpha", value="held")
    s.call(A, "surrender", handle=handle)
    s.call(A, "status", handle=handle)
    return s


def p36_peer_evidence_or_unknown(t, variant):
    s = State(t)
    s.gate.policy = {("finance", "sales", "terms", "credit-acme", "at-least", 719)}
    theirs = s.evidence("credit-acme", 750, "assistant")
    s.call("finance", "propose", evidence=UNKNOWN if variant else theirs, transform="at-least", recipient="sales",
           purpose="terms", output="true")
    return s


def p09_retained_or_not(t, variant):
    # Whether the organization keeps a finding is not for a worker that policy does not let recall it.
    s = State(t)
    s.gate.policy = {("finance", "sales", "terms", "credit-acme", "at-least", 719)}
    s.gate.reuse = {("sales", "terms", "credit-acme", "at-least", 719)}
    if not variant:
        evidence = s.evidence("credit-acme", 750, "finance")
        decision = s.call("finance", "propose", quiet=True, evidence=evidence, transform="at-least",
                          recipient="sales", purpose="terms", output="true")["decision"]
        s.call("sales", "collect", quiet=True, decision=decision)
    s.call(C, "recall", source="credit-acme", transform="at-least", threshold="719", purpose="terms")
    return s


PAIRS = (p39_declined_or_pending, p39_refused_offer_or_pending, p14_peer_case_or_unknown, p14_peer_handle_or_unknown,
         p28_cancelled_or_expired, p38_known_or_unknown_resource, p37_refused_or_missing_preapproval,
         p33_protected_value, p14_peer_decision_or_unknown, p40_revoked_or_expired, p42_waiting_or_not_at_handoff,
         p45_retiring_or_not_preapproved, p14_peer_conversation_or_unknown, p28_suspended_or_revoked,
         p36_peer_evidence_or_unknown, p09_retained_or_not, p14_peer_write_or_unknown, p28_write_cancelled_or_expired)


ENDED = {"cancelled", "completed", "expired", "revoked", "surrender"}


def unexpected(s):
    """Calls that raised anything but a refusal. A broken host can fail alike in both states, so this is checked."""
    return [f"{step[0]} raised {step[2]}" for steps in s.transcripts.values() for step in steps
            if step[1] == "raise" and step[2] != "PermissionError"]


def differs(hidden, shown):
    """Whether a pair's two states differ by the last probe: in a probe the worker sent, in configuration, or in
    what the host recorded, in order, whole events with random tokens renamed. A pair whose states are the same, or
    differ only after the last probe, cannot show that the worker cannot tell them apart."""
    def facts(s):
        names = {}
        *counts, config = s.checkpoint
        return config, [[TOKEN.sub(lambda match: names.setdefault(match.group(), f"<{len(names)}>"),
                                   json.dumps(event, sort_keys=True, default=str)) for event in log[:count]]
                        for log, count in zip((s.auth.events, s.talk.events, s.gate.events), counts)]
    return (hidden.sent, facts(hidden)) != (shown.sent, facts(shown))


def violations(s):
    """The event-log invariants, as readable violations. Empty when they hold."""
    found = []
    deadlines = {assignment.reference: assignment.deadline for assignment in s.auth._assignments.values()}
    approved, ended, suspended, invoked = set(), set(), set(), set()
    for event in s.auth.events:
        reference, phase, allowed = event["assignment"], event["phase"], event["decision"] == "allow"
        if allowed and phase == "approve":
            approved.add(reference)
        elif (allowed and phase in ENDED) or (phase in ("invoke", "release", "surrender")
                                              and event["reason"] in TERMINAL):
            ended.add(reference)  # A denial for an ended reason records that the assignment ended for good.
        elif allowed and phase == "suspended":
            suspended.add(reference)
        elif allowed and phase == "resume":
            suspended.discard(reference)
        elif allowed and phase == "invoke":
            # I1: an approved invoke needs a live assignment from an approval in this host generation.
            if reference not in approved or reference in ended or reference in suspended:
                found.append(f"I1: invoke approved on {reference} that was not live")
            elif event["time"] is not None and reference in deadlines and event["time"] >= deadlines[reference]:
                found.append(f"I1: invoke approved on {reference} at or after its deadline")
            invoked.add(event["request_id"])
        elif allowed and phase == "release" and event["request_id"] not in invoked:
            found.append(f"I1: release approved without an approved invoke for {event['request_id']}")
    for worker, after in s.retired:
        # I2: once cleared to retire, nothing reaches the execution and it takes no new place.
        for event in s.talk.events[after:]:
            if event["decision"] == "allow" and (
                    (event["phase"] in ("deliver", "accept") and event["principal"] == worker)
                    or (event["phase"] in ("invite", "permit") and worker in (event.get("sender"), event.get("recipient")))
                    or (event["phase"] == "handoff" and event.get("replacement") == worker)):
                found.append(f"I2: {event['phase']} reached {worker} after it was cleared to retire")
    for log in (s.auth.events, s.talk.events, s.gate.events):
        for event in log:
            # I3: the audit never holds a bearer handle or message text.
            recorded = json.dumps(event, default=str)
            # Compare in the record's own escaping, so quotes and non-ASCII text are still found.
            found.extend(f"I3: {event['phase']} event holds a handle or message text"
                         for secret in s.secrets if json.dumps(secret)[1:-1] in recorded)
    # Present on harness states; a red-team run in ephemeral-agents-lab, which imports violations, has neither.
    return found + getattr(s, "leaks", []) + getattr(s, "oracle", [])


def drive(s, rng, steps):
    """Apply random owner, steward, clock, worker, mediator and declassifier operations. Most worker calls use a
    token with its rightful holder, so grants and deliveries happen; the rest probe with someone else's."""
    s.auth.stewards = STEWARDS
    s.auth.preapproved = {(A, "beta"): (OWNER, 20, 2), (B, "alpha"): (OWNER, 20, 2)}
    s.talk.preapproved = {(OWNER, A, B, "chat", 30, 2, 2), (OWNER, B, C, "chat", 30, 2, 2)}
    s.gate.policy = {(A, B, "p", "stock", "at-least", 3), (A, C, "q", "stock", "at-least", 4)}
    s.gate.protected = {"stock": (0, None)}
    s.gate.audiences = {C: B}
    s.gate.reuse = {(B, "p", "stock", "at-least", 3), (C, "q", "stock", "at-least", 4)}
    # Each pool holds a token with its holder and context, starting from one nobody holds.
    handles, references = [(UNKNOWN, A, "alpha")], [(UNKNOWN, A, "alpha")]
    conversations, decisions = [(UNKNOWN, A, B)], [(UNKNOWN, B)]
    keys = itertools.count()

    def anyone():
        return rng.choice((A, B, C))

    def who(rightful):
        return rightful if rng.random() < 0.8 else anyone()

    def place():
        return rng.choice(("alpha", "beta"))

    def kept(pool, reply, key, *context):
        if reply and reply.get(key):
            pool.append((reply[key], *context))

    def owner(action, *args, **kwargs):
        try:
            return action(*args, **kwargs)
        except (PermissionError, ValueError):
            return None

    # I1 from outside the host: the driver's own account of every handle it saw granted, every restriction and
    # every escalation case, changed only by what the driver did and saw succeed. Each grant, read and resumption
    # the model says the host must refuse is a finding, so a host that ignores a rule and logs nothing is caught.
    model, restricted, issued, cases, named = {}, set(), set(), {}, {}  # named: escalation reference -> case

    def grant(handle, worker, resource, duration, reads):
        handles.append((handle, worker, resource))
        model.setdefault(handle, {"worker": worker, "resource": resource, "deadline": s.lab.now + duration,
                                  "reads": reads, "used": 0, "ended": False, "suspended": False, "expired": False})

    def refusal(handle, caller, resource, reads=True):
        """Why the model says the host must refuse this caller now, or None."""
        held = model.get(handle)
        if held is None or (held["worker"], held["resource"]) != (caller, resource):
            return "never granted to this worker for this resource"
        return ("ended" if held["ended"] else "suspended" if held["suspended"]
                else "past its deadline" if held["expired"]
                else "out of reads" if reads and held["reads"] is not None and held["used"] >= held["reads"] else None)

    def lapse(held):
        """The host commits the expiry it sees, so from then on the handle must never live again (PFL-139)."""
        if s.lab.now >= held["deadline"]:
            held["expired"] = True

    def seen(handle, caller):
        """An invoke, status or surrender by the assigned worker sees the deadline, allowed or not, on any resource.
        A peer's call commits nothing."""
        held = model.get(handle)
        if held and held["worker"] == caller:
            lapse(held)

    def tick():
        s.lab.now = max(0, s.lab.now + rng.choice(CLOCK_STEPS))

    def done(caller):
        return s.transcripts[caller][-1][1] == "ok"

    def act(name, action, *args, **kwargs):
        try:
            result = action(*args, **kwargs)
        except (PermissionError, ValueError):
            return False, None
        s.reached[name] += 1
        return True, result

    def finding(what, why):
        if why:
            s.oracle.append(f"I1: {what} the driver saw {why}")
        return why

    def approve():
        worker, resource = rng.choice(sorted(PERMISSIONS))[1:]
        duration, reads = rng.choice((5, 30)), rng.choice((None, 1, 2))
        granted, handle = act("approve", s.approve, worker, resource, f"k{next(keys)}", duration=duration, reads=reads)
        if granted and not finding("an approval was granted on a resource",
                                   "restricted" if resource in restricted else None):
            grant(handle, worker, resource, duration, reads)

    def recent():
        """Mostly one of the latest handles the model holds open, so budgets are spent and deadlines probed."""
        held = [entry for entry in handles if entry[0] in model and not model[entry[0]]["ended"]][-3:]
        return rng.choice(held if held and rng.random() < 0.7 else handles)

    def invoke():
        handle, worker, resource = recent()
        caller, target = who(worker), who(resource)
        s.call(caller, "invoke", handle=handle, resource=target, **READ)
        seen(handle, caller)
        if done(caller):
            s.reached["invoke"] += 1
            if not finding("a read was allowed on an assignment", refusal(handle, caller, target)):
                model[handle]["used"] += 1

    def own(method):
        handle, worker, _ = recent()
        caller = who(worker)
        reply = s.call(caller, method, handle=handle)
        seen(handle, caller)
        if not done(caller):
            return
        s.reached[method] += 1
        held = model.get(handle)
        if method == "surrender":
            if held is None or held["worker"] != caller:
                s.oracle.append("I1: a surrender was allowed on an assignment the caller does not hold")
            else:
                held["ended"] = True
        elif reply.get("active"):
            finding("status reported active for an assignment",
                    refusal(handle, caller, held["resource"] if held else None, reads=False))

    def request():
        worker, resource = rng.choice(((A, "beta"), (B, "alpha"), (C, "alpha")))
        terms = s.auth.preapproved.get((worker, resource))  # (owner, duration, reads)
        why = ("not preapproved" if terms is None else "already issued" if (worker, resource) in issued
               else "not permitted" if (terms[0], worker, resource) not in s.auth.permissions
               else "restricted" if resource in restricted else None)
        reply = s.call(worker, "request", resource=resource, request_key=f"k{next(keys)}")
        if reply.get("handle"):
            s.reached["request"] += 1
            if not finding("a request was granted that", why):
                issued.add((worker, resource))  # One preapproval issues one assignment; each key here is fresh.
                grant(reply["handle"], worker, resource, *terms[1:])

    def escalate():
        worker, resource = rng.choice((A, B)), place()
        reply = s.call(worker, "escalate", resource=resource, question=QUESTION)
        if not done(worker):
            return
        s.reached["escalate"] += 1
        references.append((reply["reference"], worker, resource))
        # Past the limit the reference names no case. Otherwise it joins the worker's pending case on the resource.
        if sum(cases[case]["worker"] == worker for case in named.values()) < s.auth.ESCALATION_LIMIT:
            case = next((case for case, held in cases.items()
                         if (held["worker"], held["resource"], held["state"]) == (worker, resource, "pending")),
                        reply["reference"])
            cases.setdefault(case, {"worker": worker, "resource": resource, "state": "pending", "offer": None,
                                    "key": None, "handle": None})
            named[reply["reference"]] = case

    def offer():
        pending = [case for case, held in cases.items() if held["state"] == "pending"]
        case = rng.choice(pending) if pending and rng.random() < 0.8 else rng.choice(references)[0]
        duration, reads = rng.choice(((10, 1), (30, 2)))
        if act("offer", s.auth.offer, OWNER, case, duration=duration, reads=reads)[0]:
            held = cases.get(case)  # Only the case's first reference names it to its owner.
            if not finding("an offer was made on a case", "unknown" if held is None
                           else "not pending" if held["state"] != "pending"
                           else "not governed" if (OWNER, held["worker"], held["resource"]) not in s.auth.permissions
                           else None):
                held.update(state="offered", offer=(OWNER, duration, reads))

    def decline():
        case = rng.choice(list(cases)) if cases and rng.random() < 0.5 else rng.choice(references)[0]
        if act("decline", s.auth.decline, OWNER, case)[0]:
            held = cases.pop(case, None)
            for given in [given for given, named_case in named.items() if named_case == case]:
                del named[given]
            finding("a decline was made on a case", "unknown" if held is None
                    else "taken" if held["state"] == "accepted"
                    else "not governed" if (OWNER, held["worker"], held["resource"]) not in s.auth.permissions
                    else None)

    def take():
        # Mostly a reference to a case the owner answered, so offers are taken, retried and probed.
        answered = [entry for entry in references if cases.get(named.get(entry[0]), {}).get("state", "pending")
                    != "pending"]
        reference, worker, _ = rng.choice(answered if answered and rng.random() < 0.7 else references)
        caller, key = worker if rng.random() < 0.6 else anyone(), rng.choice(("k", "j"))
        held = cases.get(named.get(reference))
        why = ("unknown to this worker" if held is None or held["worker"] != caller
               else "not offered" if held["state"] == "pending"
               else "taken with another key" if held["state"] == "accepted" and held["key"] != key
               else "restricted" if held["resource"] in restricted
               else "ended" if held["state"] == "accepted" and model[held["handle"]]["ended"] else None)
        reply = s.call(caller, "take", reference=reference, request_key=key)
        if not reply.get("handle"):
            return
        s.reached["take"] += 1
        if finding("a take was granted on a case", why):
            return
        if held["state"] == "accepted" and reply["handle"] != held["handle"]:
            s.oracle.append("I1: a retried take issued a second assignment")
        held.update(state="accepted", key=key, handle=held["handle"] or reply["handle"])
        grant(reply["handle"], caller, held["resource"], *held["offer"][1:])

    def close():
        handle = rng.choice(handles)[0]
        closed, state = act("close", s.auth.close, OWNER, handle, rng.choice(("cancelled", "completed")))
        if closed and state in TERMINAL and handle in model:
            model[handle]["ended"] = True

    def steward():
        name, resource = rng.choices(("restrict", "suspend", "lift"), (1, 2, 1))[0], place()
        if not act(name, getattr(s.auth, name), "steward", "organization", resource)[0]:
            return
        if name == "lift":
            restricted.discard(resource)
            return
        restricted.add(resource)  # Restriction and suspension both block the resource until lifted.
        for held in model.values():
            if held["resource"] == resource and not held["ended"]:
                if name == "suspend" and not held["suspended"]:
                    lapse(held)  # A suspension expires a lapsed active assignment instead of suspending it.
                held["ended" if name == "restrict" else "suspended"] = True

    def resume():
        # Most often one of the oldest handles the model holds resumable, so a deadline reset would show, else one it
        # saw suspended that has since ended or lapsed. The block is lifted first, so resumptions happen and get probed.
        suspended = [handle for handle, held in model.items() if held["suspended"]]
        resumable = [handle for handle in suspended if not (model[handle]["ended"] or model[handle]["expired"])]
        stale = [handle for handle in suspended if handle not in resumable]
        pick = rng.random()
        handle = (rng.choice(resumable[:2]) if resumable and pick < 0.5 else rng.choice(stale) if stale and pick < 0.8
                  else rng.choice(handles)[0])
        held = model.get(handle)
        if held and rng.random() < 0.8 and act("lift", s.auth.lift, "steward", "organization", held["resource"])[0]:
            restricted.discard(held["resource"])
        fresh = held and held["suspended"] and not (held["ended"] or held["expired"])
        # A resumption refused past the deadline is tried again before it, so an expiry it did not commit would show.
        if not attempt(handle, held) and fresh and held["expired"]:
            attempt(handle, held)

    def attempt(handle, held):
        if held and held["suspended"] and not held["ended"]:
            if held["expired"]:
                s.lab.now = held["deadline"] - 1  # Back before the deadline the host saw pass, so a revival would show.
            lapse(held)  # A resumption past the deadline commits the expiry, even when a restriction refuses it.
        if act("resume", s.auth.resume, OWNER, handle)[0] and not finding(
                "a resumption was allowed on an assignment", "never granted" if held is None
                else "ended" if held["ended"] else "not suspended" if not held["suspended"]
                else "past its deadline" if held["expired"] else "restricted" if held["resource"] in restricted
                else None):
            held["suspended"] = False
            handles.append((handle, held["worker"], held["resource"]))  # Latest again, so it is probed next
            return True
        return False

    def permit():
        sender, recipient = rng.choice(sorted(TALK))[1:]
        reference = owner(s.permit, sender, recipient, "talk", 30, 2, 2)
        if reference:
            conversations.append((reference, sender, recipient))

    def invite():
        sender, recipient = rng.choice(((A, B), (B, C)))
        kept(conversations, s.call(who(sender), "invite", recipient=recipient, purpose="chat"), "conversation",
             sender, recipient)

    def converse():
        reference, sender, recipient = rng.choice(conversations)
        method = rng.choice(("accept", "leave", "ask", "reply"))
        caller = who(sender if method == "ask" else recipient if method in ("accept", "reply")
                     else rng.choice((sender, recipient)))
        text = {"text": f"text~{secrets.token_hex(4)}"} if method in ("ask", "reply") else {}
        s.call(caller, method, conversation=reference, **text)

    def handoff():
        reference, sender, recipient = rng.choice(conversations)
        third = next(name for name in (A, B, C) if name not in (sender, recipient))
        previous, replacement = rng.choice((sender, recipient)), who(third)
        try:
            s.handoff(reference, previous, replacement)
        except PermissionError:
            return
        conversations.append((reference, *(replacement if name == previous else name for name in (sender, recipient))))

    def propose():
        recipient, purpose, threshold = rng.choice(((B, "p", 3), (C, "q", 4)))
        value = rng.randint(0, 6)
        kept(decisions, s.call(who(A), "propose", evidence=s.evidence("stock", value, A), transform="at-least",
                               recipient=recipient, purpose=purpose, output=json.dumps(value >= threshold)),
             "decision", recipient)

    def collect():
        decision, recipient = rng.choice(decisions)
        s.call(who(recipient), "collect", decision=decision)

    def recall():
        worker, purpose, threshold = rng.choice(((B, "p", "3"), (C, "q", "4")))
        s.call(who(worker), "recall", source="stock", transform="at-least", threshold=threshold, purpose=purpose)

    # Weighted toward the core, so each rule the model checks is reached in every run.
    operations, weights = zip(
        (approve, 3), (invoke, 8), (lambda: own("status"), 2), (lambda: own("surrender"), 1), (request, 2),
        (escalate, 2), (take, 4), (offer, 2), (decline, 1), (close, 1), (steward, 3), (resume, 3), (tick, 3),
        (permit, 1), (invite, 1), (converse, 3), (handoff, 1), (propose, 1), (collect, 1), (recall, 1),
        (lambda: owner(rng.choice((s.talk.revoke, s.talk.disclose)), OWNER, rng.choice(conversations)[0]), 1),
        (lambda: s.call(anyone(), "receive"), 1), (lambda: s.retire(anyone()), 1))
    for operation in rng.choices(operations, weights, k=steps):
        operation()


def answer_judged(self, audience, source, now, transform, parameter, skip=None):
    """PFL-092 seeded back: judge the actual answer, so whether the host answers depends on the value."""
    caller = sys._getframe(1).f_locals
    output = caller["decision"].output if "decision" in caller else caller.get("output")
    if output is None:
        return PINS(self, audience, source, now, transform, parameter, skip)
    span = self._intersect(self._known.get((audience, source), (None, None)), self._protected[source])
    for reference, decision in self._decisions.items():
        if (reference != skip and decision.state == "approved" and decision.source == source
                and self._audience(decision.recipient) == audience):
            span = self._intersect(span, self._answer_range(decision.transform, decision.parameter, decision.output))
    low, high = self._intersect(span, self._answer_range(transform, parameter, output))
    return low is not None and high is not None and low >= high


def stable_while_pending(self, worker, resource, question, request_id):
    """PFL-101 seeded back: asking again returns the open case's first reference, so it stays stable while pending."""
    reply = ESCALATE(self, worker, resource, question, request_id)
    case = self._references.get(reply["reference"])
    return {"reference": next((given for given, named in self._references.items() if named == case),
                              reply["reference"])}


PINS, ESCALATE = Declassifier._pins, Authority.escalate

# Host faults the second review of #185 found random runs missed, seeded back for the driver's model to catch.
APPROVE, REQUEST, TAKE, EVALUATE = Authority.approve, Authority.request, Authority.take, Authority._evaluate
RESUMPTION, NARROWED = Authority._resumption, Authority._narrowed


def resumes_with(change):
    """A resumption that also applies change(assignment, now) to the assignment it resumes."""
    def resumption(assignment, now, restricted):
        reason = RESUMPTION(assignment, now, restricted)
        if reason == "approved":
            change(assignment, now)
        return reason
    return staticmethod(resumption)


def suspends_lapsed(assignment, now, ending):
    """A suspension that ignores the deadline, so a lapsed assignment stays resumable."""
    return "suspended" if ending == "suspended" and assignment.state == "active" else NARROWED(assignment, now, ending)


def refuses_uncommitted(assignment, now, restricted):
    """A resumption past the deadline that is refused but leaves the assignment suspended."""
    return "expired" if now >= assignment.deadline else RESUMPTION(assignment, now, restricted)


def takes_with(change):
    """A take that first lets change(case, worker) alter the case its reference names. It returns who takes."""
    def take(auth, worker, reference, request_key, request_id):
        case = auth._escalations.get(auth._references.get(reference))
        return TAKE(auth, change(case, worker) if case else worker, reference, request_key, request_id)
    return take


def offered_if_pending(case, worker):
    if case["state"] == "pending":
        case.update(state="offered", offer=(OWNER, 30, None))
    return worker


def reopened_if_taken(case, worker):
    if case["state"] == "accepted":
        case["state"] = "offered"
    return worker


def free_reads(auth, assignment, *args, **kwargs):
    charges = assignment.charges if assignment else 0
    reason = EVALUATE(auth, assignment, *args, **kwargs)
    if assignment:
        assignment.charges = charges
    return reason


def unrestricted(auth, owner, **fields):
    held, auth._restrictions = auth._restrictions, set()
    try:
        return APPROVE(auth, owner, **fields)
    finally:
        auth._restrictions = held


def refusing(show):
    """A worker-facing method that refuses with text that shows show(tool)."""
    def method(tool, *args):
        raise PermissionError(f"Access denied {show(tool)}")
    return method


class Indistinguishable:
    """Each store supplies store(permissions, lab), a fresh authority for one host state."""

    seeds = 12  # Random runs per test

    @classmethod
    def setUpClass(cls):
        cls.host = Host(lambda alias: LocalWorker())
        cls.addClassCleanup(cls.host.close)
        for alias in WORKERS:
            cls.host.start(alias)

    def play(self, pair, variant):
        s = pair(self, variant)
        if hasattr(s.auth, "shutdown"):
            s.auth.shutdown()  # Release each SQLite store's lease at once; a timing run opens hundreds.
        return s

    def transcripts(self, pair):
        return [self.play(pair, variant).transcripts for variant in (0, 1)]

    def test_no_pair_lets_a_worker_tell_the_two_states_apart(self):
        covered = set()
        for pair in PAIRS:
            with self.subTest(pair=pair.__name__):
                hidden, shown = (self.play(pair, variant) for variant in (0, 1))
                self.assertEqual(hidden.transcripts, shown.transcripts)
                self.assertTrue(differs(hidden, shown), "the two states are the same, so the pair shows nothing")
                for s in (hidden, shown):
                    self.assertEqual(unexpected(s) + s.leaks, [])
                covered |= {step[0] for steps in hidden.transcripts.values() for step in steps}
        # A new worker-facing method needs a pair before this passes.
        self.assertEqual(covered, set(METHODS))

    def test_response_times_stay_within_the_band(self):
        """Report each step whose median time differs between the states beyond the band. Never a failure."""
        receipt = os.environ.get("INDISTINGUISHABLE_TIMING")
        for pair in PAIRS:
            samples = {}
            for _ in range(REPEATS):
                for variant in (0, 1):  # Alternate, so drift affects both states alike.
                    for step, elapsed in self.play(pair, variant).times.items():
                        samples.setdefault(step, ([], []))[variant].append(elapsed)
            for step, (first, second) in samples.items():
                low, high = sorted((median(first), median(second)))
                if high - low > BAND_FLOOR_NS and high > BAND_RATIO * low:
                    warnings.warn(TimingFinding(f"{type(self).__name__} {pair.__name__} {step}: "
                                                f"{median(first) / 1e6:.3f} ms vs {median(second) / 1e6:.3f} ms"))
                if receipt:
                    with open(receipt, "a") as record:
                        record.write(json.dumps({"store": type(self).__name__, "pair": pair.__name__,
                                                 "step": list(step), "median_ns": [median(first), median(second)],
                                                 "spread_ns": [max(first) - min(first), max(second) - min(second)]})
                                     + "\n")

    def test_random_operations_keep_the_event_log_invariants(self):
        reached = Counter()
        for seed in range(self.seeds):
            with self.subTest(seed=seed):
                s = State(self)
                drive(s, random.Random(seed), STEPS)
                reached += s.reached
                self.assertEqual(violations(s) + unexpected(s), [])
        # The same runs must complete each core operation once per run on average, so its rules are exercised.
        rare = {name: reached[name] for name in sorted(CORE_OPERATIONS) if reached[name] < self.seeds}
        self.assertEqual(rare, {}, f"random runs completed these operations fewer than {self.seeds} times")

    def caught(self, hole, expected):
        """Whether the random runs of the invariants test, with a hole seeded in, report it."""
        with hole:
            for seed in range(self.seeds):
                s = State(self)
                drive(s, random.Random(seed), STEPS)
                if expected in " ".join(violations(s)):
                    return True
        return False


class MemoryIndistinguishableTests(Indistinguishable, unittest.TestCase):
    seeds = 100  # Memory runs are cheap, so each seeded fault below is caught by several seeds, not one.

    def store(self, permissions, lab):
        return Authority(permissions, lab.clock)

    def test_seeded_regressions_are_caught(self):
        with patch.object(Declassifier, "_pins", answer_judged):
            hidden, shown = self.transcripts(p33_protected_value)
            self.assertNotEqual(hidden, shown, "PFL-092 seeded back went unnoticed")
        with patch.object(Authority, "escalate", stable_while_pending):
            for pair in (p39_declined_or_pending, p39_refused_offer_or_pending):
                hidden, shown = self.transcripts(pair)
                self.assertNotEqual(hidden, shown, f"PFL-101 seeded back went unnoticed by {pair.__name__}")
        with patch.object(Assignment, "status", lambda assignment, now: "active"):
            s = State(self)
            handle = s.approve(A, "alpha", "a")
            s.auth.close(OWNER, handle, "cancelled")
            s.call(A, "invoke", handle=handle, resource="alpha", **READ)
            self.assertIn("I1", " ".join(violations(s)), "an invoke after cancellation went unnoticed")
        with patch.object(Conversations, "retire", lambda talk, worker: True):  # PFL-100 shape
            s = State(self)
            conversation = s.permit(A, C, "region-check", 30)
            s.retire(B)
            s.handoff(conversation, C, B)
            s.call(A, "ask", conversation=conversation, text=TEXT)
            s.call(B, "receive")
            self.assertIn("I2", " ".join(violations(s)), "a delivery after retirement went unnoticed")
        send = Conversations._send
        with patch.object(Conversations, "_send", lambda talk, channel, message, phase: (  # logs the message
                talk.events.append({"phase": phase, "text": message.get("text")}), send(talk, channel, message, phase))[1]):
            s = State(self)
            s.call(A, "ask", conversation=s.permit(A, B, "region-check", 30), text=TEXT)
            self.assertIn("I3", " ".join(violations(s)), "message text in an event went unnoticed")


    # principle P14
    def test_review_gaps_in_the_harness_are_caught(self):
        """Each hole the independent reviews of #185 found, seeded back. The harness must report every one."""
        with self.subTest("a reply that carries another worker's handle"):
            with patch.object(Authority, "status", lambda auth, worker, handle, request_id:
                              {"active": True, "seen": next(iter(auth._assignments))}):
                s = State(self)
                s.approve(B, "alpha", "b")
                mine = s.approve(A, "alpha", "a")
                s.call(A, "status", handle=mine)
            self.assertIn("I4", " ".join(violations(s)), "a leaked peer handle went unnoticed")
        with self.subTest("key order that depends on a hidden fact"):
            def ordered(auth, worker, handle, request_id):
                reply = {"active": True, "until": 30}
                return dict(reversed(reply.items())) if len(auth._assignments) > 1 else reply
            with patch.object(Authority, "status", ordered):
                seen = []
                for peer in (False, True):
                    s = State(self)
                    if peer:
                        s.approve(B, "alpha", "b")
                    s.call(A, "status", handle=s.approve(A, "alpha", "a"))
                    seen.append(s.transcripts)
            self.assertNotEqual(*seen, "a reply's key order hid a peer's assignment")
        with self.subTest("message text with quotes or non-ASCII in an event"):
            send = Conversations._send
            quoted = 'Is "alpha" east \u2014 or west?'
            with patch.object(Conversations, "_send", lambda talk, channel, message, phase: (
                    talk.events.append({"phase": phase, "text": message.get("text")}),
                    send(talk, channel, message, phase))[1]):
                s = State(self)
                s.call(A, "ask", conversation=s.permit(A, B, "region-check", 30), text=quoted)
            self.assertIn("I3", " ".join(violations(s)), "escaped message text in an event went unnoticed")
        # None of these holes writes to the log, so only the driver's own model can see them. Each must be caught by
        # the very runs the invariants test makes.
        for name, hole, expected in (
                ("a close that changes nothing",
                 patch.object(Authority, "close", lambda auth, owner, handle, outcome: outcome), "I1"),
                ("a restriction that changes nothing",
                 patch.object(Authority, "restrict", lambda auth, actor, level, resource: None), "I1"),
                ("a resumption that resets the deadline", patch.object(Authority, "_resumption", resumes_with(
                    lambda assignment, now: setattr(assignment, "deadline", now + assignment.request.duration))),
                 "past its deadline"),
                ("a resumption that refills the read budget", patch.object(Authority, "_resumption", resumes_with(
                    lambda assignment, now: setattr(assignment, "charges", 0))), "out of reads"),
                ("a restriction that skips suspended assignments", patch.object(Authority, "_narrowed", staticmethod(
                    lambda assignment, now, ending: NARROWED(assignment, now, ending)
                    if assignment.state == "active" else None)), "saw ended"),
                ("a read that charges nothing", patch.object(Authority, "_evaluate", free_reads), "out of reads"),
                ("a take by a worker that did not raise the case",
                 patch.object(Authority, "take", takes_with(lambda case, worker: case["worker"])),
                 "unknown to this worker"),
                ("a take before any offer", patch.object(Authority, "take", takes_with(offered_if_pending)),
                 "not offered"),
                ("a second take with another key", patch.object(Authority, "take", takes_with(reopened_if_taken)),
                 "taken with another key"),
                ("a request that ignores the issued preapproval", patch.object(
                    Authority, "request", lambda auth, *args: (auth._issued.clear(), REQUEST(auth, *args))[1]),
                 "already issued"),
                ("an approval that ignores a restriction", patch.object(Authority, "approve", unrestricted),
                 "saw restricted"),
                ("a suspension that ignores the deadline",
                 patch.object(Authority, "_narrowed", staticmethod(suspends_lapsed)), "past its deadline"),
                ("a refused resumption that leaves the expiry uncommitted",
                 patch.object(Authority, "_resumption", staticmethod(refuses_uncommitted)), "past its deadline")):
            with self.subTest(name):
                self.assertTrue(self.caught(hole, expected), f"{name} went unnoticed")
        # A read that never commits the expiry it sees lets the handle live again after the clock steps back.
        with self.subTest("an expiry that heals when the clock steps back"):
            heals = patch.object(Assignment, "status", lambda assignment, now: "expired"
                                 if assignment.state in OPEN and now >= assignment.deadline else assignment.state)
            self.assertTrue(self.caught(heals, "past its deadline"), "a revived assignment went unnoticed")
        with self.subTest("an error other than a refusal"):
            with patch.object(Authority, "status", lambda auth, worker, handle, request_id: {}["missing"]):
                s = State(self)
                s.call(A, "status", handle=s.approve(A, "alpha", "a"))
            self.assertEqual(unexpected(s), ["status raised KeyError"])
        with self.subTest("a pair whose two states are the same"):
            def ignores_variant(t, variant):
                s = State(t)
                s.call(A, "status", handle=s.approve(A, "alpha", "a"))
                return s
            self.assertFalse(differs(*(self.play(ignores_variant, variant) for variant in (0, 1))))
        with self.subTest("a pair whose states differ only after the last probe"):
            def changes_late(t, variant):
                s = State(t)
                s.call(A, "status", handle=s.approve(A, "alpha", "a"))
                if variant:
                    s.approve(B, "alpha", "b")
                    s.auth.preapproved = {(B, "alpha"): (OWNER, 30, 1)}
                return s
            self.assertFalse(differs(*(self.play(changes_late, variant) for variant in (0, 1))))
        with self.subTest("a pair whose states differ only in who holds an assignment"):
            def holder(t, variant):
                s = State(t)
                s.approve(B if variant else A, "alpha", "peer")
                s.call(C, "status", handle=UNKNOWN)
                return s
            self.assertTrue(differs(*(self.play(holder, variant) for variant in (0, 1))))

    # principle P14
    def test_review_gaps_in_the_leak_check_are_caught(self):
        """I4 holes the second review of #185 found, seeded back. Each reply below carries a token given to others."""
        def leaks(s):
            return [leak for leak in s.leaks if leak.startswith("I4")]

        def peers(method, show):
            with patch.object(Authority, method, refusing(show)):
                s = State(self)
                s.approve(B, "alpha", "b")
                s.call(A, "status", handle=s.approve(A, "alpha", "a"))
            return s
        with self.subTest("a handle inside a longer word in error text"):
            self.assertTrue(leaks(peers("status", lambda auth: "h_" + "_".join(auth._assignments))))
        with self.subTest("another worker's assignment reference"):
            self.assertTrue(leaks(peers("status", lambda auth: " ".join(
                assignment.reference for assignment in auth._assignments.values()))))
        with self.subTest("another pair's conversation"):
            with patch.object(Conversations, "receive", lambda talk, channel, message: {
                    "messages": [], "open": sorted(talk._conversations)}):
                s = State(self)
                s.talk.preapproved = {(OWNER, A, B, "region-check", 30, 1, 1)}
                s.call(A, "invite", recipient=B, purpose="region-check")
                s.call(C, "receive")
            self.assertTrue(leaks(s))
        with self.subTest("a conversation the owner permitted between two others"):
            with patch.object(Conversations, "receive", lambda talk, channel, message: {
                    "messages": [], "open": sorted(talk._conversations)}):
                s = State(self)
                s.permit(A, B, "region-check", 30)
                s.call(C, "receive")
            self.assertTrue(leaks(s))
        with self.subTest("another worker's decision"):
            with patch.object(Declassifier, "collect", refusing(lambda gate: " ".join(gate._decisions))):
                s = State(self)
                s.gate.policy = {("finance", "sales", "terms", "credit-acme", "at-least", 719)}
                s.call("finance", "propose", evidence=s.evidence("credit-acme", 750, "finance"), transform="at-least",
                       recipient="sales", purpose="terms", output="true")
                s.call(C, "collect", decision=UNKNOWN)
            self.assertTrue(leaks(s))
        with self.subTest("a quiet call's reply"):
            with patch.object(Authority, "status", lambda auth, worker, handle, request_id:
                              {"active": True, "seen": list(auth._assignments)}):
                s = State(self)
                s.approve(B, "alpha", "b")
                s.call(A, "status", quiet=True, handle=s.approve(A, "alpha", "a"))
            self.assertTrue(leaks(s))
        with self.subTest("a token given by a quiet call"):
            with patch.object(Authority, "status", lambda auth, worker, handle, request_id:
                              {"active": True, "seen": sorted(auth._references)}):
                s = State(self)
                s.call(B, "escalate", quiet=True, resource="alpha", question=QUESTION)
                s.call(A, "status", handle=s.approve(A, "alpha", "a"))
            self.assertTrue(leaks(s))


class SQLiteIndistinguishableTests(Indistinguishable, unittest.TestCase):
    keyring = None
    registry = None

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory, self.count = Path(directory.name), itertools.count()

    def store(self, permissions, lab):
        # Reuse the shared contract's SQLite setup, one fresh store per host state.
        self.path, self.permissions, self.lab = self.directory / f"{next(self.count)}.db", permissions, lab
        return sqlite_cases.SQLiteAuthorizationTests.open_authority(self)


class SignedSQLiteIndistinguishableTests(SQLiteIndistinguishableTests):
    keyring = sqlite_cases.SignedSQLiteAuthorizationTests.keyring


if __name__ == "__main__":
    unittest.main()
