"""The Rust host as a real process, with real worker processes around it. Its provider here is a fixture process."""

import errno
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from queue import Queue
from tempfile import TemporaryFile
from threading import Thread

ROOT = Path(__file__).resolve().parent.parent
BINARY = Path(os.environ.get("EA_RUST_SERVICE", ROOT / "rust/service/target/debug/ephemeral-service"))
WAIT = 5
OWNER = "operator"
POLICY = {
    "versions": [1],
    "permissions": [[OWNER, worker, resource] for worker in ("worker-a", "worker-b", "worker-c")
                    for resource in ("alpha", "beta")],
    "stewards": [["steward", "organization", "alpha"]],
    "reviewed": [],
    "field": "region",
}


def relay(channel):
    """A worker that sends exactly the bytes it is given and passes back exactly what it receives."""
    with socket.socket(fileno=channel) as host, host.makefile("rb") as replies:
        for line in sys.stdin:
            order = json.loads(line)
            try:
                host.sendall(bytes.fromhex(order["send"]))
                if order.get("end"):
                    host.shutdown(socket.SHUT_WR)
                reply = replies.readline().decode() if order.get("wait", True) else "sent"
            except OSError as error:
                # Darwin says ENOTCONN, not EPIPE, to a send that meets the host's close itself (PFL-233).
                if error.errno not in (errno.EPIPE, errno.ECONNRESET, errno.ENOTCONN):
                    raise
                reply = ""
            print(json.dumps(reply), flush=True)


def provide(channel):
    """A fixture provider that alone holds an unlinked file. Every lookup writes a fresh record and reads it back.

    A test can order it to hold, change or break its reply. No product code imports it."""
    orders = Queue()

    def say(message):
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()

    def listen():
        for line in sys.stdin:
            orders.put(json.loads(line))
            say("noted")

    Thread(target=listen, daemon=True).start()
    with socket.socket(fileno=channel) as host, host.makefile("rb") as requests, TemporaryFile("w+") as store:
        held = False
        for line in requests:
            request = json.loads(line)
            store.seek(0)
            json.dump({"region": secrets.token_hex(16), "private": secrets.token_hex(16)}, store)
            store.truncate()
            store.seek(0)
            record = json.load(store)
            reply = {"serial": request["serial"], "result": record, "finding": True}
            # Reported before the reply, so the count never depends on what the host says about it.
            say({**request, "record": record})
            while held or not orders.empty():
                order = orders.get()
                held = order.get("hold", held)
                reply.update(order.get("reply", {}))
                if "raw" in order:
                    reply = None
                    host.sendall(order["raw"].encode())
                if order.get("half_close"):  # Say nothing more, and go on listening.
                    reply = None
                    host.shutdown(socket.SHUT_WR)
                if reply is None:  # This lookup is answered. The next order is for the next one.
                    break
            try:
                if reply:
                    host.sendall(json.dumps(reply).encode() + b"\n")
            except BrokenPipeError:
                return


class Child:
    """One process that this test started, driven by lines of JSON."""

    def __init__(self, command, fds=(), **options):
        self.process = subprocess.Popen(
            list(map(str, command)), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
            pass_fds=fds, **options)
        self.lines = Queue()
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def tell(self, message):
        self.process.stdin.write(json.dumps(message) + "\n")

    def hear(self):
        line = self.lines.get(timeout=WAIT)
        if line is None:
            self.lines.put(None)  # It stays gone, however often it is asked.
            return None
        return json.loads(line)

    def ask(self, message):
        self.tell(message)
        return self.hear()

    def kill(self):
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL)
        self.process.wait(WAIT)

    def close(self):
        self.kill()
        self.reader.join(WAIT)
        with suppress(BrokenPipeError):
            self.process.stdin.close()
        self.process.stdout.close()


class Lab:
    """A service with its provider. Every worker gets one inherited channel and nothing else."""

    def __init__(self, policy=None, channels=4, buffer=None):
        pairs = [socket.socketpair() for _ in range(channels + 1)]
        for pair in pairs if buffer else ():
            pair[0].setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, buffer)  # What the host can have under way
        self.host_ends = [pair[0].fileno() for pair in pairs]
        self.free = [pair[1] for pair in pairs]
        self.children = []
        try:
            self.service = self.start([BINARY, *self.host_ends], self.host_ends)
        finally:
            for pair in pairs:
                pair[0].close()
        self.provider = self.python("provide", self.free.pop(0))
        self.looked_up = []
        self.unused = self.host_ends[1:]
        self.serial = 0
        self.opened = self.command("open", provider=self.host_ends[0], **{**POLICY, **(policy or {})})

    def start(self, command, fds=(), **options):
        child = Child(command, fds, cwd=ROOT, **options)
        self.children.append(child)
        return child

    def python(self, role, channel):
        """Run one function of this file in its own process, holding its end of one channel."""
        code = f"import sys; sys.path.insert(0, {str(ROOT / 'tests')!r}); import rust_service; rust_service.{role}"
        fd = channel.fileno()
        child = self.start([sys.executable, "-B", "-c", f"{code}({fd})"], [fd])
        channel.close()
        return child

    def raw(self, message):
        """One supervisor frame, exactly as written."""
        self.service.process.stdin.write(message)
        return self.service.hear()

    def command(self, op, **fields):
        self.serial += 1
        reply = self.service.ask({"serial": self.serial, "op": op, **fields})
        assert reply["serial"] == self.serial, reply
        return reply.get("result", reply.get("error"))

    def channel(self, alias):
        """The worker's end of a channel that the service now treats as `alias`."""
        assert self.command("bind", alias=alias, channel=self.unused.pop(0)) == {"bound": True}
        return self.free.pop(0)

    def worker(self, alias):
        return Relay(self.python("relay", self.channel(alias)))

    def approve(self, worker, resource="alpha", key="task", **changes):
        # A request key belongs to the owner, so each worker gets its own.
        return self.command("approve", **{
            "owner": OWNER, "worker": worker, "action": "metadata.read", "resource": resource,
            "recipient": worker, "duration": 60, "request_key": f"{worker}-{key}", **changes})

    def task(self):
        return self.command("start_task", owner=OWNER)["task"]

    def events(self):
        events = []
        while page := self.command("log", after=len(events))["events"]:
            events += page
        return events

    def order(self, **order):
        """Tell the provider how to answer from now on, and wait until it has heard."""
        with suppress(BrokenPipeError):  # It went with its channel. What it said before that is still here.
            self.provider.tell(order)
        while (said := self.provider.hear()) not in (None, "noted"):
            self.looked_up.append(said)

    def lookup(self):
        """The next lookup that the provider reports, before it answers the host."""
        return self.looked_up.pop(0) if self.looked_up else self.provider.hear()

    def calls(self):
        """Every lookup since the last time this was asked, in the provider's own words."""
        self.order()
        calls, self.looked_up = self.looked_up, []
        return calls

    def close(self):
        for child in reversed(self.children):
            child.close()
        for channel in self.free:
            channel.close()


class Relay:
    def __init__(self, child):
        self.child = child
        self.serial = 0

    def send(self, frame, **options):
        """Send these bytes. The reply line comes back unparsed, or empty once the host has gone."""
        return self.child.ask({"send": frame.encode().hex(), **options})

    def agree(self, *versions):
        return self.send(json.dumps({"versions": list(versions or [1])}) + "\n")

    def request(self, handle, action="metadata.read", resource="alpha", **task):
        self.serial += 1
        return json.dumps({
            "serial": self.serial, "handle": handle, "action": action, "resource": resource, **task}) + "\n"

    def read(self, handle, *target, **task):
        return json.loads(self.send(self.request(handle, *target, **task)))
