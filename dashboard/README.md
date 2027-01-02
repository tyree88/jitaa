# JITAA dashboard

A local application owns the agent lifecycle. The [Python authorization core](../src/jitaa/authorization.py) decides which reads are allowed. The business examples use synthetic inventory. Workloads and project research use the local cluster.

## Start here

Use Node 26 and Python 3.12 in a virtual environment. From this directory run

```sh
python3 -m pip install kubernetes==29.0.0
npm ci
npm run build
npm start
```

| Goal | Start here | What to verify |
| --- | --- | --- |
| See access approved and ended without your own agent | [Access](http://127.0.0.1:3100/operations?view=access) | Choose **Add sample agent** twice, allow the field `status` in each request, then choose **Cut** on one read. The first agent is blocked and the second still reads. |
| Connect an existing source | [Connections](http://127.0.0.1:3100/operations?view=connections) | Review a trusted MCP entry or choose a Kubernetes namespace and kind. Confirm that the source syncs or starts watching. |
| Supervise an agent | [Live graph](http://127.0.0.1:3100/operations?view=live-graph) | Choose **Connect agent**. Use the [Python client](../sdk/python/README.md) or a [local model](#local-model-selection). Inspect a pending scope, approve it, then revoke while the execution is active. Follow the call to distinguish invocation from release. |
| Diagnose a workload and verify a change | [Investigations](http://127.0.0.1:3100/operations) | Set up the [dedicated lab](#local-kubernetes-setup) and [repair exercise](#review-a-repair). Review the exact probe change and the rollout evidence. |
| Try the authorization flow without external services | [Guided Playground](http://127.0.0.1:3100/playground) | Revoke one worker and confirm the other can still read synthetic inventory. |

These steps run a local dashboard for one developer. Keep it on loopback and use trusted local settings. To run it on a server for a team, follow [Run the dashboard for your team](../docs/deploy.md). The gateway mediates calls routed through it. Other clients need instrumentation to report activity. Only the dedicated lab supports repairs. For a cluster-free check of the connection and approval flow, run `node --test test/machine.test.mjs test/gateway.test.mjs` with temporary MCP providers.

## Investigations

The [home page](http://127.0.0.1:3100/) opens [Investigations](http://127.0.0.1:3100/operations). This dashboard uses the local Kubernetes API, the working tree and the owner event stream. It has a separate session and API from the [guided Playground](http://127.0.0.1:3100/playground). A synthetic run cannot populate the dashboard.

Start with a question or select an inventory row and choose **Use in question**. The host resolves that UID from your discovery snapshot and limits triage to the same object. A replacement requires a new selection. Related pods still require verified ownership and separate approvals. During the investigation, the agent controls stay in reach while you review evidence.

- **Access map** connects each worker to its requested permission and exact target set. Select a worker, permission or resource to filter the same event stream. A pending edge gives no authority. A closed edge can still show earlier releases.
- **Requests** shows the review queue and prior requests. **Workers** shows the actual pod identity, image and tool counts. **Assignments** lists issued grants and deadlines. **Resources** shows cluster inventory before launch and the discovery trail during a run. The navigation stays fixed across these views. Search, worker, request and resource filters combine without changing permissions. Use ⌘ K or Ctrl K for search. On a phone, open Menu.
- **Replay** on a closed investigation reconstructs the graph and evidence at each event. Returning to Latest restores the final state. Historical prompts cannot issue commands.
- **Resource trail** groups pods under the workloads identified by the host. Select a row to see its UID, access history and filtered activity. **Show all** includes identities that were only discovered.
- **Access requested** shows the exact targets and fields. Click **Needs approval** beside an agent to return to its request. Changing the activity filter never changes the scope of a decision.
- **Decisions** shows each model choice. Expand a row to see its stated purpose, available actions, prior observations and links to the affected resources. Model interpretations can be wrong. Compare them with the verified measurements.
- **Activity** streams newest events first. Expand an event to inspect the recorded call or data. **Access history** keeps consecutive scopes separate, including requests from the same agent on the same pod.

This workspace shows one current investigation per browser session. Reloading reconstructs it from the owner stream. Export JSON before starting another run if you want to keep the previous record. The inventory and ownership links reflect discovery at the time of the task. Use **Monitor changes** for live status updates on a selected workload.

## Connections

[Connections](http://127.0.0.1:3100/operations?view=connections) shows where each inventory snapshot came from. Use the [local cluster setup](#local-kubernetes-setup) first. The host resolves its [A2A card](http://127.0.0.1:3100/.well-known/agent-card.json), sends a loopback JSON-RPC `SendMessage` with a single-use host ticket and starts a [stdio MCP server](server/inventory-mcp.mjs). The agent lists tools and calls only `list_workloads`. The host queries Kubernetes partial metadata in `kind-ea-824c` and returns names, kinds, namespaces and UIDs. Inspect sync evidence for the message and reply IDs and timings.

While the inventory is visible it refreshes every 15 seconds. The last 12 samples in this tab show changes by UID, including replacements. Short-lived objects can fall between samples. A failed sync marks the prior snapshot stale. Starting an investigation runs fresh discovery. The supervisor handles approvals and pod execution separately and streams events to the owner. Listing a tool or a workload gives no permission to use it.

### Connect a source from the dashboard

**On this machine** scans the dashboard host. Use **Rescan** after editing settings. Kubernetes contexts come from the lab and the host kubeconfig. Choose **Review context** or **Add watch** to select a namespace and kind. MCP entries come from [fixed user-level locations](server/machine.py) for Codex, Claude Code, Claude Desktop, Cursor, VS Code, Gemini CLI and Windsurf. The parser requires Python 3.11+ and plain JSON or TOML. The list counts entries per app, including duplicate names and disabled entries. It skips project-specific configuration. A scan starts no MCP command, contacts no endpoint and runs no Kubernetes authentication plugin.

Choose **Review** on a trusted MCP entry. Verify the full command and settings in the original app before confirming. **Start and connect** runs a separate process as your OS user, with the configured arguments, environment and working directory (home by default). Package runners may fetch and execute code. No sandbox is provided. For Streamable HTTP, the normal endpoint restrictions below apply. The dashboard cannot reuse other apps’ sign-in sessions, custom headers or variable substitution. A compatible configuration still needs a working command or reachable server.

The host checks the reviewed settings again, lists tools immediately and refreshes the listing every minute. The first execution to use a machine connection keeps its MCP session. Another execution needs a separate connection, even after the first execution ends. Reusing the session is refused before the provider receives a call. For concurrent work, connect two independently configured entries. To replace a session, disconnect and review the connection again. **Disconnect** closes it and ends those reads. A host restart leaves imported entries paused until you review them again. The browser and saved connection receive the app, display label or address and opaque identifiers. Command arguments, configured environment values and endpoint paths stay out of the review and saved settings. Treat server names and returned tool metadata as visible to the workspace. A synced listing gives no permission to call a tool. See [machine checks](test/machine.test.mjs) and the [browser flow](test/machine.spec.mjs).

Choose **Connect source**, select a type, give it a unique name and connect. **Live graph** combines those connections with the current investigation and local sync history. The current task's host stream stays separate from external telemetry. Search a UID or trace ID, select an event for its evidence, or follow a trace across services. Select a connection to see its observations and the gateway calls routed through it. Pausing the view keeps the collectors running.

| Source | Configure in the form | What reaches the graph |
| --- | --- | --- |
| Kubernetes | Host context, namespace and resource kind | [Partial metadata](server/observe.py) from a LIST, then ADDED, MODIFIED and DELETED watch events starting at the returned resource version |
| Agent or managed platform | Name, then configure the exporter shown once | Completed spans sent by the instrumented process or local collector |
| A2A | Full public v1 agent card URL | Advertised skills and directory changes |
| MCP | Streamable HTTP endpoint URL | Tool listings and changes to read-only hints |
| AWS AgentCore | Host profile name and region | Runtime ID, name and status from ListAgentRuntimes. API charges may apply. |

The Kubernetes menu reads the lab and trusted contexts from the host's KUBECONFIG or ~/.kube/config. Use a verified HTTPS API with list and watch RBAC for the chosen resource in that namespace. A configured authentication plugin may execute on this host. No kubeconfig upload or arbitrary path is accepted. Add a connection per namespace and kind. A collection over 500 objects fails closed. Watch failures mark earlier data stale and retry with a fresh list after 60 seconds. The relist cannot recover every change during an interruption. Object events alone cannot identify the caller. A connection grants no status access. Live graph agents can request a separate guarded status read on a watched identity. Kubernetes must allow that read. The repair supervisor remains lab-only.

The other pull connectors refresh every minute. Use a public HTTPS endpoint or 127.0.0.1, without embedded credentials, queries, fragments or redirects. For a private endpoint, set `EA_PRIVATE_HOSTS` on the host to its `host:port`, with commas between several. An MCP server can have an access token: the host stores it in the database file, sends it to that endpoint only and returns it in no view, event or export. Configure only URLs safe to store locally. A2A cards, tools and runtime listings describe availability. The gateway records calls it mediates. For other calls, select **Trace key** on that connection and instrument the caller or server.

Each connection has one label for what you can see there and what you can stop there. Only its type decides the label. A connected agent has a second word that only the host sets, see [Who is behind an execution](#who-is-behind-an-execution).

| Label | Connections | What you can stop |
| --- | --- | --- |
| Mediated · Supervised, or Mediated · Session only | A connected agent | Its reads through the gateway, one at a time or all together |
| Mediated · App key | An app with a lasting key | The key, with every open run of the app |
| Mediated reads | Kubernetes, MCP server | A supported read that an agent sends through the gateway |
| Directory only | A2A card, AWS AgentCore | Nothing. A listed skill or runtime is available, not used. |
| Reported only | Agent telemetry, managed platform | Nothing. An exporter reported the activity. |

**End** names the route that it stops. A direct call with the agent's own access is not affected. A connection that can receive traces and has none says **No reports received, activity unknown**, because no report is not the same as no activity. A stale or failed listing says so beside the label. The AWS AgentCore listing is proved with a fixture only: a unit test reads two pages from a stub client, and no real AWS account has tested it.

### Send real activity

The dashboard provides a per-source write-only key and exporter settings. The [receiver](server/telemetry.mjs) accepts OTLP/HTTP POSTs on http://127.0.0.1:3100/ops/v1/traces with a Bearer authorization header, Protobuf or JSON and optional gzip. Batches are limited to 1,024 spans and 2 MiB before and after decompression. Configure a local OpenTelemetry SDK or collector. For remote agents, route data through a trusted collector that can reach this loopback listener. A [deployed dashboard](../docs/deploy.md) receives them on its public HTTPS address. Issuing a replacement key invalidates the old one.

Filter secrets before export. The receiver projects identifiers, timing, span status and selected service, agent, tool, RPC, model, pod and target attributes. It drops raw span names, prompts, arguments, replies, headers and status messages. Use service.name, gen_ai.agent.name, gen_ai.operation.name and gen_ai.tool.name for the clearest paths. Propagate trace context across services. Exporter reports can be incomplete, delayed or inaccurate. They cannot grant authority, prove a delivery or change what the gateway recorded, also when they use the names of a gateway call. The dashboard does not infer uninstrumented calls or stream an unfinished span.

The [local host](server/feeds.mjs) stores connector settings, hashed keys and the latest 300 connector observations per browser workspace in the ignored .scratch/operations/feeds.sqlite file on port 3100. Within that window a source, trace ID and span ID identify a retry. Server-sent events send a current snapshot on reconnect, followed by updates. The host numbers every row once and does not use a number again while it runs, so a row that arrives twice counts once and a late one takes its place. It counts the rows that each source lost to the limit, also across a restart, and the live graph shows them as a **Gap**. Host reports and the last 12 local sync samples have separate lifetimes. This is a trusted single-machine workspace with an HTTP-only browser cookie, not enterprise identity or tenant isolation. **Disconnect** stops collection, revokes its key and removes the source's saved observations. The [history](#the-history) stays. Disconnect before clearing browser data. The host may continue collecting after the tab closes.

See [feed checks](test/feeds.test.mjs) for isolation, retention, restart and key rotation. [Browser checks](test/workloads.spec.mjs) exercise Kubernetes watch changes and incoming traces. [Protocol checks](test/sources.test.mjs) use local MCP and A2A endpoints and an offline AWS client.

### Optional host directories

Set these variables on the dashboard host before starting it. Restart after changes, then sync each configured source manually under Connections. Keep credentials out of browser inputs.

| Source | Host setting | Returned inventory |
| --- | --- | --- |
| A2A v1 | `EA_A2A_CARD_URL` | Public card and advertised skill IDs and names |
| MCP | `EA_MCP_URL` | Streamable HTTP tool names and read-only hints |
| Amazon Bedrock AgentCore | `EA_AGENTCORE_REGION` and `EA_AGENTCORE_PROFILE` | Runtime IDs, names and state via `ListAgentRuntimes` using a named AWS profile |

Use trusted, unauthenticated endpoints for A2A and MCP. Use HTTPS or HTTP on 127.0.0.1, without embedded credentials, queries, fragments or redirects. These [connectors](server/sources.mjs) do not send tasks, invoke external tools, read remote execution traces or revoke remote access. AWS paging has [offline test coverage](test/sources.test.mjs). The [browser tests](test/workloads.spec.mjs) compare local discovery to Kubernetes. These optional host settings are independent of the connections saved from the form.

## MCP enforcement gateway

Open [Live graph](http://127.0.0.1:3100/operations?view=live-graph) and select **Connect agent**. **Connect source** is for discovery and telemetry. A trace key cannot call the gateway or approve a request.

### Run the local agent

**Bring my own agent** is the default. Your application supplies the task and model. For a dashboard task, choose **Run locally**, enter a name and task, select a model and press **Start agent**. In both modes the owner chooses under **What this agent can find** the connections that the agent may discover, and nothing is chosen at first. Neither requires a Deployment at registration. A session can discover identities before requesting protected reads.

The [local agent](server/gateway_agent.py) interprets the task and uses the [Python SDK](../sdk/python/README.md) to select MCP reads from synced tool names and discover workloads from the feeds that the owner chose for it. It can request both in one task. It supports one Kubernetes kind per task, including StatefulSet and DaemonSet readiness and Job completions. It matches literal names and namespaces against the returned identities and stops on an empty result or more than 12 matches. Review each proposed target. A model can misunderstand scope. For “Why is my deployment unhealthy?” the agent requests replica counts for matching Deployments and asks for readiness probe and declared TCP ports only where released counts show a shortfall. A port difference is a clue, not proof of cause. For a monitoring task it requests a separate metadata watch on an unready Deployment. A ready Deployment requires no watch. Pod tasks can request container readiness or cumulative restart counts. Use **Investigations** for deeper diagnosis and repair.

### Local model selection

The local agent, investigations and project research share the [host catalog](server/local_models.py). It lists readable files configured for the [planner](#local-investigation-model) and [research](#live-qwen) as well as additional operator-approved models. To register other weights, create the ignored file `.scratch/operations/models.json` at the repository root or set `EA_GATEWAY_MODELS` to a manifest path on the host. Use a JSON array with one object per model. Each object requires a unique `name`, an absolute `path` ending in `.gguf` and a verified lowercase `sha256` digest. Only register trusted weights that work with the local llama-server chat template and the selected task. Monitoring and investigations need constrained JSON responses. A catalog entry alone cannot establish model quality or compatibility.

Reopen the agent dialog or reload the question form after editing the manifest. Each launch resolves the selected digest on the host and verifies the file before inference. Missing or changed weights fail the run. The gateway agent loads the model before its first access request. The graph records the configured model and digest on local gateway events. External agents require no local weights. Each new gateway execution still needs its own access approval.

### Bring your own agent

The [first steps](../README.md#connect-your-own-agent-and-mcp-tool) are in the main README.

#### What your tool and agent need

- **The tool is read-only.** Your MCP server must mark it with `readOnlyHint`.
- **The tool returns `structuredContent`.** Only its top-level text, number and true/false fields can reach the agent. A tool that answers with plain text only is refused, and the agent sees a `PermissionError`.
- **You enter the inputs of the tool** in the approval form, within 45 seconds. The agent cannot choose them.
- **The server offers HTTP**, on `127.0.0.1` or public HTTPS. If it needs an access token, enter the token in the form. Leave the box under the token empty: it refuses agents that connect with a key, as yours does.
- **A stdio server works** if an app such as Claude Code or Cursor already has it in its user settings. Under *Connections*, review it in *On this machine*. Such a connection serves one agent only, so add one for each agent.
- **Set the key for the agent process only.** A one-time key opens one session and must be used within 5 minutes. After a client reconnects, a one-time key must be replaced. Choose *Lasting key* for an app that connects again and again.
- **To use an MCP client instead of the Python one**, add a Streamable HTTP server with the URL from `EA_MCP_GATEWAY` and the header `Authorization: Bearer <EA_MCP_KEY>`. The client must wait at least 45 seconds for an answer.
- **Remove the direct connection** to the tool from the agent. JITAA controls only the calls that go through it.

#### How a session works

Select **Bring my own agent**. Connect an existing Streamable HTTP MCP client to the displayed loopback URL with the displayed key as a Bearer credential, or follow the [Python installation and usage guide](../sdk/python/README.md). Use one client session per execution. A **one-time key** must be used within five minutes. A **lasting key** belongs to an app and opens a new execution, called a run, for each connection, up to 8 at once. It gives no read: the owner approves each run like any other execution. **Disconnect** on the app ends its key and all its runs, and **New key** replaces the key and ends them. The last run that ended stays in the list, and the app keeps the events of the earlier ones. Each new protected scope waits up to 45 seconds for an owner decision. A denial refuses that one read for the rest of the session, without another prompt, and the other approved reads continue. A request that nobody decides in time ends in the same way. Set the client timeout above that interval. Use **End assignment** beside an approved read to end that read alone. The agent keeps its session and its other reads. The dashboard's local agent stops its task when a read is refused. Use **End execution** to end the whole execution. A fresh execution with a one-time key needs its own name and registration. Remove previous connections only when their local event history is no longer needed.

For Kubernetes, the gateway uses the current workspace’s namespace and kind watches and the existing dashboard inventory sync. Discovery waits for an in-progress initial sync. It does not query another cluster or enumerate host contexts. A watch must have reported within 15 seconds, and local inventory must have synced within 45 seconds. Keep the live graph visible for that local sync. Agent discovery returns identities with a source ID and cluster name. Overlapping watches each return a route. The local agent applies the named connection filter first, then reads each context and UID once. An ambiguous UID requires an explicit source ID. The host pins source, context, namespace, kind, name, UID and tool. For Jobs with no fixed completion target the gateway reports the successful count and a null desired count. After approval, the existing adapter checks metadata against the chosen context before a live read and verifies the returned identity. A trusted host is assumed. A change to the kubeconfig files, also one that leaves the context alone, stops the reads that were approved before it. Those reads need a new execution, also when the files change back. The gateway compares the files when an agent asks for something, so an edit that is undone before that has no effect. Each host watch lists again about a minute after the gateway saw the change. A change in the moment between the last check and the provider's start can still send the metadata check to the new server. Its answer is never released. A missing context, stale feed or missing RBAC can prevent release. The gateway never grants Kubernetes permissions.

For MCP, `tools/list` offers tools with a read-only hint from the synced servers that the owner chose for this execution. Each has a connection-specific name, the upstream tool title and the connection label. The owner verifies read-only behavior and supplies fixed non-sensitive scalar arguments and permitted top-level scalar output fields when the agent requests the tool. Advertised fields are hints. An external client can also opt into a fixed tool on one server at registration. This fixes the arguments and projection in the stored local connection settings. The gateway does not forward agent-supplied upstream arguments, credentials, arbitrary response text, nested objects or provider error details. Only use trusted read providers. A synced tool description cannot attest a remote endpoint. The gateway checks the last synced tool digest before dispatch and release. Changes between syncs may go undetected. Raw remote results stay out of the graph.

A session supports up to 10 Kubernetes discovery calls and 24 distinct grants. The local planner considers up to 12 matching workloads and 12 MCP reads. Each approval applies to one tool and source, including the exact workload UID where applicable. Each approval has its own 20 calls and its own five minutes, and the session lasts as long as the last one. When the owner ends the assignment with the latest deadline, the session gets the deadline of the last one that is left. When none is left, the session keeps the time it has, and the agent can ask for another read. The card shows each request and each approval with its tool, target, input, fields, recipient, limit, deadline and references. The external client states no purpose, so the card shows none for it. **End execution** ends pending requests, active grants and discovery together. Disconnecting a source ends the pending and approved reads on that source, in every execution of the owner. The executions keep their sessions and their reads on other sources. Optional host directories, traces, A2A cards and AWS listings are not gateway routes.

### What an agent can find

Three listings are separate. The owner's scan of this machine reads saved settings and starts nothing. An approved connection syncs names and gives no agent a read. An agent finds only what the owner chose for its execution.

The registration holds the IDs of the chosen connections: `route.discover` in the request, with `lab` for the local cluster. Without the list the agent finds nothing. One view of the inventory, limited to that list, serves the tool list, the workload discovery, the choice of a route, the check before each call and release, and the grants that another agent passes on. So a connection that is hidden from an agent answers it like one that does not exist, and so does a listing that is too old. The agent never learns how many connections it cannot see.

The list cannot change while the execution is open. A connection that is added later is not in it, also when it has the name and address of an earlier one. Register a new execution for it. The [discovery tests](test/discovery.test.mjs) compare what two agents see of one inventory. The replies are the same. Their timing is not measured.

### Who is behind an execution

The cards, **Live graph**, **My connections** and the export say what the host knows about the sender.

| Word | Source | What the host knows |
| --- | --- | --- |
| Supervised | An agent of **Run locally** | The host started this process and gave it one end of a private channel. The channel is the execution, and it has no key. |
| Session only | An agent of **Bring my own agent** | Somebody sent the key, and then the session ID. The host does not know which process that is, or whether it is still the same one. |
| Reported only | Agent telemetry, managed platform | An exporter sent a report. It can read nothing here. |

A name, a trace, a header, `_meta` or a claimed ID changes none of these, and nobody can open a supervised execution over HTTP. After a restart of the host the agent row says only **Mediated**, because the new host started nothing.

A supervised execution ends when its process ends, when the channel ends, or when it sends more than 32 KiB without a newline or leaves more than 16 MiB of replies unread. Its reads end with it, also one that is still at the provider. A new process is a new execution with a new channel, and it asks again. A new key also makes a new execution. No key and no session adds a read or time to an earlier approval.

**Only a supervised execution can read here** is a choice for each Kubernetes or MCP connection when you add it or connect it again. It is off by default. The gateway then refuses a session-only agent before it asks you and before it calls the provider, and an agent cannot pass such a read on to one. The gateway checks this with the connection itself, at the request, at the approval, before the call and before the release. So it also holds for an approval that is older than the choice.

Limits:

- This assumes that the inherited channel is enough proof on one machine. Workers on other machines need another proof, such as [SPIRE](../lab/README.md).
- It proves which process the host started. It does not prove which program or model runs in it, and it does not stop code in that process from handing the channel to another one. A forked child shares the channel. The SDK keeps it from a program that the worker starts with `exec`.
- The host trusts its own user account. Another process of the same user can debug the worker or change its files.
- The choice belongs to one connection. Another connection to the same server or namespace without it is another route. The inventory of the lab cluster has no such choice.
- A session-only agent still sees the tools and workloads of such a connection. Only the read is refused.

### Owner sign-in

By default Operations runs in **local evaluation mode** using an HTTP-only loopback cookie without verifying who the owner is, and shows that limit in the sidebar. To require verified owner principals, set `EA_OWNER_KEYS` to a JSON file listing each principal's salted key hash (never plaintext keys) and permitted workspaces:

```json
{
  "owners": [
    { "principal": "alice", "keyHash": "scrypt$<32-hex-salt>$<64-hex-hash>", "workspaces": ["ws-a"] }
  ]
}
```

List each principal once, with all of its workspaces. An old entry can stay with `"active": false`. A file with two active entries for one principal is refused as a whole, and nobody can sign in until it is corrected.

`EA_OWNER_KEYS=<file> node owner-key.mjs alice ws-a` adds an owner with a new random key and prints the key once. Generate a hash of a key of your own with `hashOwnerKey` in [`server/principals.mjs`](server/principals.mjs). When `EA_OWNER_KEYS` (or a configured principal verifier) is set:

- Owners sign in with their key; the host binds the operator session to that principal and permitted workspace and rechecks live authorization on every command and stream.
- Wrong principals, worker gateway keys (`EA_MCP_KEY`), and OTLP exporter bearer tokens cannot inspect private run details, connect local commands, or approve, deny, or revoke grants.
- A missing/unavailable verifier or an expired operator session blocks new decisions (`503` / `401`) without revoking existing grants or claiming they were revoked.
- Any authorized replacement owner for the same workspace can inspect current state and stop permitted grants, while late clicks from a prior session (or omitting the exact `request` ID) cannot authorize a different request.

### Enforcement and evidence

The [MCP server](server/gateway.mjs) binds the first client session to an owner-created execution. Each approval creates one [core assignment](server/gateway_authority.py) for one route with 20 reads and a maximum five-minute lifetime. The executions of one owner that are open together are one investigation, and one private process holds all of their assignments on the selected engine. It starts at the first approval and ends with the last execution. When it is lost, every execution of that investigation ends. The process keeps the handles and uses a monotonic clock. The gateway gets only the public reference of an assignment. An approval that arrives twice returns the first assignment with its first limit and deadline, also after that deadline has passed. The engine refuses an approval of the same request with another input or other fields. **End assignment** closes one assignment in the engine. From the moment the command arrives, the gateway starts no call and releases no result under that assignment. It gives up each request of that assignment that is still at the provider: the worker is refused at once, the place among the four calls in flight is free again, and the provider gets an MCP cancellation. The provider can ignore it and finish the read. Its late answer goes to nobody and the call is not repeated. Other requests on the same connection go on. A result that was released before the command stays released, and the reply, the card and the events say nothing else. The answer names the state that the engine holds: `cancelled`, or `expired` or `completed` if it had ended before. A repeat gets the same answer, and the approval of that request can no longer be repeated. Until the engine confirms, the card shows the grant as **End not confirmed**. When the engine refuses the command or does not answer, the reply is 503 with `unconfirmed`. The owner can send the command again and then gets the state that the engine holds. An engine that does not answer within five seconds is lost, and then every execution of that investigation ends as **Unavailable**. The event **End unconfirmed** stays, and a repeat stays `unconfirmed`, because no engine is left to ask. When only the reply to the browser is lost, the card says **Decision unconfirmed** and the event stream brings the outcome. An ended read is refused without another prompt for the rest of the execution. To allow it again, the owner registers a new execution and approves its request, which creates a new assignment. One investigation has at most 256 executions, because an engine fixes its workers when it starts. After that, a new one can start once all of them have ended. The owner has four controls, and each one ends only what it names: **Deny request** one waiting request, **End assignment** one approved read, **Disconnect** all reads on one source, and **End execution** one agent with all its waiting and approved reads. To deny a request and end the agent, use **End execution** on the same card. Before a disconnect, the dialog lists the agents and the reads that it would end now. A disconnect ends each of those reads as **End assignment** does. It also closes the connection of the source, but not the one that all Kubernetes watches of an execution share. A source is also lost when its listing or its watch fails. Its reads then end too, because a later listing can offer the same tools again, and the owner's old decision must not come back with it. A listing that is only out of date blocks calls and ends no approval. Neither does a listing in which the tool is changed or missing: if the same definition comes back, the approval works again until its deadline. An approval that the engine is still deciding when its source goes or its time is over is closed as soon as the engine answers. **Disconnect** and **End execution** reply 503 with `unconfirmed` when the engine did not confirm. A command that arrives while the execution is already ending waits for the same answer. After an unconfirmed disconnect the source is gone, its reads have stopped, and the card shows them as **End not confirmed** so that the owner can end them again. A source that is connected again under the same name gets a new ID, a new tool name and no approval. A request asks the owner once: after a denial, a timeout or an end, the same read gets no second prompt in that execution, and an execution has at most 24 distinct requests. A canonical route binds the provider, tool, arguments and response fields. Invocation and release decisions are independent, and cancellation does not queue behind the upstream call. Credentials and assignments are memory-only. A restart ends access. Browser events have the same bounded retention as other connections.

For Kubernetes checks, **Last read** shows the projected measurement and UTC release time from the gateway. The corresponding **Released** event retains the reading, connection, workload UID and call ID for both external and local agents. This is the last authorized sample. An inventory update or a watch alone does not refresh it. Results from external MCP providers stay out of the graph.

Choose an agent (**Select** on its card) or a connection. **Live graph**, **Access map**, **Requests**, **Assignments**, **Workers**, **Decisions** and **Replay** then show that one selection. The address holds its IDs and no name or task text, so it stays after a reload. One agent in the gateway is one execution. An agent that takes the name of an earlier one is not selected. Each card shows the current call, what the worker called and the rule that asks you. The gateway learns no reason from the agent. The cards of all agents stay on the page, so you can approve for one and end a read of another.

Choose a call under **Calls and decisions**, or select an event and use **Follow call**, to see its steps in the gateway, the engine and the provider. Requested means an attempt. Invoked records dispatch after authorization. Provider answered records that an answer arrived at the gateway, with OK or Error and nothing from the answer. A call without that row has no known answer: the gateway gave up the request, or the provider or its connection failed. Released records the gateway's release decision, not a receipt from the agent. Withheld indicates an admitted call lost its release. A provider can still finish a dispatched operation. Revocation cannot recall prior results. Blocked and Failed are separate outcomes. A paused graph and a replay send no approval. **Deny request**, **End assignment** and **End execution** stay there and act on the live state. When the item under the focus is over, a text takes its place, and no key reaches the next item.

The engine writes its own record of each decision. The private process sends every new record with its next reply, and the graph shows it with **Engine** as the evidence type: phase, decision, reason, assignment and the call that it is about, and never a handle. An approval or an end has an ID that only the engine knows, shown as `engineRequest`. The time is when the gateway got the record, because the engine has its own clock. The gateway shows no record that the engine did not write. When a reply is lost, its records are lost too. These records are a separate history in the memory of the host, up to 1,200 for all executions of one browser workspace, so no other event can push them out of the graph. Above that, the execution with the longest history loses its oldest one and shows the gap. A host restart removes the history, and the graph then says so.

**Assignments** lists each assignment of these records with the state that the engine confirmed last and the live state at the gateway. They differ while an end is not confirmed, after the engine is lost and when the stream is disconnected, where the live state is `unknown`. An assignment past its own deadline is `Not allowed`, also while its execution goes on. The page reads that from the clock, because no event comes. `No calls left` means that the engine recorded a use for each call of the grant, so it refuses the next one. When the engine's record of a grant is no longer in the history, its live state is `unknown`, because its calls cannot be counted. The cards of the agents and the disconnect dialog show the same state.

**Tasks and delegation** need the Rust engine (`EPHEMERAL_ENGINE=rust`). [The container](../docs/deploy.md) has it. Each execution is then one task of the owner in the private process, from its first approval. Its approvals name that task, and **End execution** ends it in the engine, so an approval that arrives later is refused. The Python engine has no tasks and no delegation, and the page says so.

With **Let … pass on** below an approved read, the owner lets that agent ask for grants of this read for other open executions of the same owner, with a number of grants, a number of calls and a time. The agent then has one more tool, `delegate_read`, which takes `allowance`, `worker` (an execution ID), `reads` and `seconds`. The gateway refuses a call without a recipient of that allowance or with anything but positive whole numbers, because all agents of the owner share the engine's process. The engine decides the rest. The gateway gives the new grant to the execution that the engine named, which then reads without a prompt. A machine connection serves only the first execution that uses it, so a delegated read there is refused if another execution came first. The task of the first agent owns that grant.

- A read has one allowance, also after its end. An allowance gives one grant to each recipient.
- The number of calls is one budget for all grants under the allowance.
- A read that came by delegation cannot be passed on.
- When the recipient is over, or has asked for the same read itself, the grant ends at once. It still counts as one of the grants.
- The engine compares the worker with the execution that the gateway names. It does not prove the process behind it. The gateway knows that only for a [supervised execution](#who-is-behind-an-execution).

The page says before each control what it ends. **End assignment** ends one grant. **End allowance** ends the allowance and every grant under it, also during a provider call, and leaves the agent its own read. **End execution** ends the task: its reads, its allowances and the grants under them. The confirmation of **Disconnect** lists the same items, also the reads of other agents that end with it. The end of the agent's own read does not end the allowance. No other task is affected. A call that the provider already got shows as **Withheld**, and the end does not undo what it did.

A followed call shows its agent, task, allowance, grant, who asked and the authority now. **Assignments** groups the rows by task and puts each grant below its allowance. The task, the allowance and who asked come only from the engine's records, never from a trace or from equal names. What no record says is **Not known**, for example after a host restart. When the stream is disconnected, the page says since when the authority is not known and calls no access allowed.

**Export JSON** saves the record of the current view: the rows that the search and the filters leave, or those of the paused graph. For each gateway call in them it lists every phase that somebody recorded, also those that a filter hides, and leaves out the others. A call whose first row is gone has `incomplete`, and one without a final row has the outcome `unknown`. The gateway does not see whether an agent received a result, so a released call has the receipt `unknown`. It publishes nothing, so the record has no publication. The export also holds the sources with their gaps and the assignments.

The stream and the export leave out the task text, credentials, handles, tool arguments, the values of approved or configured inputs, provider errors and output fields without approval. Names of inputs and fields stay. A tool name that no source offers is shown as `Unrecognized tool`. **Show task and input values** on the card reads the two kinds of value that the owner entered, for this page only. The registration of a fixed tool keeps its inputs in the local host file.

This is a single-host prototype. For a session-only agent, possession of the key plus the MCP session identifies a connection and does not attest the process. For a supervised agent the host knows the process that it started, and [no more than that](#who-is-behind-an-execution). An agent with another provider route or credentials can bypass it. Run the agent without those routes for mandatory mediation. Do not expose the local listener as an enterprise identity service. The graph and its export are operational history. The copy of the engine's records in them is not a signed or durable audit.

### The history

**Activity** shows what the host itself recorded: requests for approval, decisions and the owner who made them, the outcome of each call, and connections that were added or removed. Reports of exporters are not in it, because the host cannot vouch for them. The search runs on the host over all kept entries. **Every step** adds the request and the dispatch of each call. **Export CSV** saves up to 10,000 entries of the current search. The chart under **Access** counts the outcomes of calls in the same history and marks the time that it has no entries for.

With more than 12 agents the board under **Access** has one row for each app. **Cut 8** ends that read for all 8 agents, each as an end of its own, and **Show** lists them. With 25 or more agents and connections the live updates go out together, at most 0.3 seconds late.

The history is the table `history` in the stored file, separate from the 300 rows of the live graph. It keeps about the latest 100,000 entries of each workspace, also after a restart and after **Disconnect**. It holds names, IDs and tool names, and no values of a tool. It is for reading only: nobody gets access from it, and it is not a signed audit.

### After a restart of the host

A restart ends all access, also after a crash. No approval or session comes back, and the new host does not repeat a call or a decision.

| Kept in the stored file, on port 3100 or in `EA_DATA_DIR` | Gone with the host |
| --- | --- |
| Connections. An endpoint is listed again, which calls no tool. An imported command stays **Paused** until you review it again. | Every execution, approval, allowance and waiting request, with the private process that decided them |
| The [history](#the-history). The latest 300 rows of your browser workspace and a count of the rows that were lost, shown as a **Gap** | The engine's records. The graph says that they are gone, and **Assignments** is empty. |
| Exporter keys, which can only send reports, and the lasting keys of apps, which can only connect and ask | One-time agent keys, MCP sessions and the channels of supervised agents. A worker is refused. It needs a new key, or you start it again. |

On another port nothing is stored. The kept rows are for reading only: no command acts on an execution that has ended, and only **Disconnect** removes its rows. Another browser workspace does not see them. An open page shows no access while the host is away. The new host does not know that page, so reload it.

Look at the last row of each call under **Calls and decisions** when you do not know what happened:

- **Released**, **Withheld**, **Blocked** or **Failed**: that is the outcome. It does not show whether the agent received a released result.
- **Invoked** or **Provider answered** without one of these: the provider may have got the call and finished it. The host cannot know. Check at the provider before you repeat it.
- **Approving** without **Approved**: the engine may have approved it, but that approval is gone and the call was not sent.

When only the answer to your decision is lost and the host still runs, send the decision again. An approval then returns the first assignment. A new host refuses it. To go on after a restart, connect the agent again and approve each read again.

### Facts about access

**Who can do what now, and the record of each fact** lists for the selected agent or connection, or for all, who can do what now, who gave it, until when, how many calls are left and what an end takes along. Code writes every line (`features/agents/authority.mjs`), and no model takes part. Each line names the engine records and gateway events that show it, or says that it is not known. The deadline, the tool and the target come from what the gateway holds now and are named so, because no engine record has them. What a call changed at the provider is always not known. A report of an exporter never counts as access.

For a selected agent the first line names the narrowest end that covers all that it holds, and what else ends with it. When two ends are as narrow, it says so and names none. It ends nothing itself.

`check` in the same file compares claims about access with the records. It refuses a claim without its record, with a wrong record, or whose facts have changed. Only the tests use it now: it is for an agent that answers questions about access. No such agent is included. In a trial, Qwen3-4B-Instruct-2507 (Q4_K_M) chose the right facts for 14 of 16 fixed questions. The two wrong answers used true facts that did not answer the question, and this check cannot find that ([#269](https://github.com/tyree88/ephemeral-agents/issues/269)).

### Gateway checks

Run from this directory. The first four commands use MCP servers on loopback, and `npm test` includes them. The second checks each approval as one assignment, and the end of one assignment before the engine admits a call, during the provider call and after the release, with a Python SDK process and a plain MCP client in both roles, on a clock that the test sets. It also applies each of the four controls while four reads are at two providers and a fifth waits for a decision, connects the source again, and prints for each control what it ended and what went on. For the end during a provider call it prints one trace of the engine's records, the provider's log, the owner's events and the receipts of both workers. It compares the export of a denied, a withheld and a released call with the engine's own records, the provider's log and those receipts, one of which is lost on the way, and looks for private marker values in the stream, a reload, the replies to the owner and the export. On Rust it also follows a delegated call of three worker processes from the task to the provider's log, and ends one grant, one allowance and one task alone, before and during a provider call, while an unrelated worker reads on. It calls one tool once through the gateway and once directly, and compares the provider's own count with the one mediated call and the one reported call. The exporters there are test processes that send OTLP over HTTP. Set `EPHEMERAL_ENGINE=rust` to check Rust. The third kills the host process before a call, during a held provider reply and after a decision whose answer the owner never got, and starts it again on the same stored file. It runs the host without the Next.js pages. [One browser check](test/restart.spec.mjs) kills the whole application. The fourth compares supervised and session-only workers: copied names, IDs, keys and sessions, a killed or replaced worker, a lost channel during a held provider reply, raw and endless frames, and each way to a connection that needs a supervised execution. A small worker replaces the program with the local model there. The process start, the channel, the SDK and the gateway are the real ones. The other two commands require the local unready checkout, the two pinned model files and kind. The last command also uses Chrome and kubectl to compare the checkout and CoreDNS Deployments to the Python result and graph before and after a page reload.

```sh
node --test test/gateway.test.mjs
node --test test/assignment.test.mjs
node --test test/restart.test.mjs
node --test test/verified.test.mjs
PLAY_GATEWAY=1 node --test test/gateway-live.test.mjs
npm run build && PLAY_GATEWAY=1 npm run browser:chrome -- gateway.spec.mjs
```

### Reference investigation

The [reference test](test/reference.test.mjs) records what the gateway does with two workers, as the control for later changes. It runs once for each of the two ways to end access. It needs no cluster, account or model, and no network beyond loopback. `npm test` includes it. To run it alone:

```sh
node --test test/reference.test.mjs
```

A worker is a separate process on the [Python SDK](../sdk/python/README.md). A gets approvals for `alpha` and `beta`, and B gets its own approval for `alpha`. The test acts as the owner through the dashboard's HTTP routes. The provider is a real MCP server in its own process that counts tool calls and directory listings separately. That server is a test instrument with made-up data, not an integration with any provider.

Each run prints one table with the execution alias, the route, the decision, the change in provider calls and what the worker received. It holds no key, execution ID or private value. No call reaches the provider before an approval, and each approved request adds exactly one. The first run ends A with the control behind **End execution**. A then loses both reads with no further provider call, and B still reads `alpha`. The second run ends only the `alpha` assignment of A, twice, with the control behind **End assignment**. A then loses `alpha` with no further provider call and still reads `beta`, and B still reads `alpha`. Every reply arrives on the MCP session that the worker opened first. A random private value in every provider answer must not reach a worker, the owner's events or a log.

The test does not cover the end of an execution during a provider call, which [the gateway test](test/gateway.test.mjs) checks, the end of an assignment during one, which [the assignment test](test/assignment.test.mjs) checks, or a worker that has another route to the provider.

The gateway cannot name the engine that decides. The test therefore starts its private authority process under a Python profiler, which copies each audit record as an engine writes it, and requires the selected engine to have written all of them. To check Rust, install the extension as in [Developer verification](#developer-verification) and set `EPHEMERAL_ENGINE=rust`.

A third test runs the same comparison with a test-only stale strategy: the gateway keeps an approval as it was when given, and the engine answers each later use with its first answer. The comparison must then fail at the count of provider calls after `alpha` ended. It covers the assignment case only. After an execution ends, calls still arrive and the gateway refuses them by its own state of the execution, which this test does not make stale. Product code has no switch for this strategy.

The one command for the offline comparison, after `npm ci` here and with `python3` on PATH, is `node --test test/reference.test.mjs`. The [operations acceptance report](../docs/operations-acceptance.md) lists its results by revision, what they show and what they leave open.

## Project research

Open [Project research](http://127.0.0.1:3100/operations?research). Enter a question and select a local model. Inspect each agent's file list, then choose **Approve & run**. **Code** and **Docs** start in parallel in two disposable local Kubernetes pods. Each has a separate in-memory authority and grant. There are no timed pauses. The task continues through a reload or a closed tab while the host and session remain alive.

The [host](server/research.py) checks the pod UID around startup and uses a dedicated exec stream for each [worker](server/research-worker.py). Discovery returns the capability allowed for that worker. The host separately issues a five-minute grant for one search per listed file and up to three context reads. The [scope](server/research-scope.json) covers selected working tree files, including uncommitted edits. It does not enumerate the cluster. A question cannot supply paths, commands, credentials or a new scope.

- **Access log** shows host observations. Open a file event to compare search arguments, bytes read, file digest and the lines actually sent. The host reads each file in full. A search returns up to two matching lines. Context reopens an unchanged match and returns up to seven lines. Lines are clipped at 240 characters. An empty delivery counts as a response.
- **Model request** shows the local instruction and input. Each pod uses the selected local model to expand search terms. It chooses matches by score and requests context, review and an answer. The host limits findings to the released lines, formatting Markdown and test names for readability. The local model selects supporting evidence. It can miss important context. Open each citation to check the original. The host checks permission to publish, with no independent check of relevance.
- **Revoke** ends one agent's future access when the authority confirms cancellation. A pending lookup or model call may still finish. The host discards a pending result if cancellation wins. Earlier deliveries remain visible. The timeline measures the overlap between grant intervals observed by the host. It does not measure CPU time.
- **Export JSON** includes the question, excerpts and model inputs from this private owner session. Treat the download as project data. This view is separate from the authorization core's audit records. Use a trusted local checkout and local machine only.

## Discover local workloads

Open [Investigations](http://127.0.0.1:3100/operations) after the [local cluster setup](#local-kubernetes-setup). Enter **Why is my deployment unhealthy?** and press **Investigate**. No selection or refresh is required. The question uses its own live inventory, independent of the manual filters.

1. **Triage** matches workload identity metadata. Review the exact names, namespaces, UIDs and fields before approving a single read per target. A readiness, availability or rollout shortfall makes a handoff eligible. If every controller meets its desired count, the task ends there.
2. **Pod diagnosis** follows controlling owner UIDs, including the intermediate ReplicaSet for a Deployment. It can ask for restart totals, status or warnings. A warnings-only question can skip replica and container status entirely. The host can see full status and event payloads. The pod gets only the [fixed projections](server/health.py). Warning messages, labels, logs and environment variables stay out of the worker transcript. A past warning may be unrelated to a current failure.
3. Expand the access log to review the actual calls. **Deny** ends a pending request. **Revoke** or **Stop task** stops future releases after cancellation wins at the host. Previous results remain visible. Each approval is tied to one stage, expires within two minutes and cannot unlock the next request. Worker lifetime caps the whole run at five minutes. A fast read may finish before you can press Revoke.

Try **Is the CoreDNS rollout stuck?**, **Are any pods restarting?** or **Why are pods restarting in kube-system?**. Counting restarts needs only cumulative regular-container totals. A question about their cause can lead to separate requests for the pods that restarted.

### Local investigation model

Install `llama-server` from llama.cpp and run these commands from the repository root. The 2.5 GB model stays in the ignored scratch directory. Set `EA_PLANNER_MODEL` to an absolute path to reuse an identical file elsewhere.

```sh
mkdir -p .scratch
curl -fLsS --retry 2 --connect-timeout 15 --max-time 500 https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/a06e946bb6b655725eafa393f4a9745d460374c9/Qwen3-4B-Instruct-2507-Q4_K_M.gguf -o .scratch/planner.gguf.part &&
echo "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597  .scratch/planner.gguf.part" | shasum -a 256 -c - && mv .scratch/planner.gguf.part .scratch/planner.gguf
```

The [local planner](server/planner.py) verifies the weights before starting a loopback server for one investigation. Missing weights, failed inference and repeated invalid actions stop the run. Manual checks remain available. There is no remote inference or scripted fallback.

The first model call sees only the question and extracts the goal, kind, name and namespace. The host resolves the selector against live metadata. Review every target because the model can misunderstand or omit a constraint. Subsequent turns receive a JSON workspace with short resource IDs, owner links, permitted actions, eligible targets and that agent’s released results. Each turn returns one action, target references and a public purpose. The [pod protocol](server/diagnostic.py) executes only host-validated proposals.

| Agent | Available actions | Limits |
| --- | --- | --- |
| Triage | Compare replicas or hand matching identities to pod diagnosis | After a replica read only controllers with a measured shortfall can advance. |
| Pod diagnosis | Count restarts, inspect container state or request warning categories | Only related pods. Each subsequent check stays within the previous set. |
| Both | Ask for clarification or conclude | A model conclusion is an interpretation of a snapshot. It cannot prove a rollout stalled over time. |

The supervisor accepts up to 12 targets per request and the first 50 matching warning events per UID. Each read requires owner approval for the named fields and targets. A handoff transfers identities and the goal. The trusted supervisor separately correlates approved evidence for repairs. The second agent receives the original question and resolves its own pod catalog. The host renders restart totals from measured counters. The time of a restart cannot be inferred from the count. Cancellation can leave inference running briefly, but the host discards late choices. The export contains the question, identity metadata, projected data and public model decisions. Keep it private.

### Review a repair

The local host can now patch one field on an existing Deployment in `default` or `ea-lab` in `kind-ea-824c`. This assumes a trusted local operator and trusted host. The browser session is scoped to a local profile. Do not expose the server to other users or point this lab at a shared cluster.

To exercise the path from this directory with a clean lab, create the [optional checkout fixture](test/checkout.yaml) once. It uses the same locally loaded Python image as the diagnostic pods. Creation refuses an existing name.

```sh
kubectl --kubeconfig ../../.scratch/operations/kubeconfig --context kind-ea-824c -n default create -f test/checkout.yaml
```

Ask **Why is the ea-checkout deployment unhealthy?**. Approve the individual diagnostic requests. The service listens on 8080 and its HTTP readiness probe checks 8081. The agent can request a patch when the following evidence agrees.

1. The approved replica read shows a shortfall. For eligible unready Deployments it can include the generation, container name, probe type and mismatched numeric ports.
2. Pod status shows an unready controlled pod. A separate warning read for that UID confirms a failed readiness probe.
3. The [host](server/repair.py) has exactly one matching controller, one container and a single declared TCP port. It supports HTTP and TCP readiness probes without a host override. It never accepts a model-supplied command, path or patch body. Unsupported cases stay diagnostic.

**Review repair** shows the exact before and after values, target, evidence, risk and scope. **Deny repair** ends the request without changing the Deployment. **Approve & verify** grants a single write and a separate bounded verification assignment. The host rechecks ownership, pod readiness and the Deployment template during staging. The JSON Patch tests the UID, generation, fresh resource version, container and old value before replacing the port. This initiates a rollout. A declared port is a candidate and the application may still fail.

The supervisor checks status up to 60 times within a 90-second grant. Verification requires the expected generation and port, all desired replicas updated, ready and available, and zero unavailable replicas. This tests Kubernetes rollout health only. Revocation before the commit decision blocks the patch. Stopping after dispatch can leave the change in place. Unknown outcomes and failed checks require review. There is no automatic retry or rollback.

To remove the disposable example after use, first confirm that the Deployment still belongs to this test.

```sh
kubectl --kubeconfig ../../.scratch/operations/kubeconfig --context kind-ea-824c -n default delete deployment ea-checkout
```

[Repair tests](test/repair_test.py) exercise the real authority with controlled provider responses, including cancellation before and after dispatch. The [live browser test](test/workloads.spec.mjs) creates a separate temporary checkout, checks the diff, rejects stale and read-only approvals, verifies the changed port and rollout with kubectl and then removes its own test workload.

### Manual checks

Try a Deployment such as `coredns`. Leave **Monitor changes** selected, choose the checks you want and press **Start task**. Each selected role runs in a separate disposable pod and requests its own access.

1. Open **Workloads discovered** in the access log. The console lists identities from Kubernetes partial metadata. Each worker sees the kind, namespace, name and UID of workloads of the selected kind in the selected namespace. Only the chosen UID has a requestable capability for that worker. Discovery never calls the status endpoint.
2. Approve **Readiness** and leave **Rollout** waiting. The first agent receives ready and desired counts. The other receives no status. **Deny** closes a pending request. Requests expire after two minutes.
3. Approve **Rollout** to see updated and desired counts alongside readiness. Each monitor reads once and then responds to Kubernetes metadata change notifications. An idle watch does not spend the read budget. When watch history expires, the host checks the UID and resource version using metadata before resuming. A changed version requires a new guarded read. Grants end after two minutes, 60 status reads or earlier revocation. **Check once** ends after a single observation.
4. Select **Revoke** for one agent. The host confirms revocation independently of a pending read. It can finish an admitted lookup, but withholds the result if revocation wins before release. An idle metadata watch can take a few seconds to unwind. **Stop task** withdraws the remaining requests and grants. Closing a tab leaves the task running. Refreshing the page restores the same session.
5. **New task** refreshes discovery. The catalog refreshes every 15 seconds while visible. **Refresh** reloads it on demand. Each UID keeps its own check selection and monitoring mode within the draft. A replacement with the same name needs a new request and approval.

| Workload | Agent A | Agent B |
| --- | --- | --- |
| Deployment, StatefulSet, DaemonSet | Ready and desired counts | Updated and desired counts |
| Pod | Ready and total regular containers | Sum of regular container restarts |
| Job | Successful pods and completion target if set | Failed pods |

These are deterministic checks. They need no model. The [cluster adapter](server/cluster.py) lists at most 500 objects outside `ea-research` and rejects truncated catalogs. The trusted host requests partial metadata for discovery and watches, and strips labels, annotations and other metadata from the list before sharing it. A status response can include the full resource on the host. Only the listed numeric aggregates reach the pod. No worker gets a kubeconfig, a service account token, a log reader or permission to change the target. The [supervisor](server/workloads.py) checks the target UID again before issuance and on each result. It binds the projection and target to a versioned capability and adapter configuration. Access is enforced in the host using the project core. The cluster trusts the host's local credentials. This lab does not issue Kubernetes RBAC grants or isolate untrusted workloads.

Run `npm test` to exercise the [authorization and projection checks](test/workloads_test.py) and [diagnostic checks](test/diagnosis_test.py) without a cluster. With the 4B model installed, run `PYTHONPATH=../../src:../..:runtime python3 test/planner_live.py` from this directory to check scope interpretation and compare healthy and failing fixtures. Run `PLAY_K8S=1 PLAY_WORKLOADS=1 npm run browser:chrome -- workloads.spec.mjs` after building to test against kind. The [browser test](test/workloads.spec.mjs) creates, scales, replaces and deletes its own randomly named Deployment in `default`. It checks that revoking one agent stops its updates while the other sees scaling, and that replacement invalidates a pending request. A second temporary Deployment fails its readiness probe. The test checks automatic discovery, the pod ownership path, approval replay rejection, warning filtering and cancellation.


### Local Kubernetes setup

Use Docker, kind, kubectl and Python 3.12. For Investigations, install the Kubernetes Python client in the same environment as the server with `python3 -m pip install kubernetes==29.0.0`. Plain-English investigations and project research use the [local model catalog](#local-model-selection). From the repository root, create a dedicated cluster once. The host uses only this kubeconfig and context. Keep the file private.

```sh
export LAB="$PWD/.scratch/operations"
mkdir -p "$LAB"
chmod 700 "$LAB"
export KUBECONFIG="$LAB/kubeconfig"
kind create cluster --name ea-824c --wait 120s --kubeconfig "$KUBECONFIG"
kubectl --context kind-ea-824c create namespace ea-research
kubectl --context kind-ea-824c label namespace ea-research pod-security.kubernetes.io/enforce=restricted
docker pull python:3.12-slim
kind load docker-image python:3.12-slim --name ea-824c
```

If Docker Desktop cannot load a multi-platform image into kind on Apple silicon, load the local platform directly.

```sh
docker image save --platform linux/arm64 python:3.12-slim | docker exec -i ea-824c-control-plane ctr -n k8s.io images import --platform linux/arm64 -
```

From `dashboard` run `npm ci`, `npm run build` and `npm start`. Use `EA_MODEL` to point to the pinned GGUF file if it lives outside this checkout. The host needs kubectl on PATH. Only the trusted local host gets Kubernetes credentials. The pods use a read-only root filesystem, no repository mount and no service account token. This setup does not isolate network egress or attest a workload. Normal completion deletes each worker pod with its original UID as a precondition and verifies that instance is gone. A crash can leave stopped pods behind. To remove this dedicated lab after use, run `kind delete cluster --name ea-824c --kubeconfig "$LAB/kubeconfig"` from the setup shell.

### Prove a task-scoped status read

The [Deployment status adapter](server/task_status.py) reads one status for one task through the compiled engine. The worker gets two numbers, ready and desired. [One script](test/task_status_live.py) proves it against a real Kubernetes API server. It does not use the lab cluster above. It starts its own k3s server in one container, without a kubelet, privileges or a volume, and removes it. It needs Docker and about 300 MB of memory for the server. The k3s image is pinned by digest and stays in the local Docker cache.

Build from a commit, because the result names it. From the repository root, with a new directory in `BUILD`:

```sh
mkdir "$BUILD" && git archive HEAD | tar -x -C "$BUILD" && cd "$BUILD"
python3.12 -m venv .venv && .venv/bin/python -m pip install --no-deps ./rust/python
PYTHONPATH=src:.:dashboard/server .venv/bin/python -B dashboard/test/task_status_live.py
```

The table keeps the reads that the engine admitted, the requests in the API server's own audit log and the replies that workers received apart. The run fails if a row is not as expected. CI does not make this run. The [adapter cases](../tests/rust_kube_cases.py) in the binding suite only count connections to a port that never answers, so they are no evidence for Kubernetes.

| Guarantee | Supplied by |
| --- | --- |
| Which worker asks, for which task, resource, action and route | The engine, before the adapter runs. Kubernetes sees only the adapter's service account and knows no task. |
| Nothing is delivered after a task ended, also when Kubernetes already answered | The engine, at its release check. Kubernetes served that request. |
| One GET for each approved read, the object's UID, the pinned certificate and the two numbers | The adapter. It can compare the UID only after Kubernetes answered. |
| The adapter's account can get the status of two named Deployments and nothing else | Kubernetes RBAC, also if the adapter is wrong. |
| A process with its own service account, or with none, reads nothing | Kubernetes: 403, or 401 without a token. |
| A worker has no route to the API server | Docker, with `--network=none`. |

This is mediated access. It revokes no credential: after task A ends, the adapter's token still reads its object, and the run measures that. No pod runs, so the ready count is always 0. The desired counts, 2 and 3, tell the two objects apart. After a forced kill of the script, remove the two stopped worker containers by hand.

### Watch a run in Operations

Open the separate [Playground monitor](http://127.0.0.1:3100/playground/monitor) for synthetic inventory, order or release scenarios. Choose **Start investigation** then **Approve & run**. These workers share one host and take turns without pauses. To test the precise boundary between a lookup and delivery, approve from the [Playground](http://127.0.0.1:3100/playground) and select **Try revoking A during the lookup**.

| When the host commits cancellation | What you can observe |
| --- | --- |
| Before grant or invocation | No provider read for that worker. |
| After lookup and before release | One provider read and zero releases for that request. |
| After release and before publication | A release remains visible. The host withholds the finding. |
| After publication | Completion already won. Published findings stay visible. |

Run `npm test` for the local tests, including [revocation during a file read](test/research_test.py). After a build, run `PLAY_K8S=1 npm run browser:chrome -- operations.spec.mjs` to include both real pod tests. Add `PLAY_LIVE=1` and `PLAY_DB=1` to exercise the additional Qwen and PostgreSQL examples.


## Explore SQLite recovery

With the local Playground running, select **Explore SQLite recovery** or visit [/recovery](http://127.0.0.1:3100/recovery). Use the synthetic owner controls to approve one read and revoke, retry after restart, test conflicting history on a separate copy, then approve a new read and publish on the original store. Expect read counts of 1, 0, 0 and 1. Only the final check publishes. A blocked copy stays blocked. This walkthrough does not repair it.

Every step starts and stops a Python host and a verified worker. Only the owner sees a historical reference. A denied worker receives a generic refusal. Reloading shows the same session's recorded observations without running a step. A new browser session starts empty. Temporary files last at most until normal session expiry or clean server shutdown. An abrupt server exit can leave synthetic files behind. This is a local POSIX fixture with Python decisions. Guided investigations still default to memory.

See the [clean checkout walkthrough](../docs/sqlite-recovery.md) for file locations, the browser test and operator reconciliation.

## Run the principles

With the Playground running, select **Principles** or visit [/principles](http://127.0.0.1:3100/principles). The page lists all 47 entries from the [principles register](../docs/architecture-principles.md). Each entry's test is split into numbered clauses. A row shows how many clauses have a tagged test and which suites run those tests: memory, SQLite, signed SQLite, Rust binding and Docker. Expand it to see each clause. **Run** starts the tagged local tests for that principle and reports how many ran and passed. It leaves out the Docker, Rust and crash-boundary suites. **Run all** does the same for every principle that has a check.

The status is computed from the tags: implemented when every clause has a tagged test, partial when some do, proposed when none do. `npm test` fails when the register's heading or counts disagree. A principle with no tagged test has no Run button. Its row says **Check required**. To add evidence, tag each test on the line directly above it with the clause it proves: `# principle P04.2` in Python, `// principle P04.2` in JavaScript. A bare `P04` is general evidence that runs in the check but covers no clause. [principles.mjs](server/principles.mjs) reads the tags from the source each time. A tag in a shared case such as `AuthorizationCases` runs here through the test class in the same file, and its suites include every class that inherits it, such as `SQLiteAuthorizationTests`.

The browser sends only a principle ID. The host maps that ID to a fixed command. One check runs at a time. A filter that matches no test and a skipped test both count as a failure.

## Try a guided review in the terminal

Use macOS or Linux, Node 26, npm and Python 3.12. From this directory run

```sh
python3 -m pip install kubernetes==29.0.0
npm ci
npm run guided
npm test
```

The recovery tests use temporary SQLite files through Python’s standard library. These commands require no model weights, cloud service, database server or A2A installation. The CLI proposes alpha, starts a real worker, observes zero reads before approval and one after approval, checks the finding and waits for exit. Run `node /absolute/path/to/dashboard/guided.mjs` from any working directory.

## Connect an agent

1. In [agent.mjs](server/agent.mjs), pass a lookup to `turn`, which checks the selection with a strict Zod resource schema. The same deterministic turn accepts either a test lookup or a socket adapter. Discovery sees only inventory labels.
2. The Node [supervisor](server/supervisor.mjs) forks [worker.mjs](server/worker.mjs) with empty environment and a private socket address. It owns shutdown, and discards a failed turn's connection. Only the trusted control plane can approve work.
3. The [bridge](server/bridge.mjs) separately starts [host.py](server/host.py). Its private control pipe carries registrations and owner commands. The worker requests one resource. In live mode the host also relays bounded tool selection and assessment messages. The host checks the connecting PID and UID against the supervised process, reserves that connection and alias, and retains the handle. The worker gets one filtered field (region or status) or a denial.
   To use the [Rust host](../rust/README.md#the-rust-host-as-a-process) instead, build it with `cargo build --manifest-path rust/service/Cargo.toml --locked` from the repository root and start the application with `EA_HOST=rust`. The Python host stays the default. The [Rust bridge](server/rust-bridge.mjs) serves the commands of a run, `approve`, `cancel`, `publish` and `retire`, and starts no Python. It refuses every other command. `freeze`, `fault` and `restart` are among them: only tests send those, so the cases named `expiry`, `outage` and `missing weights` are left out on this host. Each worker inherits one socket instead of connecting to a path, holds its own handle and reads through [client.mjs](../sdk/js/client.mjs), the twin of the [Python client](../sdk/python/README.md#read-through-the-rust-host). The bridge is the provider: it alone can reach the synthetic inventory, in a SQLite database in its memory, and it holds the rules by which the host checks a finding. PostgreSQL, Live Qwen and recovery are not served yet. A run that asks for one of them, or that finds no service, ends with a failure that says so on the page: it names the option, or says that the Rust service is required, with the build command and `EA_RUST_SERVICE`. Only the Playground reads `EA_HOST`. It selects the host process, and any value other than `python` or `rust` is refused by name. A host's `engine` names the engine that decides. The Rust bridge says `rust`. [host.py](server/host.py) says `rust` when the class of its authority has a base class named `RustAuthority`, and `python` otherwise. It reads that class, not the object that decides and not what was asked for. For recovery another class decides, `_SQLiteApprovals`, which is Python as well. The provider has a row only for the first request of the worker whose turn is open: before it answers, the bridge reads in the host's log who asks. So one turn is one read and at most one release, however often its worker asks. A second request in the same turn, a request that a worker makes after its turn, or one during the turn of another worker, finds no row. The host has nothing to release, records that lookup as `failed` with `retry_permitted`, and the worker gets `Access denied`. Outside a turn its approval stays live, and the page does not show those records: a turn starts after them in the log. A request that falls inside a later turn of the same worker counts for that turn. A turn ends as a failure when its worker asks more than once, after any release is reported, when it asks nothing, or when the lookup of its request fails. The bridge then cancels the approval of that turn, so the worker needs a new approval for its next read, and the page shows that permission as revoked at once, not only at Finish. The bridge waits only for the outcome of the first request, so a worker that keeps asking cannot hold its turn open. Two more behaviours are known. A worker that asks again under the handle of its turn before the owner publishes loses that publication: the service holds the evidence of a read only until the same worker asks again under the same handle, so `publish` is refused and the run fails. That fails closed, and it is the service's rule, not the bridge's. And one check of the provider changes only what the page is told: after its look at the log for a first request, it gives no row and reports no read when the turn ended meanwhile. The turn can end during that look only when the host gave up on the lookup, and the host releases nothing for an answer that comes after that. The Python host differs here: it keeps the handle and takes one request of a worker per turn, and a provider that fails in a guided read ends that host. One limit stays. Within its own turn a worker can ask under an older approval of its own that is still live. The bridge does not compare the assignment of a request with the approval of its turn, because no run leaves a worker two live approvals: a run approves a worker at its start, and again only after it confirmed the cancellation of the first. The two clients read a reply as one line of strict UTF-8 and take a serial or a version only as an integer as written, so `1.0`, `1e0` and `true` name none. Inside a result the names `serial` and `version` are data and may hold a fraction, and a result that is a list is no result. On every reply of the [client suite](../tests/rust_client_suite.py) they do the same, but for two. An integer that a 64-bit float cannot hold exactly comes back from the JavaScript client as the nearest float, so 9007199254740993 arrives as 9007199254740992, and from the Python client as it was sent. An integer of 400 digits is not finite in JavaScript and ends that client's channel, and the Python client hands it on. A third difference is in no case of the suite. A reply has at most 64 KiB. The Python client counts the bytes of that one line. The JavaScript client counts every byte that it has read and not yet handed on, also the bytes behind the newline. So a reply of 60 KiB whose last part arrives in one read with 10 KiB of the next reply ends the JavaScript client's channel, and the Python client returns both. That needs a host that sends a reply ahead of its request, which the service never does. The Python client marks its channel as not inheritable. The JavaScript client has no such line. It relies on Node, which at its start marks as close-on-exec the descriptors 0 to 15, and from 16 on each open descriptor up to the first number that is closed. The Playground passes the channel as descriptor 4, so a program that its worker starts does not hold it. A channel at a higher number behind a gap is not covered. Run on macOS with Node 26: a channel at 17 with 16 closed, or at 40 with 16 to 39 closed, stays open in a program that Node itself becomes through `process.execve`. A program started with `spawn` held it at none of 4, 15, 16, 17, 40 and 200, because libuv on macOS starts a program with every other descriptor closed. Read in libuv and not run: on Linux `spawn` forks and closes no other descriptor, so one without the mark passes on. The case of a program that the worker starts runs with both clients, on macOS and on Linux, and that program holds the channel with neither. A service that breaks its channel, sends a line that is not JSON or stays silent for 15 seconds is stopped, and its host reports as gone. `npm test` runs the [Rust host tests](test/rust.test.mjs) and fails without that binary. On a machine without Rust, `EA_SKIP_RUST=1 npm test` skips them. CI ignores that variable.
4. The host checks the finding against the released evidence and commits completion before publication. A process can serve multiple assignments. Only the supervisor decides when to retire it.

The local demo trusts the OS, operator, supervisor, example code and installed dependencies. Use one PID namespace. Linux uses SO_PEERCRED and macOS uses LOCAL_PEERPID and LOCAL_PEERCRED. No passing sockets between workers. A socket proves the connecting peer, not code integrity. This is not a sandbox for hostile same-user programs. The [contract](../docs/bring-your-own-agent.md) explains the boundaries.

## Explore the browser

Run `npm run dev` and open [the Playground](http://127.0.0.1:3100/playground). Choose **In memory** first. Start the investigation and approve both agents. Select either worker to inspect its identity, assignment and release count. Expand an event to see sanitized JSON.

Choose an **Example** before starting. Once the workers exit, **Next example** controls the next run. The map and history still show the completed run until you start another.

| Guided example | Agent A | Agent B | Try this |
| --- | --- | --- | --- |
| Storage region review | Check whether alpha is in the east | Check the same location independently | Revoke A and compare read counts |
| Release readiness | Check whether the build passed | Check whether the last backup is at most 24 hours old | Publish both. A stale backup holds the release even with a passing build |
| Order fulfillment | Check for at least 3 units | Check for an open pickup slot today | Revoke during lookup. A pickup slot alone cannot confirm shipment |

These are read-only exercises with synthetic data. Guided workers run deterministic checks. Storage supports PostgreSQL. All three examples support Live Qwen. For release and order reviews, the [host](server/host.py) gives each worker a different resource, fixes which field can leave the tool and independently checks the [worker’s answer](server/agent.mjs). A negative finding counts as a result. A withheld finding leaves the review incomplete.

1. Run both checks. Each worker has one read.
2. Revoke A before publishing. Its pending finding stays private, but its earlier read still counts.
3. Retry both checks. A is denied and B delivers its finding. Reapprove A, run it again, then stop both workers.
4. In a fresh run, try revoking during the lookup. Compare the number of reads with the number of releases. A read can happen without a result leaving the tool.

The UI uses a local, random, HTTP-only owner session per browser profile. Keep the server on loopback. Anyone with access to the local server can start their own disposable lab. The session protects one run from another. It does not authenticate a human to a production account. A refresh recovers the same journal. An example run times out after ten minutes. Project research runs time out after five. Confirm shutdown before quitting the server.

### Optional PostgreSQL

Start Docker with Linux containers and choose **PostgreSQL**. The trusted host starts one disposable database and a separate reader on an internal network. Each worker checks that it cannot connect directly to the database IP before registration. A reachable database stops the demonstration. A failed probe is limited evidence. Workers retain ordinary local process capabilities, including host networking and filesystem access. Use only this trusted example code.

The operator creates a NOLOGIN role per request. Each marker binds the worker alias and random public request ID. A restricted reader assumes the marker role and queries the region view. The host reconciles PostgreSQL statement statistics against the full expected set after each decision. This makes attribution testable at the cost of extra SQL and setup. Two workers can dispatch together, while the host serializes decisions. This lab measures effects, not throughput.

### Developer verification

Use the dependencies in [Start here](#start-here) and run the commands in this directory. Install Chromium with `npx playwright install chromium` or set `CHROME_CHANNEL=chrome` for installed Chrome.

```sh
npm test
npm run postgres
npm run build
PLAY_DB=1 npm run browser
```

The last command starts the production build locally on ports 3111–3119, 3122 and 3123 with separate test listeners for expiry, authority failure, unconfirmed shutdown and injected release assessments. Run `npm run browser` without PLAY_DB or PLAY_LIVE for offline cases only. The recovery page can trigger a fixed conflict on its own temporary copy. The browser cannot supply a fault, clock value or database path. Use `npm start` after a build to serve the application on port 3100.

To decide in Rust, install the [extension](../rust/README.md#run-the-integration-suites-on-rust) in the `python3` on your path and set `EPHEMERAL_ENGINE=rust` for any command here. The browser suite then checks on port 3119 that the compiled host allowed every read. The SQLite recovery page needs the Python engine.

## Live Qwen

Use the [pinned Qwen3 0.6B instructions](../examples/postgres/README.md#run-the-agent) from the repository root. Install llama-server and verify the model checksum. The Playground checks the file at `.scratch/qwen.gguf` or the absolute path in `EA_MODEL`. It starts its own loopback model server. There is no hosted inference or automatic download.

### Order fulfillment

Choose **Order fulfillment** and **Guided** or **Live Qwen**. Select **Request 3 units** under **Test data**. Start the investigation, approve both workers, then run both checks. Stock has two units and pickup has one slot. When both findings verify, choose **Publish both**. The order cannot ship today. Nothing is ordered, reserved or shipped.

Start a new run with **Request 2 units**. Stock now meets the request. Repeat with **Request 2 units · pickup closed** to see the independent pickup check block shipment. The host fixes each preset at startup. Refreshing restores that run. A model can propose the two listed checks and select a tool for its assignment. It cannot change the quantity, authorize a read or publish its answer.

Try revoking A during a lookup. Check the journal for a read followed by revocation and a withheld result. B can still finish. A missing finding leaves the decision inconclusive. Choose **Stop workers**.

In a separate run, approve both and choose **Revoke A first**, then **Retry both checks**. A makes no new read. Choose **Reapprove A** and **Run A again** to see the same worker use a fresh assignment.

### Release readiness

Select **Release readiness** and **Live Qwen**. This path needs no Docker. The host gives the model only the names of the two required checks for discovery. A valid proposal must include both exactly once. You approve the pair together. The host binds each worker to its own assignment and serializes their reads.

- Start with **24-hour backup**. Approve both, run both checks and choose **Publish both** when both answers are verified. Exactly 24 hours meets the limit.
- Repeat with **32-hour backup**. A correct negative answer yields a verified hold. If Qwen claims that the backup is fresh, the host withholds that answer. Choose **Publish verified finding** to keep the build result. The review remains inconclusive. No deployment occurs.
- A local model error leaves the independent peer eligible to finish. Loss of shared authority stops the run. Inspect the event history to distinguish a denied read, a released value and a published finding.

Run `npm run eval:release` for a direct model probe without workers. In one pinned Qwen3 0.6B run, 10 of 14 answers matched the host rule. Both prompts misclassified 32 hours. Business wording also missed 25 and 48 hours. This small fixture measures prompt sensitivity. The [relay tests](test/relay.py) independently inject a wrong answer and prove the host refuses publication. The [live tests](test/live.mjs) accept either a verified hold or an isolated contradiction for the stale backup.

Also try **25-hour backup** and **Failed build · 24-hour backup**. Each should hold the release for a different reason when both checks verify.

### Storage review

Select **Live Qwen**, then **Original row** or **Changed row**. Live storage requires Docker. The changed fixture moves alpha from east to north. The list-only planner proposes a review. The example requests two workers for comparison. Each specialist asks Qwen to select a tool and assess an admitted result. Python checks the answer against the same lookup before publication. Missing weights, malformed calls or timeouts make the run inconclusive. End the run to switch modes.

From the example directory, run the headless evaluation and the combined browser suite after building.

```sh
npm run build
npm run live
PLAY_DB=1 PLAY_LIVE=1 npm run browser
```

### What to look for

![Guided comparison after A loses permission while B completes](../docs/playground-comparison.png)

The browser shows the last confirmed state. Expand events to correlate the random request ID with the tool decision, read, release and publication. A revoked assignment stays revoked when the same worker receives a new one.

| Observation in each live comparison | SQL reads added | Result |
| --- | ---: | --- |
| A reads | 1 | Region released, finding later withheld |
| B reads | 1 | Region released |
| A retries after revocation | 0 | Denied |
| B retries | 1 | Finding published |
| A receives fresh approval and retries | 1 | Finding published |

Both test rows produced five model tool selections, four assessments and two published findings per run on the local test machine. Both findings matched east on the original row and neither did on the changed row. These are bounded classification checks. They do not measure general investigation quality. Unlike the earlier [concurrency evaluation](../examples/delegation/EVALUATION.md), both workers share one database. They have separate socket bindings. The supervisor serializes tool decisions.

### Reproduce the M6 check

From a clean checkout run `python3 -m unittest discover -s tests` at the root. In `dashboard` run `npm ci`, `npm run guided`, `npm test`, `npm run build` and `npm run browser` without weights or live flags. Then configure the pinned model and Docker as above and run these commands in sequence.

```sh
npm run eval:release
npm run postgres
npm run live
PLAY_DB=1 PLAY_LIVE=1 npm run browser
```

In the [M6 run](https://github.com/tyree88/ephemeral-agents/pull/115), 58 core, 41 Node and 8 relay tests passed. Offline Chrome passed 19 and skipped 13 optional cases. The PostgreSQL test, 9 live tests and all 32 full browser cases passed with zero failures or skips in the full run. Docker container and network IDs matched before and after.

- **Verified** — Live storage reflected both fixture regions. A 24-hour backup met the rule. Two units failed a three-unit request even with pickup available.
- **Inconclusive** — In focused live and browser repeats, Qwen misclassified the 32-hour backup. The host withheld the contradiction. Only the verified build finding was published.
- **Injected failures** — Controlled tests exercise contradictions, malformed replies and timeouts separately from model behavior. Passing a test can mean a decision was correctly withheld.

### What stays local

The Next.js application, host and worker processes run on one machine. The example was exercised on macOS with Node 26, Python 3.12, Chrome and Docker Desktop. Native Linux peer credential handling is included. On hosts that can reach the internal database IP directly the worker exits during its connectivity check. Keep this example local. The socket and browser session do not establish remote workload or human identity.

The run owns only its child processes and disposable database. Use **Stop workers** or **End run** when available. Look for the two exit events and a running count of zero. The server removes the fixture containers and their network when the host closes. Stop the local server with Ctrl+C. An abrupt machine or supervisor failure can leave Docker resources behind.
