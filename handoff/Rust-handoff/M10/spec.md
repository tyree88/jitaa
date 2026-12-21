# Rust M10 · Default runtime and rollback

[Rust M10 · Default runtime and rollback](https://github.com/tyree88/ephemeral-agents/milestone/17) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Package the runtime, rehearse controlled cutover and rollback, verify clean builds and retire duplicate Python enforcement only after support and recovery criteria are met. Retain the Python test reference. Part of #1. Follows Rust M9.

## Exit evidence

Package supported combinations locally. Require one live writer at a time in forward and reverse rehearsals. Check pending effects, fresh authority after restart, M3/M4/M7 and recovery. Prepare #143 for the maintainer. Leave defaults, distribution and retirement unchanged.

## Assignments

- [#141 · Package the Rust host and clients for clean installation](issue-141.md) · [Prompt](prompt-141.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/141)
- [#142 · Rehearse controlled cutover and rollback on synthetic work](issue-142.md) · [Prompt](prompt-142.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/142)
- [#143 · Approve the Rust default and retire duplicate live enforcement](issue-143.md) · [Prompt](prompt-143.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/143)

## Milestone prompt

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
