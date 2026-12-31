"""Private adapter to the one authority of an investigation. Never receives MCP packets, never prints a handle."""
import json
import sys
import time

from jitaa import Authority, Capability, MetadataTool, binding
from workers import ENGINE

# Both engines fix the workers and resources when an authority is built, and an owner approves routes later. So
# every grant shares this one resource, and its adapter binding pins the exact provider, tool, input and projection.
RESOURCE = "gateway-read"
READS, SECONDS = 20, 300


def serve(lines):
    read = Capability("read", 1, ("status",))
    auth = Authority({("owner", worker, RESOURCE) for worker in json.loads(next(lines))["workers"]}, time.monotonic,
                     engine=ENGINE, capabilities=[read])
    grants = {}  # assignment reference -> (worker, handle), also of the allowances to delegate
    tasks = {}  # worker -> its task. It stays after its end, so that a later approval is refused. Python has none.

    def approve(worker, request, adapter):
        """One assignment for each request. The engine answers a repeat with the first one and refuses a new scope."""
        # An approved adapter that no grant pins allows nothing, so a refused approval leaves nothing usable behind.
        auth.adapters = {**auth.adapters, adapter: {read.digest}}
        if ENGINE == "rust" and worker not in tasks:
            tasks[worker] = auth.task("owner")
        handle = auth.approve("owner", requester=worker, worker=worker, action="metadata.read", resource=RESOURCE,
                              recipient=worker, request_key=request, reads=READS, duration=SECONDS,
                              capability=read.reference, adapter=adapter,
                              **({"task": tasks[worker]} if worker in tasks else {}))
        return {"assignment": named(worker, handle), "reads": READS, "seconds": SECONDS}

    def named(worker, handle):
        if not any(handle == held for _, held in grants.values()):
            # The record of this approval is the only place where both engines give its reference.
            grants[auth.events[-1]["assignment"]] = worker, handle
        return next(name for name, (_, held) in grants.items() if held == handle)

    def allow(worker, cmd, adapter):
        """The owner lets a worker ask for grants of one approved read for others. One allowance for each read."""
        if worker not in tasks:
            raise PermissionError("Delegation denied")
        handle = auth.allow_delegation("owner", delegator=worker, recipients=set(cmd["recipients"]), grants=cmd["grants"],
                                       reads=cmd["reads"], duration=cmd["seconds"], task=tasks[worker],
                                       action="metadata.read", resource=RESOURCE, capability=read.reference,
                                       adapter=adapter, request_key="allow-"+cmd["assignment"])
        return {"assignment": named(worker, handle)}

    def delegate(worker, handle, cmd):
        """A worker's own request, which the engine decides. Its key is the allowance and the recipient."""
        tool = MetadataTool(auth, lambda channel: channel, None)
        reference = tool.delegate(worker, {
            "handle": handle, "worker": cmd.get("recipient"), "action": "metadata.read", "resource": RESOURCE,
            "capability": read.reference, "request_key": f"{cmd['assignment']}-{cmd.get('recipient')}",
            "duration": cmd.get("seconds"), "reads": cmd.get("reads")})["reference"]
        grants[reference] = next((g["worker"], g["handle"]) for g in auth.delegated("owner") if g["reference"] == reference)
        return {"assignment": reference}

    def written():
        """The engine's own records since the last reply, oldest first. They go out as they are and never with a handle."""
        nonlocal sent
        first, sent = sent, len(auth.events)
        return [{"number": number, "worker": event["worker"] or event["principal"], "request": event["request_id"],
                 **{name: event[name] for name in ("phase", "decision", "reason", "assignment")},
                 **{name: event[name] for name in ("task", "upstream", "requester") if event.get(name)}}
                for number, event in enumerate(auth.events[first:sent], first)]

    sent = 0
    for line in lines:
        cmd = json.loads(line)
        phase, result = cmd["phase"], {}
        holder, handle = grants.get(cmd.get("assignment"), (None, ""))
        adapter = binding("mcp", cmd.get("route"))
        # Other executions depend on this process, so what the engine refuses is an answer and never an exit.
        try:
            if phase == "approve":
                result = approve(cmd["worker"], cmd["request"], adapter)
            elif phase in ("allow", "delegate"):
                if holder != cmd["worker"]:
                    raise PermissionError("Delegation denied")
                result = allow(holder, cmd, adapter) if phase == "allow" else delegate(holder, handle, cmd)
            elif phase in ("invoke", "release"):
                auth.authorize(cmd["worker"], handle, "metadata.read", RESOURCE, cmd["call"], phase, adapter)
            elif phase == "fail":
                auth.fail(handle, cmd["call"])
            elif phase == "status":
                if not auth.status(cmd["worker"], handle, cmd["call"])["active"]:
                    raise PermissionError("Access ended")
            elif phase == "end":
                if holder != cmd["worker"]:
                    raise PermissionError("Closure denied")
                # The state that the engine holds. A repeat, or a grant that ended before, gets its first ending.
                result = {"outcome": auth.close("owner", handle, cmd.get("outcome", "cancelled"))}
            elif phase == "close":
                for worker, held in grants.values():
                    if worker == cmd["worker"]:
                        auth.close("owner", held, cmd["outcome"])
                if cmd["worker"] in tasks:
                    auth.end_task("owner", tasks[cmd["worker"]])
            else:
                raise ValueError("Unknown phase")
            ok = True
        except (PermissionError, ValueError):
            ok = False
        print(json.dumps({"id": cmd["id"], "ok": ok, "records": written(), **result}), flush=True)


if __name__ == "__main__":
    serve(iter(sys.stdin))
