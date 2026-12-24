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

These are the intended developer-facing contracts for the task-oriented engine. They describe product behavior, not claims that every capability is implemented today. The [core primitives index (#261)](https://github.com/tyree88/ephemeral-agents/issues/261) organizes the related acceptance work.

### Task

A task is the owner-controlled lifecycle of a bounded piece of work. Starting it grants no access. The owner starts and permanently ends it; grants, conversations and evidence may be attached while it is active. The local Rust task work proposes an owner and a shared live flag, not a persistent or distributed task service.

**Object contract (developer-facing; not a storage schema).** The fields below describe the desired model. Only `owner` and a shared live flag are part of the current #250–253 Rust task implementation scope; the task reference is the host-local object/handle, not a new persistent identifier.

| Field | Type / accepted meaning | Authority and delivery boundary |
| --- | --- | --- |
| Task reference | Opaque, host-issued reference to one task | Current host-local object identity; a stable, distributed identifier is future. Caller text does not prove identity. |
| Owner | Verified owner reference | Required; only the owner may end the task in the current scope. A mismatched owner is refused. |
| Lifecycle | Active / ended | Current shared live flag, engine-owned; creation starts active; end is permanent. Never infer workflow completion from ending. |
| Relationships | References to attached grants, conversations and evidence; participating executions derived from those records | Engine-owned membership/evidence, not a second mutable permission list. No authority from attachment alone. |
| Lifecycle evidence | Start/end event, accountable actor, decision and trusted time when available | Engine-observed evidence, not additional required storage fields for #250–253. Unavailable time must not restore access. |
| Descriptive metadata | Optional human-readable name, purpose or external work reference | Future display/context only; not an authorization rule or required for the current demo. |
| Parent task reference | Optional reference to an explicitly authorized parent | Future #255 only; no cycles, no child outlives or exceeds the parent's delegated allowance. |
| Task deadline | Optional validated deadline | Future; #250–253 retain individual grant deadlines and do not add task deadlines. |

- Ending a task refuses new attached grants and protected actions, withholds pending reads and undelivered messages or disclosures, and leaves unrelated tasks running.
- A grant retains its own operation, resource, expiry and other constraints. Ending a task never extends a grant or grants authority to an agent.
- Already delivered information and committed effects cannot be taken back. A write already admitted to commit must be reconciled under the existing ending rules; an uncertain outcome is not a confirmed rollback.
- Ending is permanent. Resuming the work requires a new task and fresh grants.
- Future nested tasks give each child its own lifecycle and narrower delegation allowance. Ending a child preserves its siblings; ending a parent ends every descendant. This is outside the current single-task issues.

### Agent

An agent may have a stable organizational principal, while each running execution has its own verified identity and can participate in more than one task (see [P47](docs/architecture-principles.md#p47)). Identity and authority are independent: registration establishes the execution, not standing permission. The agent can invoke only explicitly authorized actions, and retirement concerns the execution itself. Roles such as orchestrator, specialist or reviewer are descriptive metadata, not authority.

**Object contract (developer-facing; not a new identity registry).** Keep the organizational principal and verified running execution distinct. Existing host identity bindings are the foundation; the task participation proof is future #256, after #250.

| Field | Type / accepted meaning | Authority and delivery boundary |
| --- | --- | --- |
| Organizational principal | Optional stable reference with trusted issuer and subject, scoped to the organization | Established by the trusted integration under P47, not agent-supplied text. Current host configuration mapping is partial; federated proof and a registry outside the host are future. |
| Execution reference | Opaque host-bound instance reference; local worker alias is never reused | Required for enforcement; independently verified instance/channel. Concurrent or replacement executions cannot inherit another execution's grants. |
| Accountable owner | Trusted owner/principal mapping | Attribution and governance context; not a grant. Each approval still identifies its actual approving owner. |
| Runtime identity | Trusted instance and proof/binding reference | Engine checks the bound channel; missing, ambiguous or unavailable proof is refused. Do not export credentials or proof secrets. |
| Lifecycle / connection | Bound and verified running execution, unbound/retired or unavailable proof; connection state is observational | Engine controls binding and refusal; an unavailable proof is not evidence of retirement. No new state enum is required for #256. |
| Descriptive metadata | Optional display name, role (e.g. orchestrator, specialist, reviewer), framework, version, environment | Descriptive only; values are extensible, no label implies authority. |
| Task/grant relationships | References derived from live engine records, delegation lineage when supported | An execution may participate in independent tasks under distinct grants. No mutable agent permission list or ambient authority. |
| Activity evidence | Registration/binding, lifecycle decisions, attempted actions and scoped outcomes observed by the engine | Traceable references and actual decisions, not prompts, handles, credentials or raw payloads. Rich fleet telemetry is future. |

- Verified identity: execution reference, accountable owner, runtime identity and connection/lifecycle state.
- Descriptive metadata: display name, role, framework, version and environment. Metadata cannot grant access.
- Live relationships: tasks, grants, delegation lineage, decisions and revocations observed by the engine, not assertions supplied by the agent.
- The required product outcome is that the same verified running agent loses authority for task A while continuing task B without restarting or reconnecting. The planned #250–253 demo will check separation between two tasks using separate agents; both that demo and the same-execution case remain to be verified.

An **action** is a defined operation the engine can mediate. A **grant** is explicit, bounded, expiring permission for an agent to perform an action on a resource. **Delegation** is explicit, task-scoped authority to request or provision narrower downstream grants; a role label alone must not confer it.

### Product outcome tracking

Retain completed outcomes and link the evidence; do not infer a verified product outcome from a closed issue alone. GitHub owns implementation work and its live state. This table tracks the task-oriented product contract without changing the first release criteria.

| Product outcome | Milestone / delivery boundary | Linked issues | Status | Verification evidence |
| --- | --- | --- | --- | --- |
| End one task across grants, messages and disclosure; unrelated work continues | Single-task lifecycle | [#250](https://github.com/tyree88/ephemeral-agents/issues/250), [#251](https://github.com/tyree88/ephemeral-agents/issues/251), [#252](https://github.com/tyree88/ephemeral-agents/issues/252), [#253](https://github.com/tyree88/ephemeral-agents/issues/253) | Defined; not verified | `python3 -B -m examples.task.demo` must show task A ends and task B continues across the three paths. |
| End a child independently; end the parent and all descendants | Future nested-task lifecycle; blocked by #250 | [#255](https://github.com/tyree88/ephemeral-agents/issues/255) | Future; not verified | Observe sibling and unrelated tasks continuing while ended tasks and descendants cannot initiate work or release pending results. |
| One verified running execution participates in independently revocable tasks | Agent primitive; after single-task lifecycle | [#256](https://github.com/tyree88/ephemeral-agents/issues/256), blocked by [#250](https://github.com/tyree88/ephemeral-agents/issues/250); [#10](https://github.com/tyree88/ephemeral-agents/issues/10) and [#11](https://github.com/tyree88/ephemeral-agents/issues/11) (identity/assignment foundation) | Future proof; not yet verified for tasks | Same running execution must fail on ended task A and continue task B with its original identity and connection. |

## Supporting objects

Supporting objects represent resources, rules, attempts and evidence that connect the five core primitives. They are not additional sources of authority. The [supporting objects index (#260)](https://github.com/tyree88/ephemeral-agents/issues/260) tracks existing and future acceptance work; detailed fields and implementation scope are agreed separately for each object.

| Object | Product responsibility | Boundary |
| --- | --- | --- |
| Resource | Canonical governed target of an action, resolved through a trusted integration. | Display names and agent-supplied selectors do not prove resource identity; no implicit access. |
| Policy | Independently governed constraints on issuance and use of grants, including applicable restrictions. | Rust enforces applicable current policy; configuration and agent recommendations cannot confer authority outside it. No new policy language proposed here. |
| Action Attempt | One invocation correlated to a verified execution, task, action, grant, resource and actual execution route. | Distinguish admission, provider call, effect and release; a timeout is not proof of failure, and a later retry needs applicable authority. |
| Evidence | Attributable record of an observed decision, delivery or independently established outcome, including uncertainty. | Evidence can outlive authority without restoring it; disclosure remains separately governed. Do not collect secrets or sensitive payloads by default. |

These are intended object contracts, not claims of a general registry, event store, policy service, or fleet-wide enforcement. Existing local controls provide foundations; proof remains scoped to the associated delivery issues. Preserve the first release criteria and the current #250–253 implementation scope.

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
