Part of #201 · [Operations M1 · Verify owners and workers](https://github.com/tyree88/ephemeral-agents/milestone/18) · OPS01

**Start here.** This baseline has no dependencies.

## Scope

Extend the existing gateway and Python client checks with two independent client processes, one local counting MCP provider and two public, read-only tools called alpha and beta. Give A access to alpha and beta. Give B separate access to alpha. Record the current behavior before changing it. This is the control for later milestones.

## Acceptance

- [ ] Run without a cluster, hosted account, model weights or network beyond loopback. The real owner control surface and real gateway handle the requests.
- [ ] Show zero protected calls before approval, one successful permitted read per approved route and no private sentinel in released fields. Count directory refreshes separately.
- [ ] Use the existing end-execution control for A. Confirm A loses both reads and B can still read alpha. Record the missing single-assignment operation explicitly. This baseline must not require the old limitation to persist.

## Verification

Attach a redacted table of execution alias, requested route, decision, provider count delta and worker receipt. Save one repeatable invocation for later issues.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 1–4, 17–20, 38 in #201 · RQ3–RQ6 · T4, T7–T9 · P06, P10, P22