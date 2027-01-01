# JITAA Python SDK

*Distribution name: `jitaa-client` (`0.1.0`), import name: `jitaa_client` (formerly Ephemeral Agents).*

This package connects one Python execution to the [MCP gateway](https://github.com/tyree88/jitaa/blob/main/dashboard/README.md#mcp-enforcement-gateway). It uses Python's standard library and the gateway's JSON response mode. It is a client, not an authorization store. Use Python 3.10 or newer. You need a running [JITAA dashboard](https://github.com/tyree88/jitaa#try-it-in-the-dashboard), on your machine or your team's server.

1. Install into your agent's environment with `python3 -m pip install jitaa-client`. From a checkout, use `python3 -m pip install ./sdk/python` in the repository root.
2. Open the [live graph](http://127.0.0.1:3100/operations?view=live-graph). Choose **Connect agent → Bring my own agent**, give this execution a name and choose under **What this agent can find** the connections that it may discover. It finds nothing in the others. No workload selection is required.
3. Choose **Create connection key**. Pass `EA_MCP_GATEWAY` and `EA_MCP_KEY` to the agent through its private environment or use the constructor below. The endpoint defaults to the value shown in the dashboard. The endpoint of a [deployed dashboard](https://github.com/tyree88/jitaa/blob/main/docs/deploy.md) is `https://`, from any machine. Over `http://` the client connects to its own machine only.
4. Start the agent, with a one-time key within five minutes. Each new tool and UID pair waits up to 45 seconds for **Approve access**. Keep the graph open during approval.

This standalone check discovers the connected Deployment inventory and requests readiness for each match. Overlapping watches can return several routes to the same workload. Filter by source before calling the read tool if you intend to use only one connection.

```python
from getpass import getpass
from jitaa_client import Agent

with Agent("http://127.0.0.1:3100/ops/mcp", getpass("Connection key: ")) as agent:
    for item in agent.discover_workloads("Deployment"):
        status = agent.call_tool("deployment_readiness", {"source": item["source"], "uid": item["uid"]})
        print(item["cluster"], item["namespace"], item["name"], status, flush=True)
```

For a framework integration, open `with Agent() as agent:` outside the model loop. Register the returned descriptors from `agent.list_tools()` with your framework and execute each selection through `agent.call_tool(name, arguments)`. Give your agent its task in your application. The MCP tool `discover_workloads` takes a kind and returns identities from the dashboard's current inventory and saved watches. Supported kinds are Deployment, Pod, StatefulSet, DaemonSet and Job. Select a read from the advertised tools and supply both `source` and `uid`. Each new source, tool or UID needs a separate decision.

For MCP servers, match the returned tool title and connection label in `annotations.title`. Invoke the descriptor’s exact `name` with an empty argument object. A connection-specific name prevents collisions. The owner supplies the upstream inputs and allowed structured result fields during approval. The method returns the allowed structured fields. Run blocking calls off your async event loop.

`call_tool` tells you two things apart:

| Error | What it means |
| --- | --- |
| `PermissionError` | No access: the owner refused or ended it, or the time or the calls are used up. Do not retry. |
| `ToolFailed` | You have access, but the tool did not answer in the approved form. The owner sees **Failed**. The client gets no reason and nothing that the tool said, only `error.reference`. Show it to your user: the owner finds the call with it in **Activity**. |

`ToolFailed` is a kind of `PermissionError`, so an agent that catches only `PermissionError` keeps running. To tell the two apart, catch `ToolFailed` first:

```python
from jitaa_client import Agent, ToolFailed

try:
    result = agent.call_tool(name, {})
except ToolFailed as error:
    print("The tool is broken. Reference:", error.reference)
except PermissionError:
    print("No access.")
```

When access ends during a broken call, you get a plain `PermissionError`. An MCP client without this SDK reads the code `tool_failed` and the reference in `_meta["jitaa/error"]` of the result.

Keep the key out of prompts, logs, source files and command-line arguments. A one-time key initializes one MCP session, and a new run requires a new registration. A lasting key opens a new process each time. `Agent(user=…, purpose=…, parent=…)` tells the owner who and what it works for, see [Connect your app](https://github.com/tyree88/jitaa/blob/main/docs/deploy.md#4-connect-your-app). Closing the context ends the execution. Do not retry denials, timeouts or transport failures automatically. The provider may already have read the resource. The SDK does not intercept independent calls your process makes outside the gateway.

## Use an inherited channel

A host that starts the agent itself can give it one end of a socket pair instead of an endpoint and a key. Use `Agent(channel=3)` with the inherited descriptor, or pass the socket object. The [gateway](https://github.com/tyree88/jitaa/blob/main/dashboard/README.md#who-is-behind-an-execution) does this for the agents that it starts and shows them as **Supervised**. The methods and their limits are the same.

- Make the `Agent` before you start any other process. That keeps the channel from programs started with `exec`. A forked child shares it.
- Threads that share an `Agent` wait for each other, because the channel carries one request at a time.
- A request longer than 32 KiB ends the execution.
- After a timeout, the end of the channel or any answer that is not clear, the client closes the channel for good. The provider may have been asked already. `ConnectionError` means that the gateway ended the channel. A later call raises `RuntimeError`.

The channel is what the host checks. The client has no check of its own, and an agent cannot make itself supervised.

## Read through the Rust host

`jitaa_client.host` connects one worker process to the [Rust host](https://github.com/tyree88/jitaa/blob/main/rust/README.md#the-rust-host-as-a-process). The supervisor that starts the worker passes down one connected socket and the handle of an approved assignment. The socket is the worker's identity, so the client has no name, key or provider credential to give.

```python
from jitaa_client.host import Worker

with Worker(channel) as worker:  # The inherited socket or its descriptor
    assignment = worker.assignment(handle)
    direct = assignment.invoke("metadata.read", "alpha")
    storage = assignment.storage("alpha")
    bound = storage.read()
```

If the handle was approved in a [task](https://github.com/tyree88/jitaa/blob/main/rust/README.md#the-rust-host-as-a-process), pass the task's reference that came with it: `worker.assignment(handle, task=task)`. The host denies the handle without its task, with another one, and after the task ends. One worker can hold assignments of several tasks, and ending one leaves the others usable.

`read` is `invoke` with the operation and resource filled in. Both send the same request, and the host decides on each of them twice, before the provider is asked and before anything is released. The client has no call to release a result.

| What you see | What it means |
| --- | --- |
| `PermissionError("Access denied")` | The host refused, or its provider failed. The host never says which. Do not retry by yourself. |
| `ConnectionError("Host unavailable")` | No clear answer: the host has gone, stayed silent for `timeout` seconds or sent something unexpected. The channel is closed for good. The provider may have been asked already. |
| `TypeError` or `ValueError` from `json` | The handle, action, resource or task cannot be written as JSON, for example `bytes`. Nothing was sent, the host recorded nothing and the channel stays open. |
| `OSError` from `Worker(...)` | The channel is not an open socket. |

An object stays bound to the handle it was made with. After a cancellation it keeps failing, even when the owner approves the same work again. Make a new one from the new handle. A worker sends one request at a time, and threads that share a `Worker` wait for each other.

Limits of this client:

- **A request has at most 256 bytes**, with its serial and handle. That leaves a resource about 120 ASCII characters, or 84 with a task. Any other character is sent escaped and takes 6 bytes or 12. A longer request gets `PermissionError`, and the host then ends the channel, so the next call is `ConnectionError`.
- **A provider failure looks like a refusal.** The host records `failed` with `retry_permitted`, and the worker still sees only `Access denied`. The worker cannot tell the two apart. Its supervisor can, in the host's log ([PFL-223](https://github.com/tyree88/jitaa/blob/main/dev-docs/PITFALLS.md)).
- **It is not the other surfaces.** `Agent` above speaks to the MCP gateway and raises `PermissionError("Gateway session refused")` and `RuntimeError`. The in-process `MetadataTool` raises a provider's own exception again and records a value that is not text as `malformed_request`. This client has the errors of the table and no others.
- **A forked child shares the channel**, and the serial count as it was at the fork. Only a program that the worker starts with `exec` is kept off the channel. Use a `Worker` in one process.
- **Numbers.** A decimal with more digits than a Python float holds comes back rounded. A number that is not finite, such as `1e400`, is an unexpected answer, and so is an integer of more than 4,300 digits, which Python does not convert. The service sends neither: there a provider answer with a number beyond a 64-bit float is [no result](https://github.com/tyree88/jitaa/blob/main/rust/README.md#the-rust-host-as-a-process).
- **The raw reply** of an unexpected answer stays reachable from the error's `__context__`. It holds only bytes that the host sent to this worker's own channel.
- **A reply is UTF-8.** A reply in another encoding, behind a byte order mark or with a byte that is not UTF-8 is an unexpected answer.
- **A reply is one line.** What follows its newline is read as the next reply. So an answer that a host sends before its request is taken for the answer to that request, when it names its serial. A serial is an integer as written: `1.0` and `true` name none.
- **The JavaScript client differs on two replies.** An integer that a 64-bit float cannot hold exactly, such as 9007199254740993, comes back from this client as it was sent, and from the [JavaScript client](https://github.com/tyree88/jitaa/blob/main/sdk/js/client.mjs) as the nearest float, 9007199254740992. An integer of 400 digits comes back from this client and is an unexpected answer there. On every other reply of the client suite the two clients do the same. The suite sends these two in `test_the_replies_on_which_the_clients_differ` and two answers in one write in `test_a_reply_ends_at_its_newline`. In both of these cases the test plays the host as well.
- **A reply has at most 64 KiB**, with its newline. This client counts the bytes of that one line. The JavaScript client counts every byte that it has read and not yet handed on, also the bytes behind the newline. So a reply of 60 KiB whose last part arrives in one read with 10 KiB of the next reply comes back from this client, and ends the channel of the JavaScript client. That needs a host that sends a reply ahead of its request, which the service never does. No case of the client suite sends it, because the outcome depends on how the bytes arrive.

The [client suite](https://github.com/tyree88/jitaa/blob/main/tests/rust_client_suite.py) runs the broken client and publication cases with this client in its own process against the compiled service. In seven of its cases the test itself plays the host. Five of them send replies that the service cannot send. The other two are the two in the bullet above. All seven test the client's parser and nothing of the host.
