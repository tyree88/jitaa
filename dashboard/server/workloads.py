"""Owner-mediated, UID-bound workload checks. No Kubernetes credentials enter the pods."""
import json
import sys
import threading
import time

from authorization import Authority, Capability, MetadataTool, binding
from cluster import TargetChanged, WatchExpired, changed, checks, inventory, read_status, watch_cursor
from cluster_settings import local_api, CONTEXT
from pod import PodAgent, Stopped, supervise
from workers import ENGINE

SECONDS = 120
MAX_READS = 60


class Monitor(PodAgent):
    def __init__(self, alias, target, mode):
        self.target = target.copy()
        self.mode = mode
        self.operation, self.fields = checks(target["kind"])[alias]
        super().__init__(alias, self.operation, "workload-worker.py", {"uid": target["uid"]})
        self.gate = threading.Event()
        self.pending = False
        self.decision_deadline = None
        self.version = self.request = None
        self.limit = MAX_READS if mode == "watch" else 1
        self.resource = target["uid"]
        self.cap = Capability("k8s-"+self.operation, 1, ("status",))
        config = {"context": CONTEXT, "target": self.target, "fields": self.fields, "mode": mode}
        self.auth = Authority({("owner", alias, self.resource)}, time.monotonic, engine=ENGINE,
                              capabilities=[self.cap], adapters={binding("k8s", config): {self.cap.digest}})
        self.auth.discoverable = {(alias, self.resource, self.cap.reference)}
        self.tool = MetadataTool(self.auth, self.verify, self.lookup, field="status",
                                 adapter="k8s", configuration=config)

    def failure_reason(self, error):
        if isinstance(error, TargetChanged):
            return "Workload removed or replaced. Refresh discovery and start a new task."
        return "Workload check stopped. Cannot confirm the worker or cluster response."

    def decide(self, decision):
        with self.lock:
            if self.ended or not self.pending or decision not in ("approve", "deny"):
                return
            self.pending = False
            if time.monotonic() >= self.decision_deadline:
                self.ended = True
                self.emit("expired")
            elif decision == "deny":
                self.ended = True
                self.emit("declined")
            self.gate.set()

    def cancel(self, *, cleanup=False):
        with self.lock:
            if self.ended:
                return
            state = self.auth.close("owner", self.handle, "cancelled") if self.handle else None
            self.ended = True
            self.gate.set()
            outcome = {None:"skippedGrant", "cancelled":"revoked", "expired":"expired"}[state]
            self.emit("closed" if cleanup and state != "expired" else outcome)

    def discover(self):
        if self.receive() != {"tool":"discover"}:
            raise ValueError
        items = inventory(self.api, self.target)
        if self.target not in items:
            raise TargetChanged
        with self.lock:
            self.check()
            found = self.tool.discover(self.channel, {"resource": self.resource})["capabilities"]
            if not found:
                raise PermissionError
            # Workers see only the selected namespace and kind. Only the commissioned
            # UID has a requestable check. Browser and pod cannot change the fields.
            catalog = [dict(item, check=self.operation) if item == self.target else item for item in items]
            self.emit("catalog", tool="k8s.discover", capabilities=found, items=catalog)
            self.reply(catalog)
        if self.receive() != {"tool":"request", "uid":self.resource, "check":self.operation}:
            raise PermissionError
        with self.lock:
            self.check()
            self.pending = True
            self.decision_deadline = time.monotonic() + SECONDS
            self.emit("requested", tool="metadata.read", fields=self.fields, check=self.operation,
                      expires=int((time.time()+SECONDS)*1000),
                      target=self.target, limit=self.limit, seconds=SECONDS)

    def await_grant(self):
        if not self.gate.wait(max(0, self.decision_deadline-time.monotonic())):
            with self.lock:
                self.check()
                self.ended = True
                self.emit("expired")
            raise Stopped
        self.check()
        if self.target not in inventory(self.api, self.target):
            raise TargetChanged
        with self.lock:
            self.check()
            if self.verify(self.channel) != self.alias:
                raise PermissionError
            self.until = time.monotonic() + SECONDS
            self.handle = self.auth.approve("owner", requester=self.alias, worker=self.alias,
                                            resource=self.resource, action="metadata.read", recipient=self.alias,
                                            request_key=self.alias+"-1", reads=self.limit, duration=SECONDS,
                                            capability=self.cap.reference)
            self.emit("granted", tool="approve", deadline=int((time.time()+SECONDS)*1000))
            self.reply(True)

    def lookup(self, resource, request):
        if resource != self.resource:
            raise PermissionError
        self.request = request
        self.emit("opening", request=request, tool="k8s.status", fields=self.fields, target=self.target)
        data, self.version = read_status(self.api, self.target, self.alias)
        self.emit("lookup", request=request, tool="k8s.status", version=self.version)
        return {"status":data}

    def read(self):
        self.request = None
        try:
            data = self.tool.invoke(self.channel, {"action":"metadata.read", "handle":self.handle,
                                                   "resource":self.resource})["status"]
        except PermissionError:
            self.emit("blockedRelease" if self.request else "denied", request=self.request, tool="k8s.status")
            raise Stopped
        with self.lock:
            if self.ended or time.monotonic() >= self.until:
                self.emit("blockedRelease", request=self.request, tool="k8s.status")
                raise Stopped
            self.reply(data)
            self.emit("released", request=self.request, tool="k8s.status", data=data)
        return data

    def finish(self):
        state = self.auth.close("owner", self.handle, "completed")
        self.ended = True
        self.emit("completed" if state == "completed" else "expired")

    def inspect(self, cleanup):
        self.api = cleanup.enter_context(local_api())
        self.discover()
        self.await_grant()
        for i in range(self.limit):
            if self.receive() != {"tool":"read"}:
                raise ValueError
            if i:
                # The watch contains no status. An idle watch consumes no status budget.
                cursor = self.version
                while True:
                    with self.lock:
                        self.check()
                        if time.monotonic() >= self.until:
                            self.finish()
                            return
                    try:
                        if changed(self.api, self.target, cursor):
                            break
                    except WatchExpired:
                        self.check()
                        cursor = watch_cursor(self.api, self.target, self.version)
                        with self.lock:
                            self.check()
                            self.emit("resynced", tool="k8s.discover", target=self.target, version=cursor)
                        if cursor is None:
                            break
            data = self.read()
            report = self.receive()
            label = {"readiness":"ready", "rollout":"updated", "completions":"succeeded"}.get(self.operation)
            if label and data["desired"] is None:
                expected = f"{data['count']} {label} · no fixed target"
            elif label:
                expected = f"{data['count']} of {data['desired']} {label}"
            elif self.operation == "restarts":
                expected = f"{data['restarts']} total container restarts"
            else:
                expected = f"{data['failed']} failed pods"
            if report != {"tool":"report", "finding":expected}:
                raise ValueError
            with self.lock:
                self.check()
                if time.monotonic() >= self.until:
                    self.finish()
                    return
                self.emit("sample", tool="report", answer=expected, request=self.request)
                more = i+1 < self.limit
                if more:
                    self.emit("watching", tool="k8s.watch", version=self.version)
                else:
                    self.finish()
                self.reply(more)


def decide(agents, message):
    action, alias = message
    if action == "revoke":
        agents[alias].cancel()
    else:
        agents[alias].decide(action)


if __name__ == "__main__":
    if sys.argv[1:2] == ["list"]:
        scope = None
        if len(sys.argv) > 2:
            scope = dict(kind=sys.argv[2], namespace=sys.argv[3] if len(sys.argv) > 3 else None)
        with local_api() as client:
            print(json.dumps(dict(context=CONTEXT, items=inventory(client, scope), observedAt=int(time.time()*1000))))
    else:
        task = json.loads(input())
        aliases = ("a","b") if task["focus"] == "both" else (task["focus"],)
        supervise({id: Monitor(id, task["target"], task["mode"]) for id in aliases}, decide)
