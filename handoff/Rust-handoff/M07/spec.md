# Rust M7 · Commissioning and finding publication

[Rust M7 · Commissioning and finding publication](https://github.com/tyree88/ephemeral-agents/milestone/14) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Independently govern specialist launch, binding, tool release and final publication in Rust. Preserve one-use evidence, claim verification and cancellation ordering. Part of #1. Follows Rust M6.

## Exit evidence

Order launch, worker binding, release and independent publication against cancellation. Confirm one launch at most and one use of evidence. Verify the full effect matrix 0/0/0, 1/0/0, 1/1/0, 1/1/1 for reads, releases and findings.

## Assignments

- [#131 · Authorize specialist launch and binding independently in Rust](issue-131.md) · [Prompt](prompt-131.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/131)
- [#132 · Separate result release from verified finding publication](issue-132.md) · [Prompt](prompt-132.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/132)

## Milestone prompt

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
