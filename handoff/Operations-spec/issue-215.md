Part of #201 · [Operations M5 · Prove recovery and release limits](https://github.com/tyree88/ephemeral-agents/milestone/22) · OPS14

Blocked by: #214

## Scope

Carry the new owner and execution references through the existing single-purpose readiness probe repair. Keep the proposed change, bounded verification read and actual observed rollout visible on the investigation. Keep the dedicated local lab as the only write target.

## Acceptance

- [ ] Read approval alone sends zero patches. Require a separate decision showing cluster, namespace, UID, generation, evidence, exact old and new probe port, verification scope and effect limits.
- [ ] Reject drift, replacement, stale approval and cancellation before dispatch. One approval permits at most one patch. A lost response after dispatch reports an uncertain effect. Do not retry or claim rollback.
- [ ] Show patch acknowledgement and verified rollout separately. Verify the same UID and expected generation, desired and available replicas through the bounded verification assignment. A failed verification does not authorize another change.

## Verification

Use a disposable lab Deployment for success and controlled provider barriers for drift, cancellation and uncertain outcomes. Record patch count and independent rollout status. Clean up only the test UID and leave the operator’s exercise untouched.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 14–16, 25–26, 35–37 in #201 · RQ1, RQ4–RQ5 · T7, T33 · P06–P07, P13, P30 · PFL-164