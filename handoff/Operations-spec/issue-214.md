Part of #201 · [Operations M5 · Prove recovery and release limits](https://github.com/tyree88/ephemeral-agents/milestone/22) · OPS13

Blocked by: #212, #213

## Scope

Reuse the core’s existing recovery semantics and distinguish them from cached browser data and saved connector history. Handle lost replies, authority loss and host replacement explicitly. Do not infer a durable authorization decision from a graph event or add a new persistence engine.

## Acceptance

- [ ] After browser reconnect, show only host-confirmed current grants. After host replacement, old worker sessions, approvals and handles cannot resume. Imported commands stay paused until reviewed again.
- [ ] Interrupt the host before invocation, during a held reply and after an owner decision whose acknowledgement is lost. No unauthorized release, duplicate provider read or silent reapproval occurs. Surface uncertain outcomes and require reconciliation.
- [ ] Retained history is read-only, scoped to its owner and clearly marked when incomplete. If authoritative evidence is unavailable, show the gap and deny affected work. An authorized new execution starts only with fresh approval.

## Verification

Run the existing SQLite recovery and private authority failure patterns through the investigation. Compare recovered state with external counters, including after history eviction. Document the guarantees of the selected host mode.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 21, 24–30, 35–36 in #201 · RQ4–RQ5 · T5–T8 · P08, P10, P22, P27–P28 · #106–#114