# [RUST13] Correlate audit events and fail closed on uncertain authority

[GitHub #128](https://github.com/tyree88/ephemeral-agents/issues/128) · [Milestone spec](spec.md) · [Prompt](prompt-128.txt)

Part of #1 · [Rust M5 · Assignment lifecycle and audit ordering](https://github.com/tyree88/ephemeral-agents/milestone/12)

Blocked by: #127

## Scope

Emit restricted events for approval, denial, release and closure in the Rust host. Link each to an opaque audit reference and provider request ID, with separate requested and approved aliases. Exercise failure ordering without adding SQLite.

## Acceptance

- [ ] T6–T8 reconcile redacted decisions with actual calls and show no handles, credentials or payloads. Confirm recovery preserves committed cancellation.
- [ ] Inject recording failure and unconfirmed revocation. No unrecorded approval becomes usable, uncertain state denies reads and no unconfirmed cancellation is acknowledged as committed.

## Verification

```sh
python3 -B -m unittest discover -s tests -p test_authorization.py -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-009, PFL-012–013 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST13] Correlate audit events and
fail closed on uncertain authority. https://github.com/tyree88/ephemeral-agents/issues/128

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #127. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Correlate immutable approval, invocation, release and closure records. Inject journal
interruptions before and after commitment. Confirm no false acknowledgement, no unrecorded
allow and no resurrection. Report the scope of any fence. Keep secrets out of audit.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
