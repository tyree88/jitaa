# Rust M8 · Python and JavaScript clients

[Rust M8 · Python and JavaScript clients](https://github.com/tyree88/ephemeral-agents/milestone/15) · [Master handoff](https://github.com/tyree88/ephemeral-agents/issues/218)

Give a thin Python SDK and the existing JavaScript worker a shared Rust host. Preserve private owner commands and a protected execution interface with equivalent observable behavior. Part of #1. Follows Rust M7.

## Exit evidence

Version the worker interface independently of owner commands. The Python and JavaScript clients must reproduce M3 and M7 with no local authorization and no Python decision service. Test stale wrappers, transport loss and an unsupported version.

## Assignments

- [#133 · Separate versioned worker requests from private owner commands](issue-133.md) · [Prompt](prompt-133.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/133)
- [#134 · Expose protected execution through a thin Python SDK](issue-134.md) · [Prompt](prompt-134.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/134)
- [#135 · Connect the JavaScript worker and compare both clients](issue-135.md) · [Prompt](prompt-135.txt) · [GitHub](https://github.com/tyree88/ephemeral-agents/issues/135)

## Milestone prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on Rust M8 · Python and JavaScript
clients (#133, #134, #135). https://github.com/tyree88/ephemeral-agents/milestone/15

Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and
PITFALLS.md. Verify the issue, comments and dependencies on GitHub against current main.
Work through eligible issues in dependency order, one reviewable change per issue. Stop at
the milestone boundary. Check #125 for explicit maintainer approval covering this work
before implementation. A closed ticket is insufficient. If blocked, return the missing
decision or evidence and stop.

Version the worker interface independently of owner commands. The Python and JavaScript
clients must reproduce M3 and M7 with no local authorization and no Python decision
service. Test stale wrappers, transport loss and an unsupported version.

Use isolated synthetic fixtures. Never dispatch the same live operation through two
authorities. Stop on unexplained behavioral differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
