"""The worker protocol against the compiled service. A missing binary must fail this suite."""

import errno
import json
import os
import socket
import subprocess
import unittest
from queue import Empty
from time import monotonic, sleep

from rust_service import BINARY, OWNER, POLICY, WAIT, Lab

DENIED = "Access denied"
NO_SERIAL = {"serial": None, "error": DENIED}


class ServiceTests(unittest.TestCase):
    policy = {}

    def setUp(self):
        self.lab = Lab(self.policy)
        self.addCleanup(self.lab.close)
        self.assertEqual(self.lab.opened, {"version": 1})
        self.a = self.lab.worker("worker-a")
        self.b = self.lab.worker("worker-b")
        for worker in (self.a, self.b):
            self.assertEqual(json.loads(worker.agree(1)), {"version": 1})
        self.handle = self.lab.approve("worker-a")["handle"]
        self.peer = self.lab.approve("worker-b")["handle"]

    def one_lookup(self, worker, handle, **task):
        """Read once. The provider's channel is ordered, so this also proves that nothing earlier reached it."""
        reply = worker.read(handle, **task)
        [call] = self.lab.calls()
        self.assertEqual(reply, {"serial": worker.serial, "result": {"region": call["record"]["region"]}})
        return call

    def reasons(self, *fields):
        return [tuple(event[field] for field in fields) for event in self.lab.events()]

    def test_a_read_passes_both_checks_in_the_rust_process(self):
        call = self.one_lookup(self.a, self.handle)
        self.assertEqual(call["resource"], "alpha")
        checks = [event for event in self.lab.events() if event["request_id"] == call["request"]]
        self.assertEqual(
            [(e["phase"], e["principal"], e["decision"], e["reason"]) for e in checks],
            [("invoke", "worker-a", "allow", "approved"), ("release", "worker-a", "allow", "approved")])
        # Which engine ran: the only process that can answer is the compiled binary, and it answers for nobody else.
        self.assertEqual(self.lab.service.process.args[0], str(BINARY))
        self.assertNotEqual(BINARY.read_bytes()[:2], b"#!")
        trace = json.dumps(self.lab.events())
        for secret in (self.handle, self.peer, *call["record"].values()):
            self.assertNotIn(secret, trace)

    def test_a_frame_outside_the_protocol_reaches_no_provider(self):
        good = {"serial": 1, "handle": self.handle, "action": "metadata.read", "resource": "alpha"}
        line = json.dumps(good)
        before = len(self.lab.events())
        frames = [
            line[:-1] + ', "resource": "alpha"}',  # The same field twice, even with one value
            line[:-1] + ', "\\u0068andle": "x"}',
            json.dumps({**good, "worker": "worker-b"}),  # A claimed identity
            json.dumps({**good, "recipient": "worker-b"}),
            json.dumps({**good, "approved": True}),
            json.dumps({**good, "op": "cancel"}),
            json.dumps({"serial": 1, "op": "cancel", "owner": OWNER, "handle": self.peer}),
            json.dumps({"serial": 1, "op": "log", "after": 0}),
            json.dumps({"versions": [1]}),  # Agreed once and for all
            json.dumps({"serial": 1, "handle": self.handle}),  # A status question or a surrender: not served
            json.dumps({"serial": 1, "resource": "alpha"}),  # A discovery: not served
            json.dumps({key: value for key, value in good.items() if key != "action"}),
            json.dumps({**good, "handle": None}),
            json.dumps({**good, "resource": ["alpha"]}),
            json.dumps({**good, "serial": "1"}),
            json.dumps({**good, "serial": True}),
            json.dumps({**good, "serial": -1}),
            json.dumps({**good, "resource": "\ud800"}),
            line[:-1] + ', "task": "x", "task": "x"}',
            json.dumps({**good, "task": None}),  # Not the same as naming no task
            json.dumps({**good, "task": 7}),
            json.dumps({**good, "task": ["x"]}),
            json.dumps({"serial": 1, "task": "x", "action": "metadata.read", "resource": "alpha"}),
            json.dumps({"serial": 1, "op": "end_task", "owner": OWNER, "task": "x"}),
            json.dumps([good]),
            "null",
            "",
            "{",
            "NaN",
        ]
        for frame in frames:
            with self.subTest(frame=frame.replace(self.handle, "HANDLE")):
                self.assertEqual(json.loads(self.a.send(frame + "\n")), NO_SERIAL)
        # The channel survived all of them, and the provider heard of none.
        self.one_lookup(self.a, self.handle)
        refused = self.lab.events()[before:-2]
        self.assertEqual(len(refused), len(frames))
        for event in refused:
            self.assertEqual((event["phase"], event["reason"]), ("invoke", "malformed_request"))
            self.assertEqual([event[key] for key in ("principal", "assignment", "worker")], [None] * 3)

    def test_broken_framing_ends_the_channel_and_reaches_no_provider(self):
        exact = self.a.request(self.handle)
        padded = exact[:-1] + " " * (256 - len(exact)) + "\n"
        cases = {
            "oversized": padded[:-1] + " \n",
            "endless": "x" * 5000,
            "two requests at once": exact + exact,
        }
        # The limit itself still fits.
        self.assertEqual(len(padded), 256)
        self.assertIn("result", json.loads(self.a.send(padded)))
        self.assertEqual(len(self.lab.calls()), 1)
        for number, (name, frame) in enumerate(cases.items()):
            with self.subTest(name):
                lab = Lab()
                self.addCleanup(lab.close)
                worker = lab.worker("worker-a")
                worker.agree()
                handle = lab.approve("worker-a")["handle"]
                self.assertEqual(json.loads(worker.send(frame.replace(self.handle, handle))), NO_SERIAL)
                self.assertEqual(worker.send(worker.request(handle)), "")
                self.assertEqual(lab.calls(), [])
                # Its alias went with it.
                self.assertEqual(lab.approve("worker-a", key="again"), "unbound")

    def test_a_frame_cut_off_by_the_end_of_the_stream_is_refused(self):
        # The end is in the kernel before the host reads again: its thread is still writing a reply that does not
        # fit. On Darwin an end that arrives while the reader goes back to wait can stay unseen (PFL-233).
        lab = Lab(buffer=4096)
        self.addCleanup(lab.close)
        worker = lab.channel("worker-a")
        self.addCleanup(worker.close)
        worker.settimeout(WAIT)
        worker.sendall(b'{"versions": [1]}\n')
        self.assertEqual(json.loads(worker.recv(64)), {"version": 1})
        handle = lab.approve("worker-a")["handle"]
        lab.order(reply={"result": {"region": "x" * 60_000}})
        request = self.a.request(handle)
        worker.sendall(request.encode())
        call = lab.lookup()
        deadline = monotonic() + WAIT
        while not any(e["request_id"] == call["request"] and e["phase"] == "release" for e in lab.events()):
            self.assertLess(monotonic(), deadline, "the release was never decided")
        worker.sendall(request[:40].encode())
        worker.shutdown(socket.SHUT_WR)
        replies = b"".join(iter(lambda: worker.recv(65536), b"")).splitlines()
        self.assertEqual([json.loads(reply).get("error") for reply in replies], [None, DENIED])
        self.assertEqual(json.loads(replies[1]), NO_SERIAL)
        self.assertEqual([(e["phase"], e["reason"]) for e in lab.events()][-1], ("invoke", "malformed_request"))
        self.assertEqual(lab.calls(), [])

    def test_a_channel_ends_after_too_many_frames_outside_the_protocol(self):
        # Their records name nobody, so one worker must not be able to add them without end.
        before = len(self.lab.events())
        for _ in range(32):
            self.assertEqual(json.loads(self.a.send("{}\n")), NO_SERIAL)
        self.assertEqual(self.a.send(self.a.request(self.handle)), "")
        self.assertEqual(len(self.lab.events()) - before, 32)
        self.assertEqual(self.lab.calls(), [])
        self.assertEqual(self.lab.approve("worker-a", key="again"), "unbound")

    def test_no_common_version_ends_the_channel(self):
        for offer in ('{"versions": [2]}', '{"versions": []}', '{"versions": ["1"]}', '{"versions": [1.0]}',
                      '{"versions": 1}', '{"version": 1}', '{"versions": [1], "worker": "worker-b"}',
                      '{"versions": [1], "versions": [1]}', self.a.request(self.handle)[:-1]):
            with self.subTest(offer=offer.replace(self.handle, "HANDLE")):
                lab = Lab()
                self.addCleanup(lab.close)
                worker = lab.worker("worker-a")
                handle = lab.approve("worker-a")["handle"]
                self.assertEqual(json.loads(worker.send(offer + "\n")), NO_SERIAL)
                self.assertEqual(worker.send(worker.request(handle)), "")
                self.assertEqual(lab.calls(), [])
                self.assertEqual([e["reason"] for e in lab.events()], ["approved", "malformed_request"])
        newer = self.lab.worker("worker-c")
        self.assertEqual(json.loads(newer.agree(3, 2, 1)), {"version": 1})

    def test_a_request_outside_the_assignment_reaches_no_provider(self):
        cases = {
            "another worker's handle": (self.b, self.handle),
            "a changed resource": (self.a, self.handle, "metadata.read", "beta"),
            "another action": (self.a, self.handle, "metadata.write"),
            "an owner's action": (self.a, self.handle, "approve"),
            "an unknown handle": (self.a, "A" + "0" * 64),
        }
        for name, (worker, *request) in cases.items():
            with self.subTest(name):
                self.assertEqual(worker.read(*request), {"serial": worker.serial, "error": DENIED})
        self.one_lookup(self.a, self.handle)

    def test_a_task_grant_answers_only_under_its_own_task(self):
        a, b, unknown = self.lab.task(), self.lab.task(), "0" * 24
        self.assertNotEqual(a, b)
        # Every grant is for the same worker and resource, so only the task tells them apart.
        first = self.lab.approve("worker-a", key="a", task=a)["handle"]
        second = self.lab.approve("worker-a", key="b", task=b)["handle"]
        start = len(self.lab.events())
        cases = (
            (self.a, first, {}, "wrong_task"),
            (self.a, first, {"task": b}, "wrong_task"),
            (self.a, second, {"task": a}, "wrong_task"),
            (self.a, first, {"task": unknown}, "wrong_task"),
            (self.a, self.handle, {"task": a}, "wrong_task"),  # A grant outside every task
            (self.b, first, {"task": a}, "wrong_worker"),
            (self.a, first, {"task": a, "resource": "beta"}, "outside_assignment"),
            (self.a, "A" + "0" * 64, {"task": a}, "unknown_assignment"),
        )
        for worker, handle, named, reason in cases:
            with self.subTest(reason, named=list(named)):
                self.assertEqual(worker.read(handle, **named), {"serial": worker.serial, "error": DENIED})
        self.assertEqual(self.lab.calls(), [])
        self.assertEqual(self.reasons("phase", "reason")[start:], [("invoke", reason) for *_, reason in cases])
        self.one_lookup(self.a, first, task=a)
        self.one_lookup(self.a, second, task=b)
        self.one_lookup(self.a, self.handle)
        # A record names the task by a label of its own, never by the reference that a caller needs.
        plain, one, two = (event["task"] for event in self.lab.events() if event["phase"] == "approve"
                           and event["worker"] == "worker-a")
        self.assertIsNone(plain)
        self.assertEqual(len({one, two, a, b}), 4)
        trace = json.dumps(self.lab.events())
        for private in (first, second, a, b, unknown):
            self.assertNotIn(private, trace)

    def test_ending_a_task_withholds_its_pending_read_and_its_findings(self):
        task = self.lab.task()
        mine = self.lab.approve("worker-a", key="t", task=task)["handle"]
        peers = self.lab.approve("worker-b", key="t", task=task)["handle"]
        earlier = self.one_lookup(self.b, peers, task=task)
        self.lab.order(hold=True)
        self.a.child.tell({"send": self.a.request(mine, task=task).encode().hex()})
        pending = self.lab.lookup()
        self.assertEqual(self.lab.command("end_task", owner=OWNER, task=task), {"ended": True})
        self.lab.order(hold=False)
        self.assertEqual(json.loads(self.a.child.hear()), {"serial": self.a.serial, "error": DENIED})
        self.assertEqual(
            [(e["phase"], e["reason"]) for e in self.lab.events() if e["request_id"] == pending["request"]],
            [("invoke", "approved"), ("release", "cancelled")])
        ended = len(self.lab.events())
        self.assertEqual(self.lab.command("end_task", owner=OWNER, task=task), {"ended": True})
        self.assertEqual(len(self.lab.events()), ended)

        def publish(worker, handle, call):
            return self.lab.command("publish", owner=OWNER, worker=worker, handle=handle, request=call["request"],
                                    claim=True)

        self.assertEqual(publish("worker-a", mine, pending), "unsupported")
        self.assertEqual(publish("worker-b", peers, earlier), {"published": False, "state": "cancelled"})
        for worker, handle in ((self.a, mine), (self.b, peers)):
            self.assertEqual(worker.read(handle, task=task)["error"], DENIED)
        self.assertEqual(self.reasons("reason")[-2:], [("cancelled",)] * 2)
        for key in ("t", "new"):  # Neither a retry nor a new grant brings the task back.
            self.assertEqual(self.lab.approve("worker-a", key=key, task=task), "not_permitted")
        # A grant that the owner approved outside the task is not part of it.
        self.one_lookup(self.a, self.handle)

    def test_task_commands_are_strict(self):
        a, b = self.lab.task(), self.lab.task()
        handle = self.lab.approve("worker-a", key="t", task=a)["handle"]
        self.assertEqual(self.lab.approve("worker-a", key="t", task=a)["handle"], handle)
        for other in ({"task": b}, {}):
            self.assertEqual(self.lab.approve("worker-a", key="t", **other), "key_reused")
        for wrong in (None, 7, [a]):
            with self.subTest(wrong=type(wrong).__name__):
                self.assertEqual(self.lab.approve("worker-a", key="new", task=wrong), "malformed")
                self.assertEqual(self.lab.command("end_task", owner=OWNER, task=wrong), "malformed")
        for op, fields in (("start_task", {}), ("start_task", {"owner": OWNER, "task": a}),
                           ("end_task", {"owner": OWNER}),
                           ("end_task", {"owner": OWNER, "task": a, "worker": "worker-a"})):
            self.assertEqual(self.lab.command(op, **fields), "malformed")
        self.assertEqual(self.lab.approve("worker-a", key="new", task="0" * 24), "not_permitted")
        for owner, task in (("stranger", a), (OWNER, "0" * 24)):
            self.assertEqual(self.lab.command("end_task", owner=owner, task=task), "not_permitted")
        self.one_lookup(self.a, handle, task=a)

    def test_the_longest_request_with_a_task_fits_the_frame(self):
        resource = "r" * 64
        lab = Lab({"permissions": [[OWNER, "worker-a", resource]], "stewards": []})
        self.addCleanup(lab.close)
        worker, task = lab.worker("worker-a"), lab.task()
        worker.agree()
        handle = lab.approve("worker-a", resource=resource, task=task)["handle"]
        worker.serial = 2**64 - 2
        frame = worker.request(handle, resource=resource, task=task)
        self.assertEqual(len(frame), 255)
        reply = json.loads(worker.send(frame))
        self.assertEqual((reply["serial"], list(reply)[1], len(lab.calls())), (2**64 - 1, "result", 1))

    def test_a_cancellation_during_the_lookup_withholds_the_result(self):
        self.lab.order(hold=True)
        request = self.a.request(self.handle)
        self.a.child.tell({"send": request.encode().hex()})
        call = self.lab.lookup()
        # Every owner command still answers while the provider is busy.
        self.assertEqual(self.lab.command("cancel", owner=OWNER, handle=self.handle), {"state": "cancelled"})
        self.lab.order(hold=False)
        self.assertEqual(json.loads(self.a.child.hear()), {"serial": 1, "error": DENIED})
        self.assertEqual(
            [(e["phase"], e["reason"]) for e in self.lab.events() if e["request_id"] == call["request"]],
            [("invoke", "approved"), ("release", "cancelled")])
        self.assertEqual(self.a.read(self.handle)["error"], DENIED)
        self.one_lookup(self.b, self.peer)

    def test_a_worker_that_leaves_or_talks_out_of_turn_gets_nothing(self):
        for name, interrupt in {
            "killed": lambda lab, worker, request: worker.child.kill(),
            "a second request": lambda lab, worker, request: worker.send(request, wait=False),
            "retired": lambda lab, worker, request: lab.command("retire", alias="worker-a"),
        }.items():
            with self.subTest(name):
                lab = Lab()
                self.addCleanup(lab.close)
                worker = lab.worker("worker-a")
                worker.agree()
                handle = lab.approve("worker-a")["handle"]
                request = worker.request(handle)
                lab.order(hold=True)
                self.assertEqual(worker.send(request, wait=False), "sent")
                call = lab.lookup()
                interrupt(lab, worker, request)
                lab.order(hold=False)
                if name != "killed":
                    self.assertNotIn(call["record"]["region"], worker.send("", end=False))
                deadline = monotonic() + WAIT
                while len(checks := [e for e in lab.events() if e["request_id"] == call["request"]]) < 2:
                    self.assertLess(monotonic(), deadline, "the release was never decided")
                self.assertEqual([(e["phase"], e["decision"]) for e in checks],
                                 [("invoke", "allow"), ("release", "deny")])
                self.assertEqual(lab.calls(), [])
                if name == "a second request":
                    # To see that the worker was not quiet the host took one byte of that request, so nothing
                    # behind it starts a frame. The channel ends: no reply, no further request, and no alias.
                    self.assertEqual([worker.send(""), worker.send(worker.request(handle))], ["", ""])
                    self.assertEqual(lab.calls(), [])
                    deadline = monotonic() + WAIT  # Its thread gives the alias up when it ends, a moment later.
                    while lab.approve("worker-a", key="again") != "unbound":
                        self.assertLess(monotonic(), deadline, "the alias was still bound")

    def test_retiring_cuts_a_reply_that_a_half_closed_worker_never_read(self):
        # Darwin refuses to shut both directions at once after the peer shut its own, and then leaves ours open.
        lab = Lab(buffer=4096)  # The reply does not fit, on Linux as well.
        self.addCleanup(lab.close)
        worker = lab.channel("worker-a")
        self.addCleanup(worker.close)
        worker.settimeout(WAIT)
        worker.sendall(b'{"versions": [1]}\n')
        self.assertEqual(json.loads(worker.recv(64)), {"version": 1})
        handle = lab.approve("worker-a")["handle"]
        lab.order(reply={"result": {"region": "x" * 60_000}})
        worker.sendall(self.a.request(handle).encode())
        call = lab.lookup()
        deadline = monotonic() + WAIT
        while not any(e["request_id"] == call["request"] and e["phase"] == "release" for e in lab.events()):
            self.assertLess(monotonic(), deadline, "the release was never decided")
        worker.shutdown(socket.SHUT_WR)
        self.assertEqual(lab.command("retire", alias="worker-a"), {"retired": True})
        unread = 0
        while chunk := worker.recv(65536):
            unread += len(chunk)
        self.assertLess(unread, 60_000)

    def test_retiring_closes_the_channel_of_a_silent_worker(self):
        # Both directions end. With the read side open, the thread that waits for the worker's next request
        # would wait on, with its descriptor, and the host's end would still take what the worker sends.
        worker = self.lab.channel("worker-c")
        self.addCleanup(worker.close)
        worker.settimeout(WAIT)
        # After its answer the thread is back in recv. Darwin can lose an end that meets it on the way there
        # (PFL-233).
        worker.sendall(b'{"versions": [1]}\n')
        self.assertEqual(json.loads(worker.recv(64)), {"version": 1})
        self.assertEqual(self.lab.command("retire", alias="worker-c"), {"retired": True})
        deadline = monotonic() + WAIT
        with self.assertRaises(OSError) as closed:  # Sending nothing asks only whether the host still listens.
            while monotonic() < deadline:
                worker.send(b"")
        # Linux refuses at the shutdown. Darwin refuses once the thread has closed its end, and says ENOTCONN
        # to a send that meets the close itself.
        self.assertIn(closed.exception.errno, (errno.EPIPE, errno.ENOTCONN))

    def test_a_silent_provider_fails_the_read_and_the_next_one_is_served(self):
        self.lab.order(hold=True)
        self.a.child.tell({"send": self.a.request(self.handle).encode().hex()})
        call = self.lab.lookup()
        # The host waits 10 s for its provider (provider.rs).
        reply = json.loads(self.a.child.lines.get(timeout=10 + 2 * WAIT))
        self.assertEqual(json.loads(reply), {"serial": 1, "error": DENIED})
        self.assertEqual(
            [(e["phase"], e["reason"]) for e in self.lab.events() if e["request_id"] == call["request"]],
            [("invoke", "approved"), ("failed", "retry_permitted")])
        # The late record answers nobody.
        self.lab.order(hold=False)
        self.one_lookup(self.a, self.handle)

    def test_a_provider_failure_says_nothing_to_the_worker(self):
        self.lab.order(reply={"result": None})
        self.assertEqual(self.a.read(self.handle), {"serial": 1, "error": DENIED})
        self.lab.order(reply={"result": {"private": "synthetic-private-field"}})
        self.assertEqual(self.a.read(self.handle), {"serial": 2, "error": DENIED})
        self.assertEqual([e["reason"] for e in self.lab.events() if e["phase"] == "failed"], ["retry_permitted"] * 2)
        self.lab.calls()
        serial = self.one_lookup(self.b, self.peer)["serial"] + 1
        # A reply for a request nobody made changes nothing. One that cannot be read ends the provider, also when
        # it answers this request and only has a field too many.
        self.lab.order(raw='{"serial": 99, "result": {"region": "x"}, "finding": null}\n'
                           f'{{"serial": {serial}, "result": {{"region": "private"}}, "finding": null, "secret": 1}}\n')
        self.assertEqual(self.b.read(self.peer)["error"], DENIED)
        self.lab.calls()
        self.assertEqual(self.b.read(self.peer)["error"], DENIED)
        self.assertEqual(self.lab.calls(), [])

    def test_a_number_that_no_client_can_read_is_no_result(self):
        # The host passes a number on as the provider wrote it. One beyond a 64-bit float is no value to a client:
        # the Python client refuses `1e400` and an integer of 5,000 digits. Its release would be recorded and
        # never received.
        serial = self.one_lookup(self.a, self.handle)["serial"]
        answer = '{{"serial": {}, "result": {}, "finding": true}}\n'
        region = '{{"region": {}, "private": 1}}'
        for name, record in {
            "a float": region.format("1e400"),
            "a negative float": region.format("-1E+400"),
            "5,000 digits": region.format("9" * 5000),
            "310 digits": region.format("1" + "0" * 309),
            "nested": region.format('{"nested": [0, 1e400]}'),
            "in a field that is not released": '{"region": "x", "private": 1e400}',
        }.items():
            with self.subTest(name):
                serial += 1
                before = len(self.lab.events())
                self.lab.order(raw=answer.format(serial, record))
                reply = self.a.send(self.a.request(self.handle))
                denial = f'{{"serial":{self.a.serial},"error":"{DENIED}"}}\n'
                # Compared as text, and never printed: Python cannot even parse the longest of them.
                self.assertTrue(reply == denial, "the answer was released")
                self.assertEqual([(e["phase"], e["reason"]) for e in self.lab.events()[before:]],
                                 [("invoke", "approved"), ("failed", "retry_permitted")])
                # The provider is still asked: one answer that is no result does not end it.
                self.assertEqual(len(self.lab.calls()), 1)
        # The largest float, a long decimal and the largest power of ten leave as they were written.
        for number in ("1.7976931348623157e308", "-0." + "3" * 400, "1" + "0" * 308):
            with self.subTest(number[:24]):
                serial += 1
                self.lab.order(raw=answer.format(serial, region.format(number)))
                self.assertEqual(self.a.send(self.a.request(self.handle)),
                                 f'{{"serial":{self.a.serial},"result":{{"region":{number}}}}}\n')

    def test_a_provider_that_stops_answering_fails_each_read_at_once(self):
        # Darwin refuses to shut both directions at once after the peer shut its own (PFL-215). The host then went
        # on asking a provider whose answers nobody read, and each read waited ten seconds for one.
        self.lab.order(half_close=True)
        self.assertEqual(self.a.read(self.handle)["error"], DENIED)
        self.assertEqual(len(self.lab.calls()), 1)
        started = monotonic()
        self.b.child.tell({"send": self.b.request(self.peer).encode().hex()})
        reply = json.loads(self.b.child.lines.get(timeout=10 + 2 * WAIT))
        self.assertEqual(json.loads(reply), {"serial": 1, "error": DENIED})
        self.assertLess(monotonic() - started, WAIT)
        self.assertEqual(self.lab.calls(), [])

    def test_a_provider_that_takes_no_more_requests_fails_the_waiting_reads_together(self):
        # Half a request may be on the wire after a send that failed, so the host ends the provider there. The
        # reads that waited to send are then refused at once, not each after ten seconds of its own (provider.rs).
        aliases = [f"worker-{letter}" for letter in "abcdefghijkl"]
        lab = Lab({"permissions": [[OWNER, alias, "alpha"] for alias in aliases]}, channels=len(aliases), buffer=256)
        self.addCleanup(lab.close)
        workers = [lab.worker(alias) for alias in aliases]
        handles = [worker.agree() and lab.approve(alias)["handle"] for worker, alias in zip(workers, aliases)]
        lab.order(hold=True)
        deadline = monotonic() + 10 + WAIT
        for worker, handle in zip(workers, handles):
            worker.child.tell({"send": worker.request(handle).encode().hex()})
            if worker is workers[0]:
                lab.lookup()  # The provider took this one and reads nothing more, so the buffer fills.
        for worker in workers:
            try:
                reply = worker.child.lines.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                self.fail("a read behind the failed send waited for a timeout of its own")
            self.assertEqual(json.loads(json.loads(reply)), {"serial": 1, "error": DENIED})

    def test_a_lost_host_leaves_no_access_behind(self):
        self.one_lookup(self.a, self.handle)
        self.lab.order(hold=True)
        self.a.child.tell({"send": self.a.request(self.handle).encode().hex()})
        self.lab.lookup()
        self.lab.service.kill()
        self.lab.order(hold=False)
        self.assertEqual(self.a.child.hear(), "")
        self.assertEqual(self.a.send(self.a.request(self.handle)), "")
        # A new host has never heard of the old handle.
        lab = Lab()
        self.addCleanup(lab.close)
        worker = lab.worker("worker-a")
        worker.agree()
        self.assertEqual(worker.read(self.handle)["error"], DENIED)
        self.assertEqual(lab.calls(), [])

    def test_the_host_ends_with_its_supervisor(self):
        self.lab.service.process.stdin.close()
        self.assertEqual(self.lab.service.process.wait(WAIT), 0)
        self.assertEqual(self.a.send(self.a.request(self.handle)), "")

    def test_an_oversized_supervisor_frame_ends_the_host(self):
        self.lab.service.process.stdin.write("x" * 70_000 + "\n")
        self.assertEqual(self.lab.service.process.wait(WAIT), 1)
        self.assertEqual(self.a.send(self.a.request(self.handle)), "")

    def test_an_alias_outside_the_host_form_is_not_bound(self):
        for alias, channel in zip(("Worker-c", "w" * 65), self.lab.unused):
            self.assertEqual(self.lab.command("bind", alias=alias, channel=channel), "malformed")

    def test_one_steward_outside_the_form_refuses_the_policy(self):
        lab = Lab({"stewards": [["steward", "organization", "alpha"], ["steward", "organization", "Alpha"]]})
        self.addCleanup(lab.close)
        self.assertIsInstance(lab.opened, str)  # A refusal, whatever its reason is called

    def test_the_supervisor_channel_is_as_strict(self):
        command = {"serial": 1, "op": "cancel", "owner": OWNER, "handle": self.handle}
        for frame in (json.dumps(command)[:-1] + ', "serial": 1}', "[]", "", json.dumps({**command, "serial": "1"})):
            with self.subTest(frame=frame.replace(self.handle, "HANDLE")):
                self.assertEqual(self.lab.raw(frame + "\n"), {"serial": None, "error": "malformed"})
        for op, fields in {
            "cancel": {"owner": OWNER, "handle": self.handle, "force": True},
            "resume": {"owner": OWNER, "handle": self.handle},  # A rule this service does not serve
            "open": {},
            "log": {"after": "0"},
            "approve": {"owner": OWNER},
            "bind": {"alias": "worker-c", "channel": self.lab.unused[0], "force": True},
            "retire": {"alias": "worker-b", "force": True},
        }.items():
            with self.subTest(op):
                self.assertEqual(self.lab.command(op, **fields), "malformed")
        self.assertEqual(self.lab.approve("worker-a", key="pinned", capability="metadata/read@1"), "malformed")
        self.assertEqual(self.lab.approve("worker-a", key="half", reads=1.5), "malformed")
        self.assertEqual(self.lab.approve("worker-a", key="write", action="metadata.write"), "malformed")
        self.assertEqual(self.lab.approve("worker-c", key="absent"), "unbound")
        self.assertEqual(self.lab.approve("worker-a", key="other", owner="stranger"), "not_permitted")
        self.assertEqual(self.lab.command("cancel", owner="stranger", handle=self.handle), "not_permitted")
        # An alias and a channel each serve once.
        spare = self.lab.unused[0]
        self.assertEqual(self.lab.command("bind", alias="worker-a", channel=spare), "alias_used")
        self.assertEqual(self.lab.command("bind", alias="worker-c", channel=spare), "unknown_channel")
        self.assertEqual(self.lab.command("retire", alias="worker-b"), {"retired": True})
        self.assertEqual(self.b.send(self.b.request(self.peer)), "")
        self.assertEqual(self.lab.approve("worker-b"), "unbound")
        self.assertEqual(
            self.lab.command("bind", alias="worker-b", channel=self.lab.unused[1]), "alias_used")
        self.one_lookup(self.a, self.handle)

    def test_a_replacement_proves_nothing_of_the_instance_it_replaces(self):
        # The channel is the instance. A new process gets neither the old alias nor anything the old one held.
        self.one_lookup(self.a, self.handle)
        self.assertEqual(self.lab.command("retire", alias="worker-a"), {"retired": True})
        self.assertEqual(self.a.send(self.a.request(self.handle)), "")
        spare, end = self.lab.unused.pop(0), self.lab.free.pop(0)
        self.addCleanup(end.close)
        self.assertEqual(self.lab.command("bind", alias="worker-a", channel=spare), "alias_used")
        self.assertEqual(self.lab.approve("worker-a", key="again"), "unbound")
        later = self.lab.worker("worker-c")
        later.agree()
        self.assertEqual(later.read(self.handle), {"serial": 1, "error": DENIED})
        self.assertEqual(self.lab.calls(), [])
        self.one_lookup(later, self.lab.approve("worker-c")["handle"])

    def test_nothing_is_served_before_the_policy(self):
        lab = Lab({"field": None})
        self.addCleanup(lab.close)
        self.assertEqual(lab.opened, "malformed")
        self.assertEqual(lab.command("bind", alias="worker-a", channel=lab.unused[0]), "not_open")
        self.assertEqual(lab.command("log", after=0), "not_open")
        # A rule that this service does not serve is refused with the whole policy, never taken and ignored. So is
        # a steward's resource outside the form that the in-process authority asks for.
        for policy in ({"versions": [2]}, {"narrower": ["alpha"]}, {"pools": {OWNER: 1}},
                       {"stewards": [["steward", "organization", "Alpha"]]}):
            with self.subTest(policy):
                other = Lab(policy)
                self.addCleanup(other.close)
                self.assertEqual(other.opened, "malformed")

    def test_open_refuses_the_policy_that_the_in_process_authority_refuses(self):
        """The host crate decides both by one rule (PFL-235). A refused policy opens nothing and uses nothing up."""
        refused = ({"stewards": [["steward", "platform", "alpha"]]}, {"stewards": [["", "organization", "alpha"]]},
                   {"field": "private"}, {"reviewed": ["gamma"]},
                   # One entry outside the rules refuses the good ones given with it.
                   {"stewards": [["steward", "organization", "alpha"], ["steward", "owner ", "beta"]],
                    "reviewed": ["alpha"], "field": "status"})
        for policy in refused:
            with self.subTest(policy):
                lab = Lab(policy)
                self.addCleanup(lab.close)
                self.assertEqual(lab.opened, "malformed")
                self.assertEqual(lab.command("bind", alias="worker-a", channel=lab.unused[0]), "not_open")
                # No host is left from the refused policy, and the provider's channel is still there for a good one.
                self.assertEqual(lab.command("open", provider=lab.host_ends[0], **POLICY), {"version": 1})
                self.assertEqual(lab.command("restrict", actor="steward", level="platform", resource="alpha"),
                                 "not_permitted")
                worker = lab.worker("worker-a")
                worker.agree(1)
                reply = worker.read(lab.approve("worker-a")["handle"])
                [call] = lab.calls()
                self.assertEqual(reply["result"], {"region": call["record"]["region"]})

    def test_only_inherited_sockets_become_channels(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        self.addCleanup(os.close, write)
        fd = str(ours.fileno())
        for names in ([str(read)], ["0"], [fd, fd], ["999"], ["-1"], ["x"]):
            with self.subTest(names):
                done = subprocess.run([BINARY, *names], pass_fds=[ours.fileno(), read], stdin=subprocess.DEVNULL,
                                      capture_output=True, timeout=WAIT)
                self.assertEqual((done.returncode, done.stdout), (2, b""))
        # Its own standard input is no channel, even when that is a socket. Had it been taken, the end of the
        # supervisor's frames would end the host with success.
        ours.shutdown(socket.SHUT_WR)
        done = subprocess.run([BINARY, "0"], stdin=theirs, capture_output=True, timeout=WAIT)
        self.assertEqual((done.returncode, done.stdout), (2, b""))

    def test_a_finding_needs_its_own_live_release(self):
        publish = {"owner": OWNER, "worker": "worker-a", "handle": self.handle, "claim": True}
        request = self.one_lookup(self.a, self.handle)["request"]
        for change in ({"claim": False}, {"request": "0" * 24}, {"worker": "worker-b"}):
            with self.subTest(change):
                self.assertEqual(self.lab.command("publish", **{**publish, "request": request, **change}), "unsupported")
                if change != {"worker": "worker-b"}:  # Each wrong claim spent the evidence, so the true one is late
                    self.assertEqual(self.lab.command("publish", **publish, request=request), "unsupported")
                    request = self.one_lookup(self.a, self.handle)["request"]
        self.assertEqual(self.lab.command("publish", **publish, request=request),
                         {"published": True, "state": "completed"})
        self.assertEqual(self.lab.command("publish", **publish, request=request), "unsupported")
        # An ending that came first wins, after a release as well.
        request = self.one_lookup(self.b, self.peer)["request"]
        self.lab.command("cancel", owner=OWNER, handle=self.peer)
        late = {**publish, "worker": "worker-b", "handle": self.peer, "request": request}
        self.assertEqual(self.lab.command("publish", **late), {"published": False, "state": "cancelled"})

    def test_a_finding_without_a_standing_release_stays_unpublished(self):
        publish = {"owner": OWNER, "worker": "worker-a", "handle": self.handle, "claim": True}
        # A later request replaces the evidence, even one that is denied.
        earlier = self.one_lookup(self.a, self.handle)["request"]
        self.assertEqual(self.a.read(self.handle, "metadata.read", "beta")["error"], DENIED)
        self.assertEqual(self.lab.command("publish", **publish, request=earlier), "unsupported")
        # A record that the host withheld supports nothing. Neither does a finding that the provider did not
        # give, or gave the other way.
        for reply in ({"result": {"private": "synthetic-private-field"}}, {"finding": None}, {"finding": False}):
            with self.subTest(reply):
                self.lab.order(reply=reply)
                self.a.read(self.handle)
                [call] = self.lab.calls()
                self.assertEqual(self.lab.command("publish", **publish, request=call["request"]), "unsupported")
        self.lab.order(reply={"finding": False})
        request = self.one_lookup(self.a, self.handle)["request"]
        self.assertEqual(self.lab.command("publish", **{**publish, "claim": False}, request=request),
                         {"published": True, "state": "completed"})
        # Another owner's attempt is refused and costs the owner nothing, whatever it claims. It gets one answer,
        # so it does not learn whether its claim matched. The assigned worker's alias is no owner either.
        late = {**publish, "worker": "worker-b", "handle": self.peer}
        request = self.one_lookup(self.b, self.peer)["request"]
        for change in ({}, {"claim": False}, {"request": "0" * 24}, {"owner": "worker-b"}):
            with self.subTest(change):
                attempt = {**late, "owner": "stranger", "request": request, **change}
                self.assertEqual(self.lab.command("publish", **attempt), "not_permitted")
        self.assertEqual(self.lab.command("publish", **late, request=request),
                         {"published": True, "state": "completed"})
        # A retired worker's finding has nobody behind it.
        again = self.lab.approve("worker-b", key="again")["handle"]
        request = self.one_lookup(self.b, again)["request"]
        self.assertEqual(self.lab.command("retire", alias="worker-b"), {"retired": True})
        self.assertEqual(self.lab.command("publish", **{**late, "handle": again}, request=request), "unsupported")

    def test_an_assignment_is_over_at_its_deadline(self):
        self.assertEqual(self.lab.approve("worker-a", key="never", duration=0), "malformed")
        short = self.lab.approve("worker-a", key="short", duration=1)
        finding = {"owner": OWNER, "worker": "worker-a", "handle": short["handle"], "claim": True}
        request = self.one_lookup(self.a, short["handle"])["request"]
        sleep(short["remaining"])  # The host counted this before it replied, so its deadline has passed.
        before = len(self.lab.events())
        # Time ends it before the owner can complete it, and the finding stays unpublished.
        self.assertEqual(self.lab.command("publish", **finding, request=request), {"published": False, "state": "expired"})
        self.assertEqual(self.a.read(short["handle"])["error"], DENIED)
        self.assertEqual([(e["phase"], e["decision"], e["reason"]) for e in self.lab.events()[before:]],
                         [("expired", "allow", "approved"), ("invoke", "deny", "expired")])
        self.assertEqual(self.lab.calls(), [])
        self.one_lookup(self.a, self.handle)

    def test_owner_limits_hold(self):
        once = self.lab.approve("worker-a", key="once", reads=1)["handle"]
        self.one_lookup(self.a, once)
        self.assertEqual(self.a.read(once)["error"], DENIED)
        held = self.lab.approve("worker-a", key="held")["handle"]
        request = self.one_lookup(self.a, held)["request"]
        restricted = self.lab.command("restrict", actor="steward", level="organization", resource="alpha")
        self.assertEqual(restricted, {"restricted": True})
        # The restriction ended the assignment, so the finding from before it stays unpublished.
        self.assertEqual(
            self.lab.command("publish", owner=OWNER, worker="worker-a", handle=held, request=request, claim=True),
            {"published": False, "state": "revoked"})
        self.assertEqual(self.b.read(self.peer)["error"], DENIED)
        self.assertEqual(self.lab.approve("worker-b", key="late"), "not_permitted")
        self.assertEqual(self.lab.calls(), [])


class ReviewTests(ServiceTests):
    policy = {"reviewed": ["alpha"]}

    def test_a_failed_read_waits_for_the_review(self):
        self.lab.order(reply={"result": None})
        self.assertEqual(self.a.read(self.handle)["error"], DENIED)
        self.assertEqual(len(self.lab.calls()), 1)
        self.assertEqual(self.a.read(self.handle)["error"], DENIED)
        self.assertEqual(self.lab.calls(), [])
        self.assertEqual(self.lab.command("review", owner=OWNER, handle=self.handle), {"reviewed": True})
        self.one_lookup(self.a, self.handle)


def load_tests(loader, tests, pattern):
    review = loader.loadTestsFromName("test_a_failed_read_waits_for_the_review", ReviewTests)
    return unittest.TestSuite([loader.loadTestsFromTestCase(ServiceTests), review])


if __name__ == "__main__":
    unittest.main()
