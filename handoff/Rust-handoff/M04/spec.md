# Rust M4 · Performance and migration decision

[Rust M4 · Performance and migration decision](https://github.com/tyree88/ephemeral-agents/milestone/11) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Agree on the end-to-end budget, measure Python, Rust and the binding on comparable workloads, then record a human decision on expanding Rust ownership. A microbenchmark alone cannot authorize the transfer. Part of #1. Follows Rust M3.

## Exit evidence

Reconcile reference and binding case names, verify broken-client outcomes, and validate archived trial integrity. Apply the frozen five-pair rule per load. Compare install cost and operational risk. Explain both inconclusive results and recommend retain, investigate or approve a bounded trial. Leave the decision to the maintainer.

## Assignments

- [#123 · Set the end-to-end comparison budget before measuring](issue-123.md) · [Prompt](prompt-123.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/123)
- [#124 · Measure isolated decisions and complete protected reads](issue-124.md) · [Prompt](prompt-124.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/124)
- [#217 · Reconcile Python and native test coverage before the runtime decision](issue-217.md) · [Prompt](prompt-217.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/217)
- [#125 · Decide whether Rust should own the runtime](issue-125.md) · [Prompt](prompt-125.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/125)

## Milestone prompt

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
