# Run the dashboard for your team

One container on one server. Your team opens the dashboard over HTTPS and signs in with a key. Your apps run on any machine, connect with a key of their own, and read your tools through the dashboard. You see each call and can end the access of an app at any time.

You need Docker with Compose and a checkout of this repository. There is no published image yet, so Compose builds it. The first build downloads its packages from npm, PyPI, crates.io and Docker Hub.

The container decides with the [Rust engine](../rust/README.md), so one agent can also pass a part of its access on to its helpers. The build compiles the engine. You need no Rust on your machine.

## 1. Try it on your own machine

```sh
git clone https://github.com/tyree88/jitaa.git
cd jitaa
docker compose build
docker compose run --rm dashboard node owner-key.mjs ada   # Your name. Prints your key once.
docker compose up -d
```

Open <http://localhost:3100/operations>, sign in with the key and choose **Add sample agent** to see an approval, live calls and an end without a tool of your own.

If another program uses port 3100, put `PORT=3110` into a file `.env` next to `compose.yaml`, run `docker compose up -d` again and open port 3110 instead.

## 2. Put it on a server

Point a domain name at the server and open ports 80 and 443. Then put the name into a file `.env` next to `compose.yaml` and start it with HTTPS:

```sh
echo 'DOMAIN=jitaa.example.com' > .env
docker compose run --rm dashboard node owner-key.mjs ada
docker compose --profile https up -d --build
```

[Caddy](https://caddyserver.com) gets and renews the certificate. The dashboard answers only to that address, and its own port is open to the server itself only.

If you have a reverse proxy already, leave out `--profile https` and send the traffic to `127.0.0.1:3100`. The proxy must keep the `Host` header (nginx: `proxy_set_header Host $host;`), must not buffer (`proxy_buffering off;`) and must wait at least 60 seconds for an answer, because a call waits for your approval.

## 3. Connect a tool

Under **Connections**, choose **Connect source** and enter the address of your MCP server. It must offer Streamable HTTP and mark its tools as read-only (`readOnlyHint`). If it needs a bearer token, enter it as **Access token**: the dashboard sends it to that server only, and no agent gets it.

The address must be public HTTPS. For a tool on a private network, name its host and port in `.env` and start the dashboard again:

```sh
EA_PRIVATE_HOSTS=orders:8000,crm.internal
```

Every owner can then connect these hosts, and no others. `127.0.0.1` is the container itself, not your server. A tool in another container needs a shared Docker network.

Take the direct route to the tool away from your app. The dashboard controls only the calls that go through it.

## 4. Connect your app

Choose **Connect agent**, name your app, tick the tool and choose **Create connection key**. Give the two values to your app as secrets:

```sh
EA_MCP_GATEWAY=https://jitaa.example.com/ops/mcp
EA_MCP_KEY=ea_app_…
```

```sh
python3 -m pip install "git+https://github.com/tyree88/jitaa#subdirectory=sdk/python"
```

```python
from jitaa_client import Agent

with Agent() as agent:
    tool = next(t for t in agent.list_tools() if t.get("title") == "order_status")
    print(agent.call_tool(tool["name"]))  # Waits for an owner. PermissionError after a denial or an end, its kind ToolFailed if the tool broke.
```

Any MCP client with Streamable HTTP works too: use the address above and the header `Authorization: Bearer <EA_MCP_KEY>`.

- **The key lasts.** Your app uses it each time it starts. The app is one agent on the board, and each connection is a process of it: *name · process 1*, *process 2* and so on. Up to 100 can be open at once for one app, and 128 for a workspace. A process that stopped without closing its connection ends after 5 minutes at most.
- **Say who a process works for**, and the board groups the processes of the agent by user:

  ```python
  with Agent(name="support-desk", version="2.1", user="ana", purpose="Refund 1042") as agent:
      ...  # A process that this one starts passes parent=agent.process
  ```

  Another MCP client sends its `clientInfo` by itself, and the rest in `initialize` as `"_meta": {"jitaa": {"user": …, "purpose": …, "parent": …}}`. The parent is the value of the response header `Jitaa-Process`. A process cannot change this after it connected. It is on the board, in each request for approval and in the history, so put no secret in it. **It is what your app says, not a proof**, and it gives no access. The end of a parent does not end the processes that it started.
- **The key gives no access.** Each process asks for each read. An owner has 45 seconds to approve it. The approval then lasts 5 minutes or 20 calls. After a refusal, a missed request or an end, that process cannot ask again by itself. Choose **Ask again** on the board, or open a new `Agent`.
- **Approve once for every process.** In a request, set **Approve for** to *every process* for 1 hour, 1 day, 7 days or 30 days. Then the processes that wait, and each new one, get the same tool, arguments and fields without asking you, whoever they say they work for. Each still gets 5 minutes or 20 calls at a time, and the history shows each one. Another tool or other arguments still ask. A process that you approved with other arguments or fields keeps them for its 20 calls. After that it asks you, and does not change to the approval for every process. The list **Approved for every process** under the board shows these approvals. The list shows the names of the arguments, not their values. **Stop** ends one with all its reads. When the end time comes, no process gets a new assignment, but one from just before it still runs for up to 5 minutes or 20 calls. **Cut** and **End all** on the whole agent stop them too, but on one process or one user they do not. An approval also ends when the tool changes or disappears, or when you disconnect the tool or the app.
- **Let an agent pass a read on.** Start its helpers, select the agent on the board and open **Let … pass on**. Choose the helpers, the calls and the time. The agent can then give each helper a smaller share of that read, and the helper reads without asking you. A share ends with the allowance, with the read of the agent or with the agent. [How it works](../dashboard/README.md#mcp-enforcement-gateway).
- **See and end access** under **Access**. It draws a line from each agent through what it can read now to your data, with the calls and the time left. **Cut** stops that one read, and the board then counts the calls that were blocked. **End** ends one process, and **End all** ends all processes of an agent or of one user. The key still works after that, so a new process can connect and ask. Select a process to see its own history, the process that started it and those that it started. **Show list** gives the same as a table.
- **End the app** with **Disconnect** under Connections. Its key and all its processes stop. **New key** replaces the key and ends the processes that used the old one. Approvals for every process stay, so a process with the new key reads at once. If the old key leaked, also choose **Stop** on those that you do not want.

Choose **Turn on alerts** to hear of a new request while you look at another tab. The browser must be open. There is no alert by mail or chat yet, so for an app that works at night, approve its reads for every process first.

To show calls that do not go through the dashboard, connect a source of the type **Agent telemetry** and send OpenTelemetry traces with the settings that it shows. These are reports only. They stop nothing.

## Look after it

| Task | How |
| --- | --- |
| Add an owner | `docker compose run --rm dashboard node owner-key.mjs grace`, then `docker compose restart dashboard`. Owners of one workspace share its connections and approvals. A last word, such as `node owner-key.mjs grace billing`, puts the owner in a workspace of its own. |
| Remove an owner, or replace a key | Remove the entry from `owners.json` in the volume `data`, restart, and add the owner again for a new key. |
| Update | `git pull`, then the same `up -d --build` command as before. |
| Back up | Copy the volume `data`. It holds the key hashes, the connections **with the access tokens of your tools in plain text**, the arguments of the reads that you approved for every process, and the history of each workspace. Protect it like a password. A restored copy also brings back approvals for every process that you stopped after you made it, so check the list **Approved for every process** after you restore. |
| Find out what happened | **Activity** lists approvals, calls, ends and changes of the connections, with the owner who made each decision. Search it, or export it as CSV. It keeps about the latest 100,000 entries of each workspace, also of apps and tools that you disconnected. |
| Delete the history | Stop the dashboard and delete the rows of the table `history` in `feeds.sqlite` in the volume `data`. |
| Check that it runs | `docker compose ps`, or `GET /healthz`. |

**A restart ends all access and signs the owners out.** Connections, app keys and the history stay. An app connects again with its key, and you approve its reads again, except those that you approved for every process.

## Settings

Compose sets these. You need them only to run the server without Docker (`npm ci && npm run build && npm start` in `dashboard/`, with Node 26 and Python 3.12 or later).

| Variable | Meaning |
| --- | --- |
| `EA_PUBLIC_URL` | The one address of the dashboard. It must be `https://`, or `http://localhost` with a port. It turns on everything on this page: sign-in is required, the demo pages and the features that use the files, models and cluster of a developer's machine are off, and the cookie is sent over HTTPS only. |
| `EA_OWNER_KEYS` | The file with the owners. The server does not start without an owner. |
| `EA_DATA_DIR` | The folder for connections and events. |
| `EA_LISTEN`, `PORT` | Where the server listens. `127.0.0.1` and `3100` without a setting. |
| `EPHEMERAL_ENGINE` | `rust` in the container. Without a setting it is `python`, which cannot pass access on. Outside the container, `rust` needs `pip install --no-deps ./rust/python` and a Rust compiler. The server does not start with `rust` if the engine is missing. |
| `EA_PRIVATE_HOSTS` | Private tools that owners may connect, as `host` or `host:port`. |

## What this does not do

- **One server.** Approvals live in the memory of one process. Do not run two copies on one volume.
- **It trusts its server.** Whoever controls the server or the volume controls the dashboard.
- **A key is a secret, not a proof of who uses it.** Whoever has the key of an app can connect as that app and ask. The dashboard says *Session only* for this reason.
- **No single sign-on, and no limit on sign-in attempts.** Owner keys are 256-bit random values, so guessing them does not work. Put the dashboard behind your VPN if only your team should reach the page.
- **No Kubernetes, AWS or local model sources.** These use the credentials of a developer's machine, so only a [local dashboard](../dashboard/README.md) offers them.
- This is version `0.1.0`. Nobody has reviewed it from outside. See [SECURITY.md](../SECURITY.md).
