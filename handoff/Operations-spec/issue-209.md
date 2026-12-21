Part of #201 · [Operations M3 · Revoke one assignment](https://github.com/tyree88/ephemeral-agents/milestone/20) · OPS08

Blocked by: #208

## Scope

Order invocation and release separately against the selected assignment. Cancellation must reach the trusted authority during provider I/O. Keep other in-flight calls independent. Show pending, confirmed and unconfirmed outcomes accurately. Publication, where supported, remains a separate decision.

## Acceptance

- [ ] Before admission, cancellation yields zero provider calls. After admission but before release, the provider observes exactly one call and the worker receives no protected fields. After release, do not claim recall.
- [ ] Pause A’s alpha response with a provider barrier. Revoke without opening the barrier. A’s beta and B’s alpha still complete. Then release the barrier and observe a withheld result for the same call ID.
- [ ] Drop the control reply or lose the authority during the race. The UI shows uncertainty until reconciled. No optimistic success, automatic provider retry or late publication.

## Verification

Use the existing held-response MCP fixture and controlled clock. Capture an ordered decision trace, independent provider log and both client receipts. Avoid sleeps or visual timing as the oracle.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 18–21, 25–26 in #201 · RQ3–RQ5 · T4, T6–T8 · P06–P07, P13, P22 · PFL-154