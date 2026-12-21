Part of #201 · [Operations M1 · Verify owners and workers](https://github.com/tyree88/ephemeral-agents/milestone/18) · OPS02

Blocked by: #202

## Scope

Use the supervisor’s private control boundary and an application-configured principal verifier. The trusted application sets which owner can commission, approve and withdraw work in each workspace. Bind each operator session to that decision. Treat current loopback cookie access as a local evaluation mode with a visible trust limit.

## Acceptance

- [ ] Two owner sessions see and act only on permitted workspaces. The wrong principal cannot approve, deny, revoke, connect a command or inspect private run details.
- [ ] Worker traffic and exporter credentials cannot perform owner actions. A missing verifier or an expired operator session prevents a new decision without claiming that an existing grant was revoked.
- [ ] An authorized replacement owner session can inspect current state and stop a permitted assignment. A late click from the previous session cannot authorize a different request.

## Verification

Exercise two independent owner sessions and a worker in the reference investigation. Compare decisions and provider counts before and after principal verification is interrupted.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 2, 5–7, 14 in #201 · RQ1–RQ2 · T1, T3 · P04–P05, P37 · ADR 0001