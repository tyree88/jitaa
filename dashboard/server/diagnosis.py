"""Trusted local supervisor for the two cooperating diagnostic pods."""
from contextlib import ExitStack
import json
import secrets
import threading
import time

from authorization import Authority, Capability, MetadataTool, binding
from cluster import TargetChanged, inventory
from diagnostic import session
from planner import LIMIT, LocalModel, PlanningError, Workspace, resolve
from health import FIELDS, confirm, health, related
from cluster_settings import local_api, CONTEXT
from pod import PodAgent, Stopped, supervise
from workers import ENGINE
from workloads import SECONDS
from repair import apply_and_verify, proposal, SAMPLES, DURATION


class Investigator(PodAgent):
    def __init__(self, alias, question=None, upstream=None, infer=None, target=None, owner_ref=None):
        role = "triage" if upstream is None else "diagnosis"
        super().__init__(alias, role, "diagnostic.py", {"role":role})
        self.question = upstream.question if upstream else question
        self.infer = upstream.infer if upstream else infer
        self.owner_ref = upstream.owner_ref if upstream else owner_ref
        self.grant_owner = "owner"
        self.upstream = upstream
        self.target = target
        self.done = threading.Event()
        self.gate = threading.Event()
        self.next_targets = []
        self.ticket = None
        self.handles = {}
        self.owners = {}

    def failure_reason(self, error):
        if isinstance(error, PlanningError):
            return str(error)
        if isinstance(error, TargetChanged):
            return "Workload removed, replaced or reassigned. Start a fresh investigation."
        return "Could not verify the pod or cluster response. Check the local cluster and try again."

    def decide(self, action, ticket):
        with self.lock:
            if self.ended or not self.ticket or ticket != self.ticket or action not in (self.accept,"deny"):
                return
            self.ticket = None
            if action == "deny" or time.monotonic() >= self.deadline:
                self.ended = True
                self.emit("declined" if action == "deny" else "expired")
            self.gate.set()

    def close_handles(self, outcome):
        for handle in self.handles.values():
            self.auth.close(self.grant_owner, handle, outcome)
        self.handles.clear()

    def cancel(self, *, cleanup=False):
        with self.lock:
            if not self.ended:
                self.ended = True
                self.close_handles("cancelled")
                self.emit("closed" if cleanup else "revoked")
                self.gate.set()
            self.done.set()
            if self.upstream:
                # Wake only this waiting consumer. The producer never waits here.
                self.upstream.done.set()

    def catalog(self):
        if self.upstream is None:
            # The pin is resolved by the host from the owner's session catalog.
            # A missing or replaced workload must never broaden the model's search.
            items = inventory(self.api, self.target)
            if self.target:
                if self.target not in items:
                    raise TargetChanged
                items = [self.target]
        else:
            self.emit("waiting", reason="Waiting for the scope from triage.")
            self.upstream.done.wait()
            self.check()
            targets = self.upstream.next_targets
            if not targets:
                with self.lock:
                    self.check()
                    self.ended = True
                    self.emit("unneeded")
                raise Stopped
            confirm(self.api, targets)
            self.owners = related(self.api, targets)
            items = [pod for pod, _ in self.owners.values()]
        self.items = {item["uid"]:item for item in items}
        with self.lock:
            self.check()
            self.emit("catalog", tool="k8s.owners" if self.upstream else "k8s.discover", items=items,
                      sources={uid:owner for uid, (_, owner) in self.owners.items()})
        return items

    def wait_for_decision(self, **fields):
        with self.lock:
            self.check()
            self.accept = "apply" if fields["tool"] == "metadata.write" else "approve"
            self.gate.clear()
            self.ticket = ticket = secrets.token_hex(12)
            self.deadline = time.monotonic() + SECONDS
            self.emit("requested", ticket=ticket, **fields,
                      seconds=SECONDS, expires=int((time.time()+SECONDS)*1000))
        if not self.gate.wait(SECONDS):
            with self.lock:
                self.check()
                self.ended = True
                self.emit("expired")
            raise Stopped
        self.check()
        return ticket

    def request(self, step):
        targets = [self.items[uid] for uid in step["uids"]]
        self.operation = step["check"]
        fields = FIELDS[self.operation]
        config = dict(context=CONTEXT, targets=targets, check=self.operation, fields=fields)
        cap = Capability("k8s-"+self.operation, 1, ("status",))
        self.grant_owner = "owner"
        permissions = {("owner", self.alias, t["uid"]) for t in targets}
        self.auth = Authority(permissions, time.monotonic, engine=ENGINE, capabilities=[cap],
                              adapters={binding("k8s", config): {cap.digest}})
        self.tool = MetadataTool(self.auth, self.verify, self.lookup,
                                 field="status", adapter="k8s", configuration=config)
        ticket = self.wait_for_decision(tool="metadata.read", items=targets, reason=step["reason"],
                                        check=self.operation, fields=fields, limit=len(targets))
        confirm(self.api, targets)
        if self.upstream:
            parents = [self.owners[t["uid"]][1] for t in targets]
            confirm(self.api, parents)
            current = related(self.api, parents)
            if any(current.get(t["uid"]) != self.owners[t["uid"]] for t in targets):
                raise TargetChanged
        with self.lock:
            self.check()
            if self.verify(self.channel) != self.alias:
                raise PermissionError
            self.until = time.monotonic() + SECONDS
            for i, target in enumerate(targets):
                uid = target["uid"]
                self.handles[uid] = self.auth.approve(
                    "owner", requester=self.alias, worker=self.alias, recipient=self.alias, resource=uid,
                    action="metadata.read", request_key=f"{ticket}-{i}", reads=1,
                    duration=SECONDS, capability=cap.reference)
            self.emit("granted", tool="approve", ticket=ticket, deadline=int((time.time()+SECONDS)*1000))

    def lookup(self, uid, request):
        self.receipt = request
        target = self.items[uid]
        self.emit("opening", request=request, tool=self.provider, target=target, check=self.operation)
        data, version = health(self.api, target, self.operation)
        self.emit("lookup", request=request, tool=self.provider, target=target, version=version)
        return {"status":data}

    def read(self, uid):
        with self.lock:
            self.check()
            self.provider = "k8s.events" if self.operation == "events" else "k8s.status"
            message = dict(action="metadata.read", resource=uid, handle=self.handles[uid])
        self.receipt = None
        try:
            data = self.tool.invoke(self.channel, message)["status"]
        except PermissionError:
            self.emit("blockedRelease" if self.receipt else "denied", request=self.receipt, tool=self.provider)
            raise Stopped
        with self.lock:
            if self.ended or time.monotonic() >= self.until:
                self.emit("blockedRelease", request=self.receipt, tool=self.provider)
                raise Stopped
            self.reply(data)
            self.emit("released", request=self.receipt, tool=self.provider, target=self.items[uid], data=data)
        return data

    def propose(self, turn):
        with self.lock:
            self.check()
            if self.verify(self.channel) != self.alias:
                raise PermissionError
            self.emit("planning", model=getattr(self.infer, "name", None), tool="llm.plan", turn=turn)
        problem = None
        if turn == 1:
            items = list(self.items.values())
            if self.upstream is None:
                items, self.goal, problem = resolve(self.question, items, self.infer, self.check)
            elif not items:
                problem = "No related pods remain. The available evidence doesn’t establish a cause."
            elif len(items) > LIMIT:
                problem = "More than 12 pods match. Ask about a specific pod."
            if self.upstream:
                self.goal = self.upstream.goal
            self.workspace = Workspace(self.question, items, self.owners if self.upstream else None, self.goal)
        space = self.workspace
        if problem:
            choice = dict(action="clarify", targets=[], purpose=problem)
        else:
            choice = space.choose(self.infer, self.check)
        if choice["action"] == "finish" and "restarts" in space.evidence:
            choice["purpose"] = space.restart_summary()
        targets = [space.targets[r] for r in choice["targets"]]
        with self.lock:
            self.check()
            if self.verify(self.channel) != self.alias:
                raise PermissionError
            self.emit("planned", tool="scope.match" if problem else "llm.plan", model=getattr(self.infer, "name", None), turn=turn,
                      check=choice["action"], goal=space.goal, reason=choice["purpose"], items=targets,
                      options=[] if problem else list(space.tools()), evidence=space.evidence,
                      resources=space.resources)
        return choice, [t["uid"] for t in targets]

    def inspect(self, cleanup):
        self.api = cleanup.enter_context(local_api())
        workflow = session(self.plan["role"])
        step = next(workflow)
        while True:
            # A worker can only execute the validated action, in order, on its bound channel.
            if self.receive() != step:
                raise PermissionError
            tool = step["tool"]
            response = True
            if tool in ("discover","related"):
                response = self.catalog()
            elif tool == "plan":
                choice, uids = self.propose(step["turn"])
                response = dict(action=choice["action"], uids=uids)
                values = {}
            elif tool == "reviewRepair":
                if change := proposal(self):
                    change.update(samples=SAMPLES, duration=DURATION)
                    response = apply_and_verify(self, change)
                    with self.lock:
                        self.check()
                        self.close_handles("completed")
                        self.emit("scopeClosed", check="repair")
                else:
                    response = False
            elif tool == "request":
                self.request(dict(step, reason=choice["purpose"]))
            elif tool == "read":
                response = values[step["uid"]] = self.read(step["uid"])
            with self.lock:
                self.check()
                if tool == "close":
                    self.close_handles("completed")
                    self.emit("scopeClosed", check=self.operation)
                    self.workspace.record(choice, values)
                elif tool == "report":
                    self.emit("sample", tool="report", answer=step["answer"], target=self.items[step["uid"]])
                elif tool in ("finish", "clarify", "handoff"):
                    self.next_targets = [self.items[uid] for uid in step["uids"]]
                    self.ended = True
                    self.emit("completed", answer=choice["purpose"], items=self.next_targets, check=tool,
                              goal=self.workspace.goal, measured=tool=="finish" and "restarts" in self.workspace.evidence)
                    self.done.set()
                    self.reply(True)
                    return
                if tool != "read":
                    self.reply(response)
            step = workflow.send(response)


def decide(agents, message):
    action, alias, ticket = message
    if action == "revoke":
        agents[alias].cancel()
    else:
        agents[alias].decide(action, ticket)


if __name__ == "__main__":
    with ExitStack() as cleanup:
        plan = json.loads(input())
        triage = Investigator("a", plan["question"], infer=LocalModel(cleanup, plan["selection"]), target=plan.get("target"),
                              owner_ref=plan["ownerRef"])
        supervise({"a":triage, "b":Investigator("b", upstream=triage)}, decide)
