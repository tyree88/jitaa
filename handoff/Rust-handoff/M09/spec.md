# Rust M9 · Integration and recovery parity

[Rust M9 · Integration and recovery parity](https://github.com/tyree88/ephemeral-agents/milestone/16) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Prove each supported integration against the Rust host with independent evidence. Keep SQLite conditional on its own accepted recovery contract. Record skips and do not claim parity for unverified paths. Part of #1. Follows Rust M8.

## Exit evidence

Use isolated provider counters per route. #136 and #137 may run independently after #135. #138 follows #137. #139 requires #112, #114, #128 and #135 only for SQLite. #140 reconciles verified, simulated, skipped and unsupported paths.

## Assignments

- [#136 · Reproduce identity and revocation across local, Docker and SPIRE workers](issue-136.md) · [Prompt](prompt-136.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/136)
- [#137 · Reconcile PostgreSQL reads with Rust access and release decisions](issue-137.md) · [Prompt](prompt-137.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/137)
- [#138 · Verify Playground storage, release and order scenarios on Rust](issue-138.md) · [Prompt](prompt-138.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/138)
- [#139 · Verify SQLite recovery before switching the persistent backend](issue-139.md) · [Prompt](prompt-139.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/139)
- [#140 · Publish the provider and client compatibility matrix](issue-140.md) · [Prompt](prompt-140.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/140)

## Milestone prompt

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
