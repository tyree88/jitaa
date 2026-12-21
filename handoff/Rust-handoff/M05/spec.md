# Rust M5 · Assignment lifecycle and audit ordering

[Rust M5 · Assignment lifecycle and audit ordering](https://github.com/tyree88/ephemeral-agents/milestone/12) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Move approvals, idempotency, handles, terminal transitions and audit ordering to one in-memory Rust authority. Preserve the owner interface and restart guarantees. Keep the evaluator stateless. Part of #1. Follows Rust M4.

## Exit evidence

Start with a single writer for in-memory approvals. Prove owner-scoped idempotency under concurrency, immutable scope and deadline, first terminal outcome, restart invalidation, correlated audit and safe handling of unconfirmed closure. Keep provider I/O out of the authority lock.

## Assignments

- [#126 · Issue owner-scoped assignments from one Rust authority](issue-126.md) · [Prompt](prompt-126.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/126)
- [#127 · Order closure, expiry and restart against current authority](issue-127.md) · [Prompt](prompt-127.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/127)
- [#128 · Correlate audit events and fail closed on uncertain authority](issue-128.md) · [Prompt](prompt-128.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/128)

## Milestone prompt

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
