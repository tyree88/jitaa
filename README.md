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

![The Playground: Agent A is revoked and makes no new reads. Agent B completes its read.](docs/playground-comparison.png)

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

## Go deeper

| 🔧 Build | 📖 Learn | 🚦 Check |
| --- | --- | --- |
| [Protect a tool](docs/first-protected-tool.md) | [Full guide](docs/guide.md) | [Status](docs/guide.md#status) |
| [Python](docs/python.md) · [Rust](rust/README.md) | [Architecture](ARD.md) | [Threat model](docs/guide.md#deep-dive) |
| [Examples](docs/guide.md#examples--labs) | [Principles](docs/architecture-principles.md) | [Pitfalls](PITFALLS.md) |
