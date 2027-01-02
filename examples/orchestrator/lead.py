"""A lead that passes a smaller share of its own read on to two helpers. The steps are in docs/platforms/orchestrator.md."""
import os
import sys
import time
from pathlib import Path
from subprocess import PIPE, Popen

from jitaa_client import Agent, ToolFailed


def find(agent, title):
    return next((t for t in agent.list_tools() if t.get("title") == title), None)


def start_helper(lead, job):
    """Start one helper with its own key. Returns the program and its process ID on the board."""
    helper = Popen([sys.executable, Path(__file__).with_name("helper.py"), job, lead.process],
                   env={**os.environ, "EA_MCP_KEY": os.environ["HELPER_KEY"]}, stdin=PIPE, stdout=PIPE, text=True)
    return helper, helper.stdout.readline().strip()


def share_read(lead, helper, process, reads=15, seconds=60):
    """Give one helper a share of the lead's read, as soon as the owner allows it, and tell it to start."""
    end = time.monotonic() + 240
    while not (share := find(lead, "Delegate read")):  # The lead has this tool only while an allowance is open.
        if time.monotonic() > end:
            raise TimeoutError("The owner did not let the lead pass the read on")
        time.sleep(1)
    lead.call_tool(share["name"], {"allowance": share["inputSchema"]["properties"]["allowance"]["enum"][0],
                                   "worker": process, "reads": reads, "seconds": seconds})
    print("go", file=helper.stdin, flush=True)


if __name__ == "__main__":
    with Agent(purpose="Lead") as lead:
        read = find(lead, "order_status")["name"]
        print("lead", lead.call_tool(read), flush=True)  # Waits for your approval.
        helpers = [start_helper(lead, job) for job in ("stock", "refunds")]
        try:
            for helper, process in helpers:
                share_read(lead, helper, process)
            for helper, _ in helpers:
                helper.wait()
            print("lead", lead.call_tool(read), flush=True)
        except ToolFailed as error:  # First, because it is a PermissionError too.
            print("lead found the tool broken, reference", error.reference, flush=True)
        except PermissionError:
            print("lead has no access", flush=True)
        finally:
            for helper, _ in helpers:
                helper.kill()
