# [RUST18] Separate versioned worker requests from private owner commands

[GitHub #133](https://github.com/tyree88/ephemeral-agents/issues/133) · [Milestone spec](spec.md) · [Prompt](prompt-133.txt)

Part of #1 · [Rust M8 · Python and JavaScript clients](https://github.com/tyree88/ephemeral-agents/milestone/15)

Blocked by: #132

## Scope

Define the minimum protected execution protocol for the shared Rust host. Limit worker messages, enforce bounds before decoding, keep owner commands on a private supervisor channel and expose generic worker failures.

## Acceptance

- [ ] A valid versioned operation succeeds through the Rust host. Test transport loss and protocol negotiation with real client processes and show error messages exclude private state.
- [ ] Reject duplicate fields, oversized frames, unsupported versions, forged identity and owner commands from a worker with zero provider calls. Host loss cannot enable cached access.

## Verification

```sh
python3 -B -m unittest discover -s tests -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-029, PFL-032–034 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST18] Separate versioned worker
requests from private owner commands.
https://github.com/tyree88/ephemeral-agents/issues/133

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #132. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Specify and implement a bounded versioned worker protocol separate from private owner
commands. Keep authenticated execution identity on the host. Demonstrate deterministic
denials for invalid, unsupported and interrupted requests before dispatch.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
