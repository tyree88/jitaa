"""The Deployment status adapter on the compiled Rust host (#265). Workers are verified processes. The other side is a
port that counts connections and never answers, so nothing here is evidence for Kubernetes and no answer is made up:
`examples/example-app/test/task_status_live.py` holds that run. The adapter is imported in the tests, because the SPIRE
lab does not mount it (PFL-197)."""

import json
import socket
import subprocess
import sys
import unittest
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

from scenario import LocalWorker

APP = Path(__file__).resolve().parents[1] / "examples/example-app"
TOKEN = "made-up.token"
DENIALS = {
    "wrong resource": ("outside_assignment", 0), "wrong action": ("outside_assignment", 0),
    "extra field with a path": ("malformed_request", 0), "worker B with task A's grant": ("wrong_worker", 0),
    "worker A with task B's grant": ("wrong_worker", 0), "ended task": ("cancelled", 0),
    "changed route": ("adapter_unapproved", 0), "verifier unavailable": ("verifier_unavailable", 0),
    "clock unavailable": ("clock_unavailable", 0), "log unavailable": ("no record", 0),
    # The engine cannot know the adapter's objects, so this read is admitted and the adapter refuses it.
    "alias without an object": ("KeyError", 1), "retired host": ("revoked", 0)}


def certificate():
    """A certificate whose key nobody keeps. Nothing here gets far enough to check one."""
    return subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "/dev/null",
                           "-subj", "/CN=nobody"], capture_output=True, text=True, check=True).stdout


class RustKubeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.certificate = certificate()

    def setUp(self):
        path = [str(APP / "runtime"), str(APP / "test")]
        with patch.object(sys, "path", sys.path + path):
            import task_status
            import task_status_live
        self.adapter, self.live = task_status, task_status_live
        # The system completes each connection, so counting them needs no thread and misses none.
        self.port, self.links = socket.create_server(("127.0.0.1", 0)), []
        self.port.setblocking(False)
        self.addCleanup(lambda: [link.close() for link in (self.port, *self.links)])
        self.api = f"https://127.0.0.1:{self.port.getsockname()[1]}"
        self.targets = {alias: dict(kind="Deployment", namespace="made-up", name=name, uid=f"uid-{alias}")
                        for alias, name in (("alpha", "ea-alpha"), ("beta", "ea-beta"))}
        wait = patch.object(task_status, "TIMEOUT", 0.2)
        wait.start()
        self.addCleanup(wait.stop)

    def connections(self):
        with suppress(BlockingIOError):
            while True:
                self.links.append(self.port.accept()[0])
        return len(self.links)

    def provider(self, **change):
        return self.adapter.TaskStatus(**{**dict(api=self.api, authority_certificate=self.certificate,
                                                 targets=self.targets, token=TOKEN), **change})

    def stage(self):
        stage = self.live.Stage(self.provider(), LocalWorker)
        self.addCleanup(stage.host.close)
        return stage

    def test_one_approved_read_opens_one_connection_and_fails_closed(self):
        stage = self.stage()
        self.targets["alpha"].update(name="other")  # The provider keeps a copy of its own.
        self.assertEqual(stage.read(stage.grant()), "TimeoutError")
        self.assertEqual((stage.admitted, self.connections(), stage.received), (1, 1, []))
        records = json.dumps(stage.auth.events)
        for private in (TOKEN, "ea-alpha", "uid-alpha", "made-up", self.api, "127.0.0.1"):
            self.assertNotIn(private, records)

    def test_no_denied_read_opens_a_connection(self):
        stage, seen = self.stage(), {}
        for name, _, _, act in self.live.denials(stage):
            before = stage.admitted
            seen[name] = (act(), stage.admitted - before)
            self.assertEqual((self.connections(), stage.received), (0, []), name)
        self.assertEqual(seen, DENIALS)

    def test_ending_one_task_leaves_the_other(self):
        stage = self.stage()
        one, two = stage.auth.task("ann"), stage.auth.task("ann")
        a, b = stage.grant(task=one), stage.grant("beta", worker="worker-b", task=two)
        stage.auth.end_task("ann", one)
        self.assertEqual((stage.read(a), stage.admitted, self.connections()), ("cancelled", 0, 0))
        self.assertEqual(stage.read(b, "beta", worker=stage.b), "TimeoutError")
        self.assertEqual((stage.admitted, self.connections()), (1, 1))

    def test_each_rule_is_what_stops_the_connection(self):
        """The denied reads again without the rule. Each one opens the connection that the rule prevents."""
        stage = self.stage()
        with patch.dict(stage.provider.configuration["targets"]["alpha"], name="ea-beta"):
            stage.read(stage.grant_by_hand(capability=None, adapter=None))  # This grant names no route.
        self.assertEqual(self.connections(), 1)
        with patch.object(stage.tool, "provider", lambda _, request: stage.provider.read("alpha", request)):
            stage.read(stage.grant("gamma"), "gamma")  # An adapter that does not look at the alias.
        self.assertEqual(self.connections(), 2)
        task = stage.auth.task("ann")
        ended = stage.grant(task=task)
        stage.auth.end_task("ann", task)
        self.assertEqual((stage.read(ended), self.connections()), ("cancelled", 2))
        with self.assertRaises(TimeoutError):
            stage.provider.read("alpha", "without-the-engine")
        self.assertEqual(self.connections(), 3)

    def test_the_adapter_refuses_an_unsafe_setup(self):
        good = self.targets["alpha"]
        for change in (dict(api="http://127.0.0.1"), dict(api=self.api + "/version"),
                       dict(authority_certificate="none"), dict(targets={"alpha": {**good, "kind": "Pod"}}),
                       dict(targets={"alpha": {**good, "name": "../../secrets/x"}}),
                       dict(targets={"alpha": {**good, "more": "x"}})):
            with self.subTest(change), self.assertRaises((ValueError, OSError, self.adapter.TargetChanged)):
                self.provider(**change)
        with self.assertRaises(ValueError) as refused:
            self.provider(token=TOKEN + "\r\nX: y")
        self.assertNotIn(TOKEN, str(refused.exception))
