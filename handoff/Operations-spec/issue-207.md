Part of #201 · [Operations M2 · Govern discovery and approval](https://github.com/tyree88/ephemeral-agents/milestone/19) · OPS06

Blocked by: #206

## Scope

Carry a single immutable scope from a task proposal to the existing authority. Use distinct non-secret references for the commission, execution, request and assignment. Keep the actual handle private. Show the owner the purpose, source, operation, canonical target, input summary, allowed fields, recipient, call limit and deadline. Preserve automatic progress within the grant.

## Acceptance

- [ ] No protected provider call occurs before approval. Wrong owner, wrong worker, stale ticket, changed scope or unsupported operation cannot mint access.
- [ ] Deliver the identical approval twice. Observe one assignment with the original budget and deadline. Reusing its request key with different scope conflicts.
- [ ] An approved worker performs repeated matching reads without another click. A new resource, tool or projection prompts independently. A refused optional request does not silently close an unrelated assignment.

## Verification

Drive duplicate approvals and two simultaneous requests through the owner surface and both clients. Confirm one charge per admitted call and denial at the exact deadline using the existing controlled clock.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 6, 12–16, 20–21 in #201 · RQ1–RQ2 · T1–T3, T5, T16 · P04–P06, P20, P29, P39 · PFL-174