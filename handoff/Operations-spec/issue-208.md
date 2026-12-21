Part of #201 · [Operations M3 · Revoke one assignment](https://github.com/tyree88/ephemeral-agents/milestone/20) · OPS07

Blocked by: #207

## Scope

Expose an owner action targeting the selected assignment reference. Resolve it inside the trusted supervisor and call the existing authority’s close operation. Keep end execution explicit and separate. A worker can remain active when one assignment ends. A retry on the revoked scope cannot silently open a new prompt or restore access.

## Acceptance

- [ ] Revoke A’s alpha assignment twice. Both confirmed responses identify the same terminal outcome. A’s next alpha read makes zero calls. A’s beta read and B’s alpha read each make exactly one successful call on their original sessions.
- [ ] An owner can still end A’s whole execution. B continues. Expiry and completion remain terminal and do not inherit another approval’s deadline.
- [ ] A fresh explicitly commissioned and approved request creates a different assignment. Old references stay closed. A wrong owner, execution or previously selected assignment cannot affect a sibling.

## Verification

Repeat the OPS01 control with the assignment action. Record unchanged client sessions, both provider counters and the worker-visible outcomes. Run the same comparison with a plain MCP client.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 17–21, 24 in #201 · RQ3 · T4–T5 · P04, P07, P15, P22