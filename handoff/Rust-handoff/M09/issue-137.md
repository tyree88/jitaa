# [RUST22] Reconcile PostgreSQL reads with Rust access and release decisions

[GitHub #137](https://github.com/tyree88/ephemeral-agents/issues/137) · [Milestone spec](spec.md) · [Prompt](prompt-137.txt)

Part of #1 · [Rust M9 · Integration and recovery parity](https://github.com/tyree88/ephemeral-agents/milestone/16)

Blocked by: #135

## Scope

Run direct and commissioned PostgreSQL cases through Rust using synthetic rows. Keep the independent database counter and per-worker request attribution. Restrict database access to the trusted provider.

## Acceptance

- [ ] Changed source values produce changed findings. A cancelled read before invocation adds zero database calls. Cancellation after SQL adds one and releases nothing. Reconcile per worker.
- [ ] Kill a worker during delivery and run peers concurrently. Fail if the disconnect hides a confirmed read, any client connects directly or an unexplained query goes unattributed.

## Verification

```sh
examples/postgres/run.sh
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-001, PFL-022–023, PFL-035–036, PFL-042 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST22] Reconcile PostgreSQL reads
with Rust access and release decisions.
https://github.com/tyree88/ephemeral-agents/issues/137

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #135. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Reconcile direct and commissioned Rust reads with an independent PostgreSQL counter on
synthetic rows. Vary the source value. Demonstrate zero database calls before admission,
one call and no release after cancellation during SQL, and unaffected peers.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
