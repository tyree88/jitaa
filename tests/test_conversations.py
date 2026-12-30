"""P35: agents communicate only through host-mediated, temporary permission."""

import json
import re
import unittest
from unittest.mock import patch

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from jitaa.authorization import METHODS, Authority, Conversations, MetadataTool, _RustConversations
from workers import Host
from scenario import LocalWorker, Scenario


class Mediated:
    """A host, three workers and a conversation mediator with policy and one preapproval."""

    engine = "python"  # The binding suite runs every case here with "rust" too.

    def setUp(self):
        self.lab = Scenario()
        self.owner = self.lab.owner
        self.a, self.b, self.c = "worker-a", "worker-b", "worker-c"
        self.host = Host(lambda alias: LocalWorker())
        self.addCleanup(self.host.close)
        for alias in (self.a, self.b, self.c):
            self.host.start(alias)
        self.policy = {(self.owner, self.a, self.b), (self.owner, self.a, self.a)}
        # P40: worker A may open a region-check with B on its own, within these limits.
        self.preapproved = {(self.owner, self.a, self.b, "region-check", 30, 1, 1)}
        self.talk = self.mediator(self.policy, self.preapproved)

    def mediator(self, policy, preapproved=()):
        return Conversations(policy, self.lab.clock, self.host.verify, preapproved=preapproved, engine=self.engine)

    def kept(self):
        """(conversations, undelivered messages) the mediator still holds."""
        queues = *self.talk._inbox.values(), *self.talk._held.values()
        return len(self.talk._conversations), sum(map(len, queues))

    def send(self, caller, method, **message):
        return self.host.worker(caller).invoke(self.talk, message, method)

    def ask(self, conversation, caller=None, text="Is alpha in the east region?"):
        return self.send(caller or self.a, "ask", conversation=conversation, text=text)

    def reply(self, conversation, caller=None, text="Yes."):
        return self.send(caller or self.b, "reply", conversation=conversation, text=text)

    def inbox(self, caller):
        return self.send(caller, "receive")["messages"]

    def permit(self, **changes):
        terms = dict(owner=self.owner, sender=self.a, recipient=self.b, purpose="region-check",
                     duration=30, questions=1, replies=1)
        terms.update(changes)
        return self.talk.permit(**terms)

    def handoff(self, conversation, previous, replacement, owner=None):
        """The host passes the replacement's own channel; an alias with no running worker has none."""
        try:
            client = self.host.worker(replacement)
        except KeyError:
            client = None
        return self.talk.handoff(owner or self.owner, conversation, previous, client and client.channel)

    def refused(self, caller, method, reason, **message):
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.send(caller, method, **message)
        self.assertEqual(self.talk.events[-1]["reason"], reason)


class ConversationTests(Mediated, unittest.TestCase):
    # principle P35.1
    def test_nothing_is_delivered_without_permission(self):
        self.refused(self.a, "ask", "unknown_conversation", conversation="0" * 24, text="hello")
        self.assertEqual(self.inbox(self.b), [])
        # Policy names who may talk. An owner cannot permit anyone else.
        for sender, recipient in ((self.a, self.c), (self.b, self.a), (self.a, self.a)):
            with self.subTest(sender=sender, recipient=recipient), self.assertRaises(PermissionError):
                self.permit(sender=sender, recipient=recipient)
        with self.assertRaises(PermissionError):
            self.permit(owner="backup")

    # principle P35.2
    def test_one_question_and_one_bounded_reply(self):
        conversation = self.permit()
        self.assertEqual(self.ask(conversation), {"sent": True})
        # A reply needs a delivered question; the sender cannot answer itself.
        self.refused(self.b, "reply", "nothing_to_answer", conversation=conversation, text="early")
        self.assertEqual(self.inbox(self.b), [{"conversation": conversation, "kind": "question",
                                              "from": self.a, "text": "Is alpha in the east region?"}])
        self.refused(self.a, "ask", "exhausted", conversation=conversation, text="again?")
        self.assertEqual(self.reply(conversation), {"sent": True})
        self.refused(self.b, "reply", "exhausted", conversation=conversation, text="more")
        self.assertEqual(self.inbox(self.a), [{"conversation": conversation, "kind": "reply",
                                              "from": self.b, "text": "Yes."}])
        # Each message is delivered once.
        self.assertEqual(self.inbox(self.a), [])

    # principle P35
    def test_permission_to_ask_is_not_permission_to_reply(self):
        conversation = self.permit(replies=0)
        self.ask(conversation)
        self.inbox(self.b)
        self.refused(self.b, "reply", "exhausted", conversation=conversation, text="Yes.")

    # principle P35.3
    def test_direction_and_participants_are_fixed(self):
        conversation = self.permit()
        self.ask(conversation)
        self.inbox(self.b)
        # The recipient cannot ask, and a third agent can neither ask, reply nor receive.
        self.refused(self.b, "ask", "wrong_direction", conversation=conversation, text="forward?")
        for method in ("ask", "reply"):
            with self.subTest(method=method):
                self.refused(self.c, method, "not_participant", conversation=conversation, text="hi")
        self.reply(conversation)
        self.assertEqual(self.inbox(self.c), [])

    # principle P35.4
    def test_revocation_withholds_a_pending_reply_and_leaves_assignments_alone(self):
        auth = Authority({(self.owner, self.a, "alpha")}, self.lab.clock)
        tool = MetadataTool(auth, self.host.verify, self.lab.metadata)
        handle = auth.approve(self.owner, worker=self.a, action="metadata.read", resource="alpha",
                              recipient=self.a, duration=30, request_key="read")
        conversation = self.permit()
        self.ask(conversation)
        self.inbox(self.b)
        self.reply(conversation)
        self.talk.revoke(self.owner, conversation)
        # Revocation discards the queued reply, so nothing remains to deliver.
        self.assertEqual(self.inbox(self.a), [])
        self.assertEqual((self.talk.events[-1]["phase"], self.talk.events[-1]["reason"]), ("revoke", "approved"))
        self.refused(self.a, "ask", "closed", conversation=conversation, text="still there?")
        # Communication and resource access are separate authority.
        message = {"handle": handle, "action": "metadata.read", "resource": "alpha"}
        self.assertEqual(self.host.worker(self.a).invoke(tool, message), {"region": "east"})
        with self.assertRaises(PermissionError):
            self.talk.revoke("backup", conversation)

    # principle P35.1
    def test_deadline_ends_the_conversation_at_send_and_delivery(self):
        conversation = self.permit(duration=10)
        self.ask(conversation)
        self.lab.now = 10
        self.assertEqual(self.inbox(self.b), [])
        self.assertEqual(self.talk.events[-1]["reason"], "expired")
        self.refused(self.a, "ask", "expired", conversation=conversation, text="late")

    def test_unverified_or_malformed_messages_are_refused(self):
        conversation = self.permit()
        for message in ({"conversation": conversation}, {"conversation": conversation, "text": 3},
                        {"conversation": conversation, "text": "x" * 2001},
                        {"conversation": conversation, "text": "hi", "to": self.c}):
            with self.subTest(message=message):
                self.refused(self.a, "ask", "malformed_request", **message)
        with self.assertRaises(PermissionError):
            self.talk.ask(object(), {"conversation": conversation, "text": "hi"})
        self.assertEqual(self.talk.events[-1]["reason"], "unverified")
        self.assertEqual(self.inbox(self.b), [])

    def test_permits_are_bounded(self):
        for changes in ({"duration": 0}, {"duration": 301}, {"questions": 0}, {"questions": 11},
                        {"replies": -1}, {"replies": True}, {"purpose": "Bad purpose"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.permit(**changes)

    # principle P35
    def test_audit_records_decisions_but_never_message_text(self):
        conversation = self.permit()
        self.ask(conversation, text="secret-canary")
        self.inbox(self.b)
        self.reply(conversation, text="reply-canary")
        self.inbox(self.a)
        audit = json.dumps(self.talk.events)
        self.assertNotIn("canary", audit)
        self.assertEqual([e["phase"] for e in self.talk.events],
                         ["permit", "ask", "deliver", "reply", "deliver"])
        self.assertTrue(all(e["conversation"] == conversation for e in self.talk.events))


    # principle P35
    def test_replies_never_outnumber_delivered_questions(self):
        conversation = self.permit(questions=1, replies=2)
        self.ask(conversation)
        self.inbox(self.b)
        self.reply(conversation)
        self.inbox(self.a)
        self.refused(self.b, "reply", "nothing_to_answer", conversation=conversation, text="unasked")

    # principle P35
    def test_a_clock_fault_during_receive_keeps_the_inbox(self):
        conversation = self.permit(questions=2)
        self.ask(conversation, text="first")
        self.ask(conversation, text="second")
        for fault in (float("nan"), ValueError):
            with self.subTest(fault=fault):
                def broken():
                    if fault is ValueError:
                        raise ValueError("clock")
                    return fault
                self.talk.clock = broken
                self.refused(self.b, "receive", "invalid_time")
        self.talk.clock = self.lab.clock
        # Nothing was taken or counted while the clock was broken.
        self.refused(self.b, "reply", "nothing_to_answer", conversation=conversation, text="early")
        self.assertEqual([m["text"] for m in self.inbox(self.b)], ["first"])
        self.assertEqual([m["text"] for m in self.inbox(self.b)], ["second"])

    # principle P35.1
    def test_what_ends_between_sending_and_delivery_delivers_nothing(self):
        def lapse():
            self.lab.now = 30

        for end, reason in ((lambda: setattr(self.talk, "policy", frozenset()), "not_permitted"),
                            (lambda: self.talk.revoke(self.owner, conversation), None), (lapse, "expired")):
            for kind in ("question", "reply"):
                with self.subTest(reason=reason, kind=kind):
                    self.setUp()
                    conversation = self.permit()
                    self.ask(conversation)
                    if kind == "reply":
                        self.inbox(self.b)
                        self.reply(conversation)
                    end()
                    self.assertEqual(self.inbox(self.b if kind == "question" else self.a), [])
                    delivery = self.talk.events[-1]
                    self.assertEqual((delivery["phase"], delivery["reason"]),
                                     ("deliver", reason) if reason else ("revoke", "approved"))
                    self.assertEqual(self.kept()[1], 0)

    # principle P35
    def test_a_verifier_fault_delivers_nothing_and_loses_nothing(self):
        self.ask(self.permit())
        verify = self.talk.verify
        for fault in (OSError, RuntimeError):
            with self.subTest(fault=fault), self.assertRaises((PermissionError, fault)):
                def broken(channel):
                    raise fault("verifier down")
                self.talk.verify = broken
                self.inbox(self.b)
            self.assertEqual(self.kept(), (1, 1))
        self.talk.verify = verify
        self.assertEqual(len(self.inbox(self.b)), 1)

    # principle P35
    def test_messages_fit_one_transport_frame(self):
        conversation = self.permit(questions=2)
        # The limit counts encoded bytes, so escaped characters cannot inflate a frame.
        self.refused(self.a, "ask", "malformed_request", conversation=conversation, text="\U0001F600" * 500)
        self.assertEqual(self.ask(conversation, text="x" * (Conversations.LIMIT - 2)), {"sent": True})
        self.assertEqual(self.ask(conversation, text="y" * (Conversations.LIMIT - 2)), {"sent": True})
        # Each receive returns at most one message.
        self.assertEqual(len(self.inbox(self.b)), 1)
        self.assertEqual(len(self.inbox(self.b)), 1)

    # principle P35
    def test_expiry_and_revocation_are_final_and_audited(self):
        conversation = self.permit(duration=10)
        self.lab.now = 10
        self.refused(self.a, "ask", "expired", conversation=conversation, text="late")
        self.lab.now = 5
        self.refused(self.a, "ask", "expired", conversation=conversation, text="after the clock stepped back")
        self.talk.revoke(self.owner, conversation)
        self.assertEqual(self.talk.events[-1]["reason"], "already_ended")
        self.refused(self.a, "ask", "expired", conversation=conversation, text="still")

    def test_revocation_discards_queued_text(self):
        conversation = self.permit()
        self.ask(conversation, text="secret-canary")
        self.talk.revoke(self.owner, conversation)
        self.assertEqual(self.kept(), (1, 0))
        self.assertEqual(self.inbox(self.b), [])

    def test_permits_and_refusals_are_audited_without_message_text(self):
        conversation = self.permit()
        permit = self.talk.events[-1]
        self.assertEqual((permit["sender"], permit["recipient"], permit["purpose"], permit["questions"], permit["replies"]),
                         (self.a, self.b, "region-check", 1, 1))
        self.assertEqual(permit["deadline"], 30)
        with self.assertRaises(PermissionError):
            self.permit(sender=self.b, recipient=self.a)
        self.assertEqual((self.talk.events[-1]["phase"], self.talk.events[-1]["decision"]), ("permit", "deny"))
        with self.assertRaises(PermissionError):
            self.talk.revoke("backup", conversation)
        self.assertEqual((self.talk.events[-1]["phase"], self.talk.events[-1]["reason"]), ("revoke", "not_owner"))
        self.ask(conversation)
        self.assertEqual(self.talk.events[-1]["principal"], self.a)
        for message in ({"conversation": "f" * 24, "text": "hi"}, {"conversation": "x" * 5000, "text": "hi"},
                        {"conversation": conversation, "text": ""}, {"conversation": conversation, "text": "\ud800"}):
            with self.subTest(message=message["conversation"][:8]):
                with self.assertRaises(PermissionError):
                    self.send(self.a, "ask", **message)
                self.assertIsNone(self.talk.events[-1]["conversation"])
                self.assertEqual(self.talk.events[-1]["decision"], "deny")

    def test_a_worker_cannot_talk_to_itself_and_permits_are_typed(self):
        with self.assertRaises(PermissionError):
            self.permit(sender=self.a, recipient=self.a)
        for changes in ({"replies": 11}, {"questions": True}, {"owner": ["operator"]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.permit(**changes)
        self.lab.now = float("nan")
        with self.assertRaises(ValueError):
            self.permit()

    # principle P14.1
    def test_clock_readings_at_or_past_exact_float_limit_are_refused(self):
        for bad in (2 ** 53, 2 ** 53 + 1, 2 ** 60, -2 ** 53, 2.0 ** 53, -(2.0 ** 53), 1e300):
            with self.subTest(op="permit", now=bad):
                self.setUp()
                self.lab.now = bad
                with self.assertRaises(ValueError):
                    self.permit()
            with self.subTest(op="ask", now=bad):
                self.setUp()
                conversation = self.permit()
                self.lab.now = bad
                self.refused(self.a, "ask", "invalid_time", conversation=conversation, text="hi")
        # Positive control: readings below 2**53 are still usable.
        self.setUp()
        self.lab.now = 2 ** 53 - 400
        conversation = self.permit()
        self.assertEqual(self.ask(conversation), {"sent": True})

    def test_a_verifier_outage_refuses_without_identity(self):
        conversation = self.permit()

        def outage(channel):
            raise OSError("verifier down")

        self.talk.verify = outage
        self.refused(self.a, "ask", "unverified", conversation=conversation, text="hi")
        self.assertIsNone(self.talk.events[-1]["principal"])

    # principle P14.1
    def test_any_verifier_fault_refuses_without_identity(self):
        conversation = self.permit()
        for error in (RuntimeError("down"), ValueError("bad"), KeyError("channel")):
            def broken(channel, error=error):
                raise error

            with self.subTest(error=error):
                self.talk.verify = broken
                self.refused(self.a, "ask", "unverified", conversation=conversation, text="hi")
                self.assertIsNone(self.talk.events[-1]["principal"])
                with self.assertRaises(PermissionError):
                    self.handoff(conversation, self.a, self.c)
                self.assertEqual(self.talk.events[-1]["reason"], "unverified")

    # principle P35 P05.3
    def test_only_listed_methods_route_and_a_wrong_one_exchanges_nothing(self):
        self.assertEqual(METHODS, frozenset({"invoke", "request", "surrender", "status", "ask", "reply", "receive",
                                             "invite", "accept", "leave", "discover", "propose", "collect",
                                             "recall", "escalate", "take", "write", "delegate"}))
        with self.assertRaises(ValueError):
            self.host.worker(self.a).invoke(self.talk, {}, "permit")
        with self.assertRaises(ValueError):
            self.host.worker(self.a).invoke(self.talk, {}, "invoke")
        # The channel stays in step for the next call.
        self.assertEqual(self.inbox(self.a), [])



class EngineTests(unittest.TestCase):
    QUIET = set(), lambda: 0, lambda channel: None

    def test_an_unknown_engine_is_refused(self):
        with self.assertRaises(ValueError):
            Conversations(*self.QUIET, engine="other")

    def test_a_subclass_never_gets_python_rules_under_the_name_of_rust(self):
        # PFL-208: only `__new__` selects an engine, and the compiled mediator has its own rules and limit.
        class Forced(Conversations):
            def __init__(self, *args, **options):
                super().__init__(*args, engine="rust", **options)

        class Short(Conversations):
            LIMIT = 10

        class Dropped(Conversations):  # It takes the engine and does not pass it on, so only `__new__` sees it.
            def __init__(self, *args, engine="python"):
                super().__init__(*args)

        for build in (lambda: Forced(*self.QUIET), lambda: Short(*self.QUIET, engine="rust"),
                      lambda: Dropped(*self.QUIET, engine="rust")):
            with self.assertRaisesRegex(ValueError, "^This mediator has no Rust engine$"):
                build()
        self.assertEqual(Short(*self.QUIET).LIMIT, 10)  # The Python engine reads it.
        with self.assertRaisesRegex(ValueError, "^This mediator has only the Rust engine$"):
            _RustConversations(*self.QUIET, engine="python")

    def test_a_subclass_of_the_rust_mediator_replaces_no_rule_and_no_limit(self):
        # Rust would never ask a replaced rule, and a replaced call would never reach Rust.
        for name, value in (("ask", lambda self, channel, message: {"sent": True}), ("_allowed", lambda *_: False),
                            ("_heard", lambda *_: None), ("LIMIT", 10)):
            with self.assertRaisesRegex(TypeError, f"^Rust decides {name}, so a subclass cannot replace it$"):
                type("Mine", (_RustConversations,), {name: value})
            # The same from a parent placed before the Rust class. The class body is empty, and the name still wins.
            parent = type("Parent", (Conversations,), {name: value})
            with self.assertRaisesRegex(TypeError, f"^Rust decides {name}, so a subclass cannot replace it$"):
                type("Mine", (parent, _RustConversations), {})
        type("Named", (_RustConversations,), {"label": "one"})  # A name of its own is no rule.
        type("Named", (type("Plain", (Conversations,), {"label": "one"}), _RustConversations), {})

    def test_a_rule_that_skips_the_class_statement_builds_no_rust_mediator(self):
        # PFL-238: the refusal above ran when the class was made only. A parent whose own hook does not pass the call
        # on skipped it, and so did a rule assigned after the class statement.
        class Quiet:
            def __init_subclass__(cls, **options):
                pass

        for name, value in (("_allowed", lambda *_: False), ("ask", lambda self, channel, message: {"sent": True}),
                            ("LIMIT", 10)):
            late = type("Late", (_RustConversations,), {})
            setattr(late, name, value)
            for mine in (type("Narrow", (Quiet, _RustConversations), {name: value}), late):
                with self.subTest(name=name, mine=mine.__name__):
                    with self.assertRaisesRegex(ValueError, "^This mediator has no Rust engine$"):
                        mine(*self.QUIET, engine="rust")

    def test_a_limit_changed_on_the_class_builds_no_rust_mediator(self):
        # PFL-226: the Python engine reads these from the class. Rust has its own and would ignore a changed one.
        for name, value in (("LIMIT", 10), ("REFERENCE", re.compile("[a-f0-9]{8}"))):
            with self.subTest(name=name), patch.object(Conversations, name, value):
                with self.assertRaisesRegex(ValueError, "^This mediator has no Rust engine$"):
                    Conversations(*self.QUIET, engine="rust")
                self.assertIs(getattr(Conversations(*self.QUIET), name), value)  # The Python engine reads it.


class RelationshipTests(Mediated, unittest.TestCase):
    """P40: under preapproval, workers open, accept and end their own bounded conversations."""

    def invite(self, caller=None, recipient=None, purpose="region-check"):
        return self.send(caller or self.a, "invite", recipient=recipient or self.b, purpose=purpose)["conversation"]

    def accept(self, conversation, caller=None):
        return self.send(caller or self.b, "accept", conversation=conversation)

    def leave(self, conversation, caller):
        return self.send(caller, "leave", conversation=conversation)

    # principle P40
    def test_an_invitation_opens_only_after_acceptance(self):
        conversation = self.invite()
        self.refused(self.a, "ask", "not_accepted", conversation=conversation, text="early")
        self.assertEqual(self.accept(conversation), {"accepted": True})
        self.assertEqual(self.ask(conversation), {"sent": True})
        self.assertEqual([m["text"] for m in self.inbox(self.b)], ["Is alpha in the east region?"])
        self.reply(conversation)
        self.assertEqual([m["text"] for m in self.inbox(self.a)], ["Yes."])

    # principle P40
    def test_only_preapproved_invitations_are_sent(self):
        for caller, recipient, purpose in ((self.a, self.c, "region-check"), (self.b, self.a, "region-check"),
                                           (self.a, self.b, "other-purpose"), (self.c, self.b, "region-check")):
            with self.subTest(caller=caller, recipient=recipient, purpose=purpose):
                self.refused(caller, "invite", "not_preapproved", recipient=recipient, purpose=purpose)
        # Withdrawn policy stops a preapproved invitation.
        self.talk.policy = frozenset()
        self.refused(self.a, "invite", "not_preapproved", recipient=self.b, purpose="region-check")
        self.assertEqual(self.inbox(self.b), [])

    # principle P40
    def test_only_the_invited_worker_accepts(self):
        conversation = self.invite()
        for caller in (self.a, self.c):
            with self.subTest(caller=caller):
                self.refused(caller, "accept", "not_invited", conversation=conversation)
        self.accept(conversation)
        self.refused(self.b, "accept", "not_invited", conversation=conversation)

    # principle P40.1
    def test_either_participant_may_decline_or_end(self):
        declined = self.invite()
        self.assertEqual(self.leave(declined, self.b), {"ended": True})
        self.refused(self.b, "accept", "closed", conversation=declined)
        # A declined invitation frees the preapproval for a new one.
        conversation = self.invite()
        self.accept(conversation)
        self.ask(conversation)
        self.inbox(self.b)
        self.reply(conversation)
        # Ending while a reply waits discards it.
        self.assertEqual(self.leave(conversation, self.a), {"ended": True})
        self.assertEqual(self.inbox(self.a), [])
        self.refused(self.c, "leave", "not_participant", conversation=conversation)
        self.refused(self.b, "leave", "already_ended", conversation=conversation)

    # principle P40.2
    def test_a_replayed_invitation_cannot_reopen_a_relationship(self):
        conversation = self.invite()
        self.accept(conversation)
        self.leave(conversation, self.b)
        self.refused(self.b, "accept", "closed", conversation=conversation)
        self.refused(self.a, "ask", "closed", conversation=conversation, text="still there?")

    # principle P40
    def test_one_open_relationship_per_preapproval(self):
        conversation = self.invite()
        self.refused(self.a, "invite", "already_open", recipient=self.b, purpose="region-check")
        self.accept(conversation)
        self.refused(self.a, "invite", "already_open", recipient=self.b, purpose="region-check")
        self.lab.now = 30
        # Once the first one lapses, the preapproval can be used again.
        self.assertTrue(self.invite())

    # principle P40
    def test_an_invitation_lapses_at_its_deadline(self):
        conversation = self.invite()
        self.lab.now = 30
        self.refused(self.b, "accept", "expired", conversation=conversation)

    # principle P40.3
    def test_ending_one_relationship_leaves_others_usable(self):
        permitted = self.permit(questions=2)
        invited = self.invite()
        self.accept(invited)
        self.leave(invited, self.a)
        self.assertEqual(self.ask(permitted), {"sent": True})
        self.assertEqual([m["conversation"] for m in self.inbox(self.b)], [permitted])

    # principle P40
    def test_relationships_are_audited_without_message_text(self):
        conversation = self.invite()
        invite = self.talk.events[-1]
        self.assertEqual((invite["phase"], invite["principal"], invite["sender"], invite["recipient"], invite["purpose"]),
                         ("invite", self.a, self.a, self.b, "region-check"))
        self.accept(conversation)
        self.assertEqual((self.talk.events[-1]["phase"], self.talk.events[-1]["principal"]), ("accept", self.b))
        self.leave(conversation, self.a)
        self.assertEqual((self.talk.events[-1]["phase"], self.talk.events[-1]["reason"]), ("leave", "approved"))
        for message in ({"recipient": self.b}, {"recipient": "Bad", "purpose": "region-check"},
                        {"recipient": self.b, "purpose": "region-check", "extra": "x"}):
            with self.subTest(message=message), self.assertRaises(PermissionError):
                self.send(self.a, "invite", **message)
            self.assertEqual(self.talk.events[-1]["reason"], "malformed_request")

    # principle P40
    def test_ending_never_depends_on_the_clock(self):
        invited, permitted = self.invite(), self.permit()
        self.lab.now = float("nan")
        self.assertEqual(self.leave(invited, self.b), {"ended": True})
        self.talk.revoke(self.owner, permitted)
        self.assertEqual(self.talk.events[-1]["reason"], "approved")
        self.lab.now = 0
        self.refused(self.b, "accept", "closed", conversation=invited)
        self.refused(self.a, "ask", "closed", conversation=permitted, text="still there?")

    # principle P40
    def test_withdrawn_policy_or_preapproval_stops_everything_after_invite(self):
        for withdraw in ("policy", "preapproval"):
            with self.subTest(withdraw=withdraw):
                self.setUp()
                conversation = self.invite()
                if withdraw == "policy":
                    self.talk.policy = frozenset()
                else:
                    self.talk.preapproved = {}
                self.refused(self.b, "accept", "not_preapproved", conversation=conversation)
        # A relationship already open stops sending and delivering, including queued replies.
        self.setUp()
        conversation = self.invite()
        self.accept(conversation)
        self.ask(conversation)
        self.inbox(self.b)
        self.reply(conversation)
        self.talk.policy = frozenset()
        self.assertEqual(self.inbox(self.a), [])
        self.refused(self.b, "reply", "not_preapproved", conversation=conversation, text="more")

    # principle P40
    def test_the_invited_worker_learns_of_the_invitation_through_the_host(self):
        conversation = self.invite()
        self.assertEqual(self.inbox(self.b), [{"conversation": conversation, "kind": "invitation",
                                              "from": self.a, "text": "region-check"}])
        self.assertEqual(self.inbox(self.c), [])
        self.leave(conversation, self.b)
        # An invitation withdrawn before the recipient looks is never delivered.
        withdrawn = self.invite()
        self.leave(withdrawn, self.a)
        self.assertEqual(self.inbox(self.b), [])

    # principle P40.3
    def test_leaving_purges_only_its_own_queue(self):
        permitted = self.permit(questions=2)
        self.ask(permitted, text="keep-me")
        invited = self.invite()
        self.inbox(self.b)  # the permitted question
        self.inbox(self.b)  # the invitation
        self.accept(invited)
        self.ask(invited, text="drop-me")
        self.ask(permitted, text="keep-me-too")
        self.leave(invited, self.a)
        self.assertEqual(self.kept(), (2, 1))
        self.assertEqual([m["text"] for m in self.inbox(self.b)], ["keep-me-too"])

    # principle P40
    def test_a_participant_cannot_end_an_owner_permitted_conversation(self):
        permitted = self.permit()
        self.ask(permitted)
        self.refused(self.b, "leave", "owner_permitted", conversation=permitted)
        self.assertEqual(len(self.inbox(self.b)), 1)

    # principle P40
    def test_any_clock_fault_refuses_invites_and_acceptances(self):
        conversation = self.invite()
        for fault in (float("nan"), 10 ** 400, RuntimeError, ArithmeticError):
            with self.subTest(fault=fault):
                def broken():
                    if isinstance(fault, type):
                        raise fault("clock")
                    return fault
                self.talk.clock = broken
                self.refused(self.b, "accept", "invalid_time", conversation=conversation)
                self.refused(self.a, "invite", "invalid_time", recipient=self.b, purpose="region-check")
        self.talk.clock = self.lab.clock
        self.assertEqual(self.accept(conversation), {"accepted": True})
        self.talk.clock = lambda: 10 ** 400
        self.assertEqual(self.leave(conversation, self.b), {"ended": True})

    # principle P40
    def test_denied_invites_record_no_requested_terms(self):
        self.refused(self.a, "invite", "not_preapproved", recipient=self.c, purpose="secret-purpose")
        event = self.talk.events[-1]
        self.assertNotIn("secret-purpose", json.dumps(event))
        self.assertNotIn(self.c, json.dumps(event))

    # principle P40
    def test_ended_relationships_do_not_accumulate(self):
        for _ in range(20):
            self.leave(self.invite(), self.a)
        self.assertEqual(self.kept(), (1, 0))

    # principle P40
    def test_preapprovals_are_validated(self):
        for entry in ((self.owner, self.a, self.b, "region-check", 0, 1, 1),
                      (self.owner, self.a, self.a, "region-check", 30, 1, 1),
                      (self.owner, self.a, self.b, "region-check", 30, True, 1), ("x",)):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.mediator(self.policy, {entry})
        # Two entries for one sender, recipient and purpose are ambiguous.
        with self.assertRaises(ValueError):
            self.mediator(self.policy, {
                (self.owner, self.a, self.b, "region-check", 30, 1, 1), ("backup", self.a, self.b, "region-check", 300, 10, 10)})
        with self.assertRaises(TypeError):
            self.talk.preapproved[(self.a, self.b, "region-check")] = (self.owner, self.a, self.b, "region-check", 300, 10, 10)



class HandoffTests(Mediated, unittest.TestCase):
    """P42: an owner moves a conversation to a replacement execution. Nothing carries over by itself."""

    def setUp(self):
        super().setUp()
        self.talk.policy = self.policy | {(self.owner, self.c, self.b)}

    def waiting_reply(self):
        conversation = self.permit(questions=2, replies=2)
        self.ask(conversation)
        self.inbox(self.b)
        self.reply(conversation)  # Queued for A, not yet delivered.
        return conversation

    # principle P42.1 P42.3
    def test_a_handoff_withholds_the_waiting_reply_until_the_owner_discloses_it(self):
        conversation = self.waiting_reply()
        self.handoff(conversation, self.a, self.c)
        # The previous execution can no longer act through the conversation, nor receive the reply.
        self.assertEqual(self.inbox(self.a), [])
        self.refused(self.a, "ask", "not_participant", conversation=conversation, text="again")
        self.assertEqual(self.inbox(self.c), [])
        # A fresh disclosure decision lets the replacement receive it, once.
        self.talk.disclose(self.owner, conversation)
        self.assertEqual([m["text"] for m in self.inbox(self.c)], ["Yes."])
        self.assertEqual(self.inbox(self.c), [])
        # The replacement continues within the original counts and deadline, without repeating work.
        self.assertEqual(self.ask(conversation, caller=self.c, text="And beta?"), {"sent": True})
        self.refused(self.c, "ask", "exhausted", conversation=conversation, text="third")

    # principle P42.5
    def test_only_the_owner_hands_off_a_live_conversation_to_a_permitted_worker(self):
        conversation = self.waiting_reply()
        for owner, previous, replacement in (("someone-else", self.a, self.c), (self.owner, self.c, self.a),
                                             (self.owner, self.a, self.b), (self.owner, self.a, "worker-d"),
                                             (self.owner, self.a, self.a)):
            with self.subTest(owner=owner, previous=previous, replacement=replacement):
                with self.assertRaises(PermissionError):
                    self.handoff(conversation, previous, replacement, owner=owner)
        with self.assertRaises(PermissionError):
            self.talk.disclose("someone-else", conversation)
        # An expired conversation cannot be reopened by a handoff.
        self.lab.now = 30
        with self.assertRaises(PermissionError):
            self.handoff(conversation, self.a, self.c)
        self.assertEqual(self.talk.events[-1]["reason"], "expired")

    def test_a_place_goes_only_to_a_running_verified_execution(self):
        conversation = self.waiting_reply()
        self.host.retire(self.c)
        for replacement in (self.c, "worker-d"):
            with self.subTest(replacement=replacement), self.assertRaises(PermissionError):
                self.handoff(conversation, self.a, replacement)
            self.assertEqual(self.talk.events[-1]["reason"], "unverified")

    def test_withdrawn_policy_stops_the_replacement_and_its_disclosure(self):
        conversation = self.waiting_reply()
        self.handoff(conversation, self.a, self.c)
        self.talk.policy = self.policy  # The owner may no longer let C ask B.
        with self.assertRaises(PermissionError):
            self.talk.disclose(self.owner, conversation)
        self.assertEqual(self.talk.events[-1]["reason"], "not_permitted")
        self.refused(self.c, "ask", "not_permitted", conversation=conversation, text="And beta?")
        self.assertEqual(self.inbox(self.c), [])

    def test_a_replacement_answers_only_questions_it_is_shown(self):
        self.talk.policy = self.policy | {(self.owner, self.a, self.c)}
        seen = self.permit(questions=2, replies=2)
        self.ask(seen)
        self.inbox(self.b)  # B saw the question; C never will.
        self.handoff(seen, self.b, self.c)
        self.refused(self.c, "reply", "nothing_to_answer", conversation=seen, text="Yes.")
        # A question still queued at the handoff is held, disclosed and then answerable.
        queued = self.permit(questions=2, replies=2)
        self.ask(queued)
        self.handoff(queued, self.b, self.c)
        self.talk.disclose(self.owner, queued)
        self.assertEqual([m["kind"] for m in self.inbox(self.c)], ["question"])
        self.assertEqual(self.reply(queued, caller=self.c), {"sent": True})

    def test_disclosure_after_the_deadline_is_refused(self):
        conversation = self.waiting_reply()
        self.handoff(conversation, self.a, self.c)
        self.lab.now = 30
        with self.assertRaises(PermissionError):
            self.talk.disclose(self.owner, conversation)
        self.assertEqual(self.talk.events[-1]["reason"], "expired")

    def test_reinviting_after_a_handed_off_relationship_lapses_records_what_was_withheld(self):
        conversation = self.send(self.a, "invite", recipient=self.b, purpose="region-check")["conversation"]
        self.send(self.b, "accept", conversation=conversation)
        self.ask(conversation)
        self.inbox(self.b)
        self.reply(conversation)
        self.handoff(conversation, self.a, self.c)
        self.lab.now = 30
        self.send(self.a, "invite", recipient=self.b, purpose="region-check")
        event = next(e for e in reversed(self.talk.events) if e["phase"] == "invite")
        self.assertEqual((event["reason"], event["withheld"]), ("approved", 1))

    # principle P42
    def test_revoking_after_a_handoff_withholds_the_reply_for_good(self):
        conversation = self.waiting_reply()
        self.handoff(conversation, self.a, self.c)
        self.talk.revoke(self.owner, conversation)
        with self.assertRaises(PermissionError):
            self.talk.disclose(self.owner, conversation)
        self.assertEqual(self.inbox(self.c), [])
        self.assertTrue(all("Yes." not in repr(event) for event in self.talk.events))


class ObligationTests(Mediated, unittest.TestCase):
    """P43: a reply outlives the execution that asked for it, without carrying over its authority."""

    def setUp(self):
        super().setUp()
        self.talk.policy = self.policy | {(self.owner, self.c, self.b)}
        self.auth = Authority({(self.owner, self.a, "alpha")}, self.lab.clock)
        self.tool = MetadataTool(self.auth, self.host.verify, self.lab.metadata)
        self.handle = self.auth.approve(self.owner, worker=self.a, action="metadata.read", resource="alpha",
                                        recipient=self.a, duration=30, request_key="read")
        self.conversation = self.permit()
        self.ask(self.conversation)
        self.inbox(self.b)
        self.host.retire(self.a)  # The requester exits before the specialist answers.
        self.reply(self.conversation)

    # principle P43.1 P43.2 P43.3
    def test_a_fresh_execution_resumes_the_obligation_once(self):
        self.handoff(self.conversation, self.a, self.c)
        self.talk.disclose(self.owner, self.conversation)
        # The same event arriving again resumes nothing twice.
        with self.assertRaises(PermissionError):
            self.handoff(self.conversation, self.a, self.c)
        with self.assertRaises(PermissionError):
            self.talk.disclose(self.owner, self.conversation)
        self.assertEqual(self.inbox(self.c), [{"conversation": self.conversation, "kind": "reply",
                                               "from": self.b, "text": "Yes."}])
        self.assertEqual(self.inbox(self.c), [])
        # The replacement holds none of the previous execution's assignments.
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.host.worker(self.c).invoke(self.tool, {"handle": self.handle, "action": "metadata.read",
                                                        "resource": "alpha"})

    # principle P43.4
    def test_revocation_withholds_the_reply_and_keeps_the_obligation_for_review(self):
        self.handoff(self.conversation, self.a, self.c)
        self.talk.revoke(self.owner, self.conversation)
        with self.assertRaises(PermissionError):
            self.talk.disclose(self.owner, self.conversation)
        self.assertEqual(self.inbox(self.c), [])
        # The owner's record keeps the unresolved obligation: how much was withheld, never its text.
        event = self.talk.events[-2]
        self.assertEqual((event["phase"], event["reason"], event["withheld"]), ("revoke", "approved", 1))
        self.assertTrue(all("Yes." not in repr(event) for event in self.talk.events))

    # principle P43
    def test_a_refused_handoff_neither_succeeds_nor_discards_the_obligation(self):
        for replacement in ("worker-d", self.b):
            with self.subTest(replacement=replacement), self.assertRaises(PermissionError):
                self.handoff(self.conversation, self.a, replacement)
        self.handoff(self.conversation, self.a, self.c)
        self.talk.disclose(self.owner, self.conversation)
        self.assertEqual([m["text"] for m in self.inbox(self.c)], ["Yes."])

    # principle P43
    def test_revoking_without_a_handoff_also_records_what_was_withheld(self):
        self.talk.revoke(self.owner, self.conversation)
        self.assertEqual(self.talk.events[-1]["withheld"], 1)


class RetirementTests(Mediated, unittest.TestCase):
    """P45: a planned retirement never abandons an obligation."""

    def setUp(self):
        super().setUp()
        self.talk.policy = self.policy | {(self.owner, self.c, self.b)}
        self.conversation = self.permit()
        self.ask(self.conversation)
        self.inbox(self.b)
        self.reply(self.conversation)  # The reply arrives between registration and the planned exit.

    def verifies(self, alias):
        return self.host.verify(self.host.worker(alias).channel) == alias

    # principle P45.1 P45.2
    def test_retirement_waits_until_another_execution_accepts_the_obligation(self):
        with self.assertRaisesRegex(RuntimeError, "^Unresolved obligations$"):
            self.host.retire(self.a, settled=self.talk.retire)
        self.assertTrue(self.verifies(self.a))
        self.handoff(self.conversation, self.a, self.c)
        self.host.retire(self.a, settled=self.talk.retire)
        self.assertIsNone(self.host.worker(self.a))
        self.talk.disclose(self.owner, self.conversation)
        self.assertEqual([m["text"] for m in self.inbox(self.c)], ["Yes."])
        # A duplicate delivery commits nothing twice, and waiting never extended the deadline.
        with self.assertRaises(PermissionError):
            self.talk.disclose(self.owner, self.conversation)
        self.assertEqual(self.inbox(self.c), [])
        self.lab.now = 30
        self.refused(self.c, "ask", "expired", conversation=self.conversation, text="Still there?")

    # principle P45.3
    def test_retirement_is_refused_when_confirmation_is_unavailable(self):
        def unavailable(alias):
            raise OSError("registry unavailable")

        for settled in (unavailable, lambda alias: "yes", lambda alias: None):
            with self.subTest(settled=settled), self.assertRaisesRegex(RuntimeError, "^Unresolved obligations$"):
                self.host.retire(self.a, settled=settled)
        # Nothing was reported as handed off, and nothing was discarded.
        self.assertTrue(self.verifies(self.a))
        self.assertEqual([m["text"] for m in self.inbox(self.a)], ["Yes."])

    def test_a_held_reply_blocks_retirement_of_the_place_it_waits_for(self):
        self.handoff(self.conversation, self.a, self.c)
        self.lab.now = 30  # The conversation lapses with the reply still held for C's place.
        with self.assertRaisesRegex(RuntimeError, "^Unresolved obligations$"):
            self.host.retire(self.c, settled=self.talk.retire)
        self.talk.revoke(self.owner, self.conversation)
        self.host.retire(self.c, settled=self.talk.retire)

    def test_an_execution_cleared_to_retire_takes_no_new_place(self):
        # Between the check and the exit, the execution still verifies; the mediator must not hand it work.
        self.assertIs(self.talk.retire(self.c), True)
        with self.assertRaises(PermissionError):
            self.handoff(self.conversation, self.a, self.c)
        self.assertEqual(self.talk.events[-1]["reason"], "retired")
        with self.assertRaises(PermissionError):
            self.permit(sender=self.c)
        self.assertEqual(self.inbox(self.c), [])

    # principle P45
    def test_an_execution_with_nothing_outstanding_retires(self):
        self.host.retire(self.c, settled=self.talk.retire)
        self.assertIsNone(self.host.worker(self.c))
        # A reply left in a lapsed conversation is still unresolved until the owner closes it on the record.
        self.lab.now = 30
        with self.assertRaisesRegex(RuntimeError, "^Unresolved obligations$"):
            self.host.retire(self.a, settled=self.talk.retire)
        self.talk.revoke(self.owner, self.conversation)
        self.assertEqual(self.talk.events[-1]["withheld"], 1)
        self.host.retire(self.a, settled=self.talk.retire)
        # A clock fault confirms nothing.
        self.lab.now = float("nan")
        with self.assertRaisesRegex(RuntimeError, "^Unresolved obligations$"):
            self.host.retire(self.b, settled=self.talk.retire)


class ActivationTests(unittest.TestCase):
    """P44: two executions of one organizational agent share no authority or context by default."""

    engine = "python"

    def setUp(self):
        self.lab = Scenario()
        self.owner, self.a, self.b, self.c = self.lab.owner, "worker-a", "worker-b", "worker-c"
        identity = ("spiffe://lab.test", "sales")
        self.host = Host(lambda alias: LocalWorker(), agents={identity: "agent-sales"})
        self.addCleanup(self.host.close)
        for alias in (self.a, self.b):
            self.host.start(alias, identity=identity)
        self.identity = identity
        self.auth = Authority({(self.owner, self.a, "alpha"), (self.owner, self.b, "beta")}, self.lab.clock)
        self.tool = MetadataTool(self.auth, self.host.verify, self.lab.metadata)
        self.handles = {worker: self.auth.approve(self.owner, worker=worker, action="metadata.read",
                                                  resource=resource, recipient=worker, duration=30,
                                                  request_key="commission-" + worker)
                        for worker, resource in ((self.a, "alpha"), (self.b, "beta"))}

    def call(self, worker, method, **message):
        return self.host.worker(worker).invoke(self.tool, message, method)

    # principle P44.1 P47.1
    def test_executions_of_one_agent_cannot_see_or_use_each_others_commission(self):
        self.assertEqual(self.host.agent(self.a), self.host.agent(self.b))
        for worker, other in ((self.a, self.b), (self.b, self.a)):
            with self.subTest(worker=worker):
                self.assertEqual(self.call(worker, "status", handle=self.handles[worker]), {"active": True})
                for method, extra in (("status", {}), ("invoke", {"action": "metadata.read", "resource": "beta"})):
                    with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                        self.call(worker, method, handle=self.handles[other], **extra)
        # An event that starts another execution of the agent gives it nothing.
        self.host.start(self.c, identity=self.identity)
        for handle in self.handles.values():
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                self.call(self.c, "status", handle=handle)
        talk = Conversations(set(), self.lab.clock, self.host.verify, engine=self.engine)
        self.assertEqual(self.host.worker(self.c).invoke(talk, {}, "receive"), {"messages": []})

    # principle P44.2 P44.3
    def test_only_a_permitted_finding_crosses_and_revocation_withholds_the_reply(self):
        talk = Conversations({(self.owner, self.a, self.b)}, self.lab.clock, self.host.verify, engine=self.engine)

        def send(worker, method, **message):
            return self.host.worker(worker).invoke(talk, message, method)

        conversation = talk.permit(self.owner, self.a, self.b, "region-check", 30)
        send(self.a, "ask", conversation=conversation, text="Is beta in the west region?")
        self.assertEqual([m["text"] for m in send(self.b, "receive")["messages"]], ["Is beta in the west region?"])
        # B answers from its own commission; A never gets B's handle or a read of beta.
        self.assertEqual(self.call(self.b, "invoke", handle=self.handles[self.b], action="metadata.read",
                                   resource="beta"), {"region": "west"})
        send(self.b, "reply", conversation=conversation, text="Yes.")
        self.assertEqual([m["text"] for m in send(self.a, "receive")["messages"]], ["Yes."])
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.call(self.a, "invoke", handle=self.handles[self.b], action="metadata.read", resource="beta")
        # A second exchange is revoked before release: the pending reply is withheld.
        second = talk.permit(self.owner, self.a, self.b, "region-check", 30)
        send(self.a, "ask", conversation=second, text="And alpha?")
        send(self.b, "receive")
        send(self.b, "reply", conversation=second, text="No.")
        talk.revoke(self.owner, second)
        self.assertEqual(send(self.a, "receive"), {"messages": []})

if __name__ == "__main__":
    unittest.main()
