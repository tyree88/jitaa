# [RUST12] Order closure, expiry and restart against current authority

[GitHub #127](https://github.com/tyree88/ephemeral-agents/issues/127) · [Milestone spec](spec.md) · [Prompt](prompt-127.txt)

Part of #1 · [Rust M5 · Assignment lifecycle and audit ordering](https://github.com/tyree88/ephemeral-agents/milestone/12)

Blocked by: #126

## Scope

Serialize cancellation, completion and lazy expiration with current decisions in one Rust authority. Keep one writer per assignment. Maintain the existing local restart policy.

## Acceptance

- [ ] T4–T7 show the first terminal state wins, repeated closure is safe, unchanged peers still work and requests at the deadline fail. A fresh approval after restart works.
- [ ] Race close with release and reject an unauthorized close. Confirm all prior handles fail after restart, including a previously active handle. Recovery never reactivates cancelled work.

## Verification

```sh
python3 -B -m unittest discover -s tests -p test_authorization.py -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-008, PFL-011–013, PFL-056 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST12] Order closure, expiry and
restart against current authority. https://github.com/tyree88/ephemeral-agents/issues/127

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #126. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Order cancellation, completion, expiry and restart against live decisions. Exercise
simultaneous endings, duplicate close, exact deadline, stale references and a peer.
Preserve the first terminal outcome. Require a new binding and approval after restart.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
