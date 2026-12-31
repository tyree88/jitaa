"""An agent of the OpenAI Agents API that reads one pull request through JITAA. OpenAI runs the agent."""
import json
import os

from jitaa_client import Agent, ToolFailed
from openai import OpenAI

sessions = OpenAI().beta.agents.sessions
bot = {
    "model": os.environ["AGENT_MODEL"],
    "instructions": "You answer questions about one pull request. Read it again for each question. Answer in one or two sentences.",
    "tools": [{"type": "function", "name": "pull_request", "description": "Read the current state of the pull request.",
               "parameters": {"type": "object", "properties": {}}}],
}

with Agent(purpose="OpenAI Agents API") as jitaa:  # One process on the board, until this block ends.
    read = next(t["name"] for t in jitaa.list_tools() if t.get("title") == "pull_request")
    print("Connected to JITAA as", jitaa.process)

    def pull_request(_):
        try:
            return json.dumps(jitaa.call_tool(read))  # The first call waits for your approval.
        except ToolFailed as error:  # First, because it is a PermissionError too.
            return "The tool is broken, but you have access. Say so and give the reference " + error.reference
        except PermissionError:
            return "You have no access to the pull request now. Say so."

    handlers = {"pull_request": pull_request}
    session_id = None
    while question := input("\nYou: "):  # An empty line ends the program.
        if session_id is None:  # Without a sandbox, the first question starts the session.
            turn = sessions.create(agent=bot, environment={"type": "none"},
                                   input=question, tool_handlers=handlers, stream=True)
        else:
            turn = sessions.stream(session_id, input=question, tool_handlers=handlers)
        with turn as stream:
            answer = stream.get_final_result()  # Runs pull_request when the agent calls it.
        if session_id is None:
            print("Session at OpenAI:", answer.session_id)
        session_id = answer.session_id
        print("Bot:", answer.output_text)
