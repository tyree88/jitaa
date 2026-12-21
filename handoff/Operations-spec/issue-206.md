Part of #201 · [Operations M2 · Govern discovery and approval](https://github.com/tyree88/ephemeral-agents/milestone/19) · OPS05

Blocked by: #205

## Scope

Keep connection identity and revision through discovery, approval, invocation and release. Pin the reviewed Kubernetes context binding, namespace, kind and object UID, or MCP server binding, tool definition, fixed inputs and allowed projection. Use trusted adapter policy for read eligibility. A server’s read-only hint alone is insufficient.

## Acceptance

- [ ] Identically named tools and same-named workloads on different connections remain distinct. A named overlapping watch resolves correctly. Ambiguous requests require an explicit choice.
- [ ] Replacing a UID, rebinding a context or changing a tool definition, allowed fields or transport invalidates old scope. No silent reroute or widening. Recheck before dispatch and before release.
- [ ] Two executions using a stateful MCP server cannot receive each other’s session state. Isolate the sessions or refuse an unsupported sharing mode. Reconnecting cannot revive a grant.

## Verification

Run same-name and replacement cases across controlled providers and two context selectors. Change a binding while a response is held. Require zero new calls on stale routes and no release of the held result. Report if both selectors use the same physical cluster.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 9–13, 16, 23 in #201 · RQ1–RQ2 · T2, T16 · P04, P16, P46 · PFL-159, PFL-172