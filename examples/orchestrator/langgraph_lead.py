"""The lead of lead.py as a LangGraph agent. The model decides which helpers to start and when to pass the read on."""
import os
import sys

from jitaa_client import Agent, ToolFailed
from langchain.agents import create_agent

from lead import find, share_read, start_helper

PROMPT = """You lead helpers that check one order. Look the order up yourself first. Then start one helper for each job.
Start all of them before you share, because the owner chooses among the helpers that run. Then share the order with all
of them in one step. In the end, say in one sentence which helpers finished and which lost their access."""


def run(model, task):
    with Agent(purpose="Lead") as jitaa:
        read = find(jitaa, "order_status")["name"]
        helpers = {}

        def order_status() -> dict:
            """Look up the current status of the order."""
            try:
                return jitaa.call_tool(read)  # The first call waits for your approval.
            except ToolFailed as error:  # First, because it is a PermissionError too.
                return {"error": "The tool is broken, but you have access. Say so and give the reference " + error.reference}
            except PermissionError:
                return {"error": "You have no access to the order now."}

        def start(job: str) -> str:
            """Start one helper for a job, such as stock. Returns the ID of the helper."""
            helper, process = start_helper(jitaa, job)
            helpers[process] = helper
            return process

        def share_order(helper_id: str) -> str:
            """Let one helper read the order a few times, and wait until it finished."""
            if not (helper := helpers.get(helper_id)):
                return "There is no helper with this ID."
            try:
                share_read(jitaa, helper, helper_id)
            except (PermissionError, TimeoutError):
                return "The owner did not allow this."
            return "The helper finished." if helper.wait() == 0 else "The helper lost its access."

        bot = create_agent(model, tools=[order_status, start, share_order], system_prompt=PROMPT)
        try:
            return bot.invoke({"messages": [{"role": "user", "content": task}]})["messages"][-1].text
        finally:
            for helper in helpers.values():
                helper.kill()


if __name__ == "__main__":
    print(run(os.environ["AGENT_MODEL"], " ".join(sys.argv[1:]) or "Check the stock and the refunds of the order."))
