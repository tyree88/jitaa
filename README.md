# Ephemeral Agents

**Give an AI agent access to one resource for one task. Revoke it while the agent runs.**

```mermaid
flowchart LR
    O(["👤 Owner"]) -->|"approves or revokes"| T
    A["🤖 Agent A<br/>revoked"] --x|"❌ denied, 0 reads"| T
    B["🤖 Agent B<br/>approved"] -->|"✅ allowed"| T
    T{"🛡️ Tool<br/>checks access"} --> S[("🗄️ Storage")]
```

The tool checks access **2 times**: before the call, and before a result leaves or a write commits.

> [!IMPORTANT]
> Revocation cannot recall delivered data.

## See it

![Playground recording: the owner approves 2 agents, both read, the owner revokes Agent A, then A is denied and B completes.](docs/playground-revoke.gif)

## Try it

**Terminal:** Python 3.12+

```sh
python3 quickstart.py
```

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

## How a change ships

```mermaid
flowchart LR
    I["📋 Issue<br/>maintainer authorizes"] --> B["🤖 Build<br/>agent, branch from dev"] --> T["🧪 Test and review<br/>5 suites + a second agent"] --> D["dev"] --> R["🚀 Release<br/>maintainer only"]
```

Agents build, test, review and merge into `dev`. Only the maintainer authorizes an issue and merges a release. [Rules](CLAUDE.md)

Tests for `dev` run on a disposable local VM ([guide](tools/local_ci/README.md)). In draft: security scans ([#322](https://github.com/tyree88/ephemeral-agents/pull/322), [#334](https://github.com/tyree88/ephemeral-agents/pull/334)) and a host program that sets the review mark ([#335](https://github.com/tyree88/ephemeral-agents/pull/335)).

### Planned: the line feeds itself

```mermaid
flowchart LR
    A["👤 Maintainer<br/>authorizes an issue"] --> B["⚡ A trigger<br/>starts an agent"]:::plan --> C["🏭 The line runs"] --> D["📓 A failure is logged<br/>in PITFALLS.md"] --> E["📝 An agent opens<br/>an issue for it"]:::plan --> A
    classDef plan stroke-dasharray: 5 5
```

This loop is a proposal. The dashed steps are not built. The maintainer still decides which issues agents take, and what is released.

## Start here

| You are | Go to |
| --- | --- |
| 🆕 A new user | [Try it](#try-it) |
| 🔧 An engineer | [Protect a tool](docs/first-protected-tool.md) |
| 🤖 An AI engineer | [Connect an agent](sdk/python/README.md) |
| 🛡️ A security evaluator | [Threat model](docs/guide.md#deep-dive) |
| 📊 A stakeholder | [Product goals](PRD.md) |
| 🧑‍💻 A contributor | [Branch and review rules](CLAUDE.md) |

More: [Full guide](docs/guide.md) · [Architecture](ARD.md) · [Principles](docs/architecture-principles.md) · [Rust](rust/README.md) · [Pitfalls](PITFALLS.md)
