Part of #201 · [Operations M5 · Prove recovery and release limits](https://github.com/tyree88/ephemeral-agents/milestone/22) · OPS15

Blocked by: #215

## Scope

Provide a one-command offline comparison after setup, plus a separately documented opt-in kind run. Reuse the initial reference investigation, owner UI and standard client. Record a compatibility table by evidence source and tested environment. Report unknowns and explicit stop conditions.

## Acceptance

- [ ] From a clean checkout, run the offline comparison without a cluster, weights, credentials or paid services. A deliberately stale test-only decision strategy fails the comparison. The real protected path passes.
- [ ] Publish a redacted mapping from RQ1–RQ6 to checks, pinned revision, command, expected and observed counts, environment, skipped cases and remaining assumptions. Include client, dashboard and provider evidence.
- [ ] Run the opt-in lab proof on a disposable target. Verify no leftover worker pods or grants. Distinguish two contexts on one cluster from independent clusters, and a controlled MCP provider from a hosted integration.
- [ ] Document any failed required check as a blocker. Do not promote this report into a production, public distribution or runtime migration approval.

## Verification

Have a second operator follow the documented steps without private setup notes. Record observed results or mark that independent reproduction outstanding. Close the parent only when all milestone exit checks have evidence.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 1–4, 19–21, 29–30, 34–40 in #201 · RQ1–RQ6 · T1–T9 · P10, P17, P21 · ADR 0001