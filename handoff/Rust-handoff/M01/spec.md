# Rust M1 · Portable authorization core

[Rust M1 · Portable authorization core](https://github.com/tyree88/ephemeral-agents/milestone/8) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Reproduce the Python metadata.read invocation and release decisions in a stateless Rust library. Match internal reasons, denial order and required expiration transitions on shared cases. Keep identity verification, locking, time, lifecycle, enforcement and audit with the host. Deliver offline tests and a reproducible parity check. Python bindings, SQLite, SDK changes, performance claims and live enforcement are separate milestones.

## Exit evidence

Preserve the Python reference and the meaning of expiry. Compare the decision, restricted reason and state transition for every vector. Count unique inputs after conversion. No live host changes.

## Assignments

- [#116 · Capture Python invocation and release decisions as reproducible test vectors](issue-116.md) · [Prompt](prompt-116.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/116)
- [#117 · Implement the stateless Rust metadata authorization decision](issue-117.md) · [Prompt](prompt-117.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/117)
- [#118 · Compare Rust with the Python reference in offline CI](issue-118.md) · [Prompt](prompt-118.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/118)

## Milestone prompt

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
