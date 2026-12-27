# Ephemeral Agents

**Give an AI agent access to one resource for one task. Revoke it while the agent runs.**

```mermaid
flowchart LR
    O(["👤 Owner"]) -->|"approves or revokes"| T
    A["🤖 Agent A<br/>retry after revocation"] --x|"❌ denied, 0 provider calls"| T
    B["🤖 Agent B<br/>approved"] -->|"✅ allowed"| T
    T{"🛡️ Tool<br/>checks access"} --> S[("🗄️ Storage")]
```

The tool checks access **twice**. It checks before calling the provider and again before releasing a result or committing a write.

> [!IMPORTANT]
> Revocation cannot recall delivered data.

## Start here

| You are | Go to |
| --- | --- |
| 🆕 A new user | [Try it](#try-it) |
| 🔧 An engineer | [Protect a Python read](docs/python.md) · [Advanced: a Rust Task with Kubernetes](docs/first-protected-tool.md) |
| 🤖 An AI engineer | [Connect an agent with the Python gateway SDK](sdk/python/README.md) |
| 🛡️ A security evaluator | [Threat model and trust boundaries](docs/guide.md#deep-dive) · [Verification evidence](docs/guide.md#what-has-been-verified) |
| 📊 A stakeholder | [Product goals](PRD.md) · [Long-term direction](PRD.md#long-term-product-direction) |
| 🧑‍💻 A contributor | [Branch and review rules](AGENTS.md) · [Issue flow](docs/agents/issue-tracker.md) |

## Try it

From the repository root with **Python 3.12+**, run the [offline example](quickstart.py). No installation, model or cloud account is needed.

```sh
python3 quickstart.py
```

```text
A during cancellation withheld provider calls 1
A retry withheld provider calls 0
B independent {'region': 'east'} provider calls 1
```

A’s first read reaches the provider. Cancellation during that read blocks the result. A’s retry stops before the provider runs. B keeps access and receives only the region.

The identities and provider are synthetic. The example uses the [Python authorization core](authorization.py) to approve and revoke individual assignments. Explicit Tasks group grants and require the [opt-in Rust engine](rust/README.md#run-the-protected-tool-with-rust).

## See it

![Playground recording: the owner approves 2 agents, both read, the owner revokes Agent A, then A is denied and B completes.](docs/playground-revoke.gif)

**Playground:** Node 26, Python 3.12, macOS or Linux

```sh
cd examples/example-app
npm ci
npm run dev
```

Open <http://127.0.0.1:3100/playground>.

## How it works

The tool runs beside your agents, on your host. It is not a hosted service.

```mermaid
sequenceDiagram
    Agent->>Tool: Call with handle
    Note over Tool: Check 1: access is live
    Tool->>Storage: Read
    Note over Tool: Check 2: access is still live
    Tool-->>Agent: Result
```

If a check fails, the agent gets `Access denied`.

## Why it is built this way

| Choice | Why |
| --- | --- |
| Check at the tool | A token stays valid until it expires. |
| Check 2 times | A cancel can arrive during a read. |
| Bind the handle to 1 worker | A copied handle grants nothing. |
| The host verifies identity | A name in a prompt proves nothing. |

## Now and next

```mermaid
flowchart LR
    N["✅ Now<br/>One host<br/>Reads and writes<br/>Python decides"] --> X["🔜 Next<br/>Rust becomes<br/>the default"] --> L["❓ Open<br/>More than<br/>one host"]
```

[Full status](docs/guide.md#status)

More: [Full guide](docs/guide.md) · [Architecture](ARD.md) · [Principles](docs/architecture-principles.md) · [Rust](rust/README.md) · [Pitfalls](PITFALLS.md)
