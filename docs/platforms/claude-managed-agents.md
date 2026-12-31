# JITAA with Claude Managed Agents

Anthropic runs the agent and its loop. The tool stays in your own program, and that program asks JITAA. You approve the access in the dashboard, watch the calls, and cut one agent while another keeps reading.

```text
agent at Anthropic  ⇄  your program: order_status  →  JITAA on your machine  →  your data
```

**You do not need a public address or a server.** The agent calls a [custom tool](https://platform.claude.com/docs/en/managed-agents/tools): Anthropic puts the call into the event stream that your program holds open, and your program sends the result back. So the dashboard on your machine is enough.

Before you start:

- You need the [requirements of the dashboard](../../README.md#try-it-in-the-dashboard) and an account for the Claude API.
- Managed Agents is in beta. It costs session time as well as tokens, and Anthropic keeps the session history until you delete it.
- What the tool returns goes to Anthropic. JITAA decides whether it is returned, and which fields.

## 1. Start the dashboard and get a tool

From the repository root:

```sh
cd dashboard
npm ci
npm run dev
```

Open <http://127.0.0.1:3100/operations?view=access> and choose *Add sample agent*. This also adds *Sample orders*, a made-up MCP tool named `order_status`, which your own agent uses below. Ignore the request of the sample agent.

If another program uses port 3100, start with `PORT=3110 npm run dev` and open port 3110 instead.

## 2. Get a key for your program

1. Choose *Connect agent* and name it `support-bot`.
2. Under *Connection key*, choose *Lasting key*, so that you can start the program more than once.
3. Under *What this agent can find*, tick *Sample orders*.
4. Choose *Create connection key*, then *Copy environment*.

The key gives no access. It only lets the program ask. It stays in your program: do not put it in the agent, its prompt or its environment at Anthropic.

## 3. Create the agent, once

In a second terminal, from the repository root:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install ./sdk/python anthropic
ant auth login
export AGENT_MODEL=...
```

`ant` is the [command line tool of the Claude API](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart). You can set `ANTHROPIC_API_KEY` instead. If you have both, the key is used. `AGENT_MODEL` is an ID from the [list of models](https://platform.claude.com/docs/en/about-claude/models/overview).

Save this as `create_bot.py` and run `python3 create_bot.py`:

```python
import os

from anthropic import Anthropic

client = Anthropic()
environment = client.beta.environments.create(
    name="support-bot", config={"type": "cloud", "networking": {"type": "limited"}})
agent = client.beta.agents.create(
    name="support-bot",
    model=os.environ["AGENT_MODEL"],
    system="You answer questions about one order. Look it up again for each question.",
    tools=[{
        "type": "custom",
        "name": "order_status",
        "description": "Look up the current status of the customer's order.",
        "input_schema": {"type": "object", "properties": {}},
    }],
)
print(f"export AGENT_ID={agent.id}\nexport ENVIRONMENT_ID={environment.id}")
```

It prints two `export` lines. Keep them. The agent and its environment stay at Anthropic, so you do this only once.

## 4. Write the program that has the tool

Save this as `support_bot.py`:

```python
import json
import os

from anthropic import Anthropic
from jitaa_client import Agent, ToolFailed

client = Anthropic()


def run(jitaa, read, call):
    """Answer one tool call of the agent."""
    try:
        if call.name != "order_status" or call.evaluated_permission != "allow":
            raise PermissionError
        text, failed = json.dumps(jitaa.call_tool(read)), False  # The first call waits for your approval.
    except ToolFailed as error:  # First, because it is a PermissionError too.
        text, failed = "The tool is broken, but you have access. Say so and give the reference " + error.reference, True
    except PermissionError:
        text, failed = "You have no access to the order now. Say so.", True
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


with Agent() as jitaa:  # One process on the board, until this block ends.
    read = next(t["name"] for t in jitaa.list_tools() if t.get("title") == "order_status")
    session = client.beta.sessions.create(
        agent=os.environ["AGENT_ID"], environment_id=os.environ["ENVIRONMENT_ID"])
    while question := input("\nYou: "):  # An empty line ends the program.
        ask(session, question, jitaa, read)
```

One program is one session at Anthropic and one process on the board.

## 5. Approve it

Paste the `export` lines from steps 2 and 3, then run `python3 support_bot.py`.

Ask `Where is my order?` The agent calls the tool and your program waits. In the dashboard, the request appears between the agent and your data. Choose the field `status`, tick the box and choose *Approve access* within 45 seconds. The agent answers that the order is packed.

The tool also returns an `email`. It never leaves your machine, because you did not allow that field.

**If the program stops with `StopIteration`**, its key cannot find the tool. Create a new key and tick *Sample orders*.

## 6. Cut one agent while another keeps reading

1. Start a second one. Open a third terminal, activate `.venv`, paste the same `export` lines and run `python3 support_bot.py` again. Ask the same question and approve it. The board now shows two processes of `support-bot`.
2. Choose *Cut* on the `order_status` of the first process.
3. Ask both again. The first one says that it has no access, and its session is still open. It can still repeat the status that it read before the cut, because that stays in its session. The second one still answers.

To give the first one access again, choose *Ask again* on the board and ask it once more. An approval also ends by itself after 5 minutes or 20 calls. When the last approval of a process is over and 5 minutes have passed since it started, the process ends too, and every question gets the same "no access" answer. Then start the program again.

## Delete what you created

The agent, its environment and each session stay at Anthropic until you remove them. Save this as `delete_bot.py` and run it where the `export` lines from step 3 are set:

```python
import os

from anthropic import Anthropic

client = Anthropic()
for session in list(client.beta.sessions.list(agent_id=os.environ["AGENT_ID"])):
    client.beta.sessions.delete(session.id)
client.beta.environments.delete(os.environ["ENVIRONMENT_ID"])
client.beta.agents.archive(os.environ["AGENT_ID"])  # The package can archive an agent, not delete it.
```

## Use your own tool

Connect your MCP server in place of the sample, and change `order_status` in both files. [What your tool and agent need](../../dashboard/README.md#what-your-tool-and-agent-need) has the conditions. The important ones:

- **The tool must be read-only**, and you enter its inputs in the approval form. The agent cannot choose them. If your agent must choose the record, add the input to `input_schema` and use the [Python library](../../README.md#protect-a-python-function) in `run`. The library has no dashboard.
- **Give the agent no other way to the data**, such as an MCP server on the agent or a credential in a vault. JITAA controls only the calls that go through it.
- **If your program runs on another machine**, [run the dashboard behind HTTPS](../deploy.md). The code above stays the same.
- **In production**, connect to the event stream again when it breaks off. This example stops instead.

## Why not the MCP connector?

Managed Agents can also call an [MCP server by itself](https://platform.claude.com/docs/en/managed-agents/mcp-connector). JITAA is one, but Anthropic would then need to reach it, so you would need the [HTTPS deployment](../deploy.md). We have not tested that way. The documentation does not say how long the connector waits for an answer, or whether it keeps one MCP session. JITAA needs 45 seconds for your approval, and asks again for each new session.
