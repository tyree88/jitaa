Part of #201 · [Operations M3 · Revoke one assignment](https://github.com/tyree88/ephemeral-agents/milestone/20) · OPS09

Blocked by: #209

## Scope

Define the effect of each operator control and show affected scope before dispatch. Denying a proposal resolves that request. Revoking a grant ends that assignment. Disconnecting a source invalidates routes through that connection across affected executions. Ending an execution closes all of its routes. Preserve an explicit deny-and-end option.

## Acceptance

- [ ] With two sources per worker, disconnect one while requests and reads are outstanding. Block new calls and withhold unreleased results for that source. Other sources remain usable on both workers.
- [ ] Cancel one pending proposal. A stale approval cannot grant its replacement. A whole-execution stop closes that worker’s pending requests and assignments, leaves the peer alive and reports any unconfirmed closure.
- [ ] Reattach an identically named source. It starts with no old authority. Neither a delayed event nor an old tab can reopen the source or a grant.

## Verification

Run a matrix of four controls against two clients and two sources. Record the target reference, surviving calls and withheld reads before and after reconnection.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 16–21, 23–25 in #201 · RQ3–RQ4 · T4–T7 · P07, P15, P22, P46 · PFL-172, PFL-174