"""A Claude Managed Agent that reads one pull request through JITAA. Anthropic runs the agent, this program the tool."""
import json
import os

from anthropic import Anthropic
from jitaa_client import Agent, ToolFailed

client = Anthropic()


def run(jitaa, read, call):
    """Answer one tool call of the agent."""
    try:
        if call.name != "pull_request" or call.evaluated_permission != "allow":
            raise PermissionError
        text, failed = json.dumps(jitaa.call_tool(read)), False  # The first call waits for your approval.
    except ToolFailed as error:  # First, because it is a PermissionError too.
        text, failed = "The tool is broken, but you have access. Say so and give the reference " + error.reference, True
    except PermissionError:
        text, failed = "You have no access to the pull request now. Say so.", True
    return {"type": "user.custom_tool_result", "custom_tool_use_id": call.id, "is_error": failed,
            "content": [{"type": "text", "text": text}]}


def ask(session, question, jitaa, read):
    events = client.beta.sessions.events
    with events.stream(session.id) as stream:  # Open it before you send, so that no event is missed.
        events.send(session.id, events=[
            {"type": "user.message", "content": [{"type": "text", "text": question}]}])
        for event in stream:
            if event.type == "agent.message":
                print("Bot:", "".join(block.text for block in event.content if block.type == "text"))
            elif event.type == "agent.custom_tool_use":
                events.send(session.id, events=[run(jitaa, read, event)])
            elif event.type == "session.status_idle" and event.stop_reason.type != "requires_action":
                return
            elif event.type == "session.status_terminated":
                break
    raise SystemExit("The session or its event stream ended. Start the program again.")


def create():
    """Create the agent and its environment at Anthropic, once."""
    environment = client.beta.environments.create(
        name="pull-request-bot", config={"type": "cloud", "networking": {"type": "limited"}})
    agent = client.beta.agents.create(
        name="pull-request-bot", model=os.environ["AGENT_MODEL"],
        system="You answer questions about one pull request. Read it again for each question. Answer in one or two sentences.",
        tools=[{"type": "custom", "name": "pull_request", "description": "Read the current state of the pull request.",
                "input_schema": {"type": "object", "properties": {}}}])
    print(f"export AGENT_ID={agent.id}\nexport ENVIRONMENT_ID={environment.id}")


if "AGENT_ID" not in os.environ:
    create()
else:
    with Agent(purpose="Claude Managed Agent") as jitaa:  # One process on the board, until this block ends.
        read = next(t["name"] for t in jitaa.list_tools() if t.get("title") == "pull_request")
        session = client.beta.sessions.create(
            agent=os.environ["AGENT_ID"], environment_id=os.environ["ENVIRONMENT_ID"])
        print("Connected to JITAA as", jitaa.process, "\nSession at Anthropic:", session.id)
        while question := input("\nYou: "):  # An empty line ends the program.
            ask(session, question, jitaa, read)
