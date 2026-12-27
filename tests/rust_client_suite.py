"""The same cases for every worker client, each in its own process against the compiled service."""

import json
import os
import signal
import socket
import sys
import unittest
from contextlib import suppress
from random import Random
from time import monotonic, sleep

from rust_service import OWNER, ROOT, WAIT, Lab

DENIED = {"denied": "Access denied"}
LOST = {"lost": "Host unavailable"}


class ClientCases:
    command, environment = None, {}  # The program that uses the client
    client_number = None  # Which column of a table of differences is this client's

    def setUp(self):
        self.lab = Lab()
        self.addCleanup(self.lab.close)
        self.a, self.b = self.client("worker-a"), self.client("worker-b")
        self.handle = self.lab.approve("worker-a")["handle"]
        self.peer = self.lab.approve("worker-b")["handle"]
        self.a.ask({"name": "a", "handle": self.handle})
        self.b.ask({"name": "b", "handle": self.peer})

    def client(self, alias):
        return self.run_client(self.lab.channel(alias))

    def run_client(self, channel, *, timeout=WAIT, first={"ready": True}, given=()):
        fd = channel.fileno()
        child = self.lab.start([*self.command, fd, timeout], [fd, *given],
                               env={"PATH": os.environ["PATH"], **self.environment})
        channel.close()
        self.assertEqual(child.hear(), first)
        return child

    def trace(self, start=0):
        """Every decision since `start`, without its time, IDs and references."""
        return [(e["phase"], e["principal"], e["worker"], e["requested_resource"], e["decision"], e["reason"])
                for e in self.lab.events()[start:]]

    def released(self, reply):
        """The reply holds the approved field of exactly one lookup. Return that lookup."""
        [call] = self.lab.calls()
        # PFL-069: a failure must not print the released field.
        approved = {"result": {"region": call["record"]["region"]}}
        self.assertTrue(reply == approved, "not the approved field of this lookup")
        return call

    def publish(self, request, *, worker="worker-a", handle=None, claim=True):
        return self.lab.command("publish", owner=OWNER, worker=worker, handle=handle or self.handle,
                                request=request, claim=claim)

    def paused(self, order, during):
        """Send one order to the first client and act while its lookup waits."""
        self.lab.order(hold=True)
        self.a.tell(order)
        call = self.lab.lookup()
        during()
        self.lab.order(hold=False)
        return call, self.a.hear()

    def cancel(self, handle=None):
        self.assertEqual(self.lab.command("cancel", owner=OWNER, handle=handle or self.handle), {"state": "cancelled"})

    # M3, the broken client's cases.

    def test_a_bound_read_and_a_direct_invoke_have_the_same_effects(self):
        start = len(self.lab.events())
        self.released(self.a.ask({"name": "a"}))
        bound = self.trace(start)
        middle = len(self.lab.events())
        self.released(self.a.ask({"name": "a", "invoke": ["metadata.read", "alpha"]}))
        self.assertEqual(self.trace(middle), bound)
        self.assertEqual([(phase, reason) for phase, *_, reason in bound], [("invoke", "approved"), ("release", "approved")])

    def test_a_request_outside_the_assignment_reaches_no_provider(self):
        self.b.ask({"name": "copied", "handle": self.handle})
        self.a.ask({"name": "other", "handle": self.handle, "resource": "beta"})
        self.a.ask({"name": "unknown", "handle": "A" + "0" * 64})
        start = len(self.lab.events())
        for client, order in (
            (self.b, {"name": "copied"}),
            (self.a, {"name": "other"}),
            (self.a, {"name": "unknown"}),
            (self.a, {"name": "a", "invoke": ["metadata.write", "alpha"]}),
            (self.a, {"name": "a", "invoke": ["metadata.read", "beta"]}),
            (self.a, {"name": "a", "invoke": ["metadata.read", "\ud800"]}),
            (self.a, {"name": "a", "invoke": ["metadata.read", ["alpha"]]}),
        ):
            with self.subTest(order):
                self.assertEqual(client.ask(order), DENIED)
        self.assertEqual([reason for *_, reason in self.trace(start)], [
            "wrong_worker", "outside_assignment", "unknown_assignment", "outside_assignment", "outside_assignment",
            "malformed_request", "malformed_request"])
        self.released(self.a.ask({"name": "a"}))

    def test_a_request_too_long_for_the_host_is_refused(self):
        self.assertEqual(self.a.ask({"name": "a", "invoke": ["metadata.read", "x" * 300]}), DENIED)
        self.assertEqual(self.a.ask({"name": "a"}), LOST)
        self.assertEqual(self.lab.calls(), [])
        self.released(self.b.ask({"name": "b"}))

    def test_a_value_that_json_cannot_carry_costs_no_channel(self):
        start = len(self.lab.events())
        self.assertEqual(self.a.ask({"name": "a", "unsent": "alpha"}), {"unsent": "TypeError"})
        self.assertEqual(self.trace(start), [])
        self.released(self.a.ask({"name": "a"}))

    def test_a_fraction_inside_the_result_is_data(self):
        # Only the frame's own serial and version are integers as written. Inside a result the same names are data.
        record = {"serial": 1.5, "version": 1.0}
        self.lab.order(reply={"result": {"region": record, "private": "p"}})
        self.assertEqual(self.a.ask({"name": "a"}), {"result": {"region": record}})

    def test_requests_that_overlap_reach_the_host_one_at_a_time(self):
        reply = self.a.ask({"name": "a", "together": 4})
        calls = self.lab.calls()
        results = sorted(result["region"] for result in reply.get("results", []))
        self.assertTrue(len(calls) == 4 and results == sorted(call["record"]["region"] for call in calls),
                        "not one released lookup for each of the four reads")

    def test_going_around_the_wrapper_changes_nothing(self):
        frame = {"serial": 90, "handle": self.handle, "action": "metadata.read", "resource": "alpha"}
        for change in ({"approved": True}, {"worker": "worker-b"}, {"resource": "beta"}, {"handle": self.peer}):
            with self.subTest(list(change)):
                reply = json.loads(self.a.ask({"raw": json.dumps({**frame, **change}) + "\n"})["line"])
                self.assertEqual(reply["error"], "Access denied")
                self.assertNotIn("result", reply)
        # What it may do anyway, it gets on the same terms as through the wrapper.
        reply = json.loads(self.a.ask({"raw": json.dumps(frame) + "\n"})["line"])
        self.assertEqual(reply.pop("serial"), 90)
        self.released(reply)

    def test_a_worker_holds_no_other_route_to_a_provider(self):
        lookup = {"route": json.dumps({"serial": 1, "request": "direct", "resource": "alpha"}) + "\n"}
        # The control: a worker that was given a route finds it, and that provider answers it without the host.
        route, end = socket.socketpair()
        with route:
            provider = self.lab.python("provide", end)
            holder = self.run_client(self.lab.channel("worker-c"), given=[route.fileno()])
        self.assertEqual(holder.ask(lookup), {"sent": [len(lookup["route"])]})
        self.assertEqual(provider.hear()["request"], "direct")
        for client, name in ((self.a, "a"), (self.b, "b")):
            self.released(client.ask({"name": name}))
            self.assertEqual(client.ask(lookup), {"sent": []})
            self.assertEqual(self.lab.calls(), [])

    def test_a_cancellation_during_the_lookup_withholds_the_result(self):
        for order in ({"name": "a"}, {"name": "a", "invoke": ["metadata.read", "alpha"]}):
            with self.subTest(order):
                start = len(self.lab.events())
                call, reply = self.paused(order, self.cancel)
                self.assertEqual(reply, DENIED)
                self.assertEqual([(phase, reason) for phase, *_, reason in self.trace(start)],
                                 [("invoke", "approved"), ("cancelled", "approved"), ("release", "cancelled")])
                self.assertEqual(self.lab.calls(), [])
                self.assertEqual(self.publish(call["request"]), "unsupported")
                self.handle = self.lab.approve("worker-a", key="second")["handle"]
                self.a.ask({"name": "a", "handle": self.handle})
        self.released(self.b.ask({"name": "b"}))

    def test_the_old_object_stays_ended_after_a_new_approval(self):
        self.released(self.a.ask({"name": "a"}))
        self.cancel()
        fresh = self.lab.approve("worker-a", key="fresh")["handle"]
        self.assertTrue(fresh != self.handle, "the new approval reused the handle")
        self.a.ask({"name": "fresh", "handle": fresh})
        for order in ({"name": "a"}, {"name": "a", "invoke": ["metadata.read", "alpha"]}):
            self.assertEqual(self.a.ask(order), DENIED)
        self.released(self.a.ask({"name": "fresh"}))
        self.assertEqual(self.a.ask({"name": "a"}), DENIED)
        self.assertEqual(self.lab.calls(), [])

    def test_an_assignment_is_over_at_its_deadline(self):
        short = self.lab.approve("worker-a", key="short", duration=1)
        self.a.ask({"name": "short", "handle": short["handle"]})
        self.released(self.a.ask({"name": "short"}))
        sleep(short["remaining"])  # The host counted this before it replied, so its deadline has passed.
        start = len(self.lab.events())
        for order in ({"name": "short"}, {"name": "short", "invoke": ["metadata.read", "alpha"]}):
            self.assertEqual(self.a.ask(order), DENIED)
        self.assertEqual([(phase, reason) for phase, *_, reason in self.trace(start)], [("invoke", "expired")] * 2)
        self.assertEqual(self.lab.calls(), [])
        self.released(self.a.ask({"name": "a"}))

    # M7, who may publish what: lookups, releases and findings.

    def effects(self, reads, releases, findings, published):
        """Compare the provider's own count with the host's record and with what was published."""
        records = [(event["phase"], event["reason"]) for event in self.lab.events() if event["worker"] == "worker-a"]
        self.assertEqual(
            (len(self.lab.calls()), records.count(("release", "approved")), int(published)), (reads, releases, findings))

    def test_cancelled_before_the_call(self):
        self.cancel()
        self.assertEqual(self.a.ask({"name": "a"}), DENIED)
        self.effects(0, 0, 0, self.publish("0" * 24) != "unsupported")

    def test_cancelled_during_the_call(self):
        self.lab.order(hold=True)
        self.a.tell({"name": "a"})
        call = self.lab.lookup()
        self.lab.looked_up.append(call)
        self.cancel()
        self.lab.order(hold=False)
        self.assertEqual(self.a.hear(), DENIED)
        self.effects(1, 0, 0, self.publish(call["request"]) != "unsupported")

    def request(self):
        """The ID of the last read that the host released."""
        return [e["request_id"] for e in self.lab.events() if e["phase"] == "release"][-1]

    def test_cancelled_after_the_release(self):
        self.assertIn("result", self.a.ask({"name": "a"}))
        request = self.request()
        self.cancel()
        done = self.publish(request)
        self.assertEqual(done, {"published": False, "state": "cancelled"})
        self.effects(1, 1, 0, done["published"])

    def test_not_cancelled(self):
        self.assertIn("result", self.a.ask({"name": "a"}))
        done = self.publish(self.request())
        self.assertEqual(done, {"published": True, "state": "completed"})
        self.effects(1, 1, 1, done["published"])
        self.assertEqual(self.publish(self.request()), "unsupported")
        self.assertEqual(self.a.ask({"name": "a"}), DENIED)
        self.effects(0, 1, 0, False)

    def test_a_finding_from_the_wrong_worker_request_or_claim_is_refused(self):
        for change in ({"worker": "worker-b"}, {"request": "0" * 24}, {"claim": False}):
            with self.subTest(change):
                self.assertIn("result", self.a.ask({"name": "a"}))
                self.assertEqual(self.publish(**{"request": self.request(), **change}), "unsupported")

    def test_a_cancelled_peer_leaves_the_other_running(self):
        self.cancel(self.peer)
        self.assertEqual(self.b.ask({"name": "b"}), DENIED)
        call = self.released(self.a.ask({"name": "a"}))
        self.assertTrue(self.publish(call["request"])["published"])

    def story(self, random):
        """A random walk over everything a worker and its owner do. What each step did, and every decision."""
        names, handles, requests, record = ["a"], {"a": self.handle}, {}, []
        for step in range(120):
            # Mostly the latest ones, so that some are still open.
            name = random.choice(names[-2:] if random.random() < 0.8 else names)
            resource = random.choice(["alpha", "alpha", "beta"])
            bound = random.random() < 0.5
            order = {"name": name} if bound else {"name": name, "invoke": ["metadata.read", resource]}
            act = random.choice(["read"] * 4 + ["approve", "publish"] * 3 + ["copied", "interrupted", "cancel"])
            if act == "approve":
                name = f"a{step}"
                handles[name] = self.lab.approve("worker-a", key=name)["handle"]
                names.append(name)
                self.a.ask({"name": name, "handle": handles[name]})
                continue
            if act == "cancel":
                outcome = self.lab.command("cancel", owner=OWNER, handle=handles[name])["state"]
            elif act == "publish":
                done = self.publish(requests.get(name, "0" * 24), handle=handles[name], claim=random.random() < 0.8)
                outcome = done if done == "unsupported" else "published" if done["published"] else "withheld"
            else:
                client = self.a
                if act == "copied":
                    client = self.b
                    client.ask({"name": name, "handle": handles[name]})
                if act == "interrupted":
                    # Cancel during the lookup, if the request gets that far.
                    self.lab.order(hold=True)
                    client.tell(order)
                    while client.lines.empty() and self.lab.provider.lines.empty():
                        sleep(0.001)
                    if client.lines.empty():
                        self.cancel(handles[name])
                    self.lab.order(hold=False)
                    reply = client.hear()
                else:
                    reply = client.ask(order)
                calls = self.lab.calls()
                if "result" in reply:
                    self.assertEqual(reply["result"], {"region": calls[0]["record"]["region"]})
                    requests[name] = calls[0]["request"]
                outcome = "released" if "result" in reply else "denied"
                self.assertIn(reply, ({"result": reply.get("result")}, DENIED))
                act = f"{act} {len(calls)}"
            record.append((step, name, act, outcome))
        return record, self.trace()

    # The host or the way to it fails.

    def test_a_host_that_stops_during_the_call_releases_nothing(self):
        _, reply = self.paused({"name": "a"}, self.lab.service.kill)
        self.assertEqual(reply, LOST)
        self.assertEqual(self.a.ask({"name": "a"}), LOST)
        self.assertEqual(self.b.ask({"name": "b"}), LOST)

    def test_a_restarted_host_denies_the_old_handle_and_takes_a_new_approval(self):
        self.released(self.a.ask({"name": "a"}))
        self.lab.service.kill()
        self.assertEqual(self.a.ask({"name": "a"}), LOST)
        self.lab = Lab()
        self.addCleanup(self.lab.close)
        client = self.client("worker-a")  # The old client stays lost. Its supervisor starts another.
        client.ask({"name": "old", "handle": self.handle})
        self.assertEqual(client.ask({"name": "old"}), DENIED)
        fresh = self.lab.approve("worker-a")["handle"]  # The same request as before the restart
        client.ask({"name": "fresh", "handle": fresh})
        self.assertEqual(client.ask({"name": "old"}), DENIED)
        self.assertEqual(self.lab.calls(), [])
        self.released(client.ask({"name": "fresh"}))
        self.assertEqual([reason for phase, *_, reason in self.trace() if phase != "approve"],
                         ["unknown_assignment"] * 2 + ["approved"] * 2)

    def test_a_program_the_worker_starts_does_not_hold_its_channel(self):
        # The program is this interpreter in both clients. It opens no descriptor of its own before it looks.
        self.assertEqual(self.a.ask({"child": sys.executable}), {"child": "refused"})
        self.released(self.a.ask({"name": "a"}))

    def relayed(self, alias):
        """A client whose bytes pass through this test on their way to the host."""
        host, (ours, theirs) = self.lab.channel(alias), socket.socketpair()
        for end in (host, ours):
            end.settimeout(WAIT)  # A client that never sends its next request fails here by name, not by the job limit.
        host, ours = (self.enterContext(end).makefile("rwb", buffering=0) for end in (host, ours))
        # The client is ready only after the greeting, so give the host's answer in advance.
        host.write(b'{"versions": [1]}\n')
        ours.write(host.readline())
        client = self.run_client(theirs)
        self.assertEqual(json.loads(ours.readline()), {"versions": [1]})
        return client, host, ours

    def test_an_old_reply_is_never_taken_for_a_new_one(self):
        client, host, ours = self.relayed("worker-c")
        handle = self.lab.approve("worker-c")["handle"]
        client.ask({"name": "c", "handle": handle})
        client.tell({"name": "c"})
        host.write(ours.readline())
        old = host.readline()
        ours.write(old)
        self.released(client.hear())
        client.tell({"name": "c"})
        ours.readline()  # The second request never reaches the host
        ours.write(old)
        self.assertEqual(client.hear(), LOST)
        self.assertEqual(client.ask({"name": "c"}), LOST)
        self.assertEqual(self.lab.calls(), [])

    # In the next four the test plays the host. They are negatives of the client's parser on a scripted peer:
    # the compiled service cannot send these replies. It passes a number on as written, and a provider answer
    # with one beyond a 64-bit float is no result there (rust_service_suite).

    def test_a_reply_outside_the_protocol_is_no_result(self):
        for reply in (
            b'{"serial": 1, "result": {"region": "x"}, "error": "Access denied"}\n',
            b'{"serial": 1, "result": {"region": "x"}, "result": {"region": "y"}}\n',
            b'{"serial": 1, "result": {"region": "x", "region": "y"}}\n',  # A repeated name at any depth
            b'{"serial": 1, "result": {"a": {"k": 1, "k": 2}}}\n',
            b'{\xc2\xa0"serial": 1, "result": {"region": "x"}}\n',  # A space that JSON does not have
            b'{"serial": 1, "result": "private-detail"}\n',
            b'{"serial": 1, "result": [{"region": "x"}]}\n',  # A result is one record, and a list is none
            b'{"serial": 1, "error": "private-detail"}\n',
            b'{"serial": 7, "error": "Access denied"}\n',  # A denial of some other request
            b'{"serial": true, "error": "Access denied"}\n',  # A denial names this request by its number, or none
            b'{"serial": 1.0, "error": "Access denied"}\n',  # A serial is an integer. 1.0 equals 1 and is none
            b'{"serial": 1.0, "result": {"region": "x"}}\n',
            b'{"serial": 1e0, "result": {"region": "x"}}\n',
            b'{"serial": 10e-1, "result": {"region": "x"}}\n',
            b'{"serial": null, "result": {"region": "x"}}\n',
            b'{"serial": true, "result": {"region": "x"}}\n',
            b'{"result": {"region": "x"}}\n',
            b'{"serial": 1, "result": {"region": NaN}}\n',
            b'{"serial": 1, "result": {"region": 1e400}}\n',  # No finite number
            b'{"serial": 1, "result": {"region": ' + b"9" * 5000 + b'}}\n',  # More digits than a client converts
            b'{"serial": 1, "result": {"region": "x"}}',  # Whole, but the line never ended
            b'private-detail\n',
            b"[]\n",
            b'{"serial": 1, "result": {"region": "' + b"x" * 70000 + b'"}}\n',
            # A frame is UTF-8 and nothing else. No client may guess at another encoding.
            b'\xef\xbb\xbf{"serial": 1, "result": {"region": "x"}}\n',  # A byte order mark
            b'{"serial": 1, "result": {"region": "\xed\xa0\x80"}}\n',  # Half a surrogate pair, as bytes
            '{"serial": 1, "result": {"region": "x"}}\n'.encode("utf-16-be"),
            '{"serial": 1, "result": {"region": "x"}}\n'.encode("utf-32-be"),
        ):
            with self.subTest(reply[:60]):
                ours, theirs = socket.socketpair()
                with ours:
                    ours.sendall(b'{"version":1}\n')
                    client = self.run_client(theirs)
                    client.ask({"name": "c", "handle": "A" + "0" * 64})
                    client.tell({"name": "c"})
                    # The client may hang up before it has read all of the last one.
                    with suppress(BrokenPipeError, ConnectionResetError):
                        ours.sendall(reply)
                        if not reply.endswith(b"\n"):
                            ours.shutdown(socket.SHUT_WR)
                    self.assertEqual(client.hear(), LOST)
                    self.assertEqual(client.ask({"name": "c"}), LOST)

    def test_a_host_that_hangs_up_with_the_request_unread_is_no_result(self):
        ours, theirs = socket.socketpair()
        with ours:
            ours.settimeout(WAIT)
            ours.sendall(b'{"version":1}\n')
            client = self.run_client(theirs)
            client.ask({"name": "c", "handle": "A" + "0" * 64})
            client.tell({"name": "c"})
            # Look at the greeting and the request, and leave both unread. On Linux the client's read then fails
            # with a reset, where Darwin gives it a plain end.
            deadline = monotonic() + WAIT
            while ours.recv(4096, socket.MSG_PEEK).count(b"\n") < 2:
                self.assertLess(monotonic(), deadline)
                sleep(0.01)
        self.assertEqual(client.hear(), LOST)
        self.assertEqual(client.ask({"name": "c"}), LOST)

    def test_no_common_version_starts_no_client(self):
        for reply in (b'{"version": 2}\n', b'{"version": true}\n', b'{"version":2,"version":1}\n',
                      b'{"version":1,"extra":1}\n', b'\xef\xbb\xbf{"version":1}\n',
                      b'{"version": 1.0}\n', b'{"version": 1e0}\n',
                      b'{"serial": null, "error": "Access denied"}\n', b""):
            with self.subTest(reply):
                ours, theirs = socket.socketpair()
                with ours:
                    ours.sendall(reply)
                    if not reply:
                        ours.shutdown(socket.SHUT_WR)
                    self.run_client(theirs, first=LOST)

    def test_a_host_that_stays_silent_is_given_up(self):
        ours, theirs = socket.socketpair()
        with ours:
            ours.sendall(b'{"version":1}\n')
            client = self.run_client(theirs, timeout=0.2)
            client.ask({"name": "c", "handle": "A" + "0" * 64})
            self.assertEqual(client.ask({"name": "c"}), LOST)
            # An answer that comes too late has nobody left to read it.
            with suppress(BrokenPipeError):
                ours.sendall(b'{"serial": 1, "result": {"region": "x"}}\n')
            self.assertEqual(client.ask({"name": "c"}), LOST)

    # In the next two the test plays the host as well. Their replies are answers to a client that can hold them.

    def test_the_replies_on_which_the_clients_differ(self):
        # Each row: an integer in a reply, what the Python client makes of it and what the JavaScript client makes
        # of it. Python holds any integer. A JavaScript number is a 64-bit float: it rounds the first of these, and
        # the second is not finite there. The service passes an integer on as its provider wrote it.
        for whole, *made in (
            (2 ** 53 + 1, {"result": {"region": 2 ** 53 + 1}}, {"result": {"region": 2 ** 53}}),
            (int("9" * 400), {"result": {"region": int("9" * 400)}}, LOST),
        ):
            with self.subTest(str(whole)[:20]):
                ours, theirs = socket.socketpair()
                with ours:
                    ours.sendall(b'{"version":1}\n')
                    client = self.run_client(theirs)
                    client.ask({"name": "c", "handle": "A" + "0" * 64})
                    client.tell({"name": "c"})
                    ours.sendall(b'{"serial": 1, "result": {"region": %d}}\n' % whole)
                    self.assertEqual(client.hear(), made[self.client_number])

    def test_a_reply_ends_at_its_newline(self):
        # Two answers in one write. What follows the first is read as the next reply, not as a part of this one.
        ours, theirs = socket.socketpair()
        with ours:
            ours.sendall(b'{"version":1}\n')
            client = self.run_client(theirs)
            client.ask({"name": "c", "handle": "A" + "0" * 64})
            client.tell({"name": "c"})
            ours.sendall(b'{"serial": 1, "result": {"region": "x"}}\n{"serial": 2, "result": {"region": "y"}}\n')
            self.assertEqual(client.hear(), {"result": {"region": "x"}})
            self.assertEqual(client.ask({"name": "c"}), {"result": {"region": "y"}})


class PythonClientTests(ClientCases, unittest.TestCase):
    command = [sys.executable, "-B", str(ROOT / "tests/rust_client.py")]
    environment = {"PYTHONPATH": str(ROOT / "sdk/python")}
    client_number = 0

    def grant(self, key, task, **changes):
        """Approve a read for the first client, and give it the handle and its task under the name `key`."""
        receipt = self.lab.approve("worker-a", key=key, task=task, **changes)
        self.a.ask({"name": key, "handle": receipt["handle"], "task": task,
                    "resource": changes.get("resource", "alpha")})
        return receipt

    def test_a_number_that_json_cannot_carry_costs_no_channel(self):
        # NaN and Infinity are not JSON. A host's parser may take them, so the client must not send them.
        start = len(self.lab.events())
        for number in (float("nan"), float("inf")):
            self.assertEqual(self.a.ask({"name": "a", "invoke": ["metadata.read", number]}), {"unsent": "ValueError"})
        self.assertEqual(self.trace(start), [])
        self.released(self.a.ask({"name": "a"}))

    def test_one_task_ends_and_the_other_continues(self):
        a, b = self.lab.task(), self.lab.task()
        first, second = self.grant("first", a), self.grant("second", b, resource="beta")
        start = len(self.lab.events())
        lookups, replies, counts = [], [], []

        def count(reply):
            lookups.extend(self.lab.calls())
            replies.append(reply)
            counts.append((len(lookups), sum("result" in reply for reply in replies)))

        def end():
            self.assertEqual(self.lab.command("end_task", owner=OWNER, task=a), {"ended": True})

        count(self.a.ask({"name": "first"}))
        count(self.a.ask({"name": "second"}))
        pending, reply = self.paused({"name": "first"}, end)
        lookups.append(pending)
        count(reply)
        count(self.a.ask({"name": "first"}))
        count(self.a.ask({"name": "second"}))
        self.assertEqual(counts, [(1, 1), (2, 2), (3, 2), (3, 2), (4, 3)])
        self.assertEqual(replies[2:4], [DENIED] * 2)
        self.assertEqual([call["resource"] for call in lookups], ["alpha", "beta", "alpha", "beta"])
        # PFL-069: a failure must not print the released field.
        self.assertTrue([replies[n] for n in (0, 1, 4)] ==
                        [{"result": {"region": lookups[n]["record"]["region"]}} for n in (0, 1, 3)],
                        "not the approved field of each lookup")
        one, two = first["reference"], second["reference"]
        self.assertEqual([(e["assignment"], e["phase"], e["reason"]) for e in self.lab.events()[start:]], [
            (one, "invoke", "approved"), (one, "release", "approved"),
            (two, "invoke", "approved"), (two, "release", "approved"),
            (one, "invoke", "approved"), (one, "cancelled", "approved"), (one, "release", "cancelled"),
            (one, "invoke", "cancelled"),
            (two, "invoke", "approved"), (two, "release", "approved")])

    def test_the_host_refuses_what_the_task_of_a_grant_does_not_cover(self):
        a, b = self.lab.task(), self.lab.task()
        handle = self.grant("own", a)["handle"]
        start = len(self.lab.events())
        cases = ((self.a, handle, None, "wrong_task"), (self.a, handle, b, "wrong_task"),
                 (self.a, handle, "0" * 24, "wrong_task"), (self.a, self.handle, a, "wrong_task"),
                 (self.b, handle, a, "wrong_worker"))
        for client, held, task, _ in cases:
            client.ask({"name": "wrong", "handle": held, "task": task})
            for order in ({"name": "wrong"}, {"name": "wrong", "invoke": ["metadata.read", "alpha"]}):
                self.assertEqual(client.ask(order), DENIED)
        self.assertEqual([reason for *_, reason in self.trace(start)],
                         [reason for *_, reason in cases for _ in range(2)])
        self.assertEqual(self.lab.calls(), [])
        self.released(self.a.ask({"name": "own"}))

    def test_a_grant_expires_inside_a_live_task(self):
        task = self.lab.task()
        self.grant("long", task)
        short = self.grant("short", task, duration=1)
        self.released(self.a.ask({"name": "short"}))
        sleep(short["remaining"])  # The host counted this before it replied, so its deadline has passed.
        self.assertEqual(self.a.ask({"name": "short"}), DENIED)
        self.assertEqual(self.trace()[-1][-1], "expired")
        self.assertEqual(self.lab.calls(), [])
        self.released(self.a.ask({"name": "long"}))

    def test_an_interrupted_read_releases_nothing(self):
        self.lab.order(hold=True)
        self.a.tell({"name": "a"})
        call = self.lab.lookup()
        self.a.process.send_signal(signal.SIGINT)
        self.assertEqual(self.a.hear(), {"interrupted": True})
        self.lab.order(hold=False)
        deadline = monotonic() + WAIT
        while len(checks := [e["reason"] for e in self.lab.events() if e["request_id"] == call["request"]]) < 2:
            self.assertLess(monotonic(), deadline, "the release was never decided")
        self.assertEqual(checks, ["approved", "wrong_recipient"])
        self.assertEqual(self.a.ask({"name": "a"}), LOST)

    def test_a_reply_nested_too_deep_is_no_result(self):
        # The test plays the host, as above. Python gives up on the depth before it has a value.
        ours, theirs = socket.socketpair()
        with ours:
            ours.sendall(b'{"version":1}\n')
            client = self.run_client(theirs)
            client.ask({"name": "c", "handle": "A" + "0" * 64})
            client.tell({"name": "c"})
            ours.sendall(b'{"serial": 1, "result": {"region": ' + b"[" * 10_000 + b"]" * 10_000 + b"}}\n")
            self.assertEqual(client.hear(), LOST)


class JavaScriptClientTests(ClientCases, unittest.TestCase):
    command = ["node", str(ROOT / "examples/example-app/test/rust-client.mjs")]
    client_number = 1


class ParityTests(unittest.TestCase):
    def test_both_clients_leave_the_same_record(self):
        reached = set()
        for seed in (1, 2):
            stories = []
            for client in (PythonClientTests, JavaScriptClientTests):
                case = client("story")
                try:
                    case.setUp()
                    stories.append(case.story(Random(seed)))
                finally:
                    case.doCleanups()
            self.assertEqual(*stories)
            reached |= {outcome for *_, outcome in stories[0][0]}
        self.assertEqual(reached, {
            "released", "denied", "cancelled", "completed", "published", "withheld", "unsupported"})


if __name__ == "__main__":
    unittest.main()
