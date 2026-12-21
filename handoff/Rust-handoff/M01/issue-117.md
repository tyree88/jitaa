# [RUST2] Implement the stateless Rust metadata authorization decision

[GitHub #117](https://github.com/tyree88/ephemeral-agents/issues/117) · [Milestone spec](spec.md) · [Prompt](prompt-117.txt)

Part of #1 · [Rust M1 · Portable authorization core](https://github.com/tyree88/ephemeral-agents/milestone/8)

## Change

Add a dependency-free Rust library with typed phases, assignment states and outcomes. Evaluate a single invocation or release from trusted host facts. Check the release recipient, worker, terminal state, exact deadline and action/resource scope in Python order. Fail closed on invalid clock values. Report required expiry to the host without mutating state.

## Acceptance

- [ ] `cargo test --manifest-path rust/Cargo.toml --locked --offline --lib` passes. Cover allowed invocation, allowed release, cancellation between checks, wrong identity, wrong target, exact deadline, repeated expiry and invalid time.
- [ ] The library reads no clock or storage and receives no handle, credentials or provider payload. Only the host authenticates, serializes, applies transitions and enforces decisions.
- [ ] Check PFL-010 through PFL-013. A fresh cancelled input must defeat a previous allow. A stale input remains a host responsibility.

Depends on #116.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST2] Implement the stateless
Rust metadata authorization decision.
https://github.com/tyree88/ephemeral-agents/issues/117

Reverify this completed issue. Report drift without reopening it. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #116.

Check the dependency-free Rust evaluator for decision, restricted reason, precedence and
expiry transition. Demonstrate that a cancelled release stays denied. Keep time, I/O,
verification, locking and lifecycle in the host.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
