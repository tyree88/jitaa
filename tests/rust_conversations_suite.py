"""#131: the compiled mediator alone decides who may talk. rust_binding_suite.py runs these cases."""

import gc
import json
import random
import unittest
import weakref
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from threading import Barrier
from time import sleep

import _ephemeral_authorization
import test_conversations
from authorization import Conversations


class RustTalk:
    """The shared cases, with proof that Rust decided them: Python holds no state to decide from."""

    engine = "rust"

    def mediator(self, *args):
        talk = super().mediator(*args)
        self.assertIs(type(talk._native), _ephemeral_authorization.Conversations)
        for state in ("_conversations", "_inbox", "_held", "_retired", "_open"):
            self.assertFalse(hasattr(talk, state))
        return talk

    def kept(self):
        return self.talk._native.sizes()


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

    def step(self, pick, talk, rust, pairs, now):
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
            both = lambda: talk.permit(*terms), lambda: rust.permit(terms, now)
        elif act in ("policy", "preapproved"):
            value = pick((self.POLICY,) * 4 + (self.POLICY - {("operator", self.A, self.B)}, set()) if act == "policy"
                         else (self.PREAPPROVED, self.PREAPPROVED, self.PREAPPROVED[:1], self.PREAPPROVED * 2,
                               (self.PREAPPROVED[0][:4] + (6, 2, 1), self.PREAPPROVED[1])))
            both = (lambda: setattr(talk, act, value),
                    lambda: rust.allow(value) if act == "policy" else rust.preapprove(list(value)))
        elif act == "retire":
            worker = pick(self.WORKERS)
            both = lambda: talk.retire(worker), lambda: rust.retire(worker, now)
        elif act == "handoff":
            previous = pick((held.sender, held.recipient) * 4 + self.WORKERS if held else self.WORKERS)
            worker = pick(self.WORKERS * 3 + (None,))
            both = (lambda: talk.handoff(owner, ours, previous, worker),
                    lambda: rust.handoff(owner, theirs, previous, worker, now))
        elif act in ("revoke", "disclose"):
            both = lambda: getattr(talk, act)(owner, ours), lambda: getattr(rust, act)(owner, theirs, now)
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
            both = lambda: getattr(talk, act)(worker, message), lambda: getattr(rust, act)(worker, fields[1], now)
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
            rust = _ephemeral_authorization.Conversations(records.append)
            rust.allow(self.POLICY)
            rust.preapprove(list(self.PREAPPROVED))
            for step in range(40):
                now = choose.choice(self.TIMES[:3] * 14 + self.TIMES)
                usable = None if now in (None, 10 ** 400) else now
                act, (ours, theirs) = self.step(choose.choice, talk, rust, pairs, usable)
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
        """A bare mediator with one permitted conversation, for `log` to accept or refuse from now on."""
        rust = _ephemeral_authorization.Conversations(log)
        rust.allow(self.POLICY)
        rust.preapprove(list(self.PREAPPROVED))
        return rust, rust.permit(("operator", self.A, self.B, "check", 30, 3, 3), 0)

    def test_a_refused_record_grants_nothing_loses_nothing_and_shows_no_log_error(self):
        written, refuses = [], False

        def log(event):
            if refuses:
                raise refuses("private-audit-detail")
            written.append(event)

        talk, one = self.pair(log)
        invited = talk.invite(self.A, (self.B, "check"), 0)
        talk.ask(self.A, (one, "canary"), 0)
        grants = (
            lambda: talk.permit(("operator", self.A, self.C, "check", 30, 1, 1), 0),
            lambda: talk.invite(self.B, (self.C, "check"), 0),
            lambda: talk.receive(self.B, (), 0),  # The invitation, then the question.
            lambda: talk.accept(self.B, (invited,), 0),
            lambda: talk.receive(self.B, (), 0),
            lambda: talk.reply(self.B, (one, "canary"), 0),
            lambda: talk.handoff("operator", one, self.A, self.C, 0),
            lambda: talk.disclose("operator", one, 0),
            lambda: talk.receive(self.C, (), 0),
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
        talk.ask(self.C, (one, "canary"), 0)
        refuses = OSError
        with self.assertRaises(PermissionError):
            talk.receive(self.B, (), 30)
        self.assertEqual(talk.sizes()[1], 2)  # This question, and the invitation for C from above.
        self.assertNotIn("canary", json.dumps(written))

    def test_an_ending_holds_while_its_record_is_owed(self):
        written, refuses = [], False

        def log(event):
            if refuses:
                raise OSError("private-audit-detail")
            written.append(event)

        talk, one = self.pair(log)
        invited = talk.invite(self.A, (self.B, "check"), 0)
        talk.ask(self.A, (one, "canary"), 0)
        self.assertEqual(talk.sizes(), (2, 2))
        refuses, count = True, len(written)
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "^Access ended, but its record is not written yet$"):
                talk.revoke("operator", one, 0)
        talk.leave(self.B, (invited,), None)
        self.assertEqual((talk.sizes(), len(written)), ((2, 0), count))
        refuses = False
        self.assertIsNone(talk.receive(self.B, (), 0))  # Nothing waits, so nothing is written yet.
        with self.assertRaises(PermissionError):
            talk.ask(self.A, (one, "late"), 0)
        self.assertEqual([(event["phase"], event["reason"], event.get("withheld")) for event in written[count:]],
                         [("revoke", "approved", 1), ("leave", "approved", 1), ("ask", "closed", None)])

    def test_a_time_too_large_to_count_seconds_is_no_time(self):
        # Past 2**53 a float skips seconds, so a deadline could round late.
        talk, one = self.pair([].append)
        for now in (2.0 ** 53, -(2.0 ** 53), 1e300):
            with self.subTest(now=now), self.assertRaises(PermissionError):
                talk.ask(self.A, (one, "hi"), now)
            with self.subTest(now=now), self.assertRaisesRegex(ValueError, "^Invalid authority time$"):
                talk.permit(("operator", self.A, self.B, "check", 30, 1, 1), now)
        talk.ask(self.A, (one, "hi"), 0)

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
