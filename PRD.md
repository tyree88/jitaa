# Product requirements · Ephemeral Agents

**Release target: local reference implementation.** The primary user is a developer adding revocable access to an existing agent tool. The operator who approves work needs to stop one assignment without taking another offline.

## The outcome

A developer can keep their agent, identity provider and orchestration framework. They connect a protected tool to an authorization decision, approve one action on one resource, and demonstrate exactly when that permission ends. An operator can trace the decision to an agent and assignment without collecting prompts, credentials or resource contents.

**First use case.** A and B both review metadata for bucket alpha. A's assessment is cancelled. Both agents stay online with valid sessions. A loses access while B continues. The provider sees only B's post-cancellation read.

## Release criteria

All rows are required for the local release. Each links the user outcome to black-box checks in the [implementation spec](SPEC.md#testing-decisions) and work in the [build plan](BUILD_PLAN.md).

| ID | Developer or operator outcome | Checks | Work |
|---|---|---|---|
| RQ1 | An owner approves a bounded assignment. Duplicate delivery cannot expand it. | T1 | A1–A5 |
| RQ2 | The tool distinguishes authenticated workers and rejects exchanged handles, wrong operations and other resources. | T2, T3 | A6, A9 |
| RQ3 | Revocation, expiry and completion stop the next call. Another valid assignment keeps working. | T4, T5 | A7, A10 |
| RQ4 | Missing authority denies access. Previously admitted work cannot publish after revocation if release is checked afterward. | T6, T7 | A7, A11 |
| RQ5 | A reviewer can reconstruct decisions and count provider calls without seeing secrets. | T8 | A8, A11 |
| RQ6 | A new contributor can reproduce the comparison offline using one command after setup. | T9 | A12, P1–P3 |

## Boundaries

The core owns assignment decisions. The integrating application owns authentication infrastructure, worker lifecycle, resource credentials and the protected access path. The local example supplies a trusted launcher and synthetic provider so the boundary is visible. Existing agents may remain running across tasks.

The first release makes no claim of universal compatibility. Claim portability only for runtime pairs that pass the same checks. The A2A specialist example, cloud deployment and independent OAuth issuer experiment each have their own opt-in milestone. None changes the local release criteria.

## Core product primitives

These are the intended developer-facing contracts for the task-oriented engine. They describe product behavior, not claims that every capability is implemented today.

### Task

A task is the owner-controlled lifecycle of a bounded piece of work. Starting it grants no access. The owner starts and permanently ends it; grants, conversations and evidence may be attached while it is active. The local Rust task work proposes an owner and a shared live flag, not a persistent or distributed task service.

- Ending a task refuses new attached grants and protected actions, withholds pending reads and undelivered messages or disclosures, and leaves unrelated tasks running.
- A grant retains its own operation, resource, expiry and other constraints. Ending a task never extends a grant or grants authority to an agent.
- Already delivered information and committed effects cannot be taken back. A write already admitted to commit must be reconciled under the existing ending rules; an uncertain outcome is not a confirmed rollback.
- Ending is permanent. Resuming the work requires a new task and fresh grants.
- Future nested tasks give each child its own lifecycle and narrower delegation allowance. Ending a child preserves its siblings; ending a parent ends every descendant. This is outside the current single-task issues.

### Agent

An agent may have a stable organizational principal, while each running execution has its own verified identity and can participate in more than one task (see [P47](docs/architecture-principles.md#p47)). Identity and authority are independent: registration establishes the execution, not standing permission. The agent can invoke only explicitly authorized actions, and retirement concerns the execution itself. Roles such as orchestrator, specialist or reviewer are descriptive metadata, not authority.

- Verified identity: execution reference, accountable owner, runtime identity and connection/lifecycle state.
- Descriptive metadata: display name, role, framework, version and environment. Metadata cannot grant access.
- Live relationships: tasks, grants, delegation lineage, decisions and revocations observed by the engine, not assertions supplied by the agent.
- The required product outcome is that the same verified running agent loses authority for task A while continuing task B without restarting or reconnecting. The planned #250–253 demo will check separation between two tasks using separate agents; both that demo and the same-execution case remain to be verified.

### Action

An action is a named, bounded business operation on a governed resource that the engine can mediate. It describes what is requested, not who may do it, what tool implements it or whether an effect occurred. The same operation can have distinct trusted adapters; an action definition identifies the operation, version, accepted inputs and permitted effect/output boundaries. The existing local `metadata.read` and `metadata.write` operations are the foundation, not proof of a general action registry.

- A task may contain many actions; the orchestrator decides their sequence. Chaining an action to another tool or agent does not convey authority. Every downstream protected operation independently requires an applicable grant, verified execution and live task. Creating or registering an action grants nothing.
- Each grant authorizes explicit operation/resource/constraints and a permitted execution path. Adding or approving another adapter cannot silently expand an existing grant. A compatible replacement within explicitly authorized scope follows [P46](docs/architecture-principles.md#p46); a new route outside that scope requires explicit approval.
- The engine distinguishes action definition, attempt, authorization decision and independently verifiable outcome. An invocation denied before admission must not reach the protected provider; a later release denial withholds the result and does not imply no provider access. An allow does not prove a committed effect. A timeout may leave an outcome unknown. Ending a task stops new authority and pending protected releases, but does not undo a committed effect. Reconciliation evidence may resolve uncertainty without restoring authority or delivering protected data to the ended task. A new protected lookup, retry or compensation requires its own applicable authority.
- Rust owns enforceable authority and records; SDKs expose the contract, and orchestration owns workflow progression. Do not treat an agent's claim, a dashboard or a workflow loop as a second source of truth.

The future integration proof in #257 exercises chained authorization, adapter expansion and uncertain effects independently. Relevant principles are [P05–P08](docs/architecture-principles.md#p05), [P10](docs/architecture-principles.md#p10), [P18](docs/architecture-principles.md#p18), [P21](docs/architecture-principles.md#p21), [P23](docs/architecture-principles.md#p23) and [P46](docs/architecture-principles.md#p46). No new architectural principle or change to existing task issue scope.

A **grant** is explicit, bounded, expiring permission for an agent to perform an action on a resource. **Delegation** is explicit, task-scoped authority to request or provision narrower downstream grants; a role label alone must not confer it.

### Product outcome tracking

Retain completed outcomes and link the evidence; do not infer a verified product outcome from a closed issue alone. GitHub owns implementation work and its live state. This table tracks the task-oriented product contract without changing the first release criteria.

| Product outcome | Milestone / delivery boundary | Linked issues | Status | Verification evidence |
| --- | --- | --- | --- | --- |
| End one task across grants, messages and disclosure; unrelated work continues | Single-task lifecycle | [#250](https://github.com/tyree88/ephemeral-agents/issues/250), [#251](https://github.com/tyree88/ephemeral-agents/issues/251), [#252](https://github.com/tyree88/ephemeral-agents/issues/252), [#253](https://github.com/tyree88/ephemeral-agents/issues/253) | Defined; not verified | `python3 -B -m examples.task.demo` must show task A ends and task B continues across the three paths. |
| End a child independently; end the parent and all descendants | Future nested-task lifecycle; blocked by #250 | [#255](https://github.com/tyree88/ephemeral-agents/issues/255) | Future; not verified | Observe sibling and unrelated tasks continuing while ended tasks and descendants cannot initiate work or release pending results. |
| One verified running execution participates in independently revocable tasks | Agent primitive; after single-task lifecycle | [#256](https://github.com/tyree88/ephemeral-agents/issues/256), blocked by [#250](https://github.com/tyree88/ephemeral-agents/issues/250); [#10](https://github.com/tyree88/ephemeral-agents/issues/10) and [#11](https://github.com/tyree88/ephemeral-agents/issues/11) (identity/assignment foundation) | Future proof; not yet verified for tasks | Same running execution must fail on ended task A and continue task B with its original identity and connection. |
| Each chained protected action is independently authorized; route expansion and uncertain effects do not silently widen authority | Action primitive; after single-task lifecycle | [#257](https://github.com/tyree88/ephemeral-agents/issues/257), blocked by [#250](https://github.com/tyree88/ephemeral-agents/issues/250) | Future; not verified | Deny downstream calls without a grant and later-added routes outside scope before provider invocation; distinguish attempts, commits and releases across task ending while other work continues. |

## Long-term product direction

**Scalable supervision: one agent to supervise all your agents, with a deterministic engine that controls authority.**

The supervisory agent may observe, investigate and recommend or request actions; it never bypasses the engine or acquires authority merely by supervising. The engine remains the authority for permission decisions and enforcement. This is future product direction, not a change to the current local release criteria or implementation scope.

The product builds upward in this order:

1. **Engine:** deterministic task-scoped authority and authoritative lifecycle/decision events.
2. **SDK:** developer-friendly access to the primitives in existing agents and orchestrators; roles are metadata and all permissions remain explicit.
3. **Governance dashboard:** views of tasks, agents, grants, delegation and policies connected by the engine's evidence. An operator can trace a permission to its originating task and revoke the smallest necessary scope. Observational metadata alone does not prove enforcement.
4. **Scalable supervision:** an operator agent investigates across the fleet, recommends interventions and may execute only within explicit bounded authority. It uses the same engine, not a second source of truth.

The intended commercial direction is an open-source engine and SDK with a lightweight reference UI, and a supported fleet-management platform. The dashboard and supervisor are product direction, not commitments to build them before the preceding contracts are proved.

## How to judge a proposed change

Ask which requirement it satisfies and what a caller could observe if it were missing. Keep framework, protocol and cloud decisions outside the core. Record the evidence for a completed task in its change review. If an experiment needs live credentials, external services or spend, keep it out of the offline suite.

## Document ownership

- This document defines who benefits and what qualifies for release.
- The [spec](SPEC.md) defines user stories and observable behavior.
- The [architecture requirements](ARD.md) define trust assumptions, decision order and failure handling.
- The [build plan](BUILD_PLAN.md) tracks dependencies and delivery. [GitHub Issues](https://github.com/tyree88/ephemeral-agents/issues/1) tracks live implementation status.
