"""Prove which engine decided in a suite that runs on either one."""

import sys
from os import environ
from unittest.mock import patch

from authorization import Authority
from test_authorization import AuthorizationCases
from workers import ENGINE, bindings

if ENGINE == "rust":
    import _rust_authority
    from _ephemeral_authorization import Host as Compiled
    from _rust_authority import RustAuthority
    from rust_binding_suite import Inspected, RustAuthorizationTests


class EngineProof:
    """Put this before the test class. Every authority that a test opens is watched, in any helper that opens it."""

    def setUp(self):
        self.assertEqual(ENGINE, environ.get("EPHEMERAL_ENGINE", "python"), "The host ignored the engine it was given")
        # Some tests set up again for each of their cases.
        self.opened, self.by_rust = getattr(self, "opened", []), getattr(self, "by_rust", [])

        def watch(engine):
            opening = engine.__init__

            def opened(authority, *args, **policy):
                opening(authority, *args, **policy)
                self.opened.append(authority)

            self.enterContext(patch.object(engine, "__init__", opened))

        def compiled(permissions, log, clock):
            def record(event):
                log(event)
                self.by_rust.append(event)

            return Compiled(permissions, record, clock)

        watch(Authority)
        if ENGINE == "rust":
            watch(RustAuthority)
            self.enterContext(patch.object(_rust_authority, "Host", compiled))
        super().setUp()
        self.addCleanup(self.check_engine)

    def check_engine(self):
        """The compiled host itself wrote every record in the log. With Python selected it is not even loaded."""
        if ENGINE == "python":
            self.assertNotIn("_ephemeral_authorization", sys.modules)
            return
        by_rust = {id(event) for event in self.by_rust}
        for authority in self.opened:
            others = [event for event in authority.events if id(event) not in by_rust]
            self.assertEqual(others, [], "Another engine decided")

    def decisions(self, authority):
        """Each decision on a read, in order."""
        return [(event["phase"], event["reason"]) for event in authority.events
                if event["phase"] in ("invoke", "release") and event["operation"] != "metadata.write"]

    def assert_decided(self, authority, *expected):
        self.assertEqual(self.decisions(authority), list(expected))


class EngineCases(EngineProof, AuthorizationCases):
    """The shared cases for a real worker runtime, on the selected engine."""

    def open_authority(self):
        if ENGINE == "rust":
            return Inspected(self.permissions, self.lab.clock)
        return Authority(self.permissions, self.lab.clock, engine=ENGINE)

    def bindings(self):
        return bindings()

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


if ENGINE == "rust":
    # The binding suite names, for each of these, the Rust test of the same rule or the rule Rust still lacks (#131).
    for name in (*RustAuthorizationTests.NOT_SHARED, *RustAuthorizationTests.REFUSED):
        setattr(EngineCases, name, None)
