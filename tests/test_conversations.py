"""P35: agents communicate only through host-mediated, temporary permission."""

import json
import unittest

from authorization import METHODS, Authority, Conversations, MetadataTool
from workers import Host
from scenario import LocalWorker, Scenario


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.lab = Scenario()
        self.owner = self.lab.owner
        self.a, self.b, self.c = "worker-a", "worker-b", "worker-c"
        self.host = Host(lambda alias: LocalWorker())
        self.addCleanup(self.host.close)
        for alias in (self.a, self.b, self.c):
            self.host.start(alias)
        self.policy = {(self.owner, self.a, self.b), (self.owner, self.a, self.a)}
        self.talk = Conversations(self.policy, self.lab.clock, self.host.verify)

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

    def refused(self, caller, method, reason, **message):
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.send(caller, method, **message)
        self.assertEqual(self.talk.events[-1]["reason"], reason)

    def test_nothing_is_delivered_without_permission(self):
        self.refused(self.a, "ask", "unknown_conversation", conversation="0" * 24, text="hello")
        self.assertEqual(self.inbox(self.b), [])
        # Policy names who may talk. An owner cannot permit anyone else.
        for sender, recipient in ((self.a, self.c), (self.b, self.a), (self.a, self.a)):
            with self.subTest(sender=sender, recipient=recipient), self.assertRaises(PermissionError):
                self.permit(sender=sender, recipient=recipient)
        with self.assertRaises(PermissionError):
            self.permit(owner="backup")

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

    def test_permission_to_ask_is_not_permission_to_reply(self):
        conversation = self.permit(replies=0)
        self.ask(conversation)
        self.inbox(self.b)
        self.refused(self.b, "reply", "exhausted", conversation=conversation, text="Yes.")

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


    def test_replies_never_outnumber_delivered_questions(self):
        conversation = self.permit(questions=1, replies=2)
        self.ask(conversation)
        self.inbox(self.b)
        self.reply(conversation)
        self.inbox(self.a)
        self.refused(self.b, "reply", "nothing_to_answer", conversation=conversation, text="unasked")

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

    def test_messages_fit_one_transport_frame(self):
        conversation = self.permit(questions=2)
        # The limit counts encoded bytes, so escaped characters cannot inflate a frame.
        self.refused(self.a, "ask", "malformed_request", conversation=conversation, text="\U0001F600" * 500)
        self.assertEqual(self.ask(conversation, text="x" * (Conversations.LIMIT - 2)), {"sent": True})
        self.assertEqual(self.ask(conversation, text="y" * (Conversations.LIMIT - 2)), {"sent": True})
        # Each receive returns at most one message.
        self.assertEqual(len(self.inbox(self.b)), 1)
        self.assertEqual(len(self.inbox(self.b)), 1)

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
        self.assertNotIn("secret-canary", repr(self.talk._inbox))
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

    def test_a_verifier_outage_refuses_without_identity(self):
        conversation = self.permit()

        def outage(channel):
            raise OSError("verifier down")

        self.talk.verify = outage
        self.refused(self.a, "ask", "unverified", conversation=conversation, text="hi")
        self.assertIsNone(self.talk.events[-1]["principal"])

    def test_only_seven_methods_route_and_a_wrong_one_exchanges_nothing(self):
        self.assertEqual(METHODS, frozenset({"invoke", "request", "surrender", "status", "ask", "reply", "receive"}))
        with self.assertRaises(ValueError):
            self.host.worker(self.a).invoke(self.talk, {}, "permit")
        with self.assertRaises(ValueError):
            self.host.worker(self.a).invoke(self.talk, {}, "invoke")
        # The channel stays in step for the next call.
        self.assertEqual(self.inbox(self.a), [])


if __name__ == "__main__":
    unittest.main()
