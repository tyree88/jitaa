# JITAA

**Just-in-Time Agent Access** (*formerly Ephemeral Agents*).

**Give an AI agent access to one resource for one task. Revoke it while the agent keeps running.**

```mermaid
flowchart LR
    O(["Owner"]) -->|"approves or revokes"| T
    A["Agent A<br/>retry after revocation"] --x|"denied, 0 provider calls"| T
    B["Agent B<br/>approved"] -->|"allowed"| T
    T{"Protected Tool<br/>checks access"} --> S[("Storage")]
```

The tool checks live authority **twice**: once before calling the provider, and again before releasing a result or committing a write.

> [!IMPORTANT]
> Revocation stops future calls and withholds unreleased results. It cannot recall data already delivered or undo effects already committed, and a write that has already passed its commit check may still land afterwards. See [Limitations](#limitations).

## The problem JITAA solves

A credential that is handed to an agent and not checked again acts like a timed badge. An agent is often given an API key or OAuth access token whose revocation or task status nothing rechecks until it expires or is rotated. OAuth does offer revocation and introspection, but they act on a whole token, and only when the provider implements them and the resource checks on every call. Where nothing rechecks, an operator who cancels Agent A's task at minute 2 of a 5-minute token leaves the agent reading until minute 5. Where agents share a credential, revoking it also stops Agent B's unrelated work.

JITAA is a local authorization layer that runs **beside your agents** in your trusted host (it is not a hosted SaaS service). Your agent keeps its framework, session, and reasoning loop; the **protected tool** checks the live assignment on every call and independently of agent-supplied claims.

### Who it is for

- **Developers who run AI agents against real data** and own the Python program (the *host*) that starts those agents and holds the database, storage, or API credentials.
- **Security and platform reviewers** who need to see, per call, why an agent was allowed or denied.

It is a poor fit today if you need a hosted service, enforcement across several hosts, or protection from an agent that can reach the provider with its own credentials. See [Limitations](#limitations).

**Maturity:** an early, single-host reference implementation at version `0.1.0`, built from source. Its checks use synthetic data on one machine. It makes no production-security or hosted-deployment claim; see [Integrations and verification status](#integrations-and-verification-status) and [Limitations](#limitations).

**New here?** Run the [quickstart](#quickstart-zero-install) (about one minute, Python only), then pick your path in [Start by role](#start-by-role).

## Quickstart (zero install)

Requires **Python 3.12+** as `python3` (check with `python3 --version`) and Git. Clone the repository and run the offline demonstration ([quickstart.py](quickstart.py))—no package installation, Docker, model, or cloud account is needed:

```sh
git clone https://github.com/tyree88/jitaa.git
cd jitaa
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

## Install and demonstrate permission & revocation

> **Package & import names at version `0.1.0`:** This version keeps the existing distribution and module names (`ephemeral-agents`, `import authorization`, `ephemeral-agents-local`, `import ephemeral_agents`, and `EPHEMERAL_ENGINE`) while the repository and brand transition to **JITAA**. Packages are built from source today.

### Path A · Protect a Python read (default Python engine, no runtime dependencies)

Requires **Python 3.12+**. `pip install .` builds from this checkout and fetches its build backend (`setuptools==84.2.1`) from PyPI, so the install needs network access.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python -I -c "from authorization import Authority; print(Authority.__name__)"
```

On Windows PowerShell: `py -3.12 -m venv .venv`, `.venv\Scripts\Activate.ps1`, then run the same `pip install` and import check.

Save this minimal demonstration of an authorized read, wrong-scope denial (`0` provider calls), selective revocation, and independent worker continuation as a file and run it. Without the install, run it from the repository root with `PYTHONPATH=src`.

```python
from time import monotonic
from authorization import Authority

ea = Authority(
    {("owner", "agent-a", "alpha"), ("owner", "agent-b", "alpha")},
    monotonic,
)
handle_a = ea.approve_read("owner", worker="agent-a", resource="alpha", duration=60, request_key="a-1")
handle_b = ea.approve_read("owner", worker="agent-b", resource="alpha", duration=60, request_key="b-1")
channels = {"chan-a": "agent-a", "chan-b": "agent-b"}
storage = {"alpha": {"region": "east", "private": "omit"}, "beta": {"region": "west", "private": "omit"}}
calls = []

def read(channel, handle, target):
    with ea.reading(lambda: channels.get(channel), handle, target):
        calls.append(target)
        return {"region": storage[target]["region"]}

assert read("chan-a", handle_a, "alpha") == {"region": "east"}  # 1 provider call
assert len(calls) == 1

try:
    read("chan-a", handle_a, "beta")  # Wrong resource: denied before provider
except PermissionError as err:
    assert str(err) == "Access denied"
assert len(calls) == 1

ea.close("owner", handle_a, "cancelled")  # Revoke A only
try:
    read("chan-a", handle_a, "alpha")  # Cancelled retry: denied before provider
except PermissionError as err:
    assert str(err) == "Access denied"
assert len(calls) == 1

assert read("chan-b", handle_b, "alpha") == {"region": "east"}  # B continues
assert len(calls) == 2
print("ok", "calls=", calls, "last_denied_reason=", [e["reason"] for e in ea.read_trace() if e["decision"] == "deny"][-1])
```

Expected output:

```text
ok calls= ['alpha', 'alpha'] last_denied_reason= cancelled
```

The host, not `reading()`, does three things in this example, and a real host must keep doing them. `channels` stands in for authentication: resolve the worker from an authenticated channel, never from tool arguments or prompt text. `read` chooses the fields it returns: `reading()` does not validate or filter what the provider returns. The `return` sits inside the `with` block so the release check runs before delivery: do not stream, cache, log or publish the result inside the block.

See [docs/python.md](docs/python.md) for async reads, `ContextVar` framework bindings, `MetadataTool`, public API signatures, and failure diagnostics.

### Path B · Explicit `Task` lifecycle (opt-in Rust engine, `engine="rust"`)

Explicit `Task` grouping and delegated grants (an owner lets one worker request grants for others) require the compiled Rust engine (`engine="rust"`).

Prerequisites: **Python 3.12**, **[rustup](https://rustup.rs)** (installs pinned Rust `1.97.0` from [rust-toolchain.toml](rust-toolchain.toml)), a C linker (`cc`), and Git. The first build downloads from PyPI (`maturin==1.16.0`, `setuptools==84.2.1`), crates.io and the Rust toolchain server.

```sh
BUILD=$(mktemp -d)
git archive HEAD | tar -x -C "$BUILD"
cd "$BUILD"
python3.12 -m venv .venv
.venv/bin/python -m pip install . ./rust/python
.venv/bin/python -I -c "import _rust_authority; print(_rust_authority.BUILD)"
```

> **Why `git archive HEAD` is required (`PFL-198`):** `.gitattributes` substitutes the commit SHA into `src/authorization.py`, `src/_rust_authority.py`, and `rust/python/src/lib.rs` during `git archive`. `src/_rust_authority.py` refuses to start if the three stamps disagree. Installing straight from an unarchived `git clone` leaves the literal placeholder `$Format:%H$`, which cannot detect a mismatched pair.

Note: `ephemeral-agents` packages `authorization` and `_rust_authority` only. Multi-process worker helpers ([workers.py](src/workers.py)) and the Kubernetes status adapter stay in the exported source tree. For a complete `Task`-scoped walkthrough, see [docs/first-protected-tool.md](docs/first-protected-tool.md). It reads a throwaway k3s API server in a container, with made-up Deployments and no pods. It requires Docker. The first run downloads about 90 MB for the API server image, on top of the Rust toolchain and crates, and needs about 1 GB of disk in all. For reproducible wheels and the standalone `ephemeral-service` binary, see [rust/README.md](rust/README.md#build-and-rehearse-both-packages).

## Visual Playground

![Playground recording: the owner approves 2 agents, both read, the owner revokes Agent A, then A is denied and B completes.](docs/playground-revoke.gif)

Requires **Node 26**, **Python 3.12**, macOS or Linux:

```sh
cd apps/playground
npm ci
npm run dev
```

Open <http://127.0.0.1:3100/playground> (or `/operations` for the local MCP gateway and Operations view; `/principles` to run the checks tagged to the 47 principles). See [apps/playground/README.md](apps/playground/README.md).

## Examples

Run the commands from the repository root; the Kubernetes guide builds in its own directory. The first two need only Python 3.12+ and no install.

| Example | Shows | Needs | Run |
| --- | --- | --- | --- |
| Quickstart | Cancel A during a read; A's retry is denied; B continues | Python 3.12+ | `python3 quickstart.py` |
| [Commissioned specialist review](examples/delegation/README.md) | Owner approves one of two proposed targets; one specialist is cancelled, the other finishes. Python engine by default, with a fixed specialist program; on either engine it does not use delegated grants | Python 3.12, macOS or Linux | `python3 -m examples.delegation.demo` |
| [Your first protected tool](docs/first-protected-tool.md) | One `Task`-scoped read of a throwaway k3s API server in a container (real API server, made-up Deployments, no pods) | Python 3.12, rustup, `cc`, Docker, network on first run | Follow the guide |
| [PostgreSQL read and write ledger](examples/postgres/README.md) | Revoke a database read while the agent stays online | Python 3.12, POSIX shell, Docker (first run pulls images) | `examples/postgres/run.sh` (the example's README runs a fixture check first) |

The [guide](docs/guide.md#examples--labs) lists more examples and labs, including the Docker-worker and SPIFFE/SPIRE suites.

## Repository layout

- **Root (`/`):** `README.md`, `LICENSE`, `NOTICE`, `pyproject.toml`, and zero-install `quickstart.py`.
- **`src/` (Python host/core):** `authorization.py` and `_rust_authority.py` (`pip install .`, package `ephemeral-agents`), plus local repo helpers (`workers.py`, `_sqlite_approval.py`, `_sqlite_history.py`).
- **`rust/` (opt-in native engine):** Compiled policy core, PyO3 extension (`rust/python`, `engine="rust"` for `Task` lifecycle), and standalone host process (`rust/service`, `ephemeral-service`).
- **`sdk/` (optional worker clients):** [`sdk/python/`](sdk/python/README.md) (`ephemeral-agents-local`) and single-file [`sdk/js/client.mjs`](sdk/js/README.md) connecting workers to the local loopback MCP gateway or `ephemeral-service`; hold no policy or credentials.
- **`examples/` (minimal integrations):** `task/` (`k3s` read), `postgres/` (write ledger), and `delegation/` (in-host specialist review; not delegated grants).
- **`apps/playground/` (reference app):** Next.js Playground, Operations UI, and local `127.0.0.1` MCP gateway.
- **`lab/`, `docs/`, `tests/`, `tools/local_ci/`:** Identity fixture, user/API guides and principles, offline/parity/container test suites, and legacy private-VM CI controller helpers (hosted CI uses `.github/workflows/`).

*Protocol limits:* MCP support today is the local `127.0.0.1` loopback gateway in `apps/playground/` (not remote/hosted MCP), and `examples/delegation/` routes specialists inside one host (not cross-service A2A).

## Architecture and trust model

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

## Integrations and verification status

How to read the statuses:

- **Checked in CI** means a check for that layer is defined in [.github/workflows/offline.yml](.github/workflows/offline.yml) (`acceptance`, `rust-decisions`, `rust-python-binding`, `postgres`, `playground`), which runs on every pull request and on pushes to `dev` and `main`. The label says a check exists, not that a run passed. The check holds for a given commit only when that commit's workflow run passes; this README records no run, so check the repository's Actions tab for the commit you use.
- **Checked in release workflow** runs on pull requests to `main` and passes only from `dev` ([release.yml](.github/workflows/release.yml)). The `--record` matrix runs under **Matrix recorded on real containers** (recorded at `c55a23d8`, see [docs/adapter-matrix.md](docs/adapter-matrix.md)) are run by hand.
- **Experimental / opt-in** and **Future / not proven** rows are not verified claims for version `0.1.0`.
- Every check uses synthetic data on one host. None of them is a production-security or hosted-deployment claim.
- You can reproduce the Python core checks yourself with `python3 -m unittest discover -s tests -v` (see [CONTRIBUTING.md](CONTRIBUTING.md)).

| Layer | Status at version `0.1.0` | Where to look |
| --- | --- | --- |
| Python core (`engine="python"`), SQLite / signed-SQLite recovery | **Checked in CI** (`acceptance` job) | [docs/python.md](docs/python.md) · [docs/sqlite-recovery.md](docs/sqlite-recovery.md) |
| Rust extension (`engine="rust"`), Tasks, nested tasks, chains, delegated grants | **Checked in CI** (`rust-decisions`, `rust-python-binding`; in-memory only) | [rust/README.md](rust/README.md) · [docs/rust-m9-compatibility.md](docs/rust-m9-compatibility.md) |
| Standalone Rust service (`ephemeral-service`), Python (`ephemeral-agents-local`) & JS clients | **Checked in CI** (`rust-decisions`; reads & findings only) | [sdk/python/README.md](sdk/python/README.md) · [rust/README.md](rust/README.md#the-rust-host-as-a-process) |
| Playground, Operations UI & local loopback MCP gateway | **Checked in CI** (`playground` job; synthetic/loopback) | [apps/playground/README.md](apps/playground/README.md) · [docs/operations-acceptance.md](docs/operations-acceptance.md) |
| Kubernetes Deployment status read (`k3s`) & PostgreSQL 17.10 write ledger | **Matrix recorded on real containers** (recorded at `c55a23d8`; `first_tool.py` k3s read and `examples/postgres/run.sh` direct checks are in `offline.yml`; both `--record` matrix runs are manual) | [docs/adapter-matrix.md](docs/adapter-matrix.md) · [docs/first-protected-tool.md](docs/first-protected-tool.md) · [examples/postgres/README.md](examples/postgres/README.md) |
| Docker container workers & single-host SPIFFE/SPIRE mTLS lab | **Checked in release workflow** (`release.yml`, `dev` → `main` PRs) | [lab/README.md](lab/README.md) · [tests/docker_suite.py](tests/docker_suite.py) |
| Local Qwen model-driven specialist review (`examples/delegation`) & research-layer primitives (P09, P29, P33–P36, P38–P43) | **Experimental / opt-in** | [examples/delegation/EVALUATION.md](examples/delegation/EVALUATION.md) · [docs/architecture-principles.md](docs/architecture-principles.md) |
| Remote/hosted MCP, enterprise OAuth/WAG federation, GKE/cloud deployment, multi-host revocation, Rust default switch (`#143`), Rust SQLite (`#139`), supervisor agent (`#269`), simplified Python/Rust integration API (`#378`, proposed) | **Future / not proven** | [PRD.md](PRD.md) · [docs/guide.md#status](docs/guide.md#status) |

## Limitations

- **No recall of delivered data or committed effects.** Cancellation stops subsequent calls and withholds unreleased results only.
- **Python is the default engine.** `Authority()` defaults to `engine="python"` (per-assignment grants). Explicit `Task` lifecycle and delegated grants require `engine="rust"`. The `examples/delegation` review runs on the Python engine by default and, on either engine, does not use delegated grants.
- **Rust is in-memory only.** `engine="rust"` and `ephemeral-service` keep state in memory; restarting ends all live handles. SQLite persistence (`#139`) is Python-only today.
- **Mediated access, not revoked provider tokens.** Kubernetes and PostgreSQL adapters keep host credentials valid after a task ends; enforcement lives at the host/tool boundary.
- **A write past its commit check can land after access ends.** Expiry does not wait for such a write, and no test bounds how late it lands. On both engines, cancellation, completion, surrender, restriction and suspension (and ending a `Task` on the Rust engine) wait up to `COMMIT_WAIT` (2 s) for it. That bounds the host's wait, not the effect: on a store without `revoke` the ending is then acknowledged, the write is kept as a failure, and it may still land later. A store that offers `revoke` is asked to refuse the write; access still ends, but the ending call, except a worker's surrender, raises `Unconfirmed` until the store reports the outcome ([P07](docs/architecture-principles.md#p07)).
- **Single-host local reference.** Not a multi-tenant hosted platform, sandbox for hostile host code, or cross-host revocation service.

## Start by role

| You are | Go to |
| --- | --- |
| New developer | [Quickstart above](#quickstart-zero-install) · [Full guide](docs/guide.md) |
| Python integrator | [docs/python.md](docs/python.md) · [docs/first-protected-tool.md](docs/first-protected-tool.md) |
| Agent / SDK integrator | [sdk/python/README.md](sdk/python/README.md) · [sdk/js/README.md](sdk/js/README.md) · [apps/playground/README.md](apps/playground/README.md) |
| Security evaluator | [SECURITY.md](SECURITY.md) · [ARD.md](ARD.md) · [docs/adapter-matrix.md](docs/adapter-matrix.md) · [PITFALLS.md](PITFALLS.md) |
| Stakeholder | [PRD.md](PRD.md) · [docs/architecture-principles.md](docs/architecture-principles.md) · [docs/operations-acceptance.md](docs/operations-acceptance.md) |
| Contributor | [CONTRIBUTING.md](CONTRIBUTING.md) · [AGENTS.md](AGENTS.md) · [Issue flow](docs/agents/issue-tracker.md) · [SPEC.md](SPEC.md) · [BUILD_PLAN.md](BUILD_PLAN.md) |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for prerequisites, local checks and the pull-request flow. Report suspected vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes, not in a public issue.

## License

Licensed under the **Apache License, Version 2.0**. See [LICENSE](LICENSE) and [NOTICE](NOTICE) (including preserved third-party notices for embedded fonts and diagram generator metadata in `docs/*.svg`, and external Rust crates linked into compiled native builds).
