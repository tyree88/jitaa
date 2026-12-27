"""A worker process built on the Python SDK. The test steers it over stdin, never over its channel."""

import json
import os
import stat
import sys
from concurrent.futures import ThreadPoolExecutor

from ephemeral_agents.host import Worker


def sockets():
    """Every socket this process holds besides its own channel."""
    for fd in set(range(3, 256)) - {int(sys.argv[1])}:
        try:
            if stat.S_ISSOCK(os.fstat(fd).st_mode):
                yield fd
        except OSError:
            pass  # Nothing is open there.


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
                assignment = worker.assignment(order["handle"], task=order.get("task"))
                held[order["name"]] = assignment, assignment.storage(order.get("resource", "alpha"))
                reply = {"held": order["name"]}
            elif "raw" in order:
                # Go around the wrapper, on the only channel this process has.
                worker._channel.sendall(order["raw"].encode())
                reply = {"line": worker._replies.readline().decode()}
            elif "route" in order:
                # Go around the host, on every other socket that this process holds.
                reply = {"sent": [os.write(fd, order["route"].encode()) for fd in sockets()]}
            elif "unsent" in order:
                # A value that JSON cannot carry.
                reply = {"result": held[order["name"]][0].invoke("metadata.read", order["unsent"].encode())}
            elif "together" in order:
                # Threads that share the one Worker.
                with ThreadPoolExecutor(order["together"]) as pool:
                    reads = [pool.submit(held[order["name"]][1].read) for _ in range(order["together"])]
                reply = {"results": [read.result() for read in reads]}
            elif "child" in order:
                # A program that this worker starts tries the worker's channel.
                probe = f"{order['child']} -c 'import os; os.fstat({sys.argv[1]})' 2>/dev/null"
                reply = {"child": "refused" if os.system(probe) else "holds the channel"}
            elif "invoke" in order:
                reply = {"result": held[order["name"]][0].invoke(*order["invoke"])}
            else:
                reply = {"result": held[order["name"]][1].read()}
        except PermissionError as error:
            reply = {"denied": str(error)}
        except ConnectionError as error:
            reply = {"lost": str(error)}
        except (TypeError, ValueError) as error:
            reply = {"unsent": type(error).__name__}
        except KeyboardInterrupt:
            reply = {"interrupted": True}
        print(json.dumps(reply), flush=True)
