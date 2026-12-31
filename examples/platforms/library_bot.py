"""The jitaa package without the dashboard: two agents choose the record themselves, and your code ends one of them."""
import os
from time import monotonic

from jitaa import Authority
from langchain.agents import create_agent

from pull_request_tool import fetch


def open_task(agent, number):
    """Give one agent a tool that can read one pull request. Returns the agent, a way to end its access, and the record."""
    access = Authority({("release-app", agent, number)}, monotonic)
    grant = access.approve_read("release-app", worker=agent, resource=number, duration=300, request_key="task")

    def pull_request(number: str) -> dict:
        """Read the current state of a pull request by its number."""
        try:
            with access.reading(lambda: agent, grant, number):  # Checks before and after the read.
                pull = fetch(int(number))
                return {key: pull[key] for key in ("title", "state", "draft")}
        except PermissionError:
            return {"error": "You have no access to this pull request. Do not retry."}

    bot = create_agent(os.environ["AGENT_MODEL"], tools=[pull_request], system_prompt=(
        "You answer questions about pull requests. Read them again for each question. Answer in one or two sentences."))

    def ask(question):
        print(f"\n{agent} is asked: {question}")
        print("Bot:", bot.invoke({"messages": [{"role": "user", "content": question}]})["messages"][-1].text)

    return ask, lambda: access.close("release-app", grant, "cancelled"), access


first, end_first, record = open_task("agent-1", "391")
second, _, _ = open_task("agent-2", "390")
first("Is pull request 391 still a draft?")
first("Is pull request 390 still a draft?")  # Not its record.
end_first()  # Call this from your stop button or loop detector.
print("\nYour code ended the access of agent-1.")
first("Is pull request 391 still a draft?")
second("Is pull request 390 still a draft?")
print("\nWhat JITAA recorded for agent-1:")
for event in record.read_trace():
    print(f"  {event['phase']:8} {event['decision']:6} {event['reason']}")
