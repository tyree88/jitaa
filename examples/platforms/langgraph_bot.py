"""A LangGraph agent that reads one pull request through JITAA."""
import os

from jitaa_client import Agent, ToolFailed
from langchain.agents import create_agent

with Agent(purpose="LangGraph") as jitaa:  # One process on the board, until this block ends.
    read = next(t["name"] for t in jitaa.list_tools() if t.get("title") == "pull_request")
    print("Connected to JITAA as", jitaa.process)

    def pull_request() -> dict:
        """Read the current state of the pull request."""
        try:
            return jitaa.call_tool(read)  # The first call waits for your approval.
        except ToolFailed as error:  # First, because it is a PermissionError too.
            return {"error": "The tool is broken, but you have access. Say so and give the reference " + error.reference}
        except PermissionError:
            return {"error": "You have no access to the pull request now. Say so."}

    bot = create_agent(os.environ["AGENT_MODEL"], tools=[pull_request], system_prompt=(
        "You answer questions about one pull request. Read it again for each question. Answer in one or two sentences."))
    while question := input("\nYou: "):  # An empty line ends the program.
        answer = bot.invoke({"messages": [{"role": "user", "content": question}]})
        print("Bot:", answer["messages"][-1].text)
