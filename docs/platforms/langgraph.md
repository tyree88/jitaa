# JITAA with LangGraph

You build a LangGraph agent that looks up an order. You approve its access in the dashboard, watch its calls, and cut it while a second agent keeps reading. Everything runs on your machine, and only the model calls go out.

You need the [requirements of the dashboard](../../README.md#try-it-in-the-dashboard) and an API key for a model that can call tools.

## 1. Start the dashboard and get a tool

From the repository root:

```sh
cd dashboard
npm ci
npm run dev
```

Open <http://127.0.0.1:3100/operations?view=access> and choose *Add sample agent*. This also adds *Sample orders*, a made-up MCP tool named `order_status`, which your own agent uses below. Ignore the request of the sample agent.

If another program uses port 3100, start with `PORT=3110 npm run dev` and open port 3110 instead.

## 2. Get a key for your agent

1. Choose *Connect agent* and name it `support-bot`.
2. Under *Connection key*, choose *Lasting key*, so that you can start the agent more than once.
3. Under *What this agent can find*, tick *Sample orders*.
4. Choose *Create connection key*, then *Copy environment*.

The key gives no access. It only lets the agent ask.

## 3. Write the agent

In a second terminal, from the repository root:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install ./sdk/python langchain langchain-anthropic
```

For another provider, install its package instead, such as `langchain-openai`. Save this as `support_bot.py` in the repository root:

```python
import os

from jitaa_client import Agent, ToolFailed
from langchain.agents import create_agent

with Agent() as jitaa:  # One process on the board, until this block ends.
    read = next(t["name"] for t in jitaa.list_tools() if t.get("title") == "order_status")

    def order_status() -> dict:
        """Look up the current status of the customer's order."""
        try:
            return jitaa.call_tool(read)  # The first call waits for your approval.
        except ToolFailed as error:  # First, because it is a PermissionError too.
            return {"error": "The tool is broken, but you have access. Say so and give the reference " + error.reference}
        except PermissionError:
            return {"error": "You have no access to the order now. Say so."}

    bot = create_agent(
        os.environ["AGENT_MODEL"],
        tools=[order_status],
        system_prompt="You answer questions about one order. Look it up for each question.",
    )
    while question := input("\nYou: "):  # An empty line ends the program.
        answer = bot.invoke({"messages": [{"role": "user", "content": question}]})
        print("Bot:", answer["messages"][-1].text)
```

`create_agent` returns a LangGraph graph. In a graph that you wrote yourself, give `order_status` to your `ToolNode` in the same way.

## 4. Approve it

Paste the two `export` lines from step 2, set the model and start the agent:

```sh
export AGENT_MODEL=anthropic:...
export ANTHROPIC_API_KEY=...
python3 support_bot.py
```

`AGENT_MODEL` is `provider:model`, as in the LangChain documentation. For another provider, set its key instead.

Ask `Where is my order?` The agent calls the tool and waits. In the dashboard, its request appears between the agent and your data. Choose the field `status`, tick the box and choose *Approve access* within 45 seconds. The agent answers that the order is packed.

The tool also returns an `email`. Ask for it: the agent cannot say it, because you did not allow that field.

**If the program stops with `StopIteration`**, its key cannot find the tool. Create a new key and tick *Sample orders*.

## 5. Cut one agent while another keeps reading

1. Start a second agent. Open a third terminal, activate `.venv`, paste the same `export` lines and run `python3 support_bot.py` again. Ask it the same question and approve it. The board now shows two processes of `support-bot`.
2. Choose *Cut* on the `order_status` of the first process.
3. Ask both agents again. The first one says that it has no access, and it is still running. The second one still answers.

To give the first one access again, choose *Ask again* on the board and ask it once more. An approval also ends by itself after 5 minutes or 20 calls. When the last approval of a process is over and 5 minutes have passed since it started, the process ends too, and every question gets the same "no access" answer. Then start the agent again.

## Use your own tool

Connect your MCP server in place of the sample, and change `order_status` to the title of your tool. [What your tool and agent need](../../dashboard/README.md#what-your-tool-and-agent-need) has the conditions. The important ones:

- **The tool must be read-only**, and you enter its inputs in the approval form. The agent cannot choose them. If your agent must choose the record, keep the tool function and use the [Python library](../../README.md#protect-a-python-function) inside it. The library has no dashboard.
- **Remove the direct way to the data from the agent**, such as a database URL in its environment. JITAA controls only the calls that go through it.
- **If the agent runs on another machine**, [run the dashboard behind HTTPS](../deploy.md). The code above stays the same.

For one agent that serves many people, open one `Agent(user="ana", purpose="Refund 1042")` for each task. The board groups them by user, and you can end them one by one.
