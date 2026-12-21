Part of #201 · [Operations M1 · Verify owners and workers](https://github.com/tyree88/ephemeral-agents/milestone/18) · OPS03

Blocked by: #202

## Scope

Reuse the host’s worker-binding and agent registry contracts for a supervised local client. Resolve the verified execution at the trusted boundary and bind its channel, worker alias and lifetime. Maintain compatibility for a bring-your-own MCP client with an explicit session-only trust label. Do not present a registration key as process proof.

## Acceptance

- [ ] Two executions of the same registered agent have different aliases and independent authority. A supplied display name, trace or claimed worker ID changes neither binding.
- [ ] Replacing a worker, retiring its channel or losing proof blocks its protected calls. Replacement requires a fresh binding and approval. Credential renewal alone grants no new scope or time.
- [ ] An owner can distinguish supervised, session-only and telemetry-only sources. A route requiring verified execution refuses a session-only client before provider access.

## Verification

Use two actual local clients and a replacement process. Compare the host binding, visible trust level, provider call counts and released results. Exercise a client with no SDK-side permission checks.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 3–8, 21 in #201 · RQ2 · T3, T25, T28 · P03–P05, P16, P47 · ADR 0001