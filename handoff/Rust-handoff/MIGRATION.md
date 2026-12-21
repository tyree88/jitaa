# [RUST] Migration specs and agent handoffs · M1–M10

Part of #1 · [Current build plan](https://github.com/tyree88/ephemeral-agents/blob/main/BUILD_PLAN.md) · [ADR 0001](https://github.com/tyree88/ephemeral-agents/blob/main/docs/adr/0001-trusted-runtime.md) · [Operations #201](https://github.com/tyree88/ephemeral-agents/issues/201)

## Start here

**First engineering assignment → #217. First maintainer decision → #125.** Select one issue below and copy its Agent prompt for an individual assignment. For a milestone handoff use the prompt in that milestone’s section. Give a single agent ownership of a writable checkout. Confirm current dependencies before work begins.

**Outcome.** One trusted local runtime enforces temporary authority for an existing agent regardless of SDK language. An owner can revoke one assignment without killing the worker, its other assignment or a peer’s independent access.

**Baseline at cb875da.** The Python host owns live identity, state and provider mediation. The optional Rust binding evaluates supplied facts at invocation and release. Operations currently stops the whole gateway execution. No independent Rust host or switch of default is implied by these specs.

**Decision rule.** Only the maintainer can permit the transfer at #125 and later approve the default at #143. An issue being closed or labeled ready does not confer that permission. Follow native dependencies. Keep the supported Python path until each replacement has its own evidence. No live dual dispatch or per-call fallback.

## Shared acceptance contract

- Trace the owner decision through the SDK, protected tool and provider. Independently record admission, provider attempt, release, receipt and any publication. Use non-secret references and synthetic data. Never count directory metadata or an exported trace as proof of authority.
- Give A access to alpha and beta. Give B independent access to alpha. Hold A’s alpha response, cancel only A/alpha and confirm closure before releasing the barrier. Expect one admitted provider call and no result for that attempt. Retry A/alpha, A/beta and B/alpha on the original sessions. Require additional calls of 0, 1, 1. Whole-execution revocation is a different control.
- Preserve the [product requirements](https://github.com/tyree88/ephemeral-agents/blob/main/PRD.md), [architecture](https://github.com/tyree88/ephemeral-agents/blob/main/ARD.md) and [observable checks](https://github.com/tyree88/ephemeral-agents/blob/main/SPEC.md). Recheck identity, time, scope, target and recipient. An ambiguous result stays unconfirmed. Never revive an old grant on retry or restart.
- [Archived M4](https://github.com/tyree88/ephemeral-agents/blob/main/docs/rust-m4-results.md) had ten passes and two inconclusive comparisons. Read p95 at one worker was 1.1357× and close p99 at ten workers was 1.0939×. Preserve the [frozen plan](https://github.com/tyree88/ephemeral-agents/blob/main/docs/rust-m4-comparison.md). At 1, 10 and 100 workers compare five pairs each. Read p95 and cancellation p99 must be ≤1.10×, throughput ≥0.90× and peak RSS ≤1.20×. Require four of five pairs and the median to agree. Keep every sample. Any unexplained behavior difference blocks advancement.
- For the Operations dashboard, distinguish current host, measured engine, revision and observation date. Show archived trials separately from new results. Connect #202, #208–209 and #211–212 to actual operator, gateway, provider and worker observations. Report gaps and skipped routes. The graph cannot approve work.

## Assignment index

| GitHub milestone | Use | Issues |
| --- | --- | --- |
| [Rust M1 · Portable authorization core](https://github.com/tyree88/ephemeral-agents/milestone/8) | Verify closed work | #116 · #117 · #118 |
| [Rust M2 · Native decisions in the Python host](https://github.com/tyree88/ephemeral-agents/milestone/9) | Verify closed work | #119 · #120 |
| [Rust M3 · Enforcement with a broken SDK](https://github.com/tyree88/ephemeral-agents/milestone/10) | Verify closed work | #121 · #122 |
| [Rust M4 · Performance and migration decision](https://github.com/tyree88/ephemeral-agents/milestone/11) | Prepare decision | #123 · #124 · #217 · #125 |
| [Rust M5 · Assignment lifecycle and audit ordering](https://github.com/tyree88/ephemeral-agents/milestone/12) | Conditional on #125 | #126 · #127 · #128 |
| [Rust M6 · Worker binding and protected execution](https://github.com/tyree88/ephemeral-agents/milestone/13) | Conditional on #125 | #129 · #130 |
| [Rust M7 · Commissioning and finding publication](https://github.com/tyree88/ephemeral-agents/milestone/14) | Conditional on #125 | #131 · #132 |
| [Rust M8 · Python and JavaScript clients](https://github.com/tyree88/ephemeral-agents/milestone/15) | Conditional on #125 | #133 · #134 · #135 |
| [Rust M9 · Integration and recovery parity](https://github.com/tyree88/ephemeral-agents/milestone/16) | Conditional on #125 | #136 · #137 · #138 · #139 · #140 |
| [Rust M10 · Default runtime and rollback](https://github.com/tyree88/ephemeral-agents/milestone/17) | Rehearse and review | #141 · #142 · #143 |

## Rust M1 · Portable authorization core

[Rust M1 · Portable authorization core](https://github.com/tyree88/ephemeral-agents/milestone/8)

Reproduce the Python metadata.read invocation and release decisions in a stateless Rust library. Match internal reasons, denial order and required expiration transitions on shared cases. Keep identity verification, locking, time, lifecycle, enforcement and audit with the host. Deliver offline tests and a reproducible parity check. Python bindings, SQLite, SDK changes, performance claims and live enforcement are separate milestones.

**Exit evidence.** Preserve the Python reference and the meaning of expiry. Compare the decision, restricted reason and state transition for every vector. Count unique inputs after conversion. No live host changes.

- [#116 · Capture Python invocation and release decisions as reproducible test vectors](https://github.com/tyree88/ephemeral-agents/issues/116)
- [#117 · Implement the stateless Rust metadata authorization decision](https://github.com/tyree88/ephemeral-agents/issues/117)
- [#118 · Compare Rust with the Python reference in offline CI](https://github.com/tyree88/ephemeral-agents/issues/118)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M1 · Portable authorization
core (#116, #117, #118). https://github.com/tyree88/ephemeral-agents/milestone/8

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Reverify completed work only. Keep issues closed.

Preserve the Python reference and the meaning of expiry. Compare the decision, restricted
reason and state transition for every vector. Count unique inputs after conversion. No
live host changes.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```



## Rust M2 · Native decisions in the Python host

[Rust M2 · Native decisions in the Python host](https://github.com/tyree88/ephemeral-agents/milestone/9)

Run protected metadata reads through opt-in Rust decisions, with fresh facts at invocation and release. Retain Python enforcement, expiry application and a Python-only default. Prove parity and fail closed on binding errors. Part of #1. Follows Rust M1.

**Exit evidence.** Rebuild the binding from this checkout and prove separate native checks before dispatch and before release. Compare client-visible output and provider counts under success, exact expiry, cancellation and unavailable authority. Python owns state.

- [#119 · Route one protected Python read through Rust](https://github.com/tyree88/ephemeral-agents/issues/119)
- [#120 · Verify both engines and fail closed on binding errors](https://github.com/tyree88/ephemeral-agents/issues/120)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M2 · Native decisions in the
Python host (#119, #120). https://github.com/tyree88/ephemeral-agents/milestone/9

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Reverify completed work only. Keep issues closed.

Rebuild the binding from this checkout and prove separate native checks before dispatch
and before release. Compare client-visible output and provider counts under success, exact
expiry, cancellation and unavailable authority. Python owns state.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```



## Rust M3 · Enforcement with a broken SDK

[Rust M3 · Enforcement with a broken SDK](https://github.com/tyree88/ephemeral-agents/milestone/10)

Show that a stale or incorrect client cannot obtain protected results from the trusted host. Count provider calls, decisions and actual client-visible bytes. Show the failure in an isolated synthetic control. Part of #1. Follows Rust M2.

**Exit evidence.** Use the existing isolated client fixtures and synthetic data. Verify legitimate delivery first, then independent provider counts and actual worker receipts under cancellation. A denied request before admission produces zero provider calls.

- [#121 · Detect disclosure from a stale client in an isolated control](https://github.com/tyree88/ephemeral-agents/issues/121)
- [#122 · Prove client mistakes cannot bypass the protected provider](https://github.com/tyree88/ephemeral-agents/issues/122)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M3 · Enforcement with a broken
SDK (#121, #122). https://github.com/tyree88/ephemeral-agents/milestone/10

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Reverify completed work only. Keep issues closed.

Use the existing isolated client fixtures and synthetic data. Verify legitimate delivery
first, then independent provider counts and actual worker receipts under cancellation. A
denied request before admission produces zero provider calls.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```



## Rust M4 · Performance and migration decision

[Rust M4 · Performance and migration decision](https://github.com/tyree88/ephemeral-agents/milestone/11)

Agree on the end-to-end budget, measure Python, Rust and the binding on comparable workloads, then record a human decision on expanding Rust ownership. A microbenchmark alone cannot authorize the transfer. Part of #1. Follows Rust M3.

**Exit evidence.** Reconcile reference and binding case names, verify broken-client outcomes, and validate archived trial integrity. Apply the frozen five-pair rule per load. Compare install cost and operational risk. Explain both inconclusive results and recommend retain, investigate or approve a bounded trial. Leave the decision to the maintainer.

- [#123 · Set the end-to-end comparison budget before measuring](https://github.com/tyree88/ephemeral-agents/issues/123)
- [#124 · Measure isolated decisions and complete protected reads](https://github.com/tyree88/ephemeral-agents/issues/124)
- [#217 · Reconcile Python and native test coverage before the runtime decision](https://github.com/tyree88/ephemeral-agents/issues/217)
- [#125 · Decide whether Rust should own the runtime](https://github.com/tyree88/ephemeral-agents/issues/125)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M4 · Performance and migration
decision (#123, #124, #217, #125).
https://github.com/tyree88/ephemeral-agents/milestone/11

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Produce the decision packet only. Keep the frozen budget unchanged and stop before M5.

Reconcile reference and binding case names, verify broken-client outcomes, and validate
archived trial integrity. Apply the frozen five-pair rule per load. Compare install cost
and operational risk. Explain both inconclusive results and recommend retain, investigate
or approve a bounded trial. Leave the decision to the maintainer.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```



## Rust M5 · Assignment lifecycle and audit ordering

[Rust M5 · Assignment lifecycle and audit ordering](https://github.com/tyree88/ephemeral-agents/milestone/12)

Move approvals, idempotency, handles, terminal transitions and audit ordering to one in-memory Rust authority. Preserve the owner interface and restart guarantees. Keep the evaluator stateless. Part of #1. Follows Rust M4.

**Exit evidence.** Start with a single writer for in-memory approvals. Prove owner-scoped idempotency under concurrency, immutable scope and deadline, first terminal outcome, restart invalidation, correlated audit and safe handling of unconfirmed closure. Keep provider I/O out of the authority lock.

- [#126 · Issue owner-scoped assignments from one Rust authority](https://github.com/tyree88/ephemeral-agents/issues/126)
- [#127 · Order closure, expiry and restart against current authority](https://github.com/tyree88/ephemeral-agents/issues/127)
- [#128 · Correlate audit events and fail closed on uncertain authority](https://github.com/tyree88/ephemeral-agents/issues/128)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M5 · Assignment lifecycle and
audit ordering (#126, #127, #128).
https://github.com/tyree88/ephemeral-agents/milestone/12

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Work through eligible issues in dependency order, one reviewable change per issue. Stop at
the milestone boundary. Check #125 for explicit maintainer approval covering this work
before implementation. A closed ticket is insufficient. If blocked, return the missing
decision or evidence and stop.

Start with a single writer for in-memory approvals. Prove owner-scoped idempotency under
concurrency, immutable scope and deadline, first terminal outcome, restart invalidation,
correlated audit and safe handling of unconfirmed closure. Keep provider I/O out of the
authority lock.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```



## Rust M6 · Worker binding and protected execution

[Rust M6 · Worker binding and protected execution](https://github.com/tyree88/ephemeral-agents/milestone/13)

Bind verified execution instances and mediate reads entirely in the Rust host. Prove T1–T9, late cancellation and client isolation without a live Python decision path. Part of #1. Follows Rust M5.

**Exit evidence.** Prove T1–T9 through two real local clients without Python decisions. Admit a read, hold its response, cancel one assignment and let its peer and sibling continue. Compare 1,0,1,1 with the frozen 1,1,1,1 control and measure the M4 workload including transport.

- [#129 · Bind real workers and mediate a complete read in Rust](https://github.com/tyree88/ephemeral-agents/issues/129)
- [#130 · Replay T1–T9 and broken clients against Rust enforcement](https://github.com/tyree88/ephemeral-agents/issues/130)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M6 · Worker binding and
protected execution (#129, #130). https://github.com/tyree88/ephemeral-agents/milestone/13

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Work through eligible issues in dependency order, one reviewable change per issue. Stop at
the milestone boundary. Check #125 for explicit maintainer approval covering this work
before implementation. A closed ticket is insufficient. If blocked, return the missing
decision or evidence and stop.

Prove T1–T9 through two real local clients without Python decisions. Admit a read, hold
its response, cancel one assignment and let its peer and sibling continue. Compare 1,0,1,1
with the frozen 1,1,1,1 control and measure the M4 workload including transport.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```



## Rust M7 · Commissioning and finding publication

[Rust M7 · Commissioning and finding publication](https://github.com/tyree88/ephemeral-agents/milestone/14)

Independently govern specialist launch, binding, tool release and final publication in Rust. Preserve one-use evidence, claim verification and cancellation ordering. Part of #1. Follows Rust M6.

**Exit evidence.** Order launch, worker binding, release and independent publication against cancellation. Confirm one launch at most and one use of evidence. Verify the full effect matrix 0/0/0, 1/0/0, 1/1/0, 1/1/1 for reads, releases and findings.

- [#131 · Authorize specialist launch and binding independently in Rust](https://github.com/tyree88/ephemeral-agents/issues/131)
- [#132 · Separate result release from verified finding publication](https://github.com/tyree88/ephemeral-agents/issues/132)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M7 · Commissioning and finding
publication (#131, #132). https://github.com/tyree88/ephemeral-agents/milestone/14

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Work through eligible issues in dependency order, one reviewable change per issue. Stop at
the milestone boundary. Check #125 for explicit maintainer approval covering this work
before implementation. A closed ticket is insufficient. If blocked, return the missing
decision or evidence and stop.

Order launch, worker binding, release and independent publication against cancellation.
Confirm one launch at most and one use of evidence. Verify the full effect matrix 0/0/0,
1/0/0, 1/1/0, 1/1/1 for reads, releases and findings.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```



## Rust M8 · Python and JavaScript clients

[Rust M8 · Python and JavaScript clients](https://github.com/tyree88/ephemeral-agents/milestone/15)

Give a thin Python SDK and the existing JavaScript worker a shared Rust host. Preserve private owner commands and a protected execution interface with equivalent observable behavior. Part of #1. Follows Rust M7.

**Exit evidence.** Version the worker interface independently of owner commands. The Python and JavaScript clients must reproduce M3 and M7 with no local authorization and no Python decision service. Test stale wrappers, transport loss and an unsupported version.

- [#133 · Separate versioned worker requests from private owner commands](https://github.com/tyree88/ephemeral-agents/issues/133)
- [#134 · Expose protected execution through a thin Python SDK](https://github.com/tyree88/ephemeral-agents/issues/134)
- [#135 · Connect the JavaScript worker and compare both clients](https://github.com/tyree88/ephemeral-agents/issues/135)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M8 · Python and JavaScript
clients (#133, #134, #135). https://github.com/tyree88/ephemeral-agents/milestone/15

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Work through eligible issues in dependency order, one reviewable change per issue. Stop at
the milestone boundary. Check #125 for explicit maintainer approval covering this work
before implementation. A closed ticket is insufficient. If blocked, return the missing
decision or evidence and stop.

Version the worker interface independently of owner commands. The Python and JavaScript
clients must reproduce M3 and M7 with no local authorization and no Python decision
service. Test stale wrappers, transport loss and an unsupported version.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```



## Rust M9 · Integration and recovery parity

[Rust M9 · Integration and recovery parity](https://github.com/tyree88/ephemeral-agents/milestone/16)

Prove each supported integration against the Rust host with independent evidence. Keep SQLite conditional on its own accepted recovery contract. Record skips and do not claim parity for unverified paths. Part of #1. Follows Rust M8.

**Exit evidence.** Use isolated provider counters per route. #136 and #137 may run independently after #135. #138 follows #137. #139 requires #112, #114, #128 and #135 only for SQLite. #140 reconciles verified, simulated, skipped and unsupported paths.

- [#136 · Reproduce identity and revocation across local, Docker and SPIRE workers](https://github.com/tyree88/ephemeral-agents/issues/136)
- [#137 · Reconcile PostgreSQL reads with Rust access and release decisions](https://github.com/tyree88/ephemeral-agents/issues/137)
- [#138 · Verify Playground storage, release and order scenarios on Rust](https://github.com/tyree88/ephemeral-agents/issues/138)
- [#139 · Verify SQLite recovery before switching the persistent backend](https://github.com/tyree88/ephemeral-agents/issues/139)
- [#140 · Publish the provider and client compatibility matrix](https://github.com/tyree88/ephemeral-agents/issues/140)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M9 · Integration and recovery
parity (#136, #137, #138, #139, #140).
https://github.com/tyree88/ephemeral-agents/milestone/16

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Work through eligible issues in dependency order, one reviewable change per issue. Stop at
the milestone boundary. Check #125 for explicit maintainer approval covering this work
before implementation. A closed ticket is insufficient. If blocked, return the missing
decision or evidence and stop.

Use isolated provider counters per route. #136 and #137 may run independently after #135.
#138 follows #137. #139 requires #112, #114, #128 and #135 only for SQLite. #140
reconciles verified, simulated, skipped and unsupported paths.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```



## Rust M10 · Default runtime and rollback

[Rust M10 · Default runtime and rollback](https://github.com/tyree88/ephemeral-agents/milestone/17)

Package the runtime, rehearse controlled cutover and rollback, verify clean builds and retire duplicate Python enforcement only after support and recovery criteria are met. Retain the Python test reference. Part of #1. Follows Rust M9.

**Exit evidence.** Package supported combinations locally. Require one live writer at a time in forward and reverse rehearsals. Check pending effects, fresh authority after restart, M3/M4/M7 and recovery. Prepare #143 for the maintainer. Leave defaults, distribution and retirement unchanged.

- [#141 · Package the Rust host and clients for clean installation](https://github.com/tyree88/ephemeral-agents/issues/141)
- [#142 · Rehearse controlled cutover and rollback on synthetic work](https://github.com/tyree88/ephemeral-agents/issues/142)
- [#143 · Approve the Rust default and retire duplicate live enforcement](https://github.com/tyree88/ephemeral-agents/issues/143)

### Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M10 · Default runtime and
rollback (#141, #142, #143). https://github.com/tyree88/ephemeral-agents/milestone/17

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Work through eligible issues in dependency order, one reviewable change per issue. Stop at
the milestone boundary. Check #125 for explicit maintainer approval covering this work
before implementation. A closed ticket is insufficient. If blocked, return the missing
decision or evidence and stop.

Package supported combinations locally. Require one live writer at a time in forward and
reverse rehearsals. Check pending effects, fresh authority after restart, M3/M4/M7 and
recovery. Prepare #143 for the maintainer. Leave defaults, distribution and retirement
unchanged.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
