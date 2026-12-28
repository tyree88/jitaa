"""#131: the compiled mediator alone decides who may talk. rust_binding_suite.py runs these cases."""

import copy
import gc
import json
import pickle
import random
import re
import unittest
import weakref
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from itertools import product
from threading import Barrier, Event, Thread, get_ident
from time import sleep
from types import MappingProxyType
from unittest.mock import patch

import _ephemeral_authorization
import test_conversations
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Conversations, Unconfirmed


class RustTalk:
    """The shared cases, with proof that Rust decided them: Python holds no state to decide from, and every function
    of the Python mediator but the one that selects the engine fails the case that reaches it."""

    engine = "rust"

    def run(self, result=None):
        from rust_binding_suite import stopped  # That suite loads this one.

        with stopped(self, Conversations, {"__new__"}):
            return super().run(result)

    def mediator(self, *args):
        talk = super().mediator(*args)
        self.assertIs(type(talk._native), _ephemeral_authorization.Conversations)
        for state in ("_conversations", "_inbox", "_held", "_retired", "_open"):
            self.assertFalse(hasattr(talk, state))
        return talk

    def kept(self):
        return self.talk._native.sizes()


class Watched:
    """The compiled object, which still decides everything. This only says when a call of another thread arrives."""

    def __init__(self, native, arrived):
        self._native, self._arrived, self._first = native, arrived, get_ident()

    def __getattr__(self, name):
        if get_ident() != self._first:
            self._arrived.set()
        return getattr(self._native, name)


def both_end(decide, other):
    """`decide` runs in a thread of its own and starts `other` from inside. False when the two wait for each other."""
    first = Thread(target=decide, daemon=True)  # Daemon threads: two that wait for each other must not hold the suite.
    first.start()
    first.join(15)
    other.join(15)
    return not (first.is_alive() or other.is_alive())


class RustConversationTests(RustTalk, test_conversations.ConversationTests):
    pass


class RustRelationshipTests(RustTalk, test_conversations.RelationshipTests):
    pass


class RustHandoffTests(RustTalk, test_conversations.HandoffTests):
    pass


class RustObligationTests(RustTalk, test_conversations.ObligationTests):
    pass


class RustRetirementTests(RustTalk, test_conversations.RetirementTests):
    pass


class RustActivationTests(test_conversations.ActivationTests):
    engine = "rust"


class RustMediatorTests(unittest.TestCase):
    OWNERS, WORKERS = ("operator", "backup"), ("worker-a", "worker-b", "worker-c")
    A, B, C = WORKERS
    POLICY = set(product(("operator",), WORKERS, WORKERS)) | {("backup", A, B)}
    PAIRS = ((A, B), (A, B), (A, C), (B, C), (C, B), (A, A))
    PREAPPROVED = (("operator", A, B, "check", 5, 2, 1), ("operator", B, C, "check", 9, 1, 2))
    TIMES = (0, 1, 4, 5, 9, 10, 0.5, float("nan"), float("inf"), 10 ** 400, None)

    def test_every_shared_class_and_every_public_method_reaches_rust(self):
        # PFL-177: a case or a method that only Python has would never reach the binding.
        shared = {name for name, case in vars(test_conversations).items()
                  if isinstance(case, type) and issubclass(case, unittest.TestCase) and hasattr(case, "engine")}
        self.assertEqual({base.__name__ for case in globals().values() if isinstance(case, type)
                          for base in case.__bases__ if base.__module__ == "test_conversations"}, shared)
        rust = type(Conversations(set(), lambda: 0, lambda channel: None, engine="rust"))
        public = {name for name in vars(Conversations) if not name.startswith("_")} - {"LIMIT", "REFERENCE"}
        self.assertEqual(public - set(vars(rust)), set())

    def test_the_rust_mediator_has_only_these_functions_of_its_own(self):
        # The shared cases turn every function of the Python mediator off, not these: they are the Rust path. Each
        # passes data on, shapes a reply or keeps a copy of the policy to read back, and `_native` asks at each call
        # whether the limits and rules are still Rust's own. A new one needs a reviewer.
        rust = type(Conversations(set(), lambda: 0, lambda channel: None, engine="rust"))
        self.assertEqual({name for name in vars(rust) if not name.startswith("__")}, {
            "_native", "_decided", "_heard", "_proved", "policy", "preapproved", "permit", "revoke", "retire",
            "handoff", "disclose", "invite", "accept", "leave", "ask", "reply", "receive"})

    def test_a_limit_of_a_rust_mediator_cannot_be_set(self):
        # PFL-226: the Python engine reads a limit set on the object. Rust has its own, so one set here decides nothing.
        talk = Conversations(set(), lambda: 0, lambda channel: None, engine="rust")
        for name, value in (("LIMIT", 10), ("REFERENCE", re.compile("[a-f0-9]{8}"))):
            with self.subTest(name=name), self.assertRaisesRegex(AttributeError, f"^Rust decides {name}, so it cannot be set$"):
                setattr(talk, name, value)
            self.assertIs(getattr(talk, name), getattr(Conversations, name))

    def asked(self, engine, change=lambda talk: None, base=None):
        """One question, asked once the mediator exists and `change` was made. The reason of its record."""
        talk = (base or Conversations)({("operator", self.A, self.B)}, lambda: 0, lambda channel: channel, engine=engine)
        reference = talk.permit("operator", self.A, self.B, "check", 30)
        change(talk)
        with suppress(PermissionError):
            talk.ask(self.A, {"conversation": reference, "text": "x" * 40})
        return talk.events[-1]["reason"]

    def test_a_limit_changed_after_a_rust_mediator_was_built_stops_its_calls(self):
        # PFL-238: the mediator asked only when it was built. A limit changed afterwards was read back by the mediator
        # and ignored by Rust, which sent what the same class refused on Python. Now it asks again at each call.
        self.assertEqual((self.asked("python"), self.asked("rust")), ("approved", "approved"))
        changes = ("LIMIT", 10), ("REFERENCE", re.compile("[a-f0-9]{8}"))
        for name, value in changes:
            for route in ("class", "dictionary", "object"):
                with self.subTest(name=name, route=route), ExitStack() as undo:
                    change = {"class": lambda talk: undo.enter_context(patch.object(Conversations, name, value)),
                              "dictionary": lambda talk: vars(talk).update({name: value}),
                              "object": lambda talk: object.__setattr__(talk, name, value)}[route]
                    self.assertEqual(self.asked("python", change), "malformed_request")
                    undo.close()
                    with self.assertRaisesRegex(ValueError, "^This mediator has no Rust engine$"):
                        self.asked("rust", change)
        # Every call of a mediator that exists, and what it reads back while the class differs.
        talk = Conversations(self.POLICY, lambda: 0, lambda channel: channel, engine="rust")
        one = talk.permit("operator", self.A, self.B, "check", 30)
        said = {"conversation": one, "text": "x"}
        calls = {"permit": lambda: talk.permit("operator", self.A, self.C, "check", 30),
                 "revoke": lambda: talk.revoke("operator", one), "retire": lambda: talk.retire(self.C),
                 "handoff": lambda: talk.handoff("operator", one, self.B, self.C),
                 "disclose": lambda: talk.disclose("operator", one),
                 "invite": lambda: talk.invite(self.A, {"recipient": self.B, "purpose": "check"}),
                 "accept": lambda: talk.accept(self.B, {"conversation": one}),
                 "leave": lambda: talk.leave(self.B, {"conversation": one}),
                 "ask": lambda: talk.ask(self.A, said), "reply": lambda: talk.reply(self.B, said),
                 "receive": lambda: talk.receive(self.B, {}), "malformed": lambda: talk.ask(self.A, None),
                 "policy": lambda: setattr(talk, "policy", set()),
                 "preapproved": lambda: setattr(talk, "preapproved", self.PREAPPROVED)}
        records = len(talk.events)
        for name, value in changes:
            shipped = getattr(Conversations, name)
            with patch.object(Conversations, name, value):
                self.assertIs(getattr(talk, name), shipped)  # Rust's own, not what the class says now.
                for call, make in calls.items():
                    with self.subTest(name=name, call=call):
                        with self.assertRaisesRegex(ValueError, "^This mediator has no Rust engine$"):
                            make()
        # Nothing was decided or changed. As shipped again, the mediator decides again.
        self.assertEqual((len(talk.events), talk.policy, len(talk.preapproved)), (records, frozenset(self.POLICY), 0))
        self.assertEqual(talk.ask(self.A, said), {"sent": True})

    def test_a_value_that_only_says_it_is_the_shipped_one_builds_no_rust_mediator(self):
        # PFL-238: the rule compared with `==` and read its table through the class or the object. A value whose
        # `__eq__` always agrees passed it, and a replaced table turned it off.
        quiet = set(), lambda: 0, lambda channel: None
        lax = type("Lax", (int,), {"__eq__": lambda self, other: True, "__hash__": None})(10)
        for name, value in (("LIMIT", lax), ("LIMIT", 2000.0)):
            with self.subTest(value=type(value)), patch.object(Conversations, name, value):
                with self.assertRaisesRegex(ValueError, "^This mediator has no Rust engine$"):
                    Conversations(*quiet, engine="rust")
        with (patch.object(Conversations, "_RUST", MappingProxyType({}), create=True),
              patch.object(Conversations, "LIMIT", 10)):
            with self.assertRaisesRegex(ValueError, "^This mediator has no Rust engine$"):
                Conversations(*quiet, engine="rust")
        talk = Conversations(*quiet, engine="rust")
        talk._RUST = {}  # A table on the object decides nothing.
        with self.assertRaisesRegex(AttributeError, "^Rust decides LIMIT, so it cannot be set$"):
            talk.LIMIT = 10
        with patch.object(Conversations, "LIMIT", int("2000")):  # The same whole number in another object.
            self.assertEqual(Conversations(*quiet, engine="rust").LIMIT, 2000)

    def test_a_rule_given_to_a_subclass_after_its_mediator_was_built_stops_its_calls(self):
        # PFL-238: the refusal of a replaced rule ran when the class was made only. Rust never asked a rule that a
        # subclass got later, so the same subclass refused on Python and sent on Rust.
        rust = type(Conversations(set(), lambda: 0, lambda channel: None, engine="rust"))
        narrow = lambda talk: setattr(type(talk), "_allowed", lambda self, conversation: False)
        self.assertEqual(self.asked("python", narrow, type("Late", (Conversations,), {})), "not_permitted")
        with self.assertRaisesRegex(ValueError, "^This mediator has no Rust engine$"):
            self.asked("rust", narrow, type("Late", (rust,), {}))
        self.assertEqual(self.asked("rust", base=type("Plain", (rust,), {"label": "one"})), "approved")

    def test_a_rust_mediator_cannot_be_copied(self):
        # PFL-238: a shallow copy shared the compiled mediator. A policy set on the copy decided for the first one,
        # which read back its old policy.
        talk = Conversations(set(), lambda: 0, lambda channel: channel, engine="rust")
        for copied in (copy.copy, copy.deepcopy, pickle.dumps):
            with self.subTest(copied=copied.__name__):
                with self.assertRaisesRegex(TypeError, "^A copy would share the compiled object$"):
                    copied(talk)

    def test_the_policy_reads_back_as_a_copy_of_what_rust_took(self):
        # PFL-226: an edit of the set that the host passed in reaches neither Rust nor the copy read back here.
        given = set(self.POLICY)
        talk = Conversations(given, lambda: 0, lambda channel: channel, engine="rust")
        for _ in range(2):
            given.clear()
            self.assertEqual((type(talk.policy), talk.policy), (frozenset, frozenset(self.POLICY)))
            talk.policy = given = set(self.POLICY)

    def test_a_subclass_of_str_or_tuple_is_not_the_exact_type_on_either_engine(self):
        class Text(str):
            pass

        entry = self.PREAPPROVED[0]
        named = namedtuple("Entry", "owner sender recipient purpose duration questions replies")(*entry)
        for engine in ("python", "rust"):
            talk = Conversations(self.POLICY, lambda: 0, lambda channel: channel, engine=engine)
            one = talk.permit("operator", self.A, self.B, "check", 30)
            for message in ({"conversation": one, "text": Text("x")}, {"conversation": Text(one), "text": "x"}):
                with self.subTest(engine=engine, message=message), self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    talk.ask(self.A, message)
                self.assertEqual(talk.events[-1]["reason"], "malformed_request")
            for entries in ([named], [(Text("operator"), *entry[1:])]):
                with self.subTest(engine=engine, entries=entries), self.assertRaises(ValueError):
                    talk.preapproved = entries
            with self.assertRaisesRegex(ValueError, "^Invalid conversation$"):
                talk.permit(Text("operator"), self.A, self.B, "again", 30)
            self.assertEqual((len(talk.preapproved), talk.events[-1]["reason"]), (0, "malformed_request"))

    def test_the_shared_cases_run_with_the_python_mediator_off(self):
        # PFL-209: without `stopped` in `RustTalk.run`, a Python rule could decide a shared case and nothing would say so.
        class Decides(RustTalk, unittest.TestCase):
            def runTest(self):
                with suppress(Exception):
                    Conversations._allowed(None, None)

        result = unittest.TestResult()
        Decides().run(result)
        self.assertEqual(len(result.failures), 1)
        self.assertIn("Conversations._allowed", result.failures[0][1])

    def test_a_policy_set_by_a_record_and_one_by_another_thread_do_not_wait_for_each_other(self):
        # One thread decides, and its log sets the policy. Another thread sets it at that moment. Each setter asks the
        # gate before it takes the lock of the copy kept here. Without that, each thread held what the other needed.
        for name, value in (("policy", set()), ("preapproved", self.PREAPPROVED)):
            with self.subTest(name=name):
                talk = Conversations(self.POLICY, lambda: 0, lambda channel: channel, engine="rust")
                arrived, refused = Event(), []
                other = Thread(target=setattr, args=(talk, name, value), daemon=True)

                class Log(list):
                    def append(log, event):
                        other.start()
                        arrived.wait(15)  # The other thread is at the compiled object now.
                        try:
                            setattr(talk, name, value)
                        except ConnectionError as error:
                            refused.append(str(error))
                            raise

                def decide():
                    talk._native = Watched(talk._native, arrived)
                    talk.events = Log()
                    with suppress(Exception):
                        talk.permit("operator", self.A, self.B, "check", 30)

                self.assertTrue(both_end(decide, other), "the two threads wait for each other")
                self.assertEqual((refused, len(getattr(talk, name))), (["The host cannot decide"], len(value)))

    def test_an_ending_with_an_owed_record_raises_what_the_authority_raises(self):
        class Refuses(list):
            def append(self, event):
                raise OSError("private-audit-detail")

        talk = Conversations(self.POLICY, lambda: 0, lambda channel: channel, engine="rust")
        one = talk.permit("operator", self.A, self.B, "check", 30)
        talk.events = Refuses()
        with self.assertRaisesRegex(RuntimeError, "^Access ended, but its record is not written yet$") as caught:
            talk.revoke("operator", one)
        self.assertIs(type(caught.exception), Unconfirmed)

    def step(self, pick, talk, rust, pairs):
        """One random call, made to both. Returns what it was and the two answers."""
        ours, theirs = pick(pairs[-4:] + [("0" * 24,) * 2]) if pairs else ("0" * 24,) * 2
        held = talk._conversations.get(ours)
        # Most calls are right and move a conversation on, so the later rules decide them too.
        owner = pick((held.owner if held else "operator",) * 9 + self.OWNERS)
        waits = [worker for worker, queue in talk._inbox.items() if queue]
        act = pick(("permit", "permit", "invite", "accept", "ask", "reply", "receive", "handoff", "disclose", "revoke",
                    "leave", "policy", "policy", "preapproved", pick(("retire", "receive", "receive"))))
        if held and pick((True, True, False)):
            act = ("disclose" if talk._held.get(ours) else pick(("receive", "receive", "handoff")) if waits else
                   "accept" if held.state == "invited" else pick(("reply", "ask")) if held.asked else "ask")
        if act == "permit":
            terms = [owner, *pick(self.PAIRS), "check", pick((3, 5, 9, 300)), pick((1, 2, 3, 10)), pick((0, 1, 2, 10))]
            if not pick(range(6)):
                place, value = pick(((3, "Bad"), (4, 0), (4, 301), (4, True), (5, 0), (5, 11), (6, -1), (6, 11), (1, None)))
                terms[place] = value
            terms = tuple(terms)
            both = lambda: talk.permit(*terms), lambda: rust.permit(terms)
        elif act in ("policy", "preapproved"):
            value = pick((self.POLICY,) * 4 + (self.POLICY - {("operator", self.A, self.B)}, set()) if act == "policy"
                         else (self.PREAPPROVED, self.PREAPPROVED, self.PREAPPROVED[:1], self.PREAPPROVED * 2,
                               (self.PREAPPROVED[0][:4] + (6, 2, 1), self.PREAPPROVED[1])))
            both = (lambda: setattr(talk, act, value),
                    lambda: rust.allow(value) if act == "policy" else rust.preapprove(list(value)))
        elif act == "retire":
            worker = pick(self.WORKERS)
            both = lambda: talk.retire(worker), lambda: rust.retire(worker)
        elif act == "handoff":
            previous = pick((held.sender, held.recipient) * 4 + self.WORKERS if held else self.WORKERS)
            worker = pick(self.WORKERS * 3 + (None,))
            both = (lambda: talk.handoff(owner, ours, previous, worker),
                    lambda: rust.handoff(owner, theirs, previous, worker))
        elif act in ("revoke", "disclose"):
            both = lambda: getattr(talk, act)(owner, ours), lambda: getattr(rust, act)(owner, theirs)
        else:
            right = {"ask": "sender", "reply": "recipient", "accept": "recipient", "leave": "recipient"}.get(act)
            likely = getattr(held, right) if held and right else pick(waits or self.WORKERS)
            worker = pick((likely,) * 12 + self.WORKERS + (None,))
            if act == "invite":
                sender, recipient, purpose = pick(self.PREAPPROVED * 6 + (("", self.B, self.A, "check"),))[1:4]
                worker, fields = worker and sender, (recipient, pick((purpose,) * 9 + ("Bad purpose",)))
                message = dict(zip(("recipient", "purpose"), fields))
                fields = fields, fields
            else:
                text = pick(("canary",) * 30 + ("", "x" * 2000, "x" * 2001, "\U0001f600" * 166, "\U0001f600" * 167,
                                                "\n" * 1000, "\x7f" * 334, "\n" * 1001, "\u00e9" * 333))
                message = {} if act == "receive" else {"conversation": ours}
                fields = [() if act == "receive" else (one,) for one in (ours, theirs)]
                if act in ("ask", "reply"):
                    message["text"], fields = text, [(*one, text) for one in fields]
            if not pick(range(25)):  # The wrong keys, which Python sees.
                message, fields = {**message, "extra": "x"}, (None, None)
            both = lambda: getattr(talk, act)(worker, message), lambda: getattr(rust, act)(worker, fields[1])
        answers = []
        for call in both:
            try:
                answers.append(call())
            except (PermissionError, ValueError) as error:
                answers.append((type(error), str(error)))
        return act, answers

    def test_the_compiled_mediator_alone_decides_and_records_like_python(self):
        choose, seen, answered = random.Random(131), set(), set()

        def clock():
            if now is None:
                raise RuntimeError("clock")
            return now

        def verify(channel):
            if channel is None and choose.random() < 0.5:
                raise OSError("verifier down")
            return channel

        def told(log, ids):
            events = [dict(event, conversation=event["conversation"] and ids.setdefault(event["conversation"], len(ids)))
                      for event in log]
            log.clear()
            return events

        for round_ in range(1500):
            now, pairs, ids, records = 0, [], ({}, {}), []
            talk = Conversations(self.POLICY, clock, verify, preapproved=self.PREAPPROVED)
            rust = _ephemeral_authorization.Conversations(records.append, clock)  # Both read this one clock.
            rust.allow(self.POLICY)
            rust.preapprove(list(self.PREAPPROVED))
            for step in range(40):
                now = choose.choice(self.TIMES[:3] * 14 + self.TIMES)
                act, (ours, theirs) = self.step(choose.choice, talk, rust, pairs)
                where = (round_, step, act, now)
                if act in ("permit", "invite") and type(theirs) is str:
                    pairs.append((ours if act == "permit" else ours["conversation"], theirs))
                    ours = theirs = "opened"
                events, others = map(told, (talk.events, records), ids)
                if act == "receive" and theirs is not None and type(theirs[0]) is str:
                    ours, = ours["messages"]
                    ours = (ids[0][ours["conversation"]], ours["kind"], ours["from"], ours["text"])
                    theirs = (ids[1][theirs[0]], *theirs[1:])
                elif type(ours) is dict:
                    self.assertIn(ours, ({"sent": True}, {"accepted": True}, {"ended": True}, {"messages": []}))
                    ours = None
                self.assertEqual(ours, theirs, where)
                self.assertEqual(events, others, where)
                queues = *talk._inbox.values(), *talk._held.values()
                self.assertEqual(rust.sizes(), (len(talk._conversations), sum(map(len, queues))), where)
                self.assertNotIn("canary", json.dumps(others))
                seen |= {(event["phase"], event["reason"]) for event in others}
                answered.add((act, theirs if type(theirs) is bool else type(theirs)))
        # Guard against a run that never reaches a rule.
        worker = ("approved", "unverified", "malformed_request")
        send = (*worker, "unknown_conversation", "not_participant", "wrong_direction", "invalid_time", "expired", "closed",
                "not_accepted", "not_permitted", "not_preapproved", "exhausted")
        self.assertEqual({(phase, reason) for phase, reasons in {
            "permit": ("approved", "not_permitted"),
            "revoke": ("approved", "already_ended", "not_owner"),
            "handoff": ("approved", "not_owner", "not_participant", "invalid_time", "expired", "closed", "unverified",
                        "retired", "not_permitted"),
            "disclose": ("approved", "not_owner", "nothing_held", "invalid_time", "expired", "not_permitted",
                         "not_preapproved"),
            "invite": (*worker, "invalid_time", "not_preapproved", "retired", "already_open"),
            "accept": (*worker, "unknown_conversation", "not_invited", "invalid_time", "expired", "closed",
                       "not_preapproved"),
            "leave": (*worker, "unknown_conversation", "not_participant", "owner_permitted", "already_ended"),
            "ask": send,
            "reply": (*send, "nothing_to_answer"),
            "receive": ("unverified", "malformed_request", "invalid_time"),
            "deliver": ("approved", "expired", "not_permitted", "not_preapproved"),
        }.items() for reason in reasons} - seen, set())
        self.assertLessEqual({("retire", True), ("retire", False)}, answered)

    def pair(self, log):
        """A bare mediator with one permitted conversation, for `log` to accept or refuse from now on. It reads
        `self.now`."""
        self.now = 0
        rust = _ephemeral_authorization.Conversations(log, lambda: self.now)
        rust.allow(self.POLICY)
        rust.preapprove(list(self.PREAPPROVED))
        return rust, rust.permit(("operator", self.A, self.B, "check", 30, 3, 3))

    def test_a_refused_record_grants_nothing_loses_nothing_and_shows_no_log_error(self):
        written, refuses = [], False

        def log(event):
            if refuses:
                raise refuses("private-audit-detail")
            written.append(event)

        talk, one = self.pair(log)
        invited = talk.invite(self.A, (self.B, "check"))
        talk.ask(self.A, (one, "canary"))
        grants = (
            lambda: talk.permit(("operator", self.A, self.C, "check", 30, 1, 1)),
            lambda: talk.invite(self.B, (self.C, "check")),
            lambda: talk.receive(self.B, ()),  # The invitation, then the question.
            lambda: talk.accept(self.B, (invited,)),
            lambda: talk.receive(self.B, ()),
            lambda: talk.reply(self.B, (one, "canary")),
            lambda: talk.handoff("operator", one, self.A, self.C),
            lambda: talk.disclose("operator", one),
            lambda: talk.receive(self.C, ()),
        )
        for number, grant in enumerate(grants):
            with self.subTest(grant=number):
                before, count = talk.sizes(), len(written)
                for refuses in (OSError, KeyboardInterrupt):
                    with self.assertRaises((PermissionError, KeyboardInterrupt)) as caught:
                        grant()
                    self.assertIs(type(caught.exception), PermissionError if refuses is OSError else refuses)
                    if refuses is OSError:
                        self.assertRegex(str(caught.exception), "^(Access|Conversation|Handoff|Disclosure) denied$")
                    self.assertEqual((talk.sizes(), len(written)), (before, count))
                refuses = False
                grant()
                self.assertEqual((written[-1]["decision"], len(written)), ("allow", count + 1))
        # A withheld message stays until its record is written, so no obligation disappears.
        talk.ask(self.C, (one, "canary"))
        refuses, self.now = OSError, 30
        with self.assertRaises(PermissionError):
            talk.receive(self.B, ())
        self.assertEqual(talk.sizes()[1], 2)  # This question, and the invitation for C from above.
        self.assertNotIn("canary", json.dumps(written))

    def test_an_ending_holds_while_its_record_is_owed(self):
        written, refuses = [], False

        def log(event):
            if refuses:
                raise OSError("private-audit-detail")
            written.append(event)

        talk, one = self.pair(log)
        invited = talk.invite(self.A, (self.B, "check"))
        talk.ask(self.A, (one, "canary"))
        self.assertEqual(talk.sizes(), (2, 2))
        refuses, count = True, len(written)
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "^Access ended, but its record is not written yet$"):
                talk.revoke("operator", one)
        self.now = None  # An ending needs no reading.
        talk.leave(self.B, (invited,))
        self.assertEqual((talk.sizes(), len(written)), ((2, 0), count))
        refuses, self.now = False, 0
        self.assertIsNone(talk.receive(self.B, ()))  # Nothing waits, so nothing is written yet.
        with self.assertRaises(PermissionError):
            talk.ask(self.A, (one, "late"))
        self.assertEqual([(event["phase"], event["reason"], event.get("withheld")) for event in written[count:]],
                         [("revoke", "approved", 1), ("leave", "approved", 1), ("ask", "closed", None)])

    def test_a_time_too_large_to_count_seconds_is_no_time(self):
        # Past 2**53 a float skips seconds, so a deadline could round late.
        talk, one = self.pair([].append)
        for self.now in (2.0 ** 53, -(2.0 ** 53), 1e300, 2 ** 53, 2 ** 53 + 1):
            with self.subTest(now=self.now), self.assertRaises(PermissionError):
                talk.ask(self.A, (one, "hi"))
            with self.subTest(now=self.now), self.assertRaisesRegex(ValueError, "^Invalid authority time$"):
                talk.permit(("operator", self.A, self.B, "check", 30, 1, 1))
        self.now = 0
        talk.ask(self.A, (one, "hi"))

    def test_the_mediator_reads_its_own_clock_once_for_each_decision(self):
        written, ticks = [], iter(range(9))
        talk = _ephemeral_authorization.Conversations(written.append, lambda: next(ticks))
        talk.allow(self.POLICY)  # A change of policy is not dated.
        one = talk.permit(("operator", self.A, self.B, "check", 30, 1, 1))
        talk.ask(self.A, (one, "hi"))
        self.assertEqual((talk.receive(self.B, ())[3], talk.sizes()), ("hi", (1, 0)))
        self.assertEqual([(event["phase"], event["time"]) for event in written],
                         [("permit", 0), ("ask", 1), ("deliver", 2)])
        self.assertEqual(written[0]["deadline"], 30)

    def test_a_log_or_clock_that_calls_the_mediator_back_gets_no_answer(self):
        # It would wait for its own caller. The call it interrupts is decided without it.
        refused, terms = [], ("operator", self.A, self.B, "check", 30, 1, 1)

        def back(*event):
            try:
                talk.sizes()
            except ConnectionError as error:
                refused.append(str(error))
                raise

        talk = _ephemeral_authorization.Conversations(back, lambda: 0)
        talk.allow(self.POLICY)
        with self.assertRaisesRegex(PermissionError, "^Conversation denied$"):
            talk.permit(terms)
        talk = _ephemeral_authorization.Conversations([].append, back)
        talk.allow(self.POLICY)
        with self.assertRaisesRegex(ValueError, "^Invalid authority time$"):
            talk.permit(terms)
        self.assertEqual((refused, talk.sizes()), (["The host cannot decide"] * 2, (0, 0)))

    def test_a_dropped_mediator_is_freed(self):
        talk = Conversations(set(), lambda: 0, lambda channel: None, engine="rust")
        gone = weakref.ref(talk)
        del talk
        gc.collect()
        self.assertIsNone(gone())

    def test_two_threads_with_one_question_left_send_one(self):
        class Slow(list):
            def append(self, event):
                sleep(0.02)  # The other thread runs while the mediator decides. It has to wait its turn.
                super().append(event)

        talk = Conversations(self.POLICY, lambda: 0, lambda channel: channel, engine="rust")
        talk.events, start = Slow(), Barrier(2)

        def ask(one):
            start.wait()
            try:
                return talk.ask(self.A, {"conversation": one, "text": "hi"})
            except PermissionError:
                return None

        with ThreadPoolExecutor(2) as pool:
            for sent in range(1, 6):
                one = talk.permit("operator", self.A, self.B, "check", 30)
                self.assertEqual(sorted(map(bool, pool.map(ask, (one, one)))), [False, True])
                self.assertEqual(talk._native.sizes(), (sent, sent))
                self.assertEqual([event["reason"] for event in talk.events[-3:]], ["approved", "approved", "exhausted"])


if __name__ == "__main__":
    unittest.main()
