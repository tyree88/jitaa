"""Private adapter to the one authority of an investigation. Never receives MCP packets, never prints a handle."""
import json
import sys
import time

from authorization import Authority, Capability, binding
from workers import ENGINE

# Both engines fix the workers and resources when an authority is built, and an owner approves routes later. So
# every grant shares this one resource, and its adapter binding pins the exact provider, tool, input and projection.
RESOURCE = "gateway-read"
READS, SECONDS = 20, 300


def serve(lines):
    read = Capability("read", 1, ("status",))
    auth = Authority({("owner", worker, RESOURCE) for worker in json.loads(next(lines))["workers"]}, time.monotonic,
                     engine=ENGINE, capabilities=[read])
    grants = {}  # assignment reference -> (worker, handle)

    def approve(worker, request, adapter):
        """One assignment for each request. The engine answers a repeat with the first one and refuses a new scope."""
        # An approved adapter that no grant pins allows nothing, so a refused approval leaves nothing usable behind.
        auth.adapters = {**auth.adapters, adapter: {read.digest}}
        handle = auth.approve("owner", requester=worker, worker=worker, action="metadata.read", resource=RESOURCE,
                              recipient=worker, request_key=request, reads=READS, duration=SECONDS,
                              capability=read.reference, adapter=adapter)
        if not any(handle == held for _, held in grants.values()):
            # The record of this approval is the only place where both engines give its reference.
            grants[auth.events[-1]["assignment"]] = worker, handle
        reference = next(name for name, (_, held) in grants.items() if held == handle)
        return {"assignment": reference, "reads": READS, "seconds": SECONDS}

    def written():
        """The engine's own records since the last reply, oldest first. They go out as they are and never with a handle."""
        nonlocal sent
        first, sent = sent, len(auth.events)
        return [{"number": number, "worker": event["worker"] or event["principal"], "request": event["request_id"],
                 **{name: event[name] for name in ("phase", "decision", "reason", "assignment")},
                 **({"task": event["task"]} if event.get("task") else {})}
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
            elif phase in ("invoke", "release"):
                auth.authorize(cmd["worker"], handle, "metadata.read", RESOURCE, cmd["call"], phase, adapter)
            elif phase == "fail":
                auth.fail(handle, cmd["call"])
            elif phase == "end":
                if holder != cmd["worker"]:
                    raise PermissionError("Closure denied")
                # The state that the engine holds. A repeat, or a grant that ended before, gets its first ending.
                result = {"outcome": auth.close("owner", handle, "cancelled")}
            elif phase == "close":
                for worker, held in grants.values():
                    if worker == cmd["worker"]:
                        auth.close("owner", held, cmd["outcome"])
            else:
                raise ValueError("Unknown phase")
            ok = True
        except (PermissionError, ValueError):
            ok = False
        print(json.dumps({"id": cmd["id"], "ok": ok, "records": written(), **result}), flush=True)


if __name__ == "__main__":
    serve(iter(sys.stdin))
