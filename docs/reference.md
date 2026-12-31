# Install paths, repository layout and verification status

This page holds the detail behind the [README](../README.md). Run its commands from the repository root.

## Install and demonstrate permission & revocation

> **Package and import names:** the library is `jitaa` (`from jitaa import Authority`), the agent client is `jitaa-client` (`from jitaa_client import Agent`) and the optional Rust engine is `jitaa-rust`. They were `ephemeral-agents`, `ephemeral-agents-local` and `ephemeral-authorization-python` until this change, and the old names no longer work. The setting `EPHEMERAL_ENGINE` and the program `ephemeral-service` keep their names. Packages are built from source today.

### Path A · Protect a Python read (default Python engine, no runtime dependencies)

Requires **Python 3.12+**. `pip install .` builds from this checkout and fetches its build backend (`setuptools==84.2.1`) from PyPI, so the install needs network access.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python -I -c "from jitaa import Authority; print(Authority.__name__)"
```

On Windows PowerShell: `py -3.12 -m venv .venv`, `.venv\Scripts\Activate.ps1`, then run the same `pip install` and import check.

Save this minimal demonstration of an authorized read, wrong-scope denial (`0` provider calls), selective revocation, and independent worker continuation as a file and run it. Without the install, run it from the repository root with `PYTHONPATH=src`.

```python
from time import monotonic
from jitaa import Authority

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

See [docs/python.md](python.md) for async reads, `ContextVar` framework bindings, `MetadataTool`, public API signatures, and failure diagnostics.

### Path B · Explicit `Task` lifecycle (opt-in Rust engine, `engine="rust"`)

Explicit `Task` grouping and delegated grants (an owner lets one worker request grants for others) require the compiled Rust engine (`engine="rust"`).

Prerequisites: **Python 3.12**, **[rustup](https://rustup.rs)** (installs pinned Rust `1.97.0` from [rust-toolchain.toml](../rust-toolchain.toml)), a C linker (`cc`), and Git. The first build downloads from PyPI (`maturin==1.16.0`, `setuptools==84.2.1`), crates.io and the Rust toolchain server.

```sh
BUILD=$(mktemp -d)
git archive HEAD | tar -x -C "$BUILD"
cd "$BUILD"
python3.12 -m venv .venv
.venv/bin/python -m pip install . ./rust/python
.venv/bin/python -I -c "from jitaa import _rust_authority; print(_rust_authority.BUILD)"
```

> **Why `git archive HEAD` is required (`PFL-198`):** `.gitattributes` substitutes the commit SHA into `src/jitaa/authorization.py`, `src/jitaa/_rust_authority.py`, and `rust/python/src/lib.rs` during `git archive`. `src/jitaa/_rust_authority.py` refuses to start if the three stamps disagree. Installing straight from an unarchived `git clone` leaves the literal placeholder `$Format:%H$`, which cannot detect a mismatched pair.

Note: the `jitaa` package holds the authority only (`src/jitaa/`). Multi-process worker helpers ([workers.py](../src/workers.py)) and the Kubernetes status adapter stay in the exported source tree. For a complete `Task`-scoped walkthrough, see [docs/first-protected-tool.md](first-protected-tool.md). It reads a throwaway k3s API server in a container, with made-up Deployments and no pods. It requires Docker. The first run downloads about 90 MB for the API server image, on top of the Rust toolchain and crates, and needs about 1 GB of disk in all. For reproducible wheels and the standalone `ephemeral-service` binary, see [rust/README.md](../rust/README.md#build-and-rehearse-both-packages).

## Guided Playground

![Playground recording: the owner approves 2 agents, both read, the owner revokes Agent A, then A is denied and B completes.](playground-revoke.gif)

With the dashboard running, open <http://127.0.0.1:3100/playground> for a scripted run with synthetic inventory, or `/principles` to run the checks tagged to the 47 principles. See [dashboard/README.md](../dashboard/README.md).

## Repository layout

- **Root (`/`):** `README.md`, `LICENSE`, `NOTICE`, `pyproject.toml`, and zero-install `quickstart.py`.
- **`src/` (Python host/core):** the package `jitaa` in `src/jitaa/` (`pip install .`), plus local repo helpers (`workers.py`, `_sqlite_approval.py`, `_sqlite_history.py`).
- **`rust/` (opt-in native engine):** Compiled policy core, PyO3 extension (`rust/python`, `engine="rust"` for `Task` lifecycle), and standalone host process (`rust/service`, `ephemeral-service`).
- **`sdk/` (optional worker clients):** [`sdk/python/`](../sdk/python/README.md) (`jitaa-client`) and single-file [`sdk/js/client.mjs`](../sdk/js/README.md) connecting workers to the MCP gateway or `ephemeral-service`; hold no policy or credentials.
- **`examples/` (minimal integrations):** `task/` (`k3s` read), `postgres/` (write ledger), and `delegation/` (in-host specialist review; not delegated grants).
- **`dashboard/`:** the Next.js app. `app/` holds the pages: `operations/` is the dashboard and `(demos)/` the guided demos (`/playground`, `/principles`, `/recovery`). `features/` holds what the dashboard does, one folder each for `agents`, `approvals`, `connections`, `history`, `live-graph`, `overview` and `investigations`. `ui/` holds the parts that they share, such as the button and the field. `server/` holds the local `127.0.0.1` MCP gateway, the API and the agents.
- **`dev-docs/`:** product requirements, architecture requirements, specification, build plan, pitfalls and the records of the Rust work.
- **`lab/`, `docs/`, `tests/`, `tools/local_ci/`:** Identity fixture, user/API guides and principles, offline/parity/container test suites, and the local CI controller that runs the maintainer's `dev` checks.

*Protocol limits:* MCP support today is the gateway in `dashboard/`, on loopback or as [one container behind HTTPS](deploy.md) (not a hosted service), and `examples/delegation/` routes specialists inside one host (not cross-service A2A).

## Integrations and verification status

How to read the statuses:

- **Checked in CI** means a check for that layer is defined in [.github/workflows/offline.yml](../.github/workflows/offline.yml) (`acceptance`, `rust-decisions`, `rust-python-binding`, `postgres`, `playground`), which runs on every pull request and on pushes to `dev` and `main`. The label says a check exists, not that a run passed. The check holds for a given commit only when that commit's workflow run passes; this README records no run, so check the repository's Actions tab for the commit you use.
- **Checked in release workflow** runs on pull requests to `main` and passes only from `dev` ([release.yml](../.github/workflows/release.yml)). The `--record` matrix runs under **Matrix recorded on real containers** (recorded at `c55a23d8`, see [docs/adapter-matrix.md](adapter-matrix.md)) are run by hand.
- **Experimental / opt-in** and **Future / not proven** rows are not verified claims for version `0.1.0`.
- Every check uses synthetic data on one host. None of them is a production-security or hosted-deployment claim.
- You can reproduce the Python core checks yourself with `python3 -m unittest discover -s tests -v` (see [CONTRIBUTING.md](../CONTRIBUTING.md)).

| Layer | Status at version `0.1.0` | Where to look |
| --- | --- | --- |
| Python core (`engine="python"`), SQLite / signed-SQLite recovery | **Checked in CI** (`acceptance` job) | [docs/python.md](python.md) · [docs/sqlite-recovery.md](sqlite-recovery.md) |
| Rust extension (`engine="rust"`), Tasks, nested tasks, chains, delegated grants | **Checked in CI** (`rust-decisions`, `rust-python-binding`; in-memory only) | [rust/README.md](../rust/README.md) · [dev-docs/rust-m9-compatibility.md](../dev-docs/rust-m9-compatibility.md) |
| Standalone Rust service (`ephemeral-service`), Python (`jitaa-client`) & JS clients | **Checked in CI** (`rust-decisions`; reads & findings only) | [sdk/python/README.md](../sdk/python/README.md) · [rust/README.md](../rust/README.md#the-rust-host-as-a-process) |
| Playground, Operations UI & local loopback MCP gateway | **Checked in CI** (`playground` job; synthetic/loopback) | [dashboard/README.md](../dashboard/README.md) · [docs/operations-acceptance.md](operations-acceptance.md) |
| Kubernetes Deployment status read (`k3s`) & PostgreSQL 17.10 write ledger | **Matrix recorded on real containers** (recorded at `c55a23d8`; `first_tool.py` k3s read and `examples/postgres/run.sh` direct checks are in `offline.yml`; both `--record` matrix runs are manual) | [docs/adapter-matrix.md](adapter-matrix.md) · [docs/first-protected-tool.md](first-protected-tool.md) · [examples/postgres/README.md](../examples/postgres/README.md) |
| Docker container workers & single-host SPIFFE/SPIRE mTLS lab | **Checked in release workflow** (`release.yml`, `dev` → `main` PRs) | [lab/README.md](../lab/README.md) · [tests/docker_suite.py](../tests/docker_suite.py) |
| Local Qwen model-driven specialist review (`examples/delegation`) & research-layer primitives (P09, P29, P33–P36, P38–P43) | **Experimental / opt-in** | [examples/delegation/EVALUATION.md](../examples/delegation/EVALUATION.md) · [docs/architecture-principles.md](architecture-principles.md) |
| Dashboard in a container for one team, apps on other machines | **Partly checked in CI** (`playground` job: settings, sign-in, app keys). The image, HTTPS and an app in its own container were run by hand. | [deploy.md](deploy.md) |
| Hosted multi-tenant MCP, enterprise OAuth/WAG federation, GKE/cloud deployment, multi-host revocation, Rust default switch (`#143`), Rust SQLite (`#139`), supervisor agent (`#269`), simplified Python/Rust integration API (`#378`, proposed) | **Future / not proven** | [PRD.md](../dev-docs/PRD.md) · [docs/guide.md#status](guide.md#status) |

## How JITAA decides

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

**Trust boundary:** The host, verifier, authority, clock, and protected tool are trusted. In a mediated deployment, the tool holds standing provider privilege as an outer bound. Compromise of the host or direct worker access to provider credentials bypasses JITAA. Full contract: [ARD.md](../dev-docs/ARD.md) and [SPEC.md](../dev-docs/SPEC.md).

## Limits in detail

The [README](../README.md#limitations) has the short version.

- **Records of decisions are kept in memory**, in the library and in the dashboard. A restart loses them. The dashboard keeps a history of approvals, calls and ends on disk, but it is not a signed audit log.
- **No recall of delivered data or committed effects.** Cancellation stops subsequent calls and withholds unreleased results only.
- **Every check uses synthetic data on one host.** None of them is a claim that JITAA is ready for production.
- **Python is the default engine.** `Authority()` defaults to `engine="python"` (per-assignment grants). Explicit `Task` lifecycle and delegated grants require `engine="rust"`. The `examples/delegation` review runs on the Python engine by default and, on either engine, does not use delegated grants.
- **Rust is in-memory only.** `engine="rust"` and `ephemeral-service` keep state in memory; restarting ends all live handles. SQLite persistence (`#139`) is Python-only today.
- **Mediated access, not revoked provider tokens.** Kubernetes and PostgreSQL adapters keep host credentials valid after a task ends; enforcement lives at the host/tool boundary.
- **A write past its commit check can land after access ends.** Expiry does not wait for such a write, and no test bounds how late it lands. On both engines, cancellation, completion, surrender, restriction and suspension (and ending a `Task` on the Rust engine) wait up to `COMMIT_WAIT` (2 s) for it. That bounds the host's wait, not the effect: on a store without `revoke` the ending is then acknowledged, the write is kept as a failure, and it may still land later. A store that offers `revoke` is asked to refuse the write; access still ends, but the ending call, except a worker's surrender, raises `Unconfirmed` until the store reports the outcome ([P07](architecture-principles.md#p07)).
- **One host decides.** Not a multi-tenant hosted platform, sandbox for hostile host code, or cross-host revocation service.
