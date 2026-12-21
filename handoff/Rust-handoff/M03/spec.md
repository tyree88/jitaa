# Rust M3 · Enforcement with a broken SDK

[Rust M3 · Enforcement with a broken SDK](https://github.com/tyree88/ephemeral-agents/milestone/10) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Show that a stale or incorrect client cannot obtain protected results from the trusted host. Count provider calls, decisions and actual client-visible bytes. Show the failure in an isolated synthetic control. Part of #1. Follows Rust M2.

## Exit evidence

Use the existing isolated client fixtures and synthetic data. Verify legitimate delivery first, then independent provider counts and actual worker receipts under cancellation. A denied request before admission produces zero provider calls.

## Assignments

- [#121 · Detect disclosure from a stale client in an isolated control](issue-121.md) · [Prompt](prompt-121.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/121)
- [#122 · Prove client mistakes cannot bypass the protected provider](issue-122.md) · [Prompt](prompt-122.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/122)

## Milestone prompt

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
