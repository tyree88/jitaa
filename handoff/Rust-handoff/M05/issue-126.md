# [RUST11] Issue owner-scoped assignments from one Rust authority

[GitHub #126](https://github.com/tyree88/ephemeral-agents/issues/126) · [Milestone spec](spec.md) · [Prompt](prompt-126.txt)

Part of #1 · [Rust M5 · Assignment lifecycle and audit ordering](https://github.com/tyree88/ephemeral-agents/milestone/12)

Blocked by: #125

## Scope

After a recorded M4 go decision, move canonical request validation, owner permissions, recipient checks, secure handles, deadlines and retry keys into an in-memory Rust host. Preserve the Python owner interface as an adapter. Keep the evaluator pure.

## Acceptance

- [ ] T1 and T5 show concurrent identical retries create one assignment and deadline. A different owner is isolated. Compare independent Python and Rust runs without issuing two live approvals.
- [ ] Reject changed inputs under a reused key, invalid duration, unauthorized owner or recipient and ambiguous resource names. No retry revives a closed assignment.

## Verification

```sh
python3 -B -m unittest discover -s tests -p test_authorization.py -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-008, PFL-016 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST11] Issue owner-scoped
assignments from one Rust authority.
https://github.com/tyree88/ephemeral-agents/issues/126

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #125. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Implement owner-scoped approval in a single in-memory Rust authority. Test concurrent
identical retries, changed inputs, distinct owners, invalid scope, recipient and
deadlines. Issue once, preserve the original budget and never revive a terminal grant.
Compare isolated Python and Rust fixtures.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
