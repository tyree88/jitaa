"""The Notion page adapter on the compiled Rust host (#264). Workers are verified processes. The other side is a port
that counts connections and never answers, so nothing here is evidence for Notion: `examples/notion/prove.py` holds that
run. The adapter is imported in the tests, because the SPIRE lab does not mount it (PFL-197)."""

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import suppress
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

TOKEN = "ntn_made-up-token"
TARGET, SECOND, THIRD = "0f6f2c1e-5b0a-4d8e-9a51-3c1d2e4f5a6b", "option-two", "option-three"
DENIALS = {
    "wrong page": ("outside_assignment", 0), "extra field": ("malformed_request", 0),
    "read grant": ("outside_assignment", 0), "other worker": ("wrong_worker", 0), "ended task": ("cancelled", 0),
    "changed configuration": ("adapter_unapproved", 0), "verifier unavailable": ("verifier_unavailable", 0),
    "clock unavailable": ("clock_unavailable", 0), "log unavailable": ("no record", 0),
    # The engine cannot know the adapter's page or words, so these two calls are admitted and the adapter refuses them.
    "unmapped word": ("ValueError: This adapter does not map the value", 1),
    "grant for the other page": ("ValueError: This adapter serves another page", 1), "retired host": ("revoked", 0)}

# The end of the real run in a process of its own, with the real relay. Notion is the silent port, so nothing answers.
ENDING = """
import sys
from uuid import uuid4
from examples.notion import prove, store
prove.API, store.TIMEOUT = sys.argv[1], float(sys.argv[2])
relay, page = prove.Relay(), str(uuid4())
at = dict(api=f"http://127.0.0.1:{relay.server_port}", version=prove.VERSION, resource=prove.PAGE, page=page,
          property="s", options={"value-2": "second"})
with prove.restoring(prove.reader("made-up"), relay, page, "s", "first", "Not started"):
    if store.TIMEOUT < 1:
        raise RuntimeError("Any other stop")
    stage = prove.Stage(at, "made-up")
    try:
        print("OUTCOME", stage.write(stage.grant("first")))
    finally:
        stage.host.close()
"""


class Silent:
    """A bare port. The system completes each connection, so counting them needs no thread and misses none."""

    def __init__(self):
        self.port, self.links = socket.create_server(("127.0.0.1", 0)), []
        self.port.setblocking(False)
        self.api = f"http://127.0.0.1:{self.port.getsockname()[1]}"

    def count(self):
        with suppress(BlockingIOError):
            while True:
                self.links.append(self.port.accept()[0])
        return len(self.links)

    def received(self):
        """The first request, as it was sent. The store has closed its side."""
        self.count()
        self.links[0].settimeout(5)
        with self.links[0].makefile("rb") as sent:
            return sent.read().decode()

    def close(self):
        for link in (self.port, *self.links):
            link.close()


class RustPageTests(unittest.TestCase):
    def setUp(self):
        from examples.notion import prove, store
        self.prove, self.store = prove, store
        self.silent = Silent()
        self.addCleanup(self.silent.close)
        for wait in (patch.object(store, "TIMEOUT", 0.2), patch("authorization.COMMIT_WAIT", 0.3)):
            wait.start()
            self.addCleanup(wait.stop)
        self.configuration = dict(api=self.silent.api, version="2026-12-01", resource="target-page", page=TARGET,
                                  property="%3Aabc", options={"value-2": SECOND, "value-3": THIRD})

    def stage(self):
        stage = self.prove.Stage(self.configuration, TOKEN)
        self.addCleanup(stage.host.close)
        return stage

    def test_one_admitted_update_sends_one_request_for_one_property(self):
        stage = self.stage()
        self.configuration.update(page=str(uuid4()), property="title")  # The store keeps a copy of its own.
        self.assertEqual(stage.write(stage.grant("first")), "TimeoutError: timed out")
        self.assertEqual((stage.admitted, self.silent.count(), stage.replies), (1, 1, 0))
        head, _, body = self.silent.received().partition("\r\n\r\n")
        first, *headers = head.split("\r\n")
        self.assertEqual(first, f"PATCH /v1/pages/{TARGET} HTTP/1.1")
        headers = dict(line.split(": ") for line in headers)
        self.assertEqual((headers["Authorization"], headers["Notion-Version"]), (f"Bearer {TOKEN}", "2026-12-01"))
        self.assertEqual(json.loads(body), {"properties": {"%3Aabc": {"status": {"id": SECOND}}}})
        records = json.dumps(stage.auth.events)
        for private in (TOKEN, TARGET, SECOND, "value-2", "timed out"):
            self.assertNotIn(private, records)

    def test_no_denied_update_opens_a_connection(self):
        stage, seen = self.stage(), {}
        for name, _, _, act in self.prove.denials(stage):
            before = stage.admitted
            seen[name] = (act(), stage.admitted - before)
            self.assertEqual((self.silent.count(), stage.replies), (0, 0), name)
        self.assertEqual(seen, DENIALS)

    def test_an_update_staged_when_its_task_ends_is_not_sent(self):
        stage = self.stage()
        one, two = stage.auth.task("ann"), stage.auth.task("ann")
        a, b = stage.grant("task-a", task=one), stage.grant("task-b", worker="worker-b", task=two)
        self.assertEqual(self.prove.end_with_update_staged(stage, a, one), "cancelled")
        self.assertEqual(stage.write(a), "cancelled")
        self.assertEqual((stage.admitted, self.silent.count()), (1, 0))
        stage.write(b, worker=stage.b)
        self.assertEqual((stage.admitted, self.silent.count()), (2, 1))

    def test_an_unknown_outcome_is_not_repeated(self):
        stage = self.stage()
        first = stage.grant("lost")
        stage.write(first)
        self.assertEqual(self.silent.count(), 1)
        again = list(self.prove.repeats(stage, first, "lost", "value-2"))
        self.assertEqual((self.silent.count(), stage.admitted, again), (1, 1, ["outcome_unknown"] * 5))

    def test_only_a_refused_or_unsent_update_frees_its_effect(self):
        store = self.store.PageStatus(self.configuration, TOKEN)
        clear = {(400, "invalid_json"), (400, "invalid_request_url"), (400, "invalid_request"),
                 (400, "validation_error"), (400, "missing_version"), (401, "unauthorized"),
                 (403, "restricted_resource"), (404, "object_not_found"), (429, "rate_limited"), (529, "service_overload")}
        unclear = {(409, "conflict_error"), (500, "internal_server_error"), (502, "bad_gateway"),
                   (503, "service_unavailable"), (503, "validation_error"), (504, "gateway_timeout"),
                   (302, "validation_error"), (400, "rate_limited"), (400, None)}
        for status, code in clear | unclear:
            with self.subTest(status=status, code=code):
                name = f"{status}-{code}"
                with self.assertRaises(RuntimeError):
                    store.answered(name, status, json.dumps({"object": "error", "status": status, "code": code}))
                self.assertEqual(store.revoke(name), "revoked" if (status, code) in clear else None)
        for body in (b"", b"<html>", b"[]", b'"unauthorized"', b"{}", b'{"code": ["unauthorized"]}'):
            with self.subTest(body=body), self.assertRaises(RuntimeError):
                store.answered("other", 401, body)
        self.assertIsNone(store.revoke("other"))
        # Nothing listens, so nothing was sent, and the same effect may be tried again.
        stage = self.stage()
        handle, port = stage.grant("again"), self.silent.port.getsockname()
        self.silent.port.close()
        self.assertIn("Refused", stage.write(handle))
        self.silent.port = socket.create_server(port)
        self.silent.port.setblocking(False)
        self.assertEqual(self.silent.count(), 0)
        stage.write(handle)
        self.assertEqual((stage.admitted, self.silent.count()), (2, 1))

    def test_no_worker_process_holds_the_token(self):
        self.assertNotIn(TOKEN, json.dumps(self.stage().held))
        with patch.dict(os.environ, NOTION_TOKEN=TOKEN):  # The same look finds one that a host puts there.
            self.assertIn(TOKEN, json.dumps(self.stage().held))

    def test_each_rule_is_what_stops_the_request(self):
        """The same four calls without the rule. Each one opens the connection that the rule prevents."""
        stage = self.stage()
        unpinned = stage.grant_by_hand(capability=None, adapter=None)
        with patch.dict(stage.tool.configuration, page=str(uuid4())):
            stage.write(unpinned)  # The approval names no configuration, so a changed one is served.
        self.assertEqual(self.silent.count(), 1)
        for sent in (2, 3):
            stage.write(stage.grant_by_hand())  # The effect has no name, so its unknown outcome stops nothing.
            self.assertEqual(self.silent.count(), sent)
        task = stage.auth.task("ann")
        ended = stage.grant("ended", task=task)
        stage.auth.end_task("ann", task)
        self.assertEqual((stage.write(ended), self.silent.count()), ("cancelled", 3))
        with self.assertRaises(TimeoutError):
            stage.tool.store.commit(stage.tool.store.prepare("target-page", "value-2", "without-the-engine"))
        self.assertEqual(self.silent.count(), 4)

    def test_the_adapter_refuses_an_unsafe_setup(self):
        for change in (dict(api="http://example.com"), dict(api="https://example.com/v1"), dict(page="../users/me"),
                       dict(page=TARGET.upper()), dict(more="x")):
            with self.subTest(change), self.assertRaises(ValueError):
                self.store.PageStatus({**self.configuration, **change}, TOKEN)
        with self.assertRaises(ValueError) as refused:
            self.store.PageStatus(self.configuration, TOKEN + "\r\nX: y")
        self.assertNotIn(TOKEN, str(refused.exception))
        with self.assertRaises(ValueError):
            self.stage().grant(None)

    def start(self, *arguments):
        run = subprocess.Popen([sys.executable, "-B", *arguments], text=True, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
        self.addCleanup(run.kill)
        return run

    def test_a_stopped_run_names_the_status_and_an_open_update(self):
        ways = {signal.SIGINT: os.killpg, signal.SIGTERM: os.kill}  # Ctrl-C reaches the workers too.
        for number, (ending, stop) in enumerate(ways.items(), 1):
            with self.subTest(ending.name):
                run, late = self.start("-c", ENDING, self.silent.api, "30"), monotonic() + 15
                while self.silent.count() < number and run.poll() is None and monotonic() < late:
                    sleep(0.02)
                if run.poll() is None:
                    stop(run.pid, ending)
                said, errors = run.communicate(timeout=20)
                self.assertEqual(self.silent.count(), number, errors)  # One update and no read after it.
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("had the status 'Not started' at the start", said, errors)
                self.assertIn("may still land", said)
                self.assertNotIn("last read", said)
                self.assertNotIn("OUTCOME", said)

    def test_a_failed_last_read_still_names_the_status(self):
        run = self.start("-c", ENDING, self.silent.api, "0.2")
        said, errors = run.communicate(timeout=20)
        self.assertEqual((run.returncode, self.silent.count()), (1, 1), errors)
        self.assertIn("had the status 'Not started' at the start", said)
        self.assertIn("The last read failed", said)
        self.assertIn("Any other stop", errors)

    def test_a_run_without_a_record_says_that_it_fills_no_matrix(self):
        with tempfile.TemporaryDirectory() as folder:
            for more, lines in (([], 1), (["--record", f"{folder}/notion.json"], 0)):
                run = self.start("-m", "examples.notion.prove", "--page", "a" * 32, "--other", "b" * 32, *more)
                said, errors = run.communicate(timeout=20)
                self.assertEqual((run.returncode, said.count("will not fill the adapter matrix")), (1, lines), errors)

    def test_without_a_token_the_run_stops(self):
        run = subprocess.run([sys.executable, "-B", "-c", "from examples.notion import prove; prove.ask_token()"],
                             input=TOKEN + "\n", capture_output=True, text=True, start_new_session=True,
                             env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
        self.assertEqual(run.returncode, 1)
        self.assertIn("Notion API required", run.stderr)
        self.assertNotIn(TOKEN, run.stdout + run.stderr)
