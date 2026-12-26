# Ephemeral Agents

**Stop one task without stopping the agent.** An agent may need access to the same system for several jobs. Ephemeral Agents lets the owner withdraw permission for one job while the others continue.

For example, one worker reads bucket alpha for Task A and bucket beta for Task B. End A while its read is in progress. In the [Rust test for #256](tests/rust_binding_suite.py#L327-L349), the tool withholds A's pending answer, rejects its retry before contacting storage and still returns B's answer to the same running worker.

## How access works

The owner gives a verified worker a **grant** for a specific action, resource and time. A Task groups grants so they can end together. A handle is a secret reference to a grant. It cannot prove who is asking.

The agent chooses what to try. A trusted tool checks the rules before calling the provider and again before releasing a protected result. This keeps permission decisions independent of model output. Revocation can block future calls and withhold pending results on that path. It cannot undo a write the provider accepted, take back delivered data or control direct access outside the tool.

## What you can try

- **Released on `main`.** [Release #317](https://github.com/tyree88/ephemeral-agents/pull/317) is a private reference implementation for one trusted host. Start with the [Python quickstart](#use-the-python-library) below. It demonstrates assignment cancellation with synthetic data. Python is the default engine. Select [Rust](rust/README.md#run-the-protected-tool-with-rust) for explicit Tasks. The goal is one set of enforcement rules across languages, with [client libraries](sdk/python/README.md) that let existing agents call the host. [Coverage varies by route](docs/rust-m9-compatibility.md), including who verifies the worker.
- **On `dev`.** [Your first protected tool](https://github.com/tyree88/ephemeral-agents/blob/dev/docs/first-protected-tool.md) uses Rust, two workers and a disposable Kubernetes API server without a model. Its audit log shows one allowed request, zero for the wrong resource, zero after ending A and one for B. Check [dev verification](https://github.com/tyree88/ephemeral-agents/actions/workflows/offline.yml?query=branch%3Adev) separately from releases.
- **Operations.** In the [dashboard](examples/example-app/README.md), local evaluation leaves the owner unverified. With owner verification configured, [the dev change for #203](https://github.com/tyree88/ephemeral-agents/pull/338) checks commands after reading the body and polls open streams every 15 seconds. A stalled verifier can delay closure beyond 15 seconds. Polling does not recheck work already admitted. Track [post-merge verification](https://github.com/tyree88/ephemeral-agents/issues/203).
- **Next.** Prove more integrations, give owners a clear view of who can do what, then let a [supervisory agent](PRD.md#long-term-product-direction) recommend where to intervene under the same rules. Fleet supervision remains a goal. The [Notion trial](https://github.com/tyree88/ephemeral-agents/issues/340) stopped at link validation before contacting the provider, so it gives no live verdict.

**Contributing?** Read [AGENTS.md](AGENTS.md), check [Next work and ownership](docs/agents/issue-tracker.md), then branch from current `dev` for an authorized issue. See [principles](docs/architecture-principles.md), [pitfalls](PITFALLS.md), [architecture](ARD.md), [requirements](PRD.md), [spec](SPEC.md), [build plan](BUILD_PLAN.md) and [verification evidence](#what-has-been-verified).

Experiments on the product, such as the live red team, are in [ephemeral-agents-lab](https://github.com/tyree88/ephemeral-agents-lab), a separate repository.

## Use the Python library

From a source checkout, use Python 3.12 or newer. The Python core runs locally without a cloud account, database or model. Installation from source downloads setuptools 84.2.1 at build time. These commands use a new environment on macOS or Linux.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python -I -c "from authorization import Authority; print(Authority.__name__)"
python quickstart.py
```

On Windows use `py -3.12 -m venv .venv` and activate with `.venv\Scripts\Activate.ps1` in PowerShell. The isolated import prints `Authority` and verifies the installation outside the source import path. The quickstart runs the local checkout. Expect one withheld result, zero calls on retry and a successful independent read.

For an offline install, run `python -m pip install --no-index path/to/the-wheel.whl` with the actual wheel path. For a tool with a real provider, a proved worker and a Task that you can end, follow [Your first protected tool](docs/first-protected-tool.md). The [Python guide](docs/python.md) covers direct async reads, framework bindings and decision traces. The package name is `ephemeral-agents` and the import name is `authorization`. The [gateway client](sdk/python/README.md) is a separate package, `ephemeral-agents-local`, that connects an agent to the local dashboard.

### Adapt a real tool

Save the following as `example.py` and run `python example.py`. The program reads once, revokes the assignment and prints `Access denied` on retry. In your app, replace the channel lookup with live identity verification and the dictionary lookup with your existing provider call. Keep the provider’s own permission checks. Validate the returned resource and filter its fields inside the guard. Deliver only after the guard exits. This example uses an in-memory authority. Revoking access cannot retract data already delivered.

One trusted host owns one read operation. Use a distinct authority for each contract. Policy tuples are (owner, worker, resource). Use stable opaque aliases of 1–64 lowercase letters, digits, underscores or hyphens, starting with a letter or digit. Never use secrets or personal data. The host chooses the identity from an authenticated channel, never from tool input.

```python
from time import monotonic
from authorization import Authority

ea = Authority({("owner", "agent", "item")}, monotonic)
handle = ea.approve_read("owner", worker="agent", resource="item",
                         duration=60, request_key="job-1")

def read(channel, target):
    with ea.reading(lambda: channels.get(channel), handle, target) as request_id:
        row = storage[target]
        return {"region": row["region"]}

channel = object()
channels = {channel: "agent"}
storage = {"item": {"region": "east", "private": "omit"}}
assert read(channel, "item") == {"region": "east"}
ea.close("owner", handle, "cancelled")
try:
    read(channel, "item")
except PermissionError:
    print("Access denied")
else:
    raise AssertionError("Expected cancellation")
assert ea.read_trace()[-1]["reason"] == "cancelled"
```

Duration is in seconds. Reuse the request key for a retry of the same approval. Use different keys for independent assignments. The helper fixes the operation to metadata.read and the recipient to the worker. The equivalent explicit call is `ea.approve("owner", worker="agent", recipient="agent", action="metadata.read", resource="item", duration=60, request_key="job-1")`. Never share this authority with another tool. Keep approval, cancellation, handles and traces private to the host.

## Test the product

From the checkout root, run the focused tests with the same environment. They exercise the documented examples, simultaneous reads, cancellation, session loss and task cleanup.

```sh
python -m unittest discover -s tests -p "test_read_bindings.py"
python -m unittest discover -s tests -p "test_quickstart.py"
```

Run `python -m unittest discover -s tests` for the full Python suite. You can also run [quickstart.py](quickstart.py) directly from the checkout with just Python. Compare the observed calls with this table.

| Attempt | Finding | New provider calls |
|---|---|---|
| A, cancelled inside the provider | Withheld | 1 |
| A, same handle again | Withheld | 0 |
| B, same resource | Region east | 1 |

Four concepts carry the example. The **owner** chooses the scope. A **worker** proves its identity on a trusted channel. The **assignment** binds that worker to a resource and a deadline. The **tool** controls both storage and delivery.

1. Create one `Authority` for the existing read operation. Give it the allowed owner, worker and resource tuples and a trusted clock.
2. Call `approve_read` as the authenticated owner. Use the same key for a retry. Keep the handle in the trusted host and pass only public arguments to the worker.
3. Put the provider call and output validation inside `with authority.reading(verify, handle, resource)`. The verifier resolves the current channel on entry and exit. A return inside the block waits for the release check.
4. Call `close` with `"cancelled"` or `"completed"`. Other assignments remain usable. The worker can stay running.

To adapt [protect](quickstart.py), replace the synthetic channel lookup and provider. Keep the owner controls private. Pass the checked resource directly to storage. Filter to your approved schema before returning. Never stream, publish or cache results inside the block. Map exceptions to a generic denial at your worker boundary. An admitted call can still finish.

The guard is for one trusted, host-defined read contract per authority. It cannot inspect an arbitrary tool’s output. Use [MetadataTool](authorization.py) for built-in message validation, field filtering and versioned adapters. Set `Authority(..., projection="status")` to select status explicitly. Otherwise the first tool sets the default once, and approvals made before it take that field. Later tools can omit the field or assert the same default. A policy change affects only fresh approvals.

See the [22-story acceptance record](docs/issue-1.md) and the [SQLite compatibility check](docs/sqlite-recovery.md#check-compatibility-before-opening-a-v1-store).

![Playground showing Agent A revoked with zero new reads while Agent B completes its read](docs/playground-comparison.png)

*Playground view: **Agent A** was revoked mid-run and blocked from reading storage; **Agent B** kept its own approval and delivered a finding.*

---

## The problem & how it works

A standard access token is like a timed badge: once issued, it stays valid until it expires.

- **9:00** — An operator gives an agent 5 minutes to inspect bucket `alpha` (token valid until 9:05).
- **9:02** — The operator cancels the task, while the agent stays online.
- **9:03** — If the tool only checks the badge signature and expiry, the read still succeeds. With Ephemeral Agents, the tool checks the **live assignment** and denies `alpha` immediately—while another agent with its own approval keeps working.

```mermaid
sequenceDiagram
    participant Owner
    participant Agent as Agent A
    participant Tool as Protected Tool
    participant Auth as Authority
    participant Store as Storage (alpha)

    Owner->>Auth: Approve Agent A for alpha (5 min)
    Auth-->>Agent: Opaque handle (not a password)

    Note over Agent,Store: 9:01 — Task active
    Agent->>Tool: Read alpha (handle)
    Tool->>Auth: Check #1: Caller + handle + scope active?
    Auth-->>Tool: Allow
    Tool->>Store: Read metadata
    Store-->>Tool: Region = east
    Tool->>Auth: Check #2: Still active for this recipient?
    Auth-->>Tool: Allow
    Tool-->>Agent: Return region

    Note over Owner,Auth: 9:02 — Owner cancels assignment
    Owner->>Auth: Cancel Agent A's assignment

    Note over Agent,Store: 9:03 — Agent A stays online and retries
    Agent->>Tool: Read alpha (handle)
    Tool->>Auth: Check #1: Active?
    Auth-->>Tool: Deny (cancelled)
    Tool-->>Agent: Denied (0 storage reads)

    opt Restart the local authority
        Note over Tool,Auth: Retire old handles and execution bindings
        alt Default memory
            Note over Auth: No prior history
        else SQLite experiment
            Note over Auth: Replay journal and compare rows
            Note over Auth: Block work on disagreement
        end
        Agent->>Tool: Present old handle
        Tool-->>Agent: Denied (0 storage reads)
    end
```

**Three rules behind the flow:**

1. **Prompt names prove nothing.** The host verifies caller identity via a trusted channel (pipe, Unix socket, or platform identity), never a name claimed by an LLM.
2. **Handles aren't bearer passwords.** An opaque task handle binds one verified agent, operation, resource, and deadline (`1–300` s locally). Copying it to another worker grants zero reads.
3. **Check twice at the tool.** Check *before* calling storage (`0` reads if cancelled), and check *again* before returning the result (so a mid-read cancellation withholds data)—independent of agent framework or cloud provider.

---

## Try it locally

### 1. Visual Playground (Node 26 + Python 3.12 on macOS/Linux)

```sh
cd examples/example-app
npm ci
npm run dev
```

If port 3100 is busy, use `PORT=3187 npm run dev` and open the same paths on port 3187.

For local source discovery, see [Operations setup](examples/example-app/README.md#start-here). To connect your own agent, use the [Python SDK](sdk/python/README.md) or a standard Streamable HTTP MCP client with the [local enforcement gateway](examples/example-app/README.md#mcp-enforcement-gateway). The [live graph](http://127.0.0.1:3100/operations?view=live-graph) shows individual calls, approvals and revocations.

The home page opens [Investigations](http://127.0.0.1:3100/operations) for the [local Kubernetes cluster](examples/example-app/README.md#local-kubernetes-setup). To try the guided example without a cluster, follow these steps.

1. Open [the local Playground](http://127.0.0.1:3100/playground) and click **Start investigation** (launches two independent workers, **Agent A** and **Agent B**, against the same resource).
2. Approve both agents and run both checks.
3. **Revoke A**, retry both checks, and watch **A** get denied (`0` new reads) while **B** completes.
4. Click **Reapprove A** to see the same running worker resume with a fresh assignment.

Switch **Example** between **storage region review**, **release readiness**, and **order fulfillment**, then try **Live Qwen** for any of the three. Compare a 24-hour backup with a 32-hour backup, or request three units when only two are available. Watch which findings the host can verify before you publish. Only storage needs Docker for live runs. See [Walkthrough & limits](examples/example-app/README.md) and the [Playground architecture diagram](docs/playground.svg).

Select **Principles** to run the local tests behind each of the [47 principles](docs/architecture-principles.md). A proposal without an implementation reports that a check is required.

### 2. Compare restart behavior

The default Playground uses memory. For a separate experiment, choose **Explore SQLite recovery** from the start screen. Follow the [four recovery steps](docs/sqlite-recovery.md#run-the-playground-check). The old receipt survives a host restart. The replacement worker gets no access until the owner approves a new assignment.

### 3. Offline checks (Python 3.12 on macOS or Linux)

From the repository root, run the default memory contract first, then the full [offline suite](.github/workflows/offline.yml). The suite uses temporary SQLite files through Python’s standard library. Neither command needs Cargo, a database server, Docker or model weights.

```sh
PYTHONPATH=tests python3 -B -m unittest test_authorization.AuthorizationTests -v
python3 -m unittest discover -s tests -v
```

To read the core implementation, start with [the example approval](tests/approval.example.json), then [the tool](authorization.py) and [the acceptance tests](tests/test_authorization.py).

The host uses Python by default. With the [optional Rust binding](rust/README.md#run-the-protected-tool-with-rust), the host can select `engine="rust"`. The Rust host then decides every call from its own memory: approvals, state, restrictions, read limits and shared pools, adapters, failure reviews, required narrower operations, guarded reads and writes, a worker's own status, surrender and discovery, requests under a preapproval, cases for broader authority and offers, launch and bind checks, and each audit record. What Python still runs can refuse a call and can never allow one ([which checks](rust/README.md#run-the-protected-tool-with-rust)). On some routes Python or JavaScript still decides which worker asks, and Rust trusts that answer ([which routes](docs/rust-m9-compatibility.md#what-still-runs-on-python-only)). The trusted Python process still supplies the provider, the store, the clock and the log. Messages between agents have their own [Rust mediator](rust/README.md#messages-between-agents-in-the-rust-host), and disclosure has its own [Rust gate](rust/README.md#disclosure-in-the-rust-host). The SQLite store has no Rust engine. The examples use Python by default. The Docker, SPIRE, PostgreSQL and Playground suites [run on either engine](rust/README.md#run-the-integration-suites-on-rust).

Try the [broken SDK example](rust/README.md#try-the-broken-sdk) to see what a client receives when it keeps trusting a cancelled approval. The test-only control leaks a synthetic marker. The protected tool withholds it while a second worker continues reading.

---

## What cancellation changes

The [cancellation sequence and its frozen control](https://github.com/tyree88/ephemeral-agents/blob/8aef6479461aac3ecea713ef9e91f40289900b52/tests/test_authorization.py#L233-L278) use two online workers, a simulated clock and a 300-second approval for `metadata.read` on `alpha`. The trace below needs no OAuth issuer.

| Elapsed | Caller | Assignment | Decision | New provider calls |
| ---: | --- | --- | --- | ---: |
| 0 s | Worker A | 1 | Allow read and release | 1 |
| 120 s | Operator | 1 | Cancel | 0 |
| 120 s | Worker A | 1 | Deny at invocation · `cancelled` | **0** |
| 120 s | Worker B | 2 | Allow read and release | 1 |
| 120 s | Worker A | 3 | Allow read and release | 1 |

Checking only approval-time permissions makes **`1, 1, 1, 1`** calls across those four attempts. Live checks make **`1, 0, 1, 1`**. The [in-flight cancellation test](https://github.com/tyree88/ephemeral-agents/blob/8aef6479461aac3ecea713ef9e91f40289900b52/tests/test_authorization.py#L280-L304) pauses a read and verifies that the second check withholds the result. The [scope test](https://github.com/tyree88/ephemeral-agents/blob/8aef6479461aac3ecea713ef9e91f40289900b52/tests/test_authorization.py#L157-L169) verifies that substituting `beta` for `alpha` adds zero calls. Request IDs link decisions to provider calls without recording handles or payloads.

Writes follow the same rule. An owner can approve `metadata.write` for one bucket. The store stages the worker's value where no one can see it, and the tool checks the live assignment again before it commits. If the owner cancels, or the deadline passes, while the value is staged, the store aborts it and nothing is written. Any ending other than expiry that arrives after that second check waits up to two seconds for the commit to finish. While it waits, the assignments that it covers start nothing new and release nothing pending ([PFL-254](PITFALLS.md#local-authorization)). A restriction or suspension also waits for a commit under an assignment that was approved during its wait. If it finishes in time, no write lands after the owner is told the assignment ended. A commit that cannot be shown to have finished in time (the wait ran out, the deadline passed, the clock could not be read or the SQLite host was fenced) gives the worker `Access denied` instead of a receipt, and the host records it as quarantined for review. A store that can refuse a write closes that gap for every ending but expiry: the [PostgreSQL store](examples/postgres/store.py) decides whether the write or its cancellation came first, and the owner gets `Unconfirmed` while the answer is unknown. A read approval cannot write and a write approval cannot read. See the [write cases](tests/test_authorization.py), the [PostgreSQL cases](examples/postgres/test_cancel.py) and [T33–T35](SPEC.md).

The owner is not the only one who can stop work. A named steward can restrict a resource in an emergency, which ends every assignment on it at once, or suspend it; once the steward lifts the suspension, only each assignment's owner can resume it ([P31](docs/architecture-principles.md#p31), [P32](docs/architecture-principles.md#p32)). A worker can surrender its own assignment early. On the SQLite store, a restriction can also be kept in a separate registry file, written before the journal, so it holds when the journal write fails and after a restart ([P22](docs/architecture-principles.md#p22)). The registry serves one host.

## Scope: the core and the research layer

**The core** is one worker, one assignment, one resource, from approval to end. The tool checks the live assignment when the worker calls it, and again before the effect leaves the host: before a read's result is released, or before a write commits. The core claim rests on these checks and the principles that serve them.

**The research layer** covers how agents share what they learn and work with each other: retained findings, conversations, inference and relay limits, declassification, discovery, escalation, specialists, handoff and obligations ([P09](docs/architecture-principles.md#p09), [P29](docs/architecture-principles.md#p29), [P33–P36](docs/architecture-principles.md#p33), [P38–P43](docs/architecture-principles.md#p38)). It is built and tested, but the core does not depend on it. A live experiment found that a small model never chose narrower access by itself ([#188](https://github.com/tyree88/ephemeral-agents/pull/188)), so lower permission comes from host policy, not from the agent's restraint.

## Status

Each principle's status is computed from its tested clauses: see the [principle register](docs/architecture-principles.md). The core runs locally on one host, for reads and writes. What is open falls into five groups:

- **Not built yet:** stop the worker process after its assignment is revoked ([P31](docs/architecture-principles.md#p31)).
- **The move to Rust:** the maintainer [approved Rust as the enforcement runtime](https://github.com/tyree88/ephemeral-agents/issues/125#issuecomment-7931789923). Approvals, assignment state, restrictions, guarded [reads and writes](rust/README.md#reads-in-the-rust-host) and audit records have a Rust host, which decides alone when it is selected. The Python and JavaScript clients of the [separate Rust process](rust/README.md#the-rust-host-as-a-process) are on `dev` too. The work was planned as [#127 to #143](https://github.com/tyree88/ephemeral-agents/issues/218#issuecomment-7935977127), with SQLite (#139) deferred. The [default switch](https://github.com/tyree88/ephemeral-agents/issues/143) requires separate approval. The [compatibility record](docs/rust-m9-compatibility.md) lists which routes run on it. Python remains the default.
- **Decisions for the maintainer:** what happens to a write saved after its assignment ended ([P07](docs/architecture-principles.md#p07)), whether differences in reply timing count as disclosure ([P14](docs/architecture-principles.md#p14)), which recovery actions an agent may choose ([P30](docs/architecture-principles.md#p30)), the resumption policy ([P32](docs/architecture-principles.md#p32)) and the terms of a commission ([P37](docs/architecture-principles.md#p37)).
- **Writes at the deadline:** a commit decided just before an assignment expires can still land after it, on every store. A store that cannot refuse a write keeps the two-second limit above ([P07](docs/architecture-principles.md#p07)).
- **More than one host:** enforcing a restriction and ordering events across hosts ([P18](docs/architecture-principles.md#p18), [P20](docs/architecture-principles.md#p20), [P31](docs/architecture-principles.md#p31)).

---

## Examples & labs

| Example | What it proves | Needs | Run / Guide |
| --- | --- | --- | --- |
| **Bring your own agent** | Existing worker makes `0` reads before approval and `1` filtered read after | Python 3.12 | [Contract check](docs/bring-your-own-agent.md) |
| **Delegated review** | List-only discovery proposes `alpha` & `beta`; owner approves only `alpha` for specialists | Python 3.12 (Unix) | `python3 -m examples.delegation.demo` · [Guide](examples/delegation/README.md) · [Diagram](docs/delegation.svg) · [A2A follow-up](https://github.com/tyree88/ephemeral-agents/issues/20) |
| **Model-driven delegation** | Local Qwen proposes targets; networkless specialist uses host relay before verified publish | Python 3.12, Docker, Qwen | `python3 -m examples.delegation.live --phase 3` · [Evaluation](examples/delegation/EVALUATION.md) · [Diagram](docs/model.svg) |
| **Real PostgreSQL fixture** | Restricted SQL view counts `0` lookups after cancel while peer sees updated row | Python 3.12, Docker (opt. Qwen) | `examples/postgres/run.sh` / `examples/postgres/demo.sh` · [Quickstart](examples/postgres/README.md) · [Live trace](examples/postgres/README.md#observed-live-run) · [Qwen setup](examples/postgres/README.md#run-the-agent) · [Tests](examples/postgres/test_postgres.py) · [Diagram](docs/postgres.svg) |
| **Docker container workers** | Shared authorization suite with isolated Linux workers | Python 3.12, Docker | `python3 -m unittest discover -s tests -p docker_suite.py -v` · [Suite](tests/docker_suite.py) |
| **SPIFFE/SPIRE identity lab** | Certificate renewal keeps scope (`299 s`), while replacement workers are denied (`0` reads) | Docker (Linux) | `./lab/run.sh` · [Lab guide](lab/README.md) · [Lifecycle tests](lab/spire_cases.py) |

---

## Deep dive

<details>
<summary><b>Architecture & runtime comparison (Python vs. Docker vs. SPIFFE/SPIRE)</b></summary>

All three launchers use [AuthorizationCases](tests/test_authorization.py), the shared test cases, against [the same approval](tests/approval.example.json), synthetic inventory and [policy](authorization.py). The same cases also run on the SQLite store and the signed SQLite store. The Rust binding runs them too, except [the ones it lists](rust/README.md#how-the-host-is-checked). The [recorded launcher comparison](https://github.com/tyree88/ephemeral-agents/blob/db34781d4627f1368102416d7a59e3bbd08bd1fe/lab/README.md#L13-L17) covered **16 shared tests** plus launcher-specific checks. The totals below describe those runs.

![Three worker launchers use one metadata tool. SPIRE issues identities on the optional TLS path. The tool checks the host binding and the live assignment before reading storage and before returning the region.](docs/offline.svg)

| Check | Python processes | Docker containers | SPIRE lab |
| --- | --- | --- | --- |
| Historical local passes | 17 including binding | 17 including exit | 24 including TLS and lifecycle |
| Caller proof | Pipe and live child | Stream and live container ID | Mutual TLS, private socket and live child |
| B presents A's handle | Deny, zero reads | Deny, zero reads | Deny, zero reads |
| Fresh approval on fixed inventory | Only `beta` | Only `beta` | Only `beta` |
| Calls across cancellation | `1, 0, 1, 1` | `1, 0, 1, 1` | `1, 0, 1, 1` |

- **SPIFFE/SPIRE lifecycle**: Even with the same cryptographic SPIFFE ID, a replacement worker gets a fresh execution binding and is denied with zero new reads until approved. When the *original* process renews its `X.509-SVID` over mutual TLS, its active assignment keeps working at second 299 and expires at 300. The certificate clock is real while assignment time is simulated, trusting a single host, private sockets, and Unix user assignments (not cross-host identity).
- **Adding another launcher**: Reuse [AuthorizationCases](tests/test_authorization.py) with a host-side adapter like [DockerWorker](workers.py). Supply distinct instance IDs and private channels, verify channel ownership and liveness, relay requests and results, and keep runtime decisions outside the policy.

</details>

<details>
<summary><b>Threat model & trust boundaries</b></summary>

- **The tool must control the access path.** If an agent can call the backend provider directly with broader credentials, it can bypass the tool. The synthetic provider accepts reads of either bucket; in a real deployment, the tool holds that standing privilege even after an assignment expires, so compromising the tool could expose both buckets.
- **Identity assurance depends on the deployment.** A shared host identity cannot distinguish two workers on its own. The host owns the channel mapping, operator identity, permissions, and clock; a copied handle or claimed worker name cannot replace the assigned channel. The host provides no sandbox for hostile code.
- **Cancellation governs future decisions.** An operation already admitted may finish, and revocation cannot recover data already returned. The post-read release check withholds a result if the assignment closed or the recipient changed.
- **A restart ends live authority.** Memory loses retry history and audit events. The opt-in [SQLite fixture](docs/sqlite-recovery.md) retains restricted history on one trusted host. With keys from host configuration, each journal row is signed and chained to the one before it, so a rewritten row or a row spliced in from another journal is detected. Both modes deny old handles and fail closed on verifier or authority outages. A consistent rollback that removes the journal's newest rows can still go undetected.
- **Audit records need both identities.** A provider may see only the tool's service account, so the application must connect each provider operation to the verified agent and assignment that authorized it.

</details>

<details>
<summary><b>Verification status & runtime pitfalls</b></summary>

### What has been verified

The nine original acceptance scenarios (T1–T9) run on all three local launchers. The [spec](SPEC.md#testing-decisions) now lists T1–T35. [GitHub Actions](https://github.com/tyree88/ephemeral-agents/actions/workflows/offline.yml) runs the offline, Rust, PostgreSQL and Playground checks on every pull request, and [the Docker and SPIRE suites](.github/workflows/release.yml) before a release. Environments remain distinct: the three-launcher comparison uses synthetic storage, the PostgreSQL CI job runs direct checks over synthetic rows, and the live model and the recorded launcher comparison run locally.

| Progress | Work | Evidence or next decision |
| --- | --- | --- |
| 🟦 Merged | [Local authorization #42](https://github.com/tyree88/ephemeral-agents/pull/42) | Two workers, scoped reads, cancellation and result filtering |
| 🟩 Verified | [CI #15](https://github.com/tyree88/ephemeral-agents/issues/15) · [Trace #16](https://github.com/tyree88/ephemeral-agents/issues/16) | Clean checkout and the cancellation comparison above |
| 🟨 Maintainer review | [Distribution #17](https://github.com/tyree88/ephemeral-agents/issues/17) | Choose licensing terms and approve publication |
| 🟩 Verified locally | [Portability #18](https://github.com/tyree88/ephemeral-agents/issues/18) · [#19](https://github.com/tyree88/ephemeral-agents/issues/19) | Shared tests pass on process and Docker workers |
| 🟩 Verified locally | [SPIFFE/SPIRE #45–52](https://github.com/tyree88/ephemeral-agents/milestone/1) | Renewal preserves scope. Replacement needs approval. |
| 🟩 Verified locally and in CI | [PostgreSQL #54–62](https://github.com/tyree88/ephemeral-agents/milestone/2) | Direct checks in CI. Model walkthrough verified locally. |
| 🟩 Verified locally | [Dynamic delegation](https://github.com/tyree88/ephemeral-agents/milestone/3) | Dynamic workers, fixed program, independent approvals and measured PostgreSQL reads |
| 🟩 Verified locally | [Model-driven delegation](examples/delegation/EVALUATION.md) | Qwen discovery and specialist decisions, compared with fixed controls |
| 🟩 Verified locally and in CI | [Rust binding](rust/README.md) · [#150](https://github.com/tyree88/ephemeral-agents/pull/150) · [#153](https://github.com/tyree88/ephemeral-agents/pull/153) · [#158](https://github.com/tyree88/ephemeral-agents/pull/158) · [#159](https://github.com/tyree88/ephemeral-agents/pull/159) · [#219](https://github.com/tyree88/ephemeral-agents/pull/219) · [#223](https://github.com/tyree88/ephemeral-agents/pull/223) · [#228](https://github.com/tyree88/ephemeral-agents/pull/228) · [#235](https://github.com/tyree88/ephemeral-agents/pull/235) | When it is selected, Rust alone decides approvals, state changes, guarded reads and writes, discovery and audit records. Its outcomes match Python in the shared cases that run on it and in a random comparison. It also decides preapproved requests, cases for broader authority and offers ([#131](rust/README.md#requests-cases-and-offers-in-the-rust-host)). The examples, including specialist launch, and the SQLite store use Python. |
| 🟩 Verified locally and in CI | [SQLite recovery](docs/sqlite-recovery.md) · [#151](https://github.com/tyree88/ephemeral-agents/pull/151) · [#152](https://github.com/tyree88/ephemeral-agents/pull/152) · [#154](https://github.com/tyree88/ephemeral-agents/pull/154) · [#155](https://github.com/tyree88/ephemeral-agents/pull/155) · [#156](https://github.com/tyree88/ephemeral-agents/pull/156) | Replay fences a disagreeing history. A replacement worker needs a fresh approval. |
| 🟩 Verified locally and in CI | Writes and revocation · [#190](https://github.com/tyree88/ephemeral-agents/pull/190) · [#195](https://github.com/tyree88/ephemeral-agents/pull/195) · [#196](https://github.com/tyree88/ephemeral-agents/pull/196) · [#198](https://github.com/tyree88/ephemeral-agents/pull/198) | A write is revoked before it commits, a late commit is quarantined or refused by PostgreSQL, and a restriction outlives a failed journal write |
| 🟩 Verified locally and in CI | [Core acceptance record](docs/issue-1.md) · [#220](https://github.com/tyree88/ephemeral-agents/pull/220) · [#224](https://github.com/tyree88/ephemeral-agents/pull/224) | All 22 core stories have a named check. Replay checks resume order, and a failed audit record leaves no usable approval. |
| 🟩 Verified locally and in CI | [Python package](docs/python.md) · [#221](https://github.com/tyree88/ephemeral-agents/pull/221) | An existing Python read can be guarded directly or through a framework |
| 🟩 Verified locally and in CI | [Principle register](docs/architecture-principles.md) · [#187](https://github.com/tyree88/ephemeral-agents/pull/187) | Each status is computed from tagged tests. A check fails when the register disagrees. |
| 🟩 Verified locally | [Live red team](https://github.com/tyree88/ephemeral-agents/blob/b3ec36b8c96352fcfe0e24739a33c89feec94df6/docs/redteam-results.md) · [#189](https://github.com/tyree88/ephemeral-agents/pull/189) | Qwen3 0.6B workers on local and Docker transports: 0 successful attacks, 0 invariant violations. The red team and its offline replay now live in [ephemeral-agents-lab](https://github.com/tyree88/ephemeral-agents-lab), outside this repository's CI. |

[GKE workload identity](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/workload-identity) and the [OAuth Workload Authorization Grant draft](https://datatracker.ietf.org/doc/html/draft-carleton-workload-authz-grant-02) are optional experiments. The [local dashboard](examples/example-app/README.md#connections) exercises A2A and MCP for Kubernetes inventory. Assignment transport over A2A, cloud identities and OAuth token exchange remain untested.

### Runtime pitfalls

- **A container ID alone proves too little.** The host attaches to the container it created and checks its running state on each decision, costing an extra Docker inspection per check and assuming a trusted daemon. Containers have no network or Docker socket, and this exercise leaves the policy on the same host.
- **A denial can get lost during delivery.** Stopping a container mid-read caused `BrokenPipeError` when writing a denial to its closed stream. The Docker adapter now relays only authorized results, and the [exit test](tests/docker_suite.py) checks that the host still sees the denial.
- **A mock can skip the behavior under test.** The recipient test now removes the active binding during a read so both adapters must re-verify the channel before release. Outages remain simulated.

See [PITFALLS.md](PITFALLS.md) for the full engineering failure-mode log.

</details>

<details>
<summary><b>Design influences & traceability</b></summary>

Each source links to the code, documentation, or specification that informed a design decision. Task IDs link to the planned checks in the [build plan](BUILD_PLAN.md); GKE and WAG checks belong to optional examples.

| Source | Idea we drew from it | How we plan to apply it | Checks |
| --- | --- | --- | --- |
| [Agent Principal Profiles][Agent Principal Profiles] | A specialist needs its own authorization when another agent requests work. | Check the requester against an independent approval. Return only the approved finding. | [A4](BUILD_PLAN.md#a--prove-the-permission-boundary-locally), [B4](BUILD_PLAN.md#b--dynamic-specialist-delegation) |
| [kube-agents][task credential] | A task credential is bound to a specific worker. | Reject a copied task handle when the authenticated worker differs from the assigned worker. | [A9](BUILD_PLAN.md#a--prove-the-permission-boundary-locally), [B3a](BUILD_PLAN.md#b--dynamic-specialist-delegation) |
| [AgentWrit][revocation] | A broker can revoke access at the task level. | Check live assignment state at the tool on every call. Cancel one worker while another keeps reading the same bucket. | [A7](BUILD_PLAN.md#a--prove-the-permission-boundary-locally), [A10](BUILD_PLAN.md#a--prove-the-permission-boundary-locally) |
| [Agent Substrate][Agent Substrate] | A trusted gateway can keep provider credentials outside the agent. | Keep credentials in the tool service. Verify that workers cannot access storage directly in the GKE example. | [B4](BUILD_PLAN.md#b--dynamic-specialist-delegation), [G6](BUILD_PLAN.md#g--optional-gke-deployment) |
| [Agent Credential Broker][Agent Credential Broker] | Kubernetes TokenReview provides audience and workload evidence. | In the GKE example, require a verified pod UID and match it to the Job and assignment. | [G4](BUILD_PLAN.md#g--optional-gke-deployment) |
| [Claude Managed Agents][Claude Managed Agents] | An agent identity can span multiple sessions. | Test assignment cancellation independently of token expiry in the optional grant flow. | [C5](BUILD_PLAN.md#c--optional-wag-experiment), [C6](BUILD_PLAN.md#c--optional-wag-experiment) |
| [OAuth WAG draft 02][WAG draft 02] | A workload can request access under its own identity. | In the optional exchange, distinguish the signed grant from the API access token. Reject both paths after cancellation. | [C2](BUILD_PLAN.md#c--optional-wag-experiment), [C5](BUILD_PLAN.md#c--optional-wag-experiment) |

</details>

[Agent Principal Profiles]: https://github.com/mcguinness/agent-principal-profiles/blob/dd2124ca5acc0d708003cfc95ff6de4bb518c619/README.md#L158-L165
[task credential]: https://github.com/gke-labs/kube-agents/blob/ec96d6ecb42ceb25bde63f2f4d7f646c311d884d/a2a/taskcred/taskcred.go#L1-L24
[revocation]: https://github.com/devonartis/agentwrit/blob/3c187b8af72e5f3364ac797a9d6250986d64e70d/internal/revoke/rev_svc.go#L73-L107
[Agent Substrate]: https://github.com/agent-substrate/substrate/blob/a66c590e791500a53b75031de37f980a32facd50/docs/guides/egress-credential-injection.md#L169-L187
[Agent Credential Broker]: https://github.com/amorabito/agent-cred-broker/blob/3e1903d9b3cd8daeb0d9db51d12a36d7d0deaa02/internal/authn/tokenreview.go#L145-L173
[Claude Managed Agents]: https://platform.claude.com/docs/en/managed-agents/workload-authorization-grants
[WAG draft 02]: https://datatracker.ietf.org/doc/html/draft-carleton-workload-authz-grant-02#section-4
