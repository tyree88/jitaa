"""A helper of lead.py. Its key can find the tool, but it reads only after the lead passed the read on."""
import sys
import time

from jitaa_client import Agent, ToolFailed

job, parent = sys.argv[1:]
with Agent(purpose=job, parent=parent) as helper:
    print(helper.process, flush=True)  # The lead needs this ID to pass a read on.
    if sys.stdin.readline():  # Empty when the lead stopped.
        read = next(t["name"] for t in helper.list_tools() if t.get("title") == "order_status")
        for _ in range(15):
            try:
                print(job, helper.call_tool(read), file=sys.stderr, flush=True)
            except ToolFailed as error:  # First, because it is a PermissionError too.
                print(job, "found the tool broken, reference", error.reference, file=sys.stderr, flush=True)
            except PermissionError:
                print(job, "has no access", file=sys.stderr, flush=True)
                sys.exit(1)
            time.sleep(3)
