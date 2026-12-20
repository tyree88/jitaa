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
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

import test_sqlite_authorization as sqlite_cases
from authorization import METHODS, TERMINAL, Assignment, Authority, Capability, Conversations, Declassifier, MetadataTool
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

    def call(self, worker, method, quiet=False, **message):
        """The host routes one worker call, as LocalWorker.invoke does, and records what the worker sees.

        quiet: a call that sets up the hidden fact. It is neither recorded nor renamed."""
        tool = next(tool for tool in (self.tool, self.talk, self.gate) if callable(getattr(tool, method, None)))
        self.secrets.update(message[key] for key in ("text", "question") if key in message)
        if quiet:
            return getattr(tool, method)(self.host.worker(worker).channel, message)
        start = perf_counter_ns()
        try:
            result = getattr(tool, method)(self.host.worker(worker).channel, message)
            seen = ("ok", self.rename(json.dumps(result, sort_keys=True)))
        except Exception as error:
            result, seen = None, ("raise", type(error).__name__, self.rename(str(error)))
        elapsed = perf_counter_ns() - start
        self.secrets.update(result[key] for key in ("handle", "reference") if isinstance(result, dict) and key in result)
        steps = self.transcripts.setdefault(worker, [])
        steps.append((method, *seen))
        self.times[(worker, len(steps) - 1, method)] = elapsed
        return result or {}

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
        self.secrets.add(handle)
        return handle

    def evidence(self, source, value, reader):
        reference = self.gate.record(source, value, reader)
        self.secrets.add(reference)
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
    conversation = s.talk.permit(OWNER, A, B, "region-check", 30)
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
    conversation = s.talk.permit(OWNER, A, B, "region-check", 30)
    if not variant:
        s.call(A, "ask", conversation=conversation, text=TEXT)
    s.talk.handoff(OWNER, conversation, B, s.host.worker(C).channel)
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
            found.extend(f"I3: {event['phase']} event holds a handle or message text"
                         for secret in s.secrets if secret in recorded)
    return found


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

    def approve():
        worker, resource = rng.choice(sorted(PERMISSIONS))[1:]
        kept(handles, {"handle": owner(s.approve, worker, resource, f"k{next(keys)}", duration=rng.choice((5, 30)),
                                       reads=rng.choice((None, 2)))}, "handle", worker, resource)

    def invoke():
        handle, worker, resource = rng.choice(handles)
        s.call(who(worker), "invoke", handle=handle, resource=who(resource), **READ)

    def own(method):
        handle, worker, _ = rng.choice(handles)
        s.call(who(worker), method, handle=handle)

    def request():
        worker, resource = rng.choice(((A, "beta"), (B, "alpha"), (C, "alpha")))
        kept(handles, s.call(worker, "request", resource=resource, request_key=f"k{next(keys)}"), "handle",
             worker, resource)

    def escalate():
        worker, resource = rng.choice((A, B)), place()
        kept(references, s.call(worker, "escalate", resource=resource, question=QUESTION), "reference",
             worker, resource)

    def take():
        reference, worker, resource = rng.choice(references)
        kept(handles, s.call(who(worker), "take", reference=reference, request_key="k"), "handle", worker, resource)

    def permit():
        sender, recipient = rng.choice(sorted(TALK))[1:]
        kept(conversations, {"conversation": owner(s.talk.permit, OWNER, sender, recipient, "talk", 30, 2, 2)},
             "conversation", sender, recipient)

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
            s.talk.handoff(OWNER, reference, previous, s.host.worker(replacement).channel)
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

    operations = [
        approve, approve, invoke, invoke, invoke, lambda: own("status"), lambda: own("surrender"), request, escalate,
        take, permit, invite, converse, converse, converse, handoff, propose, collect, recall,
        lambda: owner(s.auth.close, OWNER, rng.choice(handles)[0], rng.choice(("cancelled", "completed"))),
        lambda: owner(rng.choice((s.auth.restrict, s.auth.suspend, s.auth.lift)), "steward", "organization", place()),
        lambda: owner(s.auth.resume, OWNER, rng.choice(handles)[0]),
        lambda: owner(s.auth.offer, OWNER, rng.choice(references)[0], duration=10, reads=1),
        lambda: owner(s.auth.decline, OWNER, rng.choice(references)[0]),
        lambda: owner(rng.choice((s.talk.revoke, s.talk.disclose)), OWNER, rng.choice(conversations)[0]),
        lambda: setattr(s.lab, "now", max(0, s.lab.now + rng.choice((0, 1, 4, 12, -2)))),
        lambda: s.call(anyone(), "receive"),
        lambda: s.retire(anyone()),
    ]
    for _ in range(steps):
        rng.choice(operations)()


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


class Indistinguishable:
    """Each store supplies store(permissions, lab), a fresh authority for one host state."""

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
                hidden, shown = self.transcripts(pair)
                self.assertEqual(hidden, shown)
                covered |= {step[0] for steps in hidden.values() for step in steps}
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
        for seed in range(12):
            with self.subTest(seed=seed):
                s = State(self)
                drive(s, random.Random(seed), 150)
                self.assertEqual(violations(s), [])


class MemoryIndistinguishableTests(Indistinguishable, unittest.TestCase):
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
            conversation = s.talk.permit(OWNER, A, C, "region-check", 30)
            s.retire(B)
            s.talk.handoff(OWNER, conversation, C, s.host.worker(B).channel)
            s.call(A, "ask", conversation=conversation, text=TEXT)
            s.call(B, "receive")
            self.assertIn("I2", " ".join(violations(s)), "a delivery after retirement went unnoticed")
        send = Conversations._send
        with patch.object(Conversations, "_send", lambda talk, channel, message, phase: (  # logs the message
                talk.events.append({"phase": phase, "text": message.get("text")}), send(talk, channel, message, phase))[1]):
            s = State(self)
            s.call(A, "ask", conversation=s.talk.permit(OWNER, A, B, "region-check", 30), text=TEXT)
            self.assertIn("I3", " ".join(violations(s)), "message text in an event went unnoticed")


class SQLiteIndistinguishableTests(Indistinguishable, unittest.TestCase):
    keyring = None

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
