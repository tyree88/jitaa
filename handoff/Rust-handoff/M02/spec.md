# Rust M2 · Native decisions in the Python host

[Rust M2 · Native decisions in the Python host](https://github.com/tyree88/ephemeral-agents/milestone/9) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Run protected metadata reads through opt-in Rust decisions, with fresh facts at invocation and release. Retain Python enforcement, expiry application and a Python-only default. Prove parity and fail closed on binding errors. Part of #1. Follows Rust M1.

## Exit evidence

Rebuild the binding from this checkout and prove separate native checks before dispatch and before release. Compare client-visible output and provider counts under success, exact expiry, cancellation and unavailable authority. Python owns state.

## Assignments

- [#119 · Route one protected Python read through Rust](issue-119.md) · [Prompt](prompt-119.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/119)
- [#120 · Verify both engines and fail closed on binding errors](issue-120.md) · [Prompt](prompt-120.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/120)

## Milestone prompt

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
