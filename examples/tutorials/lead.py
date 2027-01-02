"""A lead agent that reads with your approval, then gives two helpers a smaller share of that read."""
import os
import sys
import time
from subprocess import PIPE, Popen

from jitaa_client import Agent


def find(agent, title):
    return next((t for t in agent.list_tools() if t.get("title") == title), None)


with Agent(purpose="Lead") as lead:
    read = find(lead, "failed_payments")["name"]
    print("lead: waiting for your approval", flush=True)
    print("lead", lead.call_tool(read), flush=True)
    helpers = []
    for job in ("count", "amount"):
        helper = Popen([sys.executable, "helper.py", job, lead.process], stdin=PIPE, stdout=PIPE, text=True,
                       env={**os.environ, "EA_MCP_KEY": os.environ["HELPER_KEY"]})
        helpers.append((helper, helper.stdout.readline().strip()))
    print("lead: now let me pass the read on", flush=True)
    while not (share := find(lead, "Delegate read")):  # This tool appears when you allow it.
        time.sleep(1)
    allowance = share["inputSchema"]["properties"]["allowance"]["enum"][0]
    for helper, process in helpers:
        lead.call_tool(share["name"], {"allowance": allowance, "worker": process, "reads": 15, "seconds": 60})
        print("go", file=helper.stdin, flush=True)
    for helper, _ in helpers:
        helper.wait()
    print("lead", lead.call_tool(read), flush=True)
