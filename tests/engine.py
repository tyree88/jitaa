"""Prove which engine decided in a suite that runs on either one."""

import sys
from collections import Counter
from os import environ
from unittest.mock import patch

from authorization import Authority
from test_authorization import AuthorizationCases
from workers import ENGINE

OPEN = Authority.__init__


def asked(event):
    """A read decision that an engine made. The host denies a bad message, clock, channel or connection by itself."""
    return (event["phase"] in ("invoke", "release") and event["operation"] != "metadata.write"
            and (event["assignment"] or event["reason"] == "unknown_assignment")
            and event["reason"] not in ("clock_unavailable", "authority_unavailable"))


class Compiled:
    """Pass every call through to the compiled host. Keep what it approved and how it answered each check."""

    def __init__(self, native):
        self.native, self.approved, self.answers = native, [], []

    def __getattr__(self, call):
        return getattr(self.native, call)

    def approve(self, *args):
        receipt = self.native.approve(*args)
        self.approved.append(receipt[1])
        return receipt

    def authorize(self, phase, worker, handle, action, resource, request_id, *rest):
        reason = self.native.authorize(phase, worker, handle, action, resource, request_id, *rest)
        self.answers.append((phase, request_id, reason))
        return reason


class EngineProof:
    """Put this before the test class. Every authority that a test opens is watched, in any helper that opens it."""

    def setUp(self):
        self.assertEqual(ENGINE, environ.get("EPHEMERAL_ENGINE", "python"), "The host ignored the engine it was given")
        self.opened = getattr(self, "opened", [])  # Some tests set up again for each of their cases.

        def opening(authority, *args, **options):
            OPEN(authority, *args, **options)
            if authority._engine == "rust":
                native = authority._native_host
                self.assertIs(type(native), sys.modules["_ephemeral_authorization"].Host)
                authority._native_host = Compiled(native)
            self.opened.append(authority)

        self.enterContext(patch.object(Authority, "__init__", opening))
        super().setUp()
        self.addCleanup(self.check_engine)

    def check_engine(self):
        """Rust gave every approval, read decision and reason in the log. With Python selected it is not loaded."""
        for authority in self.opened:
            grants = {e["assignment"] for e in authority.events if (e["phase"], e["decision"]) == ("approve", "allow")}
            checks = Counter((e["phase"], e["request_id"], e["reason"]) for e in authority.events if asked(e))
            if not grants and not checks:
                continue
            self.assertEqual(authority._engine, ENGINE, "Another engine decided")
            if ENGINE == "rust":
                self.assertLessEqual(grants, set(authority._native_host.approved), "Rust did not give an approval")
                self.assertLessEqual(checks, Counter(authority._native_host.answers), "Rust did not make a decision")
        if ENGINE == "python":
            self.assertNotIn("_ephemeral_authorization", sys.modules)

    def answers(self, authority):
        """What the compiled host answered, in order. Python has none."""
        return [(phase, reason) for phase, _, reason in authority._native_host.answers] if ENGINE == "rust" else []

    def assert_decided(self, authority, *expected):
        """Exactly these compiled decisions were made, or none when Python is selected."""
        self.assertEqual(self.answers(authority), list(expected) if ENGINE == "rust" else [])


class EngineCases(EngineProof, AuthorizationCases):
    """The shared cases for a real worker runtime, on the selected engine."""

    def open_authority(self):
        return Authority(self.permissions, self.lab.clock, engine=ENGINE)

    def test_a_changed_registry_entry_denies_the_pinned_assignment(self):
        if ENGINE == "python":
            return super().test_a_changed_registry_entry_denies_the_pinned_assignment()
        # Rust keeps its own registry, so a change behind the setter shows as a disagreement. It still reads nothing.
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1")
        with patch.dict(self.auth._capabilities, {"metadata-region@1": self.BROAD}):
            self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")

    def test_the_selected_engine_decides_identity_and_revocation(self):
        self.permissions.add((self.owner, "worker-c", "alpha"))
        self.restart_authority()
        provider, first = self.tool.provider, self.approval()
        self.assertEqual(self.read(first), {"region": "east"})
        self.denied(first, caller=self.b)

        def cancel_during_read(resource, request_id):
            result = provider(resource, request_id)
            self.auth.close(self.owner, first, "cancelled")
            return result

        with patch.object(self.tool, "provider", cancel_during_read), self.assertRaises(PermissionError):
            self.read(first)
        self.denied(first)
        self.host.retire(self.a)
        self.host.start("worker-c")
        self.denied(first, caller="worker-c")
        fresh = self.approval(worker="worker-c", recipient="worker-c", request_key="fresh")
        self.assertEqual(self.read(fresh, caller="worker-c"), {"region": "east"})
        self.assertEqual(len(self.lab.calls), 3)
        self.assert_decided(
            self.auth, ("invoke", "approved"), ("release", "approved"), ("invoke", "wrong_worker"),
            ("invoke", "approved"), ("release", "cancelled"), ("invoke", "cancelled"), ("invoke", "wrong_worker"),
            ("invoke", "approved"), ("release", "approved"))
