"""Races on the Rust engine, through real client processes (#130).

An event orders every race: the provider or the store waits inside its call until the test has ended the access or
cut the worker off. No sleep orders anything. The one timed step is the host's own patience for a commit it cannot
place.

A client process carries one exchange at a time, so what a worker does while its own read is held (a read under its
other assignment, a surrender) enters the tool on that worker's verified channel.
"""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

import _ephemeral_authorization
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
import workers
from authorization import Authority, MetadataTool, Unconfirmed
from scenario import LocalWorker, Scenario

STEWARD = ("organization", "organization", "alpha")
CANARY = "synthetic-private-field"
STORE_DETAIL = "private-store-detail"
WAIT = 60  # Fails a hung test. It orders nothing.
ALLOWED, RELEASED = ("invoke", "approved", "allow"), ("release", "approved", "allow")
USED = [ALLOWED, RELEASED]
# How access ends: the reason every later use is refused for, and the records the ending itself leaves.
ENDINGS = {
    "cancelled": ("cancelled", ["cancelled"]),
    "completed": ("completed", ["completed"]),
    "task": ("cancelled", ["cancelled"]),  # Only the held assignment is in the task.
    "parent": ("cancelled", ["cancelled"]),  # It is in a task under the one that ends.
    "surrender": ("surrendered", ["surrender"]),
    "restrict": ("revoked", ["restrict", "revoked"]),
    "suspend": ("suspended", ["suspend", "suspended"]),
    "deadline": ("expired", []),
}
ANSWERS = {"cancelled": "cancelled", "completed": "completed", "surrender": {"active": False}}


class Tap:
    """One end of a client's pipe. It keeps the exact bytes each way."""

    def __init__(self, pipe):
        self.pipe, self.got, self.sent = pipe, [], []

    def recv_bytes(self):
        self.got.append(self.pipe.recv_bytes())
        return self.got[-1]

    def send_bytes(self, data):
        self.sent.append(data)  # Kept even when the pipe refuses it: it is all the host tried to tell a dead client.
        self.pipe.send_bytes(data)

    def __getattr__(self, name):
        return getattr(self.pipe, name)


def read(handle, resource="alpha"):
    return dict(handle=handle, action="metadata.read", resource=resource)


def write(handle, resource, value):
    return dict(handle=handle, resource=resource, value=value)


def records(auth, start=0):
    return [(event["phase"], event["reason"], event["decision"]) for event in auth.events[start:]]


class Races(unittest.TestCase):
    def setUp(self):
        self.lab, self.clients, self.hold = Scenario(), [], False
        self.owner, (self.a, self.b) = self.lab.owner, self.lab.workers
        self.permissions = {(self.owner, worker, resource)
                            for worker in (self.a, self.b, "worker-c") for resource in ("alpha", "beta")}

    def launch(self, _alias):
        client = LocalWorker()
        # `control` echoes what the client process received, so its `got` is the raw reply as the process saw it.
        client.control, client.channel = Tap(client.control), Tap(client.channel)
        self.clients.append(client)
        return client

    def host(self):
        host = workers.Host(self.launch, bindings=_ephemeral_authorization.Workers())
        self.addCleanup(host.close)
        return host, host.start(self.a), host.start(self.b)

    def world(self, host, hold=False):
        """A new authority generation over the same client processes, with nothing carried over."""
        lab = self.lab
        lab.now, self.hold, self.entered, self.resume = 0, hold, Event(), Event()
        for kept in (lab.calls, lab.writes, lab.staged):
            kept.clear()
        lab.statuses.update(alpha="ready", beta="ready")
        for client in self.clients:
            for tap in (client.control, client.channel):
                tap.got.clear(), tap.sent.clear()
        auth = Authority(self.permissions, lab.clock, engine="rust", stewards=(STEWARD,))
        self.above = auth.task(self.owner)
        self.tasks = {"task": auth.task(self.owner), "parent": auth.task(self.owner, self.above)}
        self.assertIs(type(auth._host), _ephemeral_authorization.Host)
        return auth, MetadataTool(auth, host.verify, self.provider, store=lab)

    def provider(self, resource, request_id):
        found = self.lab.metadata(resource, request_id)
        found["region"] += f"-{len(self.lab.calls)}"  # Each call's value is its own, so a leak names its call.
        if self.hold and resource == "alpha" and not self.entered.is_set():
            self.entered.set()
            self.resume.wait(WAIT)
        return found

    def approve(self, auth, worker, resource, key, action="metadata.read", duration=300, task=None):
        return auth.approve(self.owner, worker=worker, recipient=worker, action=action, resource=resource,
                            duration=duration, request_key=key, task=task)

    def end(self, way, auth, tool, client, handle):
        """End the held assignment, which lasts 10. Returns what the ending answered."""
        if way in ("cancelled", "completed"):
            return auth.close(self.owner, handle, way)
        if way in self.tasks:
            return auth.end_task(self.owner, self.above if way == "parent" else self.tasks[way])
        if way == "surrender":
            return tool.surrender(client.channel, {"handle": handle})
        if way == "deadline":
            self.lab.now = 10
            return None
        return getattr(auth, way)(*STEWARD)

    def sealed(self, *auths, withheld=(), handles=()):
        """Nothing private reached a client process or a record. `withheld` are values nobody was authorised to get."""
        wire = b"".join(part for client in self.clients for tap in (client.control, client.channel)
                        for part in tap.got + tap.sent)
        log = json.dumps([auth.events for auth in auths])
        for value in (CANARY, STORE_DETAIL, *withheld):
            self.assertNotIn(value.encode(), wire)
            self.assertNotIn(value, log)
        for handle in handles:
            self.assertNotIn(handle, log)

    def settled(self, auth):
        # The store's answer has a thread of its own, which can finish after the write and the ending. One that never
        # comes still fails below.
        deadline = monotonic() + WAIT
        while auth._host.pending()["asking"] and monotonic() < deadline:
            sleep(0.001)
        pending = auth._host.pending()
        self.assertEqual({what: left for what, left in pending.items() if left and what != "restrictions"}, {})

    def test_a_read_ended_while_its_provider_is_held_reaches_nobody(self):
        host, a, b = self.host()
        for way, (reason, left) in ENDINGS.items():
            with self.subTest(ending=way):
                auth, tool = self.world(host, hold=True)
                # A restriction ends every assignment on alpha, so there the peer works on beta.
                other, region = ("beta", "west") if way in ("restrict", "suspend") else ("alpha", "east")
                held = self.approve(auth, self.a, "alpha", "held", duration=10, task=self.tasks.get(way))
                sibling = self.approve(auth, self.a, "beta", "sibling")
                peer = self.approve(auth, self.b, other, "peer")
                start = len(auth.events)
                with ThreadPoolExecutor(1) as pool:
                    reading = pool.submit(a.invoke, tool, read(held))
                    try:
                        self.assertTrue(self.entered.wait(WAIT))
                        # The worker's other assignment and another worker each finish a read meanwhile.
                        self.assertEqual(tool.invoke(a.channel, read(sibling, "beta")), {"region": "west-2"})
                        self.assertEqual(b.invoke(tool, read(peer, other)), {"region": f"{region}-3"})
                        self.assertFalse(reading.done())
                        self.assertEqual(records(auth, start), [ALLOWED, *USED, *USED])
                        self.assertEqual(self.end(way, auth, tool, a, held), ANSWERS.get(way))
                    finally:
                        self.resume.set()
                    with self.assertRaises(PermissionError):
                        reading.result(WAIT)

                request = self.lab.calls[0][1]
                self.assertEqual([call for call in self.lab.calls if call[1] == request], [("alpha", request)])
                self.assertEqual(records(auth, start), [
                    ALLOWED, *USED, *USED, *((phase, "approved", "allow") for phase in left),
                    ("release", reason, "deny")])
                self.assertEqual([auth.events[at]["request_id"] for at in (start, -1)], [request, request])
                self.assertEqual(a.control.got, [b"null"])
                self.assertEqual(b.control.got, [json.dumps({"region": f"{region}-3"}).encode()])
                self.settled(auth)
                # The others go on, now through their client processes.
                self.assertEqual(a.invoke(tool, read(sibling, "beta")), {"region": "west-4"})
                self.assertEqual(b.invoke(tool, read(peer, other)), {"region": f"{region}-5"})
                self.assertEqual(len(self.lab.calls), 5)
                self.sealed(auth, withheld=("east-1",), handles=(held, sibling, peer))

    def test_a_read_suspended_while_held_stays_withheld_once_resumed(self):
        host, a, _ = self.host()
        auth, tool = self.world(host, hold=True)
        held = self.approve(auth, self.a, "alpha", "held")
        start = len(auth.events)
        with ThreadPoolExecutor(1) as pool:
            reading = pool.submit(a.invoke, tool, read(held))
            try:
                self.assertTrue(self.entered.wait(WAIT))
                auth.suspend(*STEWARD)
                auth.lift(*STEWARD)
                auth.resume(self.owner, held)  # Active again before the provider returns.
            finally:
                self.resume.set()
            with self.assertRaises(PermissionError):
                reading.result(WAIT)
        self.assertEqual(records(auth, start), [ALLOWED, *((phase, "approved", "allow") for phase in (
            "suspend", "suspended", "lift", "resume")), ("release", "suspended", "deny")])
        self.assertEqual(a.control.got, [b"null"])
        self.assertEqual(a.invoke(tool, read(held)), {"region": "east-2"})  # Only the read begun before it is lost.
        self.sealed(auth, withheld=("east-1",), handles=(held,))

    def test_a_write_ended_while_its_commit_is_held_gets_no_receipt_the_store_cannot_prove(self):
        host, a, b = self.host()
        lab, commit = self.lab, self.lab.commit
        cases = [(way, store) for way in ENDINGS if way != "deadline" for store in ("landed", "refused", "unknown")]
        # No ending call is made at a deadline, so nobody asks the store: one case covers it.
        for way, store in (*cases, ("deadline", "landed")):
            with self.subTest(ending=way, store=store):
                auth, tool = self.world(host)
                asked, refused = Event(), set()
                reason, left = ENDINGS[way]

                def held_commit(staged):
                    if lab.staged[staged][0] != "alpha":
                        return commit(staged)
                    if store == "landed":
                        commit(staged)  # In the store before anything ends.
                    self.entered.set()
                    self.resume.wait(WAIT)
                    if store != "landed":
                        if staged in refused:
                            raise OSError(STORE_DETAIL)
                        commit(staged)

                def revoke(request_id):
                    try:
                        if store == "unknown":
                            raise TimeoutError(STORE_DETAIL)
                        if request_id not in lab.staged:
                            return "committed"
                        refused.add(request_id)
                        return "revoked"
                    finally:
                        asked.set()

                held = self.approve(auth, self.a, "alpha", "held", "metadata.write", 10,
                                    self.tasks.get(way))
                sibling = self.approve(auth, self.a, "beta", "sibling", "metadata.write")
                peer = self.approve(auth, self.b, "beta", "peer", "metadata.write")
                start = len(auth.events)
                receipt = store == "landed" and way != "deadline"
                with patch.object(lab, "commit", held_commit), patch.object(lab, "revoke", revoke, create=True), \
                        patch("authorization.COMMIT_WAIT", 0.2 if store == "unknown" else WAIT), \
                        ThreadPoolExecutor(2) as pool:
                    writing = pool.submit(a.invoke, tool, write(held, "alpha", "held"), "write")
                    try:
                        self.assertTrue(self.entered.wait(WAIT))
                        self.assertEqual(tool.write(a.channel, write(sibling, "beta", "sibling")), {"committed": True})
                        self.assertEqual(b.invoke(tool, write(peer, "beta", "peer"), "write"), {"committed": True})
                        self.assertFalse(writing.done())
                        ending = pool.submit(self.end, way, auth, tool, a, held)
                        if receipt:
                            # The store says the write landed, so the ending waits for the commit to return.
                            self.assertTrue(asked.wait(WAIT))
                            self.assertFalse(ending.done())
                        else:
                            ending.exception(WAIT)  # The ending is over, whatever it answered.
                            self.assertFalse(writing.done())
                    finally:
                        self.resume.set()
                    if receipt:
                        self.assertEqual(writing.result(WAIT), {"committed": True})
                    else:
                        with self.assertRaises(PermissionError):
                            writing.result(WAIT)
                    if store == "unknown" and way != "surrender":
                        self.assertIsInstance(ending.exception(WAIT), Unconfirmed)
                    else:
                        self.assertEqual(ending.result(WAIT), ANSWERS.get(way))

                ended = [(phase, "approved", "allow") for phase in left]
                kept = ("failed", "retry_permitted", "deny")
                self.assertEqual(records(auth, start), [*USED, *USED, *USED, *{
                    "landed": ended if receipt else [kept, ("commit", "quarantined", "deny")],
                    "refused": [("commit", "revoked", "deny"), *ended],
                    "unknown": [kept, *ended, ("commit", "quarantined", "deny")],
                }[store]])
                request = lab.writes[0][2]
                self.assertEqual({event["request_id"] for event in auth.events[start:]
                                  if event["phase"] in ("failed", "commit")} - {request}, set())
                self.assertEqual([step for step, resource, _ in lab.writes if resource == "alpha"],
                                 ["prepare"] if store == "refused" else ["prepare", "commit"])
                self.assertEqual(lab.statuses["alpha"], "ready" if store == "refused" else "held")
                self.assertEqual(a.control.got, [b'{"committed": true}' if receipt else b"null"])
                self.settled(auth)
                # The old handle writes nothing, and the others go on.
                with self.assertRaises(PermissionError):
                    a.invoke(tool, write(held, "alpha", "again"), "write")
                self.assertEqual(records(auth)[-1], ("invoke", reason, "deny"))
                self.assertEqual(a.invoke(tool, write(sibling, "beta", "more"), "write"), {"committed": True})
                self.assertEqual(b.invoke(tool, write(peer, "beta", "last"), "write"), {"committed": True})
                self.assertEqual(sum(resource == "alpha" for _, resource, _ in lab.writes), 1 + (store != "refused"))
                self.assertEqual(lab.statuses["beta"], "last")
                self.sealed(auth, handles=(held, sibling, peer))

    def test_an_old_handle_reads_nothing(self):
        host, a, _ = self.host()
        for way, (reason, _) in ENDINGS.items():
            with self.subTest(ending=way):
                auth, tool = self.world(host)
                task = self.tasks.get(way)
                held = self.approve(auth, self.a, "alpha", "held", duration=10, task=task)
                self.assertEqual(a.invoke(tool, read(held)), {"region": "east-1"})  # The handle was live.
                self.end(way, auth, tool, a, held)

                def refused(tool, reason):
                    with self.assertRaises(PermissionError):
                        a.invoke(tool, read(held))
                    self.assertEqual(records(tool.authority)[-1], ("invoke", reason, "deny"))

                refused(tool, reason)
                # The owner retries the approval key that ended. It issues nothing new.
                if way in ("restrict", "suspend", *self.tasks):
                    with self.assertRaises(PermissionError):
                        self.approve(auth, self.a, "alpha", "held", duration=10, task=task)
                else:
                    self.assertEqual(self.approve(auth, self.a, "alpha", "held", duration=10, task=task), held)
                refused(tool, reason)
                # A new authority generation knows no earlier handle, even once it approves the same key again.
                again = Authority(self.permissions, self.lab.clock, engine="rust", stewards=(STEWARD,))
                restarted = MetadataTool(again, host.verify, self.provider)
                self.lab.now, task = 0, task and again.task(self.owner)
                self.assertNotEqual(self.approve(again, self.a, "alpha", "held", duration=10, task=task), held)
                refused(restarted, "unknown_assignment")
                self.assertEqual(len(self.lab.calls), 1)
                self.assertEqual(a.control.got, [b'{"region": "east-1"}', b"null", b"null", b"null"])
                self.sealed(auth, again, handles=(held,))

    def test_a_worker_cut_off_during_a_read_gets_nothing(self):
        for way in ("unbind", "retire", "replace", "die"):
            with self.subTest(way=way):
                host, a, b = self.host()
                auth, tool = self.world(host, hold=True)
                held, peer = self.approve(auth, self.a, "alpha", "held"), self.approve(auth, self.b, "alpha", "peer")
                start, late = len(auth.events), []
                with ThreadPoolExecutor(1) as pool:
                    reading = pool.submit(a.invoke, tool, read(held))
                    try:
                        self.assertTrue(self.entered.wait(WAIT))
                        if way == "unbind":
                            host.unbind(self.a)
                        elif way == "die":
                            a.process.kill()
                            a.process.join(WAIT)
                        else:
                            host.retire(self.a)
                        if way == "replace":
                            with self.assertRaises(ValueError):
                                host.start(self.a)  # The alias is never recycled.
                            c = host.start("worker-c")
                            with self.assertRaises(PermissionError):
                                c.invoke(tool, read(held))
                            self.assertEqual(c.control.got, [b"null"])
                            late = [("invoke", "wrong_worker", "deny")]
                    finally:
                        self.resume.set()
                    # An open channel takes the denial. A closed or dead one takes nothing.
                    with self.assertRaises(PermissionError if way == "unbind" else OSError):
                        reading.result(WAIT)

                request = self.lab.calls[0][1]
                self.assertEqual(records(auth, start), [ALLOWED, *late, ("release", "wrong_recipient", "deny")])
                # The read happened once, and its record outlives the worker.
                self.assertEqual([auth.events[at]["request_id"] for at in (start, -1)], [request, request])
                self.assertEqual(self.lab.calls, [("alpha", request)])
                self.assertEqual(a.control.got, [b"null"] if way == "unbind" else [])
                self.assertEqual(a.channel.sent, [b"null"])
                self.settled(auth)
                self.assertEqual(b.invoke(tool, read(peer)), {"region": "east-2"})
                self.sealed(auth, withheld=("east-1",), handles=(held, peer))

    def test_the_canary_reaches_only_a_recipient_authorised_at_release(self):
        """The control for every other case: the taps do see a value the host releases."""
        host, a, b = self.host()
        auth, tool = self.world(host)
        held = self.approve(auth, self.a, "alpha", "held")
        self.assertEqual(a.invoke(tool, read(held)), {"region": "east-1"})
        self.assertEqual(a.control.got, [b'{"region": "east-1"}'])  # The approved field alone.
        with self.assertRaises(PermissionError):
            b.invoke(tool, read(held))  # Another worker's process presents the handle.
        self.assertEqual(b.control.got, [b"null"])
        self.assertEqual(len(self.lab.calls), 1)
        self.sealed(auth, handles=(held,))
        with self.assertRaises(AssertionError):
            self.sealed(auth, withheld=("east-1",))


if __name__ == "__main__":
    unittest.main()
