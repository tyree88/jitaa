"""A worker process built on the Python SDK. The test steers it over stdin, never over its channel."""

import json
import sys

from ephemeral_agents.host import Worker

try:
    worker = Worker(int(sys.argv[1]), timeout=float(sys.argv[2]))
except ConnectionError as error:
    print(json.dumps({"lost": str(error)}), flush=True)
    sys.exit()
with worker:
    held = {}
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        order = json.loads(line)
        try:
            if "handle" in order:
                # One assignment and one method bound to it, kept for the rest of the process.
                assignment = worker.assignment(order["handle"])
                held[order["name"]] = assignment, assignment.storage(order.get("resource", "alpha"))
                reply = {"held": order["name"]}
            elif "raw" in order:
                # Go around the wrapper, on the only channel this process has.
                worker._channel.sendall(order["raw"].encode())
                reply = {"line": worker._replies.readline().decode()}
            elif "invoke" in order:
                reply = {"result": held[order["name"]][0].invoke(*order["invoke"])}
            else:
                reply = {"result": held[order["name"]][1].read()}
        except PermissionError as error:
            reply = {"denied": str(error)}
        except ConnectionError as error:
            reply = {"lost": str(error)}
        print(json.dumps(reply), flush=True)
