# Rust M6 · Worker binding and protected execution

[Rust M6 · Worker binding and protected execution](https://github.com/tyree88/ephemeral-agents/milestone/13) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Bind verified execution instances and mediate reads entirely in the Rust host. Prove T1–T9, late cancellation and client isolation without a live Python decision path. Part of #1. Follows Rust M5.

## Exit evidence

Prove T1–T9 through two real local clients without Python decisions. Admit a read, hold its response, cancel one assignment and let its peer and sibling continue. Compare 1,0,1,1 with the frozen 1,1,1,1 control and measure the M4 workload including transport.

## Assignments

- [#129 · Bind real workers and mediate a complete read in Rust](issue-129.md) · [Prompt](prompt-129.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/129)
- [#130 · Replay T1–T9 and broken clients against Rust enforcement](issue-130.md) · [Prompt](prompt-130.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/130)

## Milestone prompt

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
