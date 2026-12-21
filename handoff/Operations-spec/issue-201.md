Part of #1 · Follow-on to #199 and merged PR #200 · Local reference implementation · OPS

## Problem Statement

I operate agents that can stay online across tasks. I can connect local sources and watch an investigation, but if one read becomes inappropriate I need to withdraw that exact assignment while other approved work continues. When the dashboard says access ended, I need to know which provider calls were prevented, which results were withheld and which effects had already happened.

The merged dashboard can stop a gateway execution. Its session key identifies a connection, its workspace can list synced sources and its graph combines host and exporter observations. None of those facts alone establishes a verified worker, permission to discover a specific resource or proof of what a provider did. The platform already has an assignment-level contract. Operations needs to demonstrate that contract through the operator experience.

## Solution

Start with a question, connect trusted sources once and follow the investigation in one workspace. The agent discovers permitted identities, proposes narrowly scoped reads and proceeds autonomously inside an approved assignment. The owner can deny a proposal, revoke one assignment, disconnect a source or end an execution. Each control shows its own effect and what continues.

**Decisive example.** Worker A has two assignments, alpha and beta. Worker B has separate access to alpha. Hold A’s alpha response at the provider, revoke only that assignment and then let the response return. A receives no protected result. Its next alpha attempt never reaches the provider. A can still read beta and B can still read alpha on their original sessions. The investigation shows the same outcomes the provider and clients independently observed.

### Delivery order

| Milestone | Issues in order | Exit check |
| --- | --- | --- |
| [Operations M1 · Verify owners and workers](https://github.com/tyree88/ephemeral-agents/milestone/18) | #202 · #203 · #204 | Prove who is approving, which execution is acting and which calls actually pass through the protected tool. Two independently bound workers must be distinguishable even when they share an agent name. |
| [Operations M2 · Govern discovery and approval](https://github.com/tyree88/ephemeral-agents/milestone/19) | #205 · #206 · #207 | A task selects only permitted identities from current connections. A precise, repeatable owner decision authorizes one bounded operation. Verify with both Kubernetes and MCP. |
| [Operations M3 · Revoke one assignment](https://github.com/tyree88/ephemeral-agents/milestone/20) | #208 · #209 · #210 | Revoke one assignment mid-call. Keep its worker, a second assignment and a peer alive. Show the independent provider counts and what each worker received. |
| [Operations M4 · Explain decisions in one investigation](https://github.com/tyree88/ephemeral-agents/milestone/21) | #211 · #212 · #213 | An operator can follow a task across discovery, requests, decisions and results in one workspace. Evidence distinguishes mediated calls, directory entries and reported activity. |
| [Operations M5 · Prove recovery and release limits](https://github.com/tyree88/ephemeral-agents/milestone/22) | #214 · #215 · #216 | After a restart old access stays closed. Verify a separately approved lab repair and publish a reproducible local acceptance report with explicit coverage limits. |

**Start with #202.** Then #203 and #204 can run in parallel. Repeat the held-response test in #209 and record final evidence in #216.

## User Stories

1. As an operator, I want to start with a question, so that I can investigate without already knowing the faulty workload.
2. As an owner, I want my permitted workspaces and actions to come from trusted policy, so that opening the dashboard grants no authority by itself.
3. As an integrator, I want to keep my existing agent and model, so that adopting protected tools does not require replacing my orchestrator.
4. As a developer, I want a working offline comparison, so that I can understand the enforcement boundary before connecting real services.
5. As an owner, I want an agent name and its individual executions shown separately, so that a replacement cannot inherit an approval.
6. As an owner, I want to see which principal is authorized to decide, so that a request or exporter cannot approve itself.
7. As an operator, I want to see the strength of the worker binding, so that I understand what a session key proves.
8. As an administrator, I want to distinguish configured entries, connected sources and mediated routes, so that I know what is actually accessible.
9. As an operator, I want to review configured MCP commands before they start, so that scanning settings cannot run software.
10. As a worker, I want to discover only the sources and capabilities permitted for this task, so that unrelated resource identities remain private.
11. As an operator, I want stale or incomplete inventories identified, so that an unavailable source is never presented as an empty result.
12. As an operator, I want overlapping watches and identically named tools distinguished by connection, so that the right resource is selected.
13. As an owner, I want the reason for a proposed read beside its supporting observations, so that I can judge whether the scope is warranted.
14. As an owner, I want the exact tool, source, resource, inputs, output fields and recipient before approval, so that I know what the worker can obtain.
15. As an owner, I want a visible call budget and deadline, so that repeated approval delivery cannot extend a grant.
16. As a worker, I want to continue matching work automatically, so that the owner is interrupted only when a new decision is required.
17. As an owner, I want to deny one optional request, so that I can leave unrelated approved work running.
18. As an owner, I want to revoke one assignment in place, so that the worker retains its other independently approved assignments.
19. As a second worker, I want my independent access to survive a peer’s cancellation, so that I can finish the same investigation.
20. As an owner, I want a retry of a closed request to stay closed, so that a delayed click cannot restore access.
21. As an operator, I want a fresh execution to require fresh approval, so that reusing a label or restarting a process cannot restore old permission.
22. As an operator, I want to see which resources each worker discovered, requested and actually used, so that I can explain its path.
23. As an owner, I want to disconnect one source across affected workers, so that other connections continue operating.
24. As an owner, I want an explicit control to end a whole execution, so that an incident can stop all its assignments together.
25. As an owner, I want a pending result withheld when cancellation wins, so that provider latency cannot extend authority.
26. As an operator, I want already released data and dispatched changes labeled accurately, so that I do not mistake revocation for recall.
27. As an investigator, I want to follow a call from either worker or source, so that a filter cannot hide the relevant decision.
28. As a reviewer, I want to distinguish a provider attempt, release, receipt and publication, so that evidence of one is never used as proof of another.
29. As a reviewer, I want exported traces and gateway decisions labeled separately, so that I can identify paths with observation only.
30. As a data owner, I want a redacted evidence export, so that I can share a review without sharing credentials, prompts or raw results.
31. As an operator using a keyboard or small screen, I want stable, labeled controls, so that concurrent updates cannot redirect my decision.
32. As an operator, I want to pause or replay the graph safely, so that reviewing history cannot authorize a stale request.
33. As an operator, I want to switch between requests, workers and evidence without losing task context, so that I can return to a pending decision.
34. As an integrator, I want explicit coverage for Kubernetes, MCP, A2A and managed runtime feeds, so that I know which activities need additional instrumentation.
35. As an operator, I want unconfirmed closure and interrupted activity shown explicitly, so that I can reconcile an outage before acting again.
36. As a reviewer, I want to inspect retained history after restart, so that I can investigate a failure without reviving a prior session.
37. As a lab owner, I want to approve an exact readiness probe change and check the rollout separately, so that a patch acknowledgement cannot masquerade as a healthy workload.
38. As a maintainer, I want reproducible expected and observed provider counts, so that I can detect an incorrect permission decision even when the interface looks right.
39. As a platform maintainer, I want each integration’s identity, enforcement and recovery limits documented, so that local evidence is not generalized to untested environments.
40. As a contributor, I want a dependency-ordered backlog with objective exit checks, so that I can pick up a slice without guessing what was already shipped.

## Implementation Decisions

- **Platform ownership.** Follow ADR 0001. Organization policy defines permissible authority. The integrating application owns authentication, execution supervision, credentials and provider isolation. The trusted Python host and existing authority decide assignments. Keep framework, Kubernetes, MCP and dashboard behavior outside the portable core. This work does not choose a new runtime.
- **One authority model.** Resolve the owner principal and worker binding independently. Keep operator commands on a private control surface. Map agent, verified execution, task, proposal, assignment and call to distinct opaque public references. An assignment handle stays private and cannot establish identity. Use the existing assignment lifecycle for each protected route. The graph and SDK never make permission decisions.
- **Source lifecycle.** Machine configuration is operator metadata. Connecting starts only the reviewed source. A feed can supply discovery metadata, telemetry, a mediated route or a combination. Bind the connection revision to the reviewed adapter. A connection and read-only hints alone confer no right to call a tool.
- **Discovery.** Intersect fresh owner-connected inventory with the worker’s permitted capabilities and commission. Keep discovery, request eligibility, invocation and release independent. Avoid leaking hidden resources through hints, counts and errors. Model choices are untrusted proposals. Keep explicit source and UID selection when ambiguity remains.
- **Proposal and assignment.** Authenticate the owner and bind decisions to the live proposal and execution. Pin canonical resource, tool version, fixed inputs, allowed projection, recipient, budget and deadline. Idempotent approval returns the original outcome. A material change requires a new proposal. Independent assignments never pool their rights.
- **Enforcement.** Recheck live state immediately before dispatch and before releasing projected fields. Route authority changes independently of provider I/O. Preserve a separately authorized publication step where one exists. Return a generic denial to the worker and appropriately scoped evidence to the owner.
- **Control semantics.** Deny resolves a proposal. Revoke closes one assignment. Disconnect retires the source and invalidates affected routes. End execution closes all of that execution’s authority. A closed assignment is terminal. Confirm only after the host acknowledges the decision. A missing acknowledgement stays unconfirmed pending reconciliation.
- **Evidence.** Correlate observations by stable references and preserve origin, order, freshness and gaps. Separate authoritative events, operator observations and exporter reports. Keep the bounded dashboard feed separate from authorization audit. Persist only permitted evidence and reuse the existing recovery contract. Never reconstruct permission from a snapshot.
- **Experience.** Make the investigation the shared context for connections, requests, activity, graph, replay and decisions. Show pending and active scopes simultaneously. Maintain selection under live updates. Keep the guided Playground separate.
- **Effects.** Retain the existing single-purpose repair only in the dedicated lab. A read cannot authorize a write. Confirm target identity and change preconditions, obtain a separate write decision and verify through a bounded read. A dispatched effect may outlive cancellation. No automatic retry or rollback.

## Testing Decisions

Use one end-to-end acceptance scenario. An operator commissions work in the existing dashboard, a worker requests a protected read through the SDK and loopback MCP gateway, and an independently counted provider holds the response. Exercise the owner decision in the UI, then compare the gateway’s decision with the provider log and the worker’s actual receipt. Repeat the contract with a standard MCP client.

Use observable outcomes independent of internal classes, local state flags, generated prose or graph animation. Reuse the existing owner browser flow, Python SDK, plain MCP client, held-response provider, controlled clock, namespace watches, recorder and recovery fixtures. Provider and recipient records are independent witnesses within the same scenario. Add lower-level checks only where the public flow cannot force a deterministic race or outage.

| Operator action | Provider evidence | Worker or owner evidence |
| --- | --- | --- |
| Discover permitted identities | No new protected read | Only permitted public identities, no assignment |
| Deny before invocation | Zero calls | No protected fields |
| Revoke A/alpha after admission, before release | One admitted A/alpha call | Zero A/alpha result fields, call marked withheld |
| Retry A/alpha on the same session | Zero additional calls | Denied, no new grant |
| Read A/beta and B/alpha | One additional call on each authorized route | Both receive only their approved projection |
| Repeat the same owner decision | No duplicate effect | Original outcome, same budget and deadline |
| Lose authority or restart the host | No stale dispatch or automatic replay | Uncertainty visible, fresh binding and approval required |
| Approve a lab repair | At most one patch against the original UID | Verification reads and rollout conclusion recorded separately |

Exercise RQ1–RQ6 and T1–T9 through Operations. Reuse T16 for capability drift, T20 for discovery, T25/T28 for execution identity and T33 for write rechecks. Use T34/T35 as evidence specific to PostgreSQL. Separate offline acceptance from opt-in live kind coverage. A passing simulated comparison alone cannot establish production isolation.

## Out of Scope

- Rebuilding the dashboard prototype, inventing activity, replacing the core or requiring a particular model.
- Authorizing the Rust ownership transfer in #125 or duplicating #126–#143. The Operations MCP client remains distinct from the future runtime client work in #133–#135.
- Hosted multi-tenant identity, distributed ordering, cross-host revocation guarantees, remote command execution, cloud provisioning, general-purpose writes or expanded repair permissions.
- A2A assignment transport (#20), independent token exchange (#27–#32), GKE (#33–#41), production account setup, spend and public release clearance (#17).
- Inferring calls from a directory, enforcing a direct provider route outside the gateway, recalling released information or treating a successful rollout as application-level correctness.

## Further Notes

The baseline is PR #200 at cb875da. This is a proposed Operations track under #1. Existing role and lifecycle terms retain their platform meanings. The product requirements, architecture contract and ADR 0001 take precedence if a new task would change the trust boundary.

The first issue establishes the working control. The decisive product proof is the end of milestone 3. Milestones 4 and 5 make the outcome inspectable and reproducible. Every dependency is a sequencing constraint. The ready-for-agent label means the task is specified. Start only when its blockers are closed.

Close a task only with the tested revision, reproducible steps, redacted expected and observed results, and remaining limits. Use synthetic names and no credentials or personal machine inventory in public evidence. Close the parent after every milestone exit condition has been demonstrated.