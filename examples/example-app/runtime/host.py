"""Local trusted host. Only the supervisor has the control pipe."""

import json
import os
import secrets
import select
import socket
import sqlite3
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from contextlib import ExitStack, closing, suppress
from dataclasses import replace

from authorization import TERMINAL, Authority, MetadataTool
from examples.delegation.review import publishable
from examples.postgres.agent import unique_fields
from examples.postgres.fixture import fixture
from storage import MeasuredStorage
from workers import ENGINE, bindings
import live
import release


def peer(channel):
    if sys.platform == "linux":
        pid, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        return pid, uid
    if sys.platform == "darwin":
        # Darwin SOL_LOCAL, LOCAL_PEERPID and xucred from LOCAL_PEERCRED.
        pid = channel.getsockopt(0, 2)
        _, uid = struct.unpack_from("II", channel.getsockopt(0, 1, 128))
        return pid, uid
    raise OSError("Unsupported local credential mechanism")


class LabAuthority(Authority):
    unavailable = False
    by_rust = 0  # Checks that the compiled host allowed

    def authorize(self, *args, **kwargs):
        if self.unavailable:
            raise ConnectionError
        return super().authorize(*args, **kwargs)


if ENGINE == "rust":
    from _rust_authority import RustAuthority

    class LabAuthority(RustAuthority):
        unavailable = False
        by_rust = 0

        def _write(self, event):
            """Only the compiled host calls this, with each record it makes."""
            super()._write(event)
            self.by_rust += event["phase"] in ("invoke", "release", "publish") and event["decision"] == "allow"

        def mediate_read(self, tool, channel, message):
            """Rust runs a whole read and never calls `authorize`, so an injected outage starts here."""
            if self.unavailable:
                self.record_denial("invoke", "authority_unavailable", secrets.token_hex(12), tool.verify(channel),
                                   message["resource"])
                raise PermissionError("Access denied")
            return super().mediate_read(tool, channel, message)


INVENTORIES = {"release": ["build", "backup"], "order": ["stock", "pickup"]}


class _SocketWorker:
    """One bound Playground socket for the compiled Workers table."""

    def __init__(self, host, channel, instance_id):
        self._host = host
        self._channel = channel
        self.instance_id = instance_id

    def proves(self, channel):
        if self._host.fault == "verifier":
            raise OSError("Verifier unavailable")
        if channel is None or channel is not self._channel:
            return False
        return channel.fileno() >= 0 and not select.select([channel], [], [], 0)[0]


class _Channels(dict):
    """Maps alias -> socket for Python I/O. First bind registers the worker in Rust."""

    def __init__(self, on_bind):
        super().__init__()
        self._on_bind = on_bind

    def __setitem__(self, alias, channel):
        self._on_bind(alias, channel)
        super().__setitem__(alias, channel)


class Host:
    def __init__(self, listener, cleanup, postgres=False, example="storage", preset="standard"):
        if example != "storage" and postgres:
            raise ValueError("Synthetic example only")
        if example not in INVENTORIES and (example != "storage" or preset != "standard"):
            raise ValueError("Invalid scenario")
        self.tasks = {}
        self.quantity = 3
        if example == "release":
            build, age = {"standard": ("passed", 32), "fresh": ("passed", 24),
                          "late": ("passed", 25), "failed": ("failed", 24)}[preset]
            self.tasks = {"a": ("build", build), "b": ("backup", age)}
        elif example == "order":
            self.quantity, slots = {"standard": (3, 1), "two": (2, 1), "closed": (2, 0)}[preset]
            self.tasks = {"a": ("stock", 2), "b": ("pickup", slots)}
        self.field = "status" if self.tasks else "region"
        self.commission = "ship"  # P29: the owner's question. "report" asks for both checks.
        self.choices = {}  # P29: alias -> the live choice its next read asks the model to make
        self.chosen = {}   # P29: alias -> [tool the model chose or None, sha256 of the prompt it saw]
        self.sampling = None
        self.listener = listener
        self.cleanup = cleanup
        self.port = None
        self._bindings = bindings()
        self._workers = {}
        self.channels = _Channels(self._bind_worker)
        self.handles = {}
        self.deadlines = {}
        self.evidence = {}
        self.findings = {}  # P29: alias -> its verified finding. Publishing consumes evidence, not this.
        self.reads = []
        self.storage = MeasuredStorage(cleanup.enter_context(fixture())) if postgres else None
        self.frozen = None
        self.fault = None
        self.interrupt = None
        self.progress = None
        self.permissions = {("owner", alias, resource) for alias in ("a", "b", "c")
                            for resource in ("alpha", "beta")}
        if self.tasks:
            self.permissions = {("owner", alias, task[0]) for alias, task in self.tasks.items()}
        self.clock = lambda: time.monotonic() if self.frozen is None else self.frozen
        self.authority = LabAuthority(self.permissions, self.clock, engine=ENGINE, projection=self.field)
        self.tool = MetadataTool(self.authority, self.verify, self.lookup, field=self.field)

    def open_recovery(self, path, conflict):
        if ENGINE != "python":
            raise ValueError("The SQLite store decides in Python only")
        from _sqlite_approval import _SQLiteApprovals

        if conflict:
            # Only the supervisor supplies this disposable copy of a closed store.
            with closing(sqlite3.connect(path)) as db, db:
                if db.execute("UPDATE assignments SET state='active' WHERE state='cancelled'").rowcount != 1:
                    raise ValueError("Missing cancelled fixture")
        self.authority = _SQLiteApprovals(path, self.permissions, self.clock, projection=self.field)
        self.cleanup.callback(self.authority.shutdown)
        self.tool = MetadataTool(self.authority, self.verify, self.lookup, field=self.field)

    def receipt(self):
        # Private owner projection. Never send journal snapshots to a worker.
        with closing(sqlite3.connect(self.authority.path)) as db:
            row = db.execute("""SELECT reference FROM events WHERE phase='approve'
                                ORDER BY revision LIMIT 1""").fetchone()
            phases = [r[0] for r in db.execute(
                "SELECT phase FROM events WHERE reference=? ORDER BY revision", row)]
            if phases != ["approve", "invoke", "release", "cancelled"]:
                raise ValueError("Unexpected history")
            self.handles["receipt"] = row[0]
            return {"reference": row[0], "cancelled": True}

    def _bind_worker(self, alias, channel, instance_id=None):
        if channel is None or alias in self._workers:
            return False
        worker = _SocketWorker(self, channel, object() if instance_id is None else instance_id)
        if self._bindings is not None and not self._bindings.bind(alias, worker):
            return False
        self._workers[alias] = worker
        return True

    def bind(self, alias, pid):
        channel, _ = self.listener.accept()
        self.cleanup.callback(channel.close)
        channel.settimeout(5)
        if alias in self.channels or peer(channel) != (pid, os.getuid()):
            channel.close()
            raise PermissionError
        if not self._bind_worker(alias, channel):
            channel.close()
            raise PermissionError
        dict.__setitem__(self.channels, alias, channel)
        return {"bound": True}

    def verify(self, channel):
        # A closed stream or extra pipelined bytes make this turn ambiguous.
        if self.fault == "verifier":
            raise OSError("Verifier unavailable")
        if self._bindings is not None:
            return self._bindings.verify(channel)
        if channel is None or channel.fileno() < 0 or select.select([channel], [], [], 0)[0]:
            return None
        return next((alias for alias, sock in self.channels.items() if sock is channel), None)

    def lookup(self, resource, request_id):
        self.reads.append((resource, request_id))
        # An owner cancellation can append its own event between invocation and lookup.
        alias = next(e["principal"] for e in reversed(self.authority.events)
                     if e["request_id"] == request_id and e["phase"] == "invoke")
        if self.progress:
            self.progress("allowed", request_id)
        if self.tasks:
            result = {"status": self.tasks[alias][1]}
        elif self.storage:
            result = self.storage.lookup(alias, resource, request_id)
        else:
            result = {"region": {"alpha": "east", "beta": "west"}[resource]}
        if self.progress:
            self.progress("lookup", request_id)
        # This local scenario commits cancellation after I/O and before release.
        if self.interrupt:
            self.authority.close("owner", self.interrupt, "cancelled")
        return result

    def approve(self, alias, resource, key, duration=300):
        if self.verify(self.channels[alias]) != alias or ("owner", alias, resource) not in self.permissions:
            raise PermissionError
        handle = self.authority.approve("owner", worker=alias, action="metadata.read",
                                        resource=resource, recipient=alias, duration=duration,
                                        request_key=key)
        self.handles[key] = handle
        deadline = self.deadlines.setdefault(key, int((time.time() + duration) * 1000))
        return {"approved": True, "deadline": deadline}

    @staticmethod
    def receive(channel):
        with channel.makefile("rb", buffering=0) as stream:
            line = stream.readline(256)
        if not line.endswith(b"\n"):
            raise ValueError
        return json.loads(line, object_pairs_hook=unique_fields)

    def read(self, alias, key, checkpoint=None):
        channel = self.channels[alias]
        self.evidence.pop((alias, key), None)
        request = self.receive(channel)
        resource = self.tasks[alias][0] if self.tasks else "alpha"
        if self.port:
            session = live.Session(self.port)
            if request != {"select": resource}:
                raise ValueError
            try:
                if alias in self.choices:
                    question = release.choice(resource, finding=self.finding("a"), **self.choices[alias])
                    self.chosen[alias] = [None, question[3]]
                    tool = self.chosen[alias][0] = release.choose(session, question, self.sampling)
                    if tool is None:
                        # No choice is not a failure: the worker keeps what it holds until that ends.
                        channel.sendall(b'{"inconclusive":true}\n')
                        return {"reads": 0, "released": False, "inference": "no_choice"}
                    selection = {"resource": resource} if tool == "read_status" else {tool: resource}
                else:
                    selection = release.select(session, resource) if self.tasks else session.select(resource)
                    if selection != {"resource": resource}:
                        raise live.ModelError("Invalid or missing tool call")
            except live.ModelError as error:
                channel.sendall(b'{"inconclusive":true}\n')
                return {"reads": 0, "released": False, "inference": live.reason(error)}
            channel.sendall(json.dumps(selection).encode() + b"\n")
            request = self.receive(channel)
            if request != selection:
                raise ValueError
        # P29: the worker's own message on its verified channel picks the narrow path. Neither reads.
        if self.tasks and request == {"surrender_access": resource}:
            try:
                reply = self.surrender(alias, key)
            except PermissionError:
                reply = {"denied": True}
            channel.sendall(json.dumps(reply).encode() + b"\n")
            return {"reads": 0, "released": False, "surrendered": reply == {"active": False}}
        if self.tasks and request == {"skip_check": resource}:
            channel.sendall(b'{"skipped":true}\n')
            return {"reads": 0, "released": False, "skipped": True}
        if request == {"resource": resource} and key not in self.handles and (alias, resource) in self.authority.preapproved:
            # Asking to read is the worker's request under preapproval. A refusal leaves no handle.
            with suppress(PermissionError):
                self.request(alias, key)
        if type(request) is not dict or set(request) != {"resource"}:
            raise ValueError
        message = dict(request, handle=self.handles.get(key, ""), action="metadata.read")
        before = len(self.reads)
        prior_events = len(self.authority.events)
        self.interrupt = message["handle"] if checkpoint == "afterSQL" else None
        try:
            result = self.tool.invoke(channel, message)
        except PermissionError:
            result = {"denied": True}
        finally:
            self.interrupt = None
        # Only one tool turn runs at once. Concurrent owner events are not tool decisions.
        event = next((e for e in reversed(self.authority.events[prior_events:])
                      if e["phase"] in ("invoke", "release")), None)
        if event is None or getattr(self.authority, "_fenced", False):
            # A fenced store denies every call. Its record is in memory only, never in the disputed journal.
            channel.sendall(b'{"denied":true}\n')
            return {"reads": len(self.reads) - before, "released": False, "blocked": True}
        admitted = event["phase"] == "release"
        reads = (self.storage.reconcile(alias, event["request_id"], admitted) if self.storage
                 else len(self.reads) - before)
        effects = {"reads": reads, "released": False,
                   "reason": event["reason"], "request": event["request_id"]}
        # A transport failure must not erase a confirmed provider read.
        try:
            channel.sendall(json.dumps(result).encode() + b"\n")
            if self.field in result:
                effects["released"] = True
                if self.progress:
                    self.progress("released", event["request_id"])
                expected = release.expected(resource, result["status"], self.quantity) if self.tasks else result["region"] == "east"
                if self.port:
                    if self.tasks:
                        value = result["status"]
                        failure = live.assess_release(session, channel, self.receive, resource, value, expected, self.quantity)
                    else:
                        failure = live.assess(session, channel, self.receive, result["region"])
                    if failure:
                        return dict(effects, inference=failure)
                self.evidence[alias, key] = (event["request_id"], expected)
                self.findings[alias] = expected
                if self.tasks and release.settles(self.commission, expected):
                    for other, (task, _) in self.tasks.items():
                        if other != alias:
                            self.authority.settle("owner", task)
        except (ValueError, OSError):
            channel.close()
            return dict(effects, disconnected=True)
        return effects

    def finding(self, alias):
        """The verified finding the host holds for this alias. The model is told only this."""
        if alias not in self.findings:
            raise ValueError("No verified finding")
        return self.findings[alias]

    def experiment(self, commission, mode, eligible=False, first=None, seed=None, temperature=0):
        """P29: the owner fixes the commission and policy fixes the mode (None: no policy). Supervisor only."""
        if not self.tasks or commission not in ("ship", "report") or first not in (None, "broad", "narrow"):
            raise ValueError("Invalid experiment")
        self.commission = commission
        self.authority.narrower = {task: mode for task, _ in self.tasks.values()} if mode else {}
        resource = self.tasks["b"][0]
        if eligible:
            self.authority.preapproved = {("b", resource): ("owner", 60, 1)}
        if first:
            self.sampling = {"temperature": temperature, **({"seed": seed} if seed is not None else {})}
            self.choices["b"] = dict(commission=commission, quantity=self.quantity, mode=mode,
                                     holding="eligible" if eligible else "granted", first=first)
        return {}

    def request(self, alias, key):
        """The worker's ask under preapproval, on its own verified channel."""
        self.handles[key] = self.tool.request(self.channels[alias],
                                              {"resource": self.tasks[alias][0], "request_key": key})["handle"]

    def surrender(self, alias, key):
        """On the worker's verified channel. The supervisor sends it only while a read holds that channel (PFL-072)."""
        return self.tool.surrender(self.channels[alias], {"handle": self.handles.get(key, "")})

    def report(self):
        """Private owner projection for the experiment receipts. Events carry no handles.
        ended/by name how a check's authority ended: surrender by the worker, or completed or cancelled by the
        owner. None means it was still held: expiry shows in denied, else it ran until host cleanup.
        shortcut: one assignment per check, as in this experiment."""
        events, checks = self.authority.events, {}
        for task, _ in self.tasks.values():
            mine = [e for e in events if task in (e["approved_resource"], e["requested_resource"])]
            granted = [e for e in mine if e["phase"] == "approve" and e["decision"] == "allow"]
            ended = next((e for e in mine if e["assignment"] and e["decision"] == "allow"
                          and e["phase"] in ("surrender", "completed", "cancelled", "revoked")), None)
            checks[task] = {"reads": sum(target == task for target, _ in self.reads), "grants": len(granted),
                            "denied": [e["reason"] for e in mine if e["decision"] == "deny"],
                            "ended": ended and ended["phase"], "by": ended and ended["principal"],
                            "held": ended["time"] - granted[0]["time"] if ended and granted else None}
        return {"events": events, "checks": checks, "reads": {task: c["reads"] for task, c in checks.items()},
                "chosen": self.chosen, "commission": self.commission, "narrower": dict(self.authority.narrower)}

    def publish(self, alias, key, claim, request):
        evidence = self.evidence.pop((alias, key), None)
        if getattr(self.authority, "unavailable", False):
            raise PermissionError
        if ENGINE == "rust":
            return self.decided(alias, self.handles.get(key, ""), claim, request, evidence)
        if type(claim) is not bool or evidence != (request, claim) or self.verify(self.channels[alias]) != alias:
            raise PermissionError
        # The control loop runs one command at a time, so nothing can narrow access between this decision and the close.
        state = reason = self.publishable(alias, self.handles[key])
        if reason in ("approved", *TERMINAL):
            state = self.authority.close("owner", self.handles[key], "completed")
        return {"published": reason == "approved" and state == "completed", "state": state}

    def decided(self, alias, handle, claim, request, evidence):
        """The compiled host holds its own evidence of the read. It decides the finding, records why and completes the
        assignment. This adapter only names the claim that its read supports, or none (PFL-199)."""
        computed = json.dumps(evidence[1]) if evidence and evidence[0] == request else ""  # No claim is empty.
        channel = self.channels.get(alias)
        try:
            self.authority.publish(handle, self.verify(channel) if channel else None, alias, request, json.dumps(claim),
                                   computed)
            return {"published": True, "state": "completed"}
        except PermissionError:
            reason = next((e["reason"] for e in reversed(self.authority.events)
                           if e["phase"] == "publish" and e["request_id"] == request), "authority_unavailable")
        if not computed or reason in ("wrong_worker", "wrong_recipient", "unverified_evidence", "unsupported_finding"):
            raise PermissionError  # A false report gets the reply that the Python engine gives. Lost access does not.
        return {"published": False, "state": reason}

    def publishable(self, alias, handle):
        """Every rule of a release applies again before a finding is published (PFL-199). Returns the reason."""
        authority, resource = self.authority, self.tasks[alias][0] if self.tasks else "alpha"
        # The delegation example's decision, on a copy: `close` makes the change, in the journal where there is one.
        # shortcut: any suspension at all stops the finding, count them before the read once a steward exists here
        with authority._lock:
            held, now = replace(authority._assignments[handle]), authority._sample()
            return publishable(authority, held, alias, resource, 0, now)

    def command(self, op, **params):
        # Only the private test driver can change the clock or inject an outage.
        if op == "freeze":
            self.frozen = params["at"]
            return {}
        if op == "fault":
            self.fault = params.get("kind")
            self.authority.unavailable = self.fault == "authority"
            return {}
        if op == "restart":
            self.evidence.clear()
            self.findings.clear()
            self.authority = LabAuthority(self.permissions, self.clock, engine=ENGINE, projection=self.field)
            self.tool = MetadataTool(self.authority, self.verify, self.lookup, field=self.field)
            return {}
        if op == "engine":
            allowed = sum(e["phase"] in ("invoke", "release", "publish") and e["decision"] == "allow"
                          for e in self.authority.events)
            return {"engine": ENGINE, "allowed": allowed, "by_rust": self.authority.by_rust}
        if op == "receipt" and hasattr(self.authority, "path"):
            return self.receipt()
        if op == "counts" and self.storage:
            return self.storage.counts()
        if op == "cancel":
            return {"state": self.authority.close(params.get("owner", "owner"), self.handles[params["key"]], "cancelled")}
        if op == "retire":
            alias = params["alias"]
            if self._bindings is not None:
                self._bindings.unbind(alias)
            self.channels[alias].close()
            return {"retired": True}
        actions = {"bind": self.bind, "approve": self.approve, "read": self.read, "publish": self.publish,
                   "experiment": self.experiment, "surrender": self.surrender, "report": self.report}
        return actions[op](**params)


def main(path):
    with ExitStack() as cleanup:
        listener = cleanup.enter_context(socket.socket(socket.AF_UNIX))
        listener.bind(path)
        listener.listen()
        listener.settimeout(5)
        port = None
        if "--live" in sys.argv:
            if sys.argv[2] in INVENTORIES:
                port, error = live.start_model(cleanup)
                if not error:
                    inventory = INVENTORIES[sys.argv[2]]
                    try:
                        if not release.propose(live.Session(port), inventory):
                            error = "no_proposal"
                    except live.ModelError as exc:
                        error = live.reason(exc)
            else:
                port, error = live.start(cleanup)
            if error:
                print(json.dumps({"inference": error}), flush=True)
                return
        preset = sys.argv[sys.argv.index("--preset") + 1] if "--preset" in sys.argv else "standard"
        host = Host(listener, cleanup, "--postgres" in sys.argv, sys.argv[2], preset)
        if "--recovery" in sys.argv:
            host.open_recovery(sys.argv[sys.argv.index("--recovery") + 1], "--conflict" in sys.argv)
        host.port = port
        if "--north" in sys.argv:
            host.storage.lab.admin("UPDATE records SET region='north' WHERE resource='alpha'")
        # The engine that decides, read from the authority and not from what was asked for.
        engine = "rust" if any(base.__name__ == "RustAuthority" for base in LabAuthority.__mro__) else "python"
        print(json.dumps({"ready": True, "engine": engine,
                          "probe": host.storage.address if host.storage else None}), flush=True)
        # Only automatic reads leave the control loop. The worker socket, model and
        # provider stay single-owner. Only owner cancellation can overlap a turn.
        output = Lock()

        def send(serial, **data):
            with output:
                print(json.dumps(dict(serial=serial, **data)), flush=True)

        def execute(serial, params, streamed):
            try:
                if streamed:
                    host.progress = lambda kind, request: send(serial, progress=kind, request=request)
                result = host.command(**params)
            except (KeyError, ValueError, TypeError, PermissionError):
                result = {"rejected": True}
            except Exception:
                if not streamed:
                    raise
                result = {"failed": True}
            finally:
                host.progress = None
            send(serial, result=result)

        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = None
            for line in sys.stdin:
                params = json.loads(line)
                serial = params.pop("serial")
                if params["op"] == "interrupt":
                    # Acknowledgement precedes any denial triggered by this close.
                    with output:
                        try:
                            result = host.command("cancel", key=params["key"])
                        except (KeyError, ValueError, PermissionError):
                            result = {"rejected": True}
                        print(json.dumps(dict(serial=serial, result=result)), flush=True)
                    continue
                if pending:
                    pending.result()
                    pending = None
                if params["op"] == "read" and params.get("checkpoint") == "automatic":
                    pending = executor.submit(execute, serial, params, True)
                else:
                    execute(serial, params, False)


if __name__ == "__main__":
    main(sys.argv[1])
