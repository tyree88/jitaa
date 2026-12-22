"""Private, single-execution adapter to the existing authority. Never receives MCP packets."""
import json
import sys
import time

from authorization import Authority, Capability, binding
from workers import ENGINE


def serve(lines):
    policy = json.loads(next(lines))
    worker = policy["worker"]
    # One immutable assignment per tool and exact, host-selected input and projection.
    rules = {}
    for i, route in enumerate(policy["routes"]):
        adapter = binding("mcp", route)
        if not adapter:
            raise ValueError("Invalid adapter")
        rules[route["tool"]] = (adapter.split(":")[-1], adapter, Capability(f"read-{i}", 1, ("status",)))
    auth = Authority({("owner", worker, resource) for resource, _, _ in rules.values()}, time.monotonic, engine=ENGINE,
                     capabilities=[cap for _, _, cap in rules.values()],
                     adapters={adapter: {cap.digest} for _, adapter, cap in rules.values()})
    handles = {}
    for tool, (resource, adapter, cap) in rules.items():
        handles[tool] = auth.approve("owner", requester=worker, worker=worker, action="metadata.read",
            resource=resource, recipient=worker, request_key=resource, reads=20,
            duration=300, capability=cap.reference)
    print(json.dumps({"id": "ready", "ok": True}), flush=True)
    for line in lines:
        cmd = json.loads(line)
        phase = cmd["phase"]
        ok = True
        try:
            if phase == "close":
                for handle in handles.values():
                    auth.close("owner", handle, cmd["outcome"])
            else:
                handle = handles[cmd["tool"]]
                resource, adapter, _ = rules[cmd["tool"]]
                if phase == "fail":
                    auth.fail(handle, cmd["call"])
                elif phase in ("invoke", "release"):
                    auth.authorize(worker, handle, "metadata.read", resource, cmd["call"], phase, adapter)
                else:
                    raise ValueError
        except PermissionError:
            ok = False
        print(json.dumps({"id": cmd["id"], "ok": ok}), flush=True)
        if phase == "close":
            return


if __name__ == "__main__":
    serve(iter(sys.stdin))
