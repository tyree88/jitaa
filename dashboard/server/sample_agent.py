"""The agent behind "Add sample agent". It connects the way your own agent does: EA_MCP_GATEWAY and EA_MCP_KEY in its environment."""
import time

from jitaa_client import Agent, ToolFailed

with Agent() as agent:
    tool = next(t for t in agent.list_tools() if t.get("title") == "order_status")
    for _ in range(50):  # Five minutes, the longest that one approval lasts.
        try:
            print("read", agent.call_tool(tool["name"]), flush=True)
        except ToolFailed as error:  # First, because it is a PermissionError too.
            print("tool failed", error.reference, flush=True)
        except PermissionError:
            print("denied", flush=True)  # The agent keeps running. Only its access is over.
        time.sleep(6)
