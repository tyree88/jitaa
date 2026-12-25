"""Rehearse the installed packages. rust/package.sh runs this outside the checkout with `python -I`."""
import copy
import subprocess
import sys
import unittest
from time import monotonic
from unittest.mock import patch

import _ephemeral_authorization
import _rust_authority
import authorization

STALE = "--stale"


def named(channel):
    """The worker that a channel proves. Here a channel is the worker's name. A real host verifies it."""
    return channel


class Host:
    """One generation of a trusted host on the installed Rust engine, with a provider that counts its calls."""

    def __init__(self):
        self.authority = authorization.Authority({("owner", "agent", "item")}, monotonic, engine="rust")
        self.calls = 0

    def approve(self, key):
        return self.authority.approve_read("owner", worker="agent", resource="item", duration=60, request_key=key)

    def read(self, handle, during=lambda: None):
        try:
            with self.authority.reading(lambda: "agent", handle, "item"):
                self.calls += 1
                during()
                return "east"
        except PermissionError:
            return "denied"

    def compiled(self, handle):
        return self.authority._host.state(handle)


class InstalledTests(unittest.TestCase):
    def test_both_packages_come_from_this_environment(self):
        for package in (authorization, _rust_authority, _ephemeral_authorization):
            self.assertTrue(package.__file__.startswith(sys.prefix), package.__file__)
        # Every compiled class. A new one needs a rehearsal here first. No installed module uses Workers.
        self.assertEqual({name for name, value in vars(_ephemeral_authorization).items() if isinstance(value, type)},
                         {"Conversations", "Declassifier", "Host", "Task", "Workers"})

    def test_task_ending(self):
        host = Host()
        task = host.authority.task("owner")
        handle = host.authority.approve_read("owner", worker="agent", resource="item", duration=60,
                                             request_key="scoped", task=task)
        host.authority.end_task("owner", task)
        self.assertEqual((host.read(handle), host.calls), ("denied", 0))

    def test_read_cancel_restart_and_approve_again(self):
        host = Host()
        self.assertIs(type(host.authority._host), _ephemeral_authorization.Host)
        handle = host.approve("first")
        self.assertEqual((host.read(handle), host.calls), ("east", 1))

        def cancel():
            host.authority.close("owner", handle, "cancelled")

        self.assertEqual((host.read(handle, cancel), host.calls), ("denied", 2))  # The provider ran. Nothing left.
        self.assertEqual((host.read(handle), host.calls), ("denied", 2))
        self.assertEqual(host.compiled(handle), "cancelled")

        live = host.approve("second")
        self.assertEqual((host.read(live), host.calls, host.compiled(live)), ("east", 3, "active"))
        # A new process is a new host. It knows neither handle, and approves the same request afresh.
        for stale in (handle, live):
            restarted = subprocess.run([sys.executable, "-I", __file__, STALE], input=stale, text=True,
                                       capture_output=True, timeout=60)
            self.assertEqual((restarted.stdout, restarted.returncode), ("denied 0 unknown_assignment east 1 denied 1", 0))

    def test_the_mediator_delivers_a_question_and_nothing_after_the_owner_revokes(self):
        talk = authorization.Conversations({("owner", "agent", "peer")}, monotonic, named, engine="rust")
        self.assertIs(type(talk._native), _ephemeral_authorization.Conversations)
        conversation = talk.permit("owner", "agent", "peer", "region-check", 60)
        talk.ask("agent", {"conversation": conversation, "text": "east?"})
        self.assertEqual([message["text"] for message in talk.receive("peer", {})["messages"]], ["east?"])
        talk.revoke("owner", conversation)
        with self.assertRaises(PermissionError):
            talk.reply("peer", {"conversation": conversation, "text": "yes"})
        self.assertEqual((talk.events[-1]["reason"], talk.receive("agent", {})["messages"]), ("closed", []))

    def test_the_disclosure_gate_releases_one_answer_once(self):
        gate = authorization.Declassifier({("agent", "peer", "order", "stock", "at-least", 3)}, monotonic, named,
                                          engine="rust")
        self.assertIs(type(gate._native), _ephemeral_authorization.Declassifier)
        proposal = {"evidence": gate.record("stock", 5, "agent"), "transform": "at-least", "recipient": "peer",
                    "purpose": "order", "output": "true"}
        decision = {"decision": gate.propose("agent", proposal)["decision"]}
        self.assertIs(gate.collect("peer", decision)["output"], True)
        with self.assertRaises(PermissionError):
            gate.collect("peer", decision)
        self.assertEqual(gate.events[-1]["reason"], "already_collected")

    def test_a_commissioned_specialist_publishes_one_finding_to_its_recipient(self):
        authority = authorization.Authority({("owner", "region-check", "item")}, monotonic, engine="rust")
        self.assertIs(type(authority._host), _ephemeral_authorization.Host)
        authority.route({"region-check": ("discovery", "reviewer")})
        proposal = ("discovery", "region-check", "item", "reviewer", "metadata.read")
        self.assertIsNone(authority.commission("owner", "declined", proposal, allow=False, seconds=60))
        worker, handle, _, _ = authority.commission("owner", "approved", proposal, allow=True, seconds=60)
        authority.launch("owner", handle)
        authority.claim(handle, "channel")
        authority.bind(handle, worker)
        with self.assertRaises(PermissionError):  # Asked before the read, so a finding for anyone else spends none.
            authority.addressed(handle, "agent")
        authority.addressed(handle, "reviewer")
        with authority.reading(lambda: worker, handle, "item") as read:
            pass
        authority.publish(handle, worker, "reviewer", read, "east", "east")
        self.assertEqual(authority._host.state(handle), "completed")
        with self.assertRaises(PermissionError):
            authority.publish(handle, worker, "reviewer", read, "east", "east")

    def test_a_changed_limit_or_a_copy_stops_every_rust_class(self):
        # PFL-238: the installed files hold the table of Rust's own limits and the rule that asks it at each call.
        rust = {"engine": "rust"}
        cases = ((authorization.Authority, "authority", "ESCALATION_LIMIT",
                  lambda: authorization.Authority(set(), monotonic, **rust), lambda made: made.route({})),
                 (authorization.Conversations, "mediator", "LIMIT",
                  lambda: authorization.Conversations(set(), monotonic, named, **rust),
                  lambda made: made.receive("peer", {})),
                 (authorization.Declassifier, "declassifier", "MAX_AGE",
                  lambda: authorization.Declassifier(set(), monotonic, named, **rust),
                  lambda made: made.record("stock", 5, "agent")))
        for owner, kind, limit, start, call in cases:
            with self.subTest(kind=kind):
                made, shipped = start(), authorization._RUST[owner][limit]
                with self.assertRaisesRegex(TypeError, "^A copy would share the compiled object$"):
                    copy.copy(made)
                for changed in (shipped + 1, float(shipped)):  # The second only says that it is the shipped one.
                    with patch.object(owner, limit, changed):
                        for stopped in (start, lambda: call(made)):  # A new one, and a call of the one that exists.
                            with self.assertRaisesRegex(ValueError, f"^This {kind} has no Rust engine$"):
                                stopped()
                        self.assertEqual(getattr(made, limit), shipped)  # Rust's own, not what the class says now.
                call(made)  # As shipped again, it decides again.


def restart(stale):
    host = Host()
    print(host.read(stale), host.calls, host.authority.events[-1]["reason"], end=" ")
    print(host.read(host.approve("second")), host.calls, host.read(stale), host.calls, end="")


if __name__ == "__main__":
    restart(sys.stdin.read()) if sys.argv[1:] == [STALE] else unittest.main()
