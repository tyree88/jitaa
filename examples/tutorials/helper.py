"""A helper of lead.py. Its key gives no access. It reads only what the lead passed on."""
import sys
import time

from jitaa_client import Agent

job, parent = sys.argv[1:]
with Agent(purpose=job, parent=parent) as helper:
    print(helper.process, flush=True)  # The lead needs this ID to pass a read on.
    sys.stdin.readline()
    read = next(t["name"] for t in helper.list_tools() if t.get("title") == "failed_payments")
    for _ in range(10):
        try:
            print(job, helper.call_tool(read), file=sys.stderr, flush=True)
        except PermissionError:
            sys.exit(print(job, "has no access", file=sys.stderr, flush=True))
        time.sleep(3)
