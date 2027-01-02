# Tutorials

Your agents read live data through JITAA. You decide who reads what, you see it on one board, and you stop any one agent without stopping the rest.

| Tutorial | Problem it solves | What you end up with |
| --- | --- | --- |
| [1. Pass on a smaller share](delegate.md) | A lead agent starts helpers, and each helper gets the lead's full access | Helpers read with fewer calls and less time, and you end one helper alone |
| [2. Revoke access to an MCP server](revoke.md) | One agent misbehaves, and a shared token means stopping all of them | One click cuts one agent, or every agent from that server |
| [3. See a swarm](swarm.md) | 12 agents run and nobody knows what they touch | One board: who runs, for whom, on which data |
| [4. Use your MCP gateway](gateway.md) | You already have one address for all your MCP servers | JITAA sits in front of it, with approval and a stop for each agent |
| [5. Any MCP client](mcp-client.md) | Your agent does not use our Python client | Claude Code or any other MCP client connects with an address and a key |
| [6. Agent to agent (A2A)](a2a.md) | Another team's agent asks yours for data | Your agent answers only after you approve the read behind it |

Do the set-up on this page once. After that, each tutorial stands alone. The agents are small programs without an AI model, so you can see every call. To use a real model, see the [platform guides](../platforms/README.md).

## Set up once

You need macOS or Linux, Git, Docker, Node 26 and Python 3.12 or later. Tutorial 1 also needs a Rust compiler and says when.

### 1. Get JITAA

```sh
git clone https://github.com/tyree88/jitaa.git
cd jitaa/examples/tutorials
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install ../.. ../../sdk/python "mcp>=2,<3" "psycopg[binary]" uvicorn fastmcp "a2a-sdk[http-server]"
```

All programs of the tutorials are in this folder, [`examples/tutorials`](../../examples/tutorials). In each new terminal, go to this folder and run `. .venv/bin/activate` first.

### 2. Start the dashboard

In the same terminal:

```sh
cd ../../dashboard
npm ci
npm run dev
```

Leave it running. Open <http://127.0.0.1:3100/operations?view=access>.

### 3. Start a practice database

This is a real PostgreSQL database with [invented customers](../../examples/tutorials/practice.sql). In a second terminal:

```sh
docker run -d --name jitaa-tutorial-db -e POSTGRES_PASSWORD=admin-only -p 127.0.0.1:5433:5432 postgres:17
sleep 10
docker exec -i jitaa-tutorial-db psql -U postgres < practice.sql
```

### 4. Start two MCP servers

[`tool.py`](../../examples/tutorials/tool.py) holds both servers. They are the only programs with the database password, and they answer only callers that send their token. Each has one tool, marked as read-only:

```python
@payments.tool(annotations=READ_ONLY)
def failed_payments() -> FailedPayments:
    """How many payments failed, and for how much."""
```

Make the tokens once, in a file that only you can read, and start the first server:

```sh
umask 077
echo "export DATABASE_URL=postgresql://agent_reader:change-me@127.0.0.1:5433/postgres" > .env
echo "export TOOL_TOKEN=$(openssl rand -hex 32)" >> .env
echo "export GATEWAY_TOKEN=$(openssl rand -hex 32)" >> .env
. ./.env
python3 tool.py payments
```

In a third terminal:

```sh
. ./.env
python3 tool.py orders
```

Leave both running. They print one line for each time the database is read. Load `.env` only for the servers, never in the terminal of an agent.

### 5. Connect both servers to JITAA

1. In the dashboard, open **Connections** and choose **Connect source**.
2. Choose **MCP server** and name it `Payments`.
3. Enter `http://127.0.0.1:3199/mcp`. Under **Access token**, paste the value of `TOOL_TOKEN` from `.env`.
4. Choose **Connect**. After a few seconds it says **Synced**.
5. Do the same for `Orders` with `http://127.0.0.1:3198/mcp` and the same token.

### 6. How you connect an agent

Each tutorial starts with this step, with its own name:

1. On the Access page, choose **Connect agent** and type the name.
2. Set **Connection key** to **Lasting key** and tick the servers that it may ask for.
3. Choose **Create connection key**, then **Copy environment**.
4. Open a new terminal in `examples/tutorials`, activate `.venv` and paste the two lines.

The key lets the agent ask. It gives no access. You have 45 seconds to approve a request, and one approval lasts 5 minutes or 20 calls.

With many agents on the board, JITAA closes the groups. Choose **Review** to open a request, or the arrow next to a name to see its processes. Stop the programs of a tutorial with Ctrl+C before you start the next one.

## Use it on your own data

1. **Pick one question** that your agents ask again and again.
2. **Make a database user** that can read only the tables for that question.
3. **Change the query and the fields** in `tool.py`. Put private details in a field of their own, so you can leave them out when you approve.
4. **Take the old way in away.** Remove the database password and the token of the server from your agents, and keep `.env` where they cannot read it. JITAA controls only the calls that go through it.

To run the dashboard for a team, follow the [deployment guide](../deploy.md).

### What JITAA does not do yet

- It approves reads. It does not approve actions that change something, such as refunds.
- The inputs of a read are fixed when you approve it.
- It keeps the token of the server in plain text on the machine that runs the dashboard. Do not connect real customer data on a shared server until that is encrypted.
- Cutting an agent does not cancel the token of the server. An old copy still works until you replace it at the server.

## Clean up

Stop the programs with Ctrl+C. Then delete the practice database and the tokens:

```sh
docker rm -f -v jitaa-tutorial-db
rm .env
```
