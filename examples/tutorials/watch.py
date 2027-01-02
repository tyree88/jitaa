"""An agent that reads the same number every 5 seconds."""
import sys
import time

from jitaa_client import Agent

user, title = sys.argv[1:]
with Agent(purpose="Watch " + title, user=user) as agent:
    tool = next(t["name"] for t in agent.list_tools() if t.get("title") == title)
    print("Waiting for your approval in the dashboard.", flush=True)
    while True:
        try:
            print("Read:", agent.call_tool(tool), flush=True)
        except PermissionError:
            print("No access. I keep running without the data.", flush=True)
        time.sleep(5)
