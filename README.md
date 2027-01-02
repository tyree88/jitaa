# JITAA

**Just-in-Time Agent Access** (*formerly Ephemeral Agents*).

**Give an AI agent access to one tool. See every call. End the access while the agent keeps running.**

**Why:** Agents often read sensitive data with a token that stays valid until it expires. If one agent starts to read more than it should, it is hard to stop that agent without stopping the others. An approval step or an `if` in your tool decides before the call. If you change your mind while the query runs, the agent still gets the data.

**What:** JITAA sits between your agents and your tools. It gives each agent limited, temporary access, and it decides on every call whether that agent may still read.

```text
your agent  →  JITAA: may this agent still read this?  →  your tool or database
```

**How:** You approve one read for one agent, or your code does. JITAA checks that approval before the call and again before the result goes out. You can end it at any time, and it ends by itself after 5 minutes at most, unless you [approve a read for longer](docs/deploy.md#4-connect-your-app).

**Goal:** Protect one real tool of your own. Then stop one agent while another keeps working.

**Result:** The next call of the stopped agent is refused before it reaches your data, and a result that is still on its way is held back. The agent keeps running with what it already has, and the other agent keeps reading. This is how it looks in the dashboard:

![Dashboard, Access page. A line runs from sample agent 2 through order_status to Sample orders, with the time and calls left and a Cut button. Sample agent 1 was cut: its line stops, and 3 calls were blocked since.](docs/dashboard.png)

*Agent 1 lost its access and is still running. Agent 2 keeps reading.*

## Is it for you?

**Start here:** [try the sample agent](#try-it-in-the-dashboard). It needs no agent or tool of your own. Then connect your own, with the row below that fits.

| Your tools are | Use | What you can protect today |
| --- | --- | --- |
| Python functions, in any agent framework | [The Python library](#protect-a-python-function) | Reads, such as "look up this order". Your code approves each record, for up to 5 minutes, and ends access. The library has no dashboard |
| On an MCP server | [The dashboard](#connect-your-own-agent-and-mcp-tool) | One fixed, repeated read, such as polling a status. You approve by hand and set the arguments; the agent cannot choose others. Only read-only tools. Up to 5 minutes or 20 calls for each approval |

If your agent must choose the record, use the library.

Not supported: refunds and other calls that change something through an outside API, and unattended jobs through the dashboard, except reads that you [approved for every process](docs/deploy.md) of an app before. Writes inside one PostgreSQL transaction have [an example](examples/postgres/README.md). JITAA cannot stop an agent that has its own credentials for the same data. This is an early version (`0.1.0`), built from source. One dashboard runs on one machine; your agents can run on others. See [Limitations](#limitations).

## What is in this repository

| Folder | What it is | Do you need it? |
| --- | --- | --- |
| [`dashboard/`](dashboard/README.md) | The dashboard, and the gateway that MCP calls go through | Yes, for MCP tools |
| [`src/`](docs/python.md) | The Python library. `pip install .` installs it | Yes, for Python functions |
| [`sdk/`](sdk/python/README.md) | The Python client that connects your agent to the dashboard. Also a [JavaScript client](sdk/js/README.md), for the Rust engine only | Yes, with the dashboard, unless you use an MCP client |
| [`examples/`](docs/guide.md#examples--labs) | Example integrations to copy from | Optional |
| [`docs/`](docs/README.md) | Tutorials, guides and reference | Optional |
| [`rust/`](rust/README.md) | A second engine, which can end a whole task at once | Optional |
| `dev-docs/`, `lab/`, `tests/`, `tools/` | Plans, specifications and checks for people who work on JITAA | No |

## Try it in the dashboard

Requires **Node 26**, **Python 3.12** as `python3`, Git, and macOS or Linux. No model, cloud account or Docker is needed.

```sh
git clone https://github.com/tyree88/jitaa.git
cd jitaa/dashboard
npm ci
npm run dev
```

Open <http://127.0.0.1:3100/operations?view=access>.

1. **Choose *Add sample agent*.** It connects a made-up order tool and starts a small [agent program](dashboard/server/sample_agent.py). The agent asks to read `order_status` and waits. The tool has not been called.
2. **Approve it.** The request appears between the agent and your data. Choose the field `status`, tick the box and choose *Approve access* within 45 seconds. The agent now reads every 6 seconds. The tool also returns an `email`, which the agent never receives, because you did not allow that field.
3. **Add and approve a second sample agent.**
4. **Cut the first one.** Choose *Cut* on its `order_status`. The line to the data goes away, and the board counts the calls that are blocked before they reach the tool. Its program keeps running, and the second agent keeps reading.

*Activity* lists each approval, call and refusal. You can ignore *Local inventory unavailable*, which is about an optional Kubernetes lab. If a request times out, add another sample agent. An approval ends by itself after 5 minutes or 20 calls, which is about 2 minutes at the pace of the sample.

## Run it for your team

One container on your server, behind HTTPS. Owners sign in with a key, and your apps connect from other machines with a key that lasts until you end it. With Docker, from the repository root:

```sh
docker compose build
docker compose run --rm dashboard node owner-key.mjs ada   # Your name. Prints your key once.
docker compose up -d                                       # http://localhost:3100/operations
```

[Run the dashboard for your team](docs/deploy.md) has the rest: a domain name, your own tools and your own app.

## Protect a Python function

Install from the repository root with `python3 -m pip install .` in a virtual environment. This example gives each support ticket its own tool, which can read one order:

```python
from time import monotonic
from jitaa import Authority

orders = {"order-1042": {"status": "packed", "email": "customer@example.com"}}  # Your database.

def open_ticket(agent, order_id):
    # Your code calls this when it assigns a ticket, after it checked that the order belongs to the customer.
    # Who may approve what for whom: (approver, agent, record).
    access = Authority({("support-app", agent, order_id)}, monotonic)
    grant = access.approve_read("support-app", worker=agent, resource=order_id,
                                duration=300, request_key="ticket")  # Seconds. 300 is the most.

    def lookup_order(order_id: str) -> dict:
        """Look up the status of an order."""
        try:
            with access.reading(lambda: agent, grant, order_id):  # Checks before and after the query.
                return {"status": orders[order_id]["status"]}     # Return only what the agent may see.
        except PermissionError:
            return {"error": "Access ended. Do not retry."}       # The agent reads this and goes on.

    return lookup_order, lambda: access.close("support-app", grant, "cancelled")

lookup_order, end_access = open_ticket("agent-1", "order-1042")
other_lookup, _ = open_ticket("agent-2", "order-1042")
print(lookup_order("order-1042"))    # {'status': 'packed'}

end_access()                         # Call this from your stop button or loop detector.
print(lookup_order("order-1042"))    # {'error': 'Access ended. Do not retry.'} The database was not called.
print(other_lookup("order-1042"))    # {'status': 'packed'} The other agent keeps working.
```

- **Give `lookup_order` to your agent framework** as an ordinary function tool. In LangChain or LangGraph, that is `tool(lookup_order)`. The agent never sees the grant.
- **The agent gets the `error` message** after you end access, after the time is up, and for any other order.
- **To continue after 5 minutes**, call `open_ticket` again and give the agent the new tool.
- **Name records** with 1 to 64 lowercase letters, digits, `-` or `_`.
- **To see each decision**, your program can read `access.read_trace()`. Do not show it to the agent.

The [Python guide](docs/python.md) covers async tools. To see access end in the middle of a read, run `python3 quickstart.py`, which needs no install. To end everything that belongs to one task at once, use the optional Rust engine: [Your first protected tool](docs/first-protected-tool.md).

## Connect your own agent and MCP tool

You need an MCP server with a read-only tool, and the dashboard running as above.

1. **Add the tool.** Under *Connections*, choose *Connect source*, pick *MCP server* and enter its address, and its access token if it needs one.
2. **Register your agent.** Choose *Connect agent*, name it, tick your tool and choose *Create connection key*. *Copy environment* gives you `EA_MCP_GATEWAY` and `EA_MCP_KEY`. Set both where your agent runs, and start it within 5 minutes.
3. **Call the tool from your agent.** Install the client from the repository root with `python3 -m pip install ./sdk/python`:

   ```python
   from jitaa_client import Agent

   with Agent() as agent:
       tool = next(t for t in agent.list_tools() if t.get("title") == "your_tool_name")
       print(agent.call_tool(tool["name"]))  # Waits for your approval. PermissionError after you end access.
   ```

4. **Approve, watch and end access** in the dashboard, as with the sample. If your tool takes inputs, enter them in the approval form.

Then remove the direct connection to your tool from the agent. JITAA controls only the calls that go through it.

**With a real agent, step by step:** [LangGraph](docs/platforms/langgraph.md), [Claude Managed Agents](docs/platforms/claude-managed-agents.md) or the [OpenAI Agents API](docs/platforms/openai-agents-api.md). For a lead agent that passes access on to helpers, see [Lead and helpers](docs/platforms/orchestrator.md). For another platform, see [which setup it needs](docs/platforms/README.md).

Something does not fit, or you use another MCP client? See [what your tool and agent need](dashboard/README.md#what-your-tool-and-agent-need).

## How it works

1. **Your code says who is calling**, never the agent or its prompt.
2. **An approval works for one agent, one read and a limited time.** Another agent that copies it is refused.
3. **JITAA checks twice:** before the call reaches your tool, and again before the result goes out.
4. **If a check cannot run, access is refused.** A restart also ends all open access.

Your program and the protected tool are trusted, and only they hold the credentials for the data. The [exact rules and the trust boundary](docs/reference.md#how-jitaa-decides) are in the reference.

## Limitations

- **JITAA cannot take data back.** Ending access stops the next call and holds back a result that is still on its way. What the agent already received stays with it.
- **JITAA does not cancel passwords or tokens.** It controls the calls that go through it. An agent with its own credentials can go around it.
- **A write that has already started can still land** after you end access. This concerns the library, and repairs in the dashboard's local Kubernetes lab. Tools that you connect to the dashboard must be read-only.
- **A restart ends all open access** and loses the list of decisions. An app can read again without asking only where you approved a read [for every process](docs/deploy.md). The dashboard keeps a history on disk, but it is not a signed audit log.
- **One machine decides.** JITAA is not a hosted service for many customers, and not a sandbox for code that you do not trust.
- **It is not proven in production.** Every check uses made-up data on one machine.

The [exact limits](docs/reference.md#limits-in-detail) cover the two engines, writes and stored state.

## Where to go next

| You want to | Go to |
| --- | --- |
| Follow six worked examples: helpers, revoking, a swarm, a gateway, any MCP client, A2A | [Tutorials](docs/tutorials/README.md) |
| Use LangGraph, Claude Managed Agents, the OpenAI Agents API or another platform | [Platform guides](docs/platforms/README.md) |
| Learn the dashboard | [Dashboard guide](dashboard/README.md) |
| Run it for a team | [Deployment guide](docs/deploy.md) |
| Protect Python code | [Python guide](docs/python.md) |
| Copy an example | [Examples](docs/guide.md#examples--labs) |
| Look up a rule, or see what is checked | [Reference](docs/reference.md) |
| Review the security | [Security policy](SECURITY.md) |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for prerequisites, local checks and the pull-request flow. Report suspected vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes, not in a public issue.

## License

Licensed under the **Apache License, Version 2.0**. See [LICENSE](LICENSE) and [NOTICE](NOTICE) (including preserved third-party notices for embedded fonts and diagram generator metadata in `docs/*.svg`, and external Rust crates linked into compiled native builds).
