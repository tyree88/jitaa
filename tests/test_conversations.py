"""P35: agents communicate only through host-mediated, temporary permission."""

import json
import unittest

from authorization import Authority, Conversations, MetadataTool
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
        self.talk = Conversations({(self.owner, self.a, self.b)}, self.lab.clock, self.host.verify)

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
        self.refused(self.a, "ask", "unknown_conversation", conversation="made-up", text="hello")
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
        self.assertEqual(self.inbox(self.a), [])
        self.assertEqual(self.talk.events[-1]["reason"], "closed")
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


if __name__ == "__main__":
    unittest.main()
