"""Prove which engine decided in a suite that runs on either one."""

import sys
from os import environ
from unittest.mock import patch

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Authority
from test_authorization import AuthorizationCases
import workers
from workers import ENGINE, bindings

if ENGINE == "rust":
    import _rust_authority
    from _ephemeral_authorization import Host as Compiled, Workers
    from _rust_authority import RustAuthority
    from rust_binding_suite import Inspected, RustAuthorizationTests


class EngineProof:
    """Put this before the test class. Every authority that a test opens is watched, in any helper that opens it."""

    def setUp(self):
        self.assertEqual(ENGINE, environ.get("EPHEMERAL_ENGINE", "python"), "The host ignored the engine it was given")
        # Some tests set up again for each of their cases.
        self.opened, self.by_rust = getattr(self, "opened", []), getattr(self, "by_rust", [])

        self.hosts = getattr(self, "hosts", [])

        def watch(watched, opened):
            opening = watched.__init__

            def record(made, *args, **options):
                opening(made, *args, **options)
                opened.append(made)

            self.enterContext(patch.object(watched, "__init__", record))

        def compiled(permissions, log, clock):
            def record(event):
                log(event)
                self.by_rust.append(event)

            return Compiled(permissions, record, clock)

        watch(Authority, self.opened)
        if ENGINE == "rust":
            watch(RustAuthority, self.opened)
            watch(workers.Host, self.hosts)
            self.enterContext(patch.object(_rust_authority, "Host", compiled))
        super().setUp()
        self.addCleanup(self.check_engine)

    def check_engine(self):
        """The compiled host itself wrote every record in the log, and decided which worker each channel proves.
        With Python selected it is not even loaded."""
        if ENGINE == "python":
            self.assertNotIn("_ephemeral_authorization", sys.modules)
            return
        by_rust = {id(event) for event in self.by_rust}
        for authority in self.opened:
            others = [event for event in authority.events if id(event) not in by_rust]
            self.assertEqual(others, [], "Another engine decided")
        for host in self.hosts:
            if not host.agents:  # The shared case for organizational agents opens a Python host of its own.
                self.assertIs(type(host._bindings), Workers, "Python decided which worker a channel proves")

    def decisions(self, authority, worker=None):
        """Each decision on a read, in order. One compiled host can keep the log of many runs, so name the worker."""
        return [(event["phase"], event["reason"]) for event in authority.events
                if event["phase"] in ("invoke", "release") and event["operation"] != "metadata.write"
                and worker in (None, event["principal"])]

    def assert_decided(self, authority, *expected, worker=None):
        self.assertEqual(self.decisions(authority, worker), list(expected))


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
    # The binding suite names, for each of these, the Rust test of the same rule.
    for name in RustAuthorizationTests.NOT_SHARED:
        setattr(EngineCases, name, None)
