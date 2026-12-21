# [RUST23] Verify Playground storage, release and order scenarios on Rust

[GitHub #138](https://github.com/tyree88/ephemeral-agents/issues/138) · [Milestone spec](spec.md) · [Prompt](prompt-138.txt)

Part of #1 · [Rust M9 · Integration and recovery parity](https://github.com/tyree88/ephemeral-agents/milestone/16)

Blocked by: #137

## Scope

Run the Playground with the Rust host across storage, release readiness and order fulfillment. Check guided behavior and browser evidence. Track optional live model checks separately.

## Acceptance

- [ ] Exercise 24 and 25 hours, changed stock quantities, cancellation after SQL and interruption before publication. Confirm actual reads, outcomes and timeline ordering match. Verify cleanup.
- [ ] Inject a contradictory answer or peer failure and ensure an unsupported finding never publishes. Retain confirmed reads on disconnect. Record skipped optional model runs.

## Verification

```sh
cd examples/example-app && npm ci && npm test && npm run postgres && npm run build && PLAY_DB=1 npm run browser
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-035–038, PFL-040–048, PFL-055 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST23] Verify Playground storage,
release and order scenarios on Rust.
https://github.com/tyree88/ephemeral-agents/issues/138

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #137. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Exercise the Playground storage, release and order flows through Rust. Compare 24 versus
25 hours, varied stock, cancellation after SQL and cancellation before publication.
Reconcile browser events against actual effects. Report optional live inference
separately.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
