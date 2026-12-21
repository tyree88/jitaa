Part of #201 · [Operations M4 · Explain decisions in one investigation](https://github.com/tyree88/ephemeral-agents/milestone/21) · OPS11

Blocked by: #211

## Scope

Use one task selection for the investigation, activity graph, access map, requests, workers, assignments, decisions and replay. Let an operator see multiple active workers, resolve a request and revoke a specific assignment without navigating away. Preserve the selected task and filters when switching panels.

## Acceptance

- [ ] Start from a plain-English task with no selected deployment. Identify the worker, its current operation, source, access state and reason for the next request. Approve one and revoke another from the same screen.
- [ ] Filter by either a worker or a resource connection and follow a call through its decisions. Concurrent updates cannot change the target of a focused action. A paused view or historical replay cannot submit historical approvals. Live stop controls remain reachable.
- [ ] At narrow and desktop widths, keyboard-only use reaches each action with visible focus. Names and text distinguish workers and statuses without relying on color. Reload or reconnect restores the correct task and reconciles state.

## Verification

Use existing browser checks for desktop, mobile, replay and reload with two workers, two concurrent proposals and a same-name replacement. Verify the selected call in both the owner UI and the independent evidence.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 1, 13–18, 22–25, 27–33 in #201 · RQ3, RQ5 · T4, T7–T8 · P12, P21–P22, P28 · PFL-165, PFL-175