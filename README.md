# JITAA

**Just-in-Time Agent Access** (*formerly Ephemeral Agents*).

**Give an AI agent access to one tool. See every call. End the access while the agent keeps running.**

![The dashboard with two sample agents: Sample agent 1 has no access any more and its last call was blocked, Sample agent 2 still reads.](docs/dashboard.png)

An API key usually works until it expires or someone rotates it, and taking back a shared key stops every agent that uses it. JITAA puts a check in front of the tool instead: the owner approves each agent, the check runs **before every call and again before the result goes out**, and the owner can end one agent's access without touching the others.

JITAA is an early, single-host reference implementation at version `0.1.0`, built from source. It runs on your machine and is not a hosted service. See [Limitations](#limitations).

## Try it in the dashboard

Requires **Node 26**, **Python 3.12** as `python3`, Git, and macOS or Linux. No model, cloud account or Docker is needed.

```sh
git clone https://github.com/tyree88/jitaa.git
cd jitaa/apps/playground
npm ci
npm run dev
```

Open <http://127.0.0.1:3100/operations?view=live-graph>.

1. **Choose *Add sample agent*.** It connects a made-up order tool and starts a small [agent program](apps/playground/runtime/sample_agent.py). The agent asks to read `order_status` and waits. The tool has not been called.
2. **Approve it.** Type `status` in *Allowed output fields*, tick the box and choose *Approve access* within 45 seconds. The agent now reads every 6 seconds. The tool also returns an `email`, which the agent never receives, because you did not allow that field.
3. **Add and approve a second sample agent.**
4. **Choose *End assignment* on the first one.** Its next call is blocked before it reaches the tool. Its program keeps running, and the second agent keeps reading.

Calls, approvals and refusals are listed further down the same page. *Local inventory unavailable* only means that you have no local Kubernetes lab, which this does not need. If a request times out, add another sample agent. An approval ends by itself after 5 minutes or 20 calls, which is about 2 minutes at the pace of the sample.

## Connect your own agent and tool

Your tool must be an MCP server over HTTP, on `127.0.0.1` or public HTTPS, and mark the tool as read-only (`readOnlyHint`). The gateway handles reads only.

1. **Add the tool.** Under *Connections*, choose *Connect source*, pick *MCP server* and enter its address. Leave the *supervised execution* box empty, because it refuses agents that connect with a key.
2. **Register the agent.** Choose *Connect agent*, name it, tick your tool and choose *Create connection key*. *Copy environment* gives you `EA_MCP_GATEWAY` and `EA_MCP_KEY`. Set them for the agent process only. The key opens one session and must be used within 5 minutes.
3. **Install the client** from the repository root with `python3 -m pip install ./sdk/python`, and call the tool through it:

   ```python
   from ephemeral_agents import Agent

   with Agent() as agent:
       for tool in agent.list_tools():
           print(tool["name"], tool["description"])
       # result = agent.call_tool(name)  # Waits for your approval. Raises PermissionError when access is over.
   ```

4. **Approve, watch and end access** in the dashboard, as above. You also set the tool's arguments there; the agent cannot change them.

Any MCP client that supports Streamable HTTP and a Bearer header works too. Take the provider's own credentials away from the agent: JITAA controls only the calls that go through it. The [dashboard guide](apps/playground/README.md#mcp-enforcement-gateway) has the details, including Kubernetes sources and owner sign-in.

## Protect a Python function without the dashboard

The same check is a Python library with no runtime dependencies. This demonstration needs only Python 3.12+. Run it from the repository root:

```sh
python3 quickstart.py
```

```text
A during cancellation withheld provider calls 1
A retry withheld provider calls 0
B independent {'region': 'east'} provider calls 1
```

It prints these three lines and exits with `0`. What each line shows:
- **A during cancellation:** the provider read had already started when A was cancelled, so the provider counted `1` call, and the second check withheld the result.
- **A retry:** A kept its session and presented the same handle, but the first check denied it before calling the provider (`0` new calls).
- **B independent:** B held its own approval for the same resource, read once (`1` call), and received only the projected field (`{'region': 'east'}`).

This is a scripted demonstration in one process, not a deployment. The script calls the cancellation from inside the provider read, so the output is the same on every run. Its identities and provider are synthetic, its channels are in-process objects that stand in for an authenticated transport, and no agent, model or network is involved. It uses the default Python engine (`engine="python"`).

To guard your own function, install with `python -m pip install .` in a virtual environment and follow the [Python guide](docs/python.md). For a real provider, a proved worker and a `Task` that ends all of its access at once (opt-in Rust engine), follow [Your first protected tool](docs/first-protected-tool.md).

## How it works

```mermaid
sequenceDiagram
    Agent->>Tool: Call with handle
    Note over Tool: Check 1: channel identity + live grant/task + scope
    Tool->>Storage: Read or stage write
    Note over Tool: Check 2: still live for this recipient?
    Tool-->>Agent: Filtered result (or commit)
```

| Invariant | Meaning |
| --- | --- |
| **Verify caller on the channel** | The host derives identity from a trusted pipe, socket, or platform binding—never from tool arguments or prompt text. |
| **Handles are not bearer tokens** | Each opaque handle binds one owner, worker, operation, canonical resource, recipient, and deadline (`1–300` s). Copying it to another worker yields `0` provider calls. |
| **Check twice at the tool** | Check before admission (`0` provider calls on denial) and again before releasing a read or committing a write (withholding in-flight results if ended mid-call). |
| **Fail closed** | Missing authority, unavailable verifier, broken clock, or host restart denies access. Only the protected tool holds provider credentials on the mediated path. |

**Trust boundary:** The host, verifier, authority, clock, and protected tool are trusted. In a mediated deployment, the tool holds standing provider privilege as an outer bound. Compromise of the host or direct worker access to provider credentials bypasses JITAA. Full contract: [ARD.md](ARD.md) and [SPEC.md](SPEC.md).

## Limitations

- **No recall of delivered data or committed effects.** Cancellation stops subsequent calls and withholds unreleased results only.
- **Python is the default engine.** `Authority()` defaults to `engine="python"` (per-assignment grants). Explicit `Task` lifecycle and delegated grants require `engine="rust"`. The `examples/delegation` review runs on the Python engine by default and, on either engine, does not use delegated grants.
- **Rust is in-memory only.** `engine="rust"` and `ephemeral-service` keep state in memory; restarting ends all live handles. SQLite persistence (`#139`) is Python-only today.
- **Mediated access, not revoked provider tokens.** Kubernetes and PostgreSQL adapters keep host credentials valid after a task ends; enforcement lives at the host/tool boundary.
- **A write past its commit check can land after access ends.** Expiry does not wait for such a write, and no test bounds how late it lands. On both engines, cancellation, completion, surrender, restriction and suspension (and ending a `Task` on the Rust engine) wait up to `COMMIT_WAIT` (2 s) for it. That bounds the host's wait, not the effect: on a store without `revoke` the ending is then acknowledged, the write is kept as a failure, and it may still land later. A store that offers `revoke` is asked to refuse the write; access still ends, but the ending call, except a worker's surrender, raises `Unconfirmed` until the store reports the outcome ([P07](docs/architecture-principles.md#p07)).
- **Single-host local reference.** Not a multi-tenant hosted platform, sandbox for hostile host code, or cross-host revocation service.

## Where to go next

| You want to | Go to |
| --- | --- |
| Learn the dashboard | [apps/playground/README.md](apps/playground/README.md) |
| Protect Python code | [docs/python.md](docs/python.md) · [docs/guide.md](docs/guide.md) |
| Connect an agent | [sdk/python/README.md](sdk/python/README.md) · [sdk/js/README.md](sdk/js/README.md) |
| Run more examples | [Specialist review](examples/delegation/README.md) · [PostgreSQL](examples/postgres/README.md) · [all examples and labs](docs/guide.md#examples--labs) |
| Install the Rust engine, or see what is checked and the folder layout | [docs/reference.md](docs/reference.md) |
| Review the security | [SECURITY.md](SECURITY.md) · [ARD.md](ARD.md) · [SPEC.md](SPEC.md) · [docs/adapter-matrix.md](docs/adapter-matrix.md) · [PITFALLS.md](PITFALLS.md) |
| Read the direction | [PRD.md](PRD.md) · [docs/architecture-principles.md](docs/architecture-principles.md) · [docs/operations-acceptance.md](docs/operations-acceptance.md) |
| Contribute | [CONTRIBUTING.md](CONTRIBUTING.md) · [AGENTS.md](AGENTS.md) · [Issue flow](docs/agents/issue-tracker.md) · [BUILD_PLAN.md](BUILD_PLAN.md) |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for prerequisites, local checks and the pull-request flow. Report suspected vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes, not in a public issue.

## License

Licensed under the **Apache License, Version 2.0**. See [LICENSE](LICENSE) and [NOTICE](NOTICE) (including preserved third-party notices for embedded fonts and diagram generator metadata in `docs/*.svg`, and external Rust crates linked into compiled native builds).
