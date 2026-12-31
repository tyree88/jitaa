# JITAA

**Just-in-Time Agent Access** (*formerly Ephemeral Agents*).

**Give an AI agent access to one tool. See every call. End the access while the agent keeps running.**

You run JITAA next to your agents. Agents call your tools through it, and it decides on every call whether that agent may still read.

```text
your agent  →  JITAA: may this agent still read this?  →  your tool or database
```

**Use it when** several agents read sensitive data and you must be able to stop one of them. For example, two support agents each work on a customer's order, and one starts to read more than it should. You end its access to orders, and it can still finish its reply with what it has. Its next call is refused before it reaches the database, a result that is still on its way is held back, and the other agent keeps working.

![Dashboard, Access page. A line runs from sample agent 2 through order_status to Sample orders, with the time and calls left and a Cut button. Sample agent 1 was cut: its line stops, and 3 calls were blocked since.](docs/dashboard.png)

*Agent 1 lost its access and is still running. Agent 2 keeps reading.*

**Why not something simpler?** A scoped token often stays valid until it expires. A human approval step decides before a call, not during it. An `if` in the tool runs before the query: if you end access while the query runs, the agent still gets the data. JITAA checks again before the result goes out, for each agent, and keeps a list of its decisions in memory.

## Is it for you?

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
| [`docs/`](docs/guide.md) | Guides and reference | Optional |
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

Your MCP server must offer HTTP, on `127.0.0.1` or public HTTPS, and must mark the tool as read-only (`readOnlyHint`). A stdio server works if an app such as Claude Code or Cursor already has it in its user settings: under *Connections*, review it in *On this machine*. Such a connection serves one agent only, so add one for each agent.

1. **Add the tool.** Under *Connections*, choose *Connect source*, pick *MCP server* and enter its address, and its access token if it needs one. Leave the box under it empty: it refuses agents that connect with a key, as yours does.
2. **Register the agent.** Choose *Connect agent*, name it, tick your tool and choose *Create connection key*. *Copy environment* gives you `EA_MCP_GATEWAY` and `EA_MCP_KEY`. Set them for the agent process only. A one-time key opens one session and must be used within 5 minutes. Choose *Lasting key* for an app that connects again and again.
3. **Install the client** from the repository root with `python3 -m pip install ./sdk/python`, and call the tool through it:

   ```python
   from jitaa_client import Agent

   with Agent() as agent:
       tool = next(t for t in agent.list_tools() if t.get("title") == "your_tool_name")
       print(agent.call_tool(tool["name"]))  # Waits for your approval. PermissionError after you end access.
   ```

   To use an MCP client instead, add a Streamable HTTP server with the URL from `EA_MCP_GATEWAY` and the header `Authorization: Bearer <EA_MCP_KEY>`. The client must wait at least 45 seconds for an answer. After it reconnects, a one-time key must be replaced.
4. **Approve, watch and end access** in the dashboard, as above.

Remove the direct connection to your tool from the agent: JITAA controls only the calls that go through it. The [dashboard guide](dashboard/README.md#mcp-enforcement-gateway) has the details, including Kubernetes sources and owner sign-in.

## How it works

1. **Your code says who is calling**, never the agent or its prompt.
2. **An approval works for one agent, one read and a limited time.** Another agent that copies it is refused.
3. **JITAA checks twice:** before the call reaches your tool, and again before the result goes out.
4. **If a check cannot run, access is refused.** A restart also ends all access.

Your program and the protected tool are trusted, and only they hold the credentials for the data. The [exact rules and the trust boundary](docs/reference.md#how-jitaa-decides) are in the reference.

## Limitations

- **Records of decisions are kept in memory**, in the library and in the dashboard. A restart loses them. The dashboard keeps a history of approvals, calls and ends on disk, but it is not a signed audit log.
- **No recall of delivered data or committed effects.** Cancellation stops subsequent calls and withholds unreleased results only.
- **Every check uses synthetic data on one host.** None of them is a claim that JITAA is ready for production.
- **Python is the default engine.** `Authority()` defaults to `engine="python"` (per-assignment grants). Explicit `Task` lifecycle and delegated grants require `engine="rust"`. The `examples/delegation` review runs on the Python engine by default and, on either engine, does not use delegated grants.
- **Rust is in-memory only.** `engine="rust"` and `ephemeral-service` keep state in memory; restarting ends all live handles. SQLite persistence (`#139`) is Python-only today.
- **Mediated access, not revoked provider tokens.** Kubernetes and PostgreSQL adapters keep host credentials valid after a task ends; enforcement lives at the host/tool boundary.
- **A write past its commit check can land after access ends.** Expiry does not wait for such a write, and no test bounds how late it lands. On both engines, cancellation, completion, surrender, restriction and suspension (and ending a `Task` on the Rust engine) wait up to `COMMIT_WAIT` (2 s) for it. That bounds the host's wait, not the effect: on a store without `revoke` the ending is then acknowledged, the write is kept as a failure, and it may still land later. A store that offers `revoke` is asked to refuse the write; access still ends, but the ending call, except a worker's surrender, raises `Unconfirmed` until the store reports the outcome ([P07](docs/architecture-principles.md#p07)).
- **One host decides.** Not a multi-tenant hosted platform, sandbox for hostile host code, or cross-host revocation service.

## Where to go next

| You want to | Go to |
| --- | --- |
| Learn the dashboard | [dashboard/README.md](dashboard/README.md) |
| Run it for a team | [docs/deploy.md](docs/deploy.md) |
| Protect Python code | [docs/python.md](docs/python.md) · [docs/guide.md](docs/guide.md) |
| Connect an agent | [sdk/python/README.md](sdk/python/README.md) · [sdk/js/README.md](sdk/js/README.md) |
| Run more examples | [Specialist review](examples/delegation/README.md) · [PostgreSQL](examples/postgres/README.md) · [all examples and labs](docs/guide.md#examples--labs) |
| Install the Rust engine, or see what is checked and the folder layout | [docs/reference.md](docs/reference.md) |
| Review the security | [SECURITY.md](SECURITY.md) · [ARD.md](dev-docs/ARD.md) · [SPEC.md](dev-docs/SPEC.md) · [docs/adapter-matrix.md](docs/adapter-matrix.md) · [PITFALLS.md](dev-docs/PITFALLS.md) |
| Read the direction | [PRD.md](dev-docs/PRD.md) · [docs/architecture-principles.md](docs/architecture-principles.md) · [docs/operations-acceptance.md](docs/operations-acceptance.md) |
| Contribute | [CONTRIBUTING.md](CONTRIBUTING.md) · [AGENTS.md](AGENTS.md) · [Issue flow](docs/agents/issue-tracker.md) · [BUILD_PLAN.md](dev-docs/BUILD_PLAN.md) |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for prerequisites, local checks and the pull-request flow. Report suspected vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes, not in a public issue.

## License

Licensed under the **Apache License, Version 2.0**. See [LICENSE](LICENSE) and [NOTICE](NOTICE) (including preserved third-party notices for embedded fonts and diagram generator metadata in `docs/*.svg`, and external Rust crates linked into compiled native builds).
