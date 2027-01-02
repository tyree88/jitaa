# JITAA with the OpenAI Agents API

OpenAI runs the agent and its loop. The tool stays in your own program, and that program asks JITAA. You approve the access in the dashboard, watch the calls, and cut one agent while another keeps reading.

```text
agent at OpenAI  ⇄  your program: order_status  →  JITAA on your machine  →  your data
```

**You do not need a public address or a server.** The agent calls a [function](https://developers.openai.com/api/docs/guides/agents-api/tools/functions): OpenAI puts the call into the event stream that your program holds open, and your program sends the result back. So the dashboard on your machine is enough.

Before you start:

- You need the [requirements of the dashboard](../../README.md#try-it-in-the-dashboard) and an OpenAI API key.
- The Agents API is in beta. OpenAI charges your account for each run and [keeps the session](https://developers.openai.com/api/docs/guides/agents-api/sessions/manage) so that it can continue. Delete it when you no longer need it.
- What the tool returns goes to OpenAI. JITAA decides whether it is returned, and which fields.
- This is not the [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/), which runs the loop in your own program. For that one, follow the [LangGraph guide](langgraph.md) and register the same function there.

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

The key gives no access. It only lets the program ask. It stays in your program: do not put it in the instructions of the agent.

## 3. Write the agent

In a second terminal, from the repository root:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install ./sdk/python 'openai>=3.77'
export OPENAI_API_KEY=...
export AGENT_MODEL=...
```

`AGENT_MODEL` is an ID from the [list of models](https://developers.openai.com/api/docs/models). We ran this guide with `gpt-6-luna`. Save this as `support_bot.py`:

```python
import json
import os

from jitaa_client import Agent, ToolFailed
from openai import OpenAI

sessions = OpenAI().beta.agents.sessions
support_bot = {
    "model": os.environ["AGENT_MODEL"],
    "instructions": "You answer questions about one order. Look it up again for each question.",
    "tools": [{
        "type": "function",
        "name": "order_status",
        "description": "Look up the current status of the customer's order.",
        "parameters": {"type": "object", "properties": {}},
    }],
}

with Agent() as jitaa:  # One process on the board, until this block ends.
    read = next(t["name"] for t in jitaa.list_tools() if t.get("title") == "order_status")

    def order_status(_):
        try:
            return json.dumps(jitaa.call_tool(read))  # The first call waits for your approval.
        except ToolFailed as error:  # First, because it is a PermissionError too.
            return "The tool is broken, but you have access. Say so and give the reference " + error.reference
        except PermissionError:
            return "You have no access to the order now. Say so."

    handlers = {"order_status": order_status}
    session_id = None
    while question := input("\nYou: "):  # An empty line ends the program.
        if session_id is None:  # Without a sandbox, the first question starts the session.
            turn = sessions.create(agent=support_bot, environment={"type": "none"},
                                   input=question, tool_handlers=handlers, stream=True)
        else:
            turn = sessions.stream(session_id, input=question, tool_handlers=handlers)
        with turn as stream:
            answer = stream.get_final_result()  # Runs order_status when the agent calls it.
        session_id = answer.session_id
        print("Bot:", answer.output_text)
    print("Session:", session_id)
```

One program is one session at OpenAI and one process on the board.

## 4. Approve it

Paste the `export` lines from step 2, then run `python3 support_bot.py`.

Ask `Where is my order?` The agent calls the tool and your program waits. In the dashboard, the request appears between the agent and your data. Choose the field `status`, tick the box and choose *Approve access* within 45 seconds. The agent answers that the order is packed.

The tool also returns an `email`. It never leaves your machine, because you did not allow that field.

**If the program stops with `StopIteration`**, its key cannot find the tool. Create a new key and tick *Sample orders*.

## 5. Cut one agent while another keeps reading

1. Start a second one. Open a third terminal, activate `.venv`, set the same variables and run `python3 support_bot.py` again. Ask the same question and approve it. The board now shows two processes of `support-bot`.
2. Choose *Cut* on the `order_status` of the first process.
3. Ask both again. The first one says that it has no access, and its session is still open. It can still repeat the status that it read before the cut, because that stays in its session. The second one still answers.

To give the first one access again, choose *Ask again* on the board and ask it once more. An approval also ends by itself after 5 minutes or 20 calls. When the last approval of a process is over and 5 minutes have passed since it started, the process ends too, and every question gets the same "no access" answer. Then start the program again.

## Delete what you created

Each session stays at OpenAI until you delete it. The program prints its ID when it ends. Delete it with that ID:

```sh
python3 -c 'import sys; from openai import OpenAI; OpenAI().beta.agents.sessions.delete(sys.argv[1])' SESSION_ID
```

## Use your own tool

Connect your MCP server in place of the sample, and change `order_status` in the code. [What your tool and agent need](../../dashboard/README.md#what-your-tool-and-agent-need) has the conditions. The important ones:

- **The tool must be read-only**, and you enter its inputs in the approval form. The agent cannot choose them. If your agent must choose the record, add the input to `parameters` and use the [Python library](../../README.md#protect-a-python-function) in `order_status`. The library has no dashboard.
- **Give the agent no other way to the data**, such as an MCP server on the agent or a credential in a vault. JITAA controls only the calls that go through it.
- **If your program runs on another machine**, [run the dashboard behind HTTPS](../deploy.md). The code above stays the same.
- **In production**, catch the errors of `get_final_result` and continue from the saved session. This example stops instead. Any other error inside `order_status` reaches the agent only as "Tool handler failed.", so log it there.

## Why not let the agent call JITAA by MCP?

The Agents API can also [call an MCP server for you](https://developers.openai.com/api/docs/guides/agents-api/tools/mcp), and JITAA is one. OpenAI would then need to reach JITAA, through the [HTTPS deployment](../deploy.md) or through OpenAI's [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels). We have not tested either way. JITAA needs 45 seconds for your approval, and asks again for each new MCP session.
