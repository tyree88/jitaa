Part of #201 · [Operations M4 · Explain decisions in one investigation](https://github.com/tyree88/ephemeral-agents/milestone/21) · OPS10

Blocked by: #210

## Scope

Normalize existing gateway and investigation observations into one operator-readable event contract. Include stable source, task, worker, request, assignment and call references where available, origin, ordering, observation time and outcome. Keep authority history separate from the dashboard’s bounded feed. Do not synthesize missing observations.

## Acceptance

- [ ] For a denied, withheld and released call, reconstruct just the applicable phases. Distinguish dispatch, provider confirmation, release, worker receipt and publication. If receipt is unavailable it remains unknown.
- [ ] Replay duplicated and out-of-order observations. Counts stay accurate across sources and overlapping call labels. A gap in bounded history is visible, with the last confirmed state clearly distinguished from live state.
- [ ] Owner views and exports omit raw task text by default, credentials, usable handles, command arguments and unapproved payloads. Approved fields and safe measurements follow the applicable disclosure policy.

## Verification

Compare the graph export to independently captured provider and client observations for OPS08. Include private sentinel values and a missing receipt. Verify absence across stream, replay, error messages and export.

Record the tested revision, repeatable steps, expected and observed outcomes and remaining limits. Use synthetic names and redact private values from all public evidence.

## Platform references

Stories 22, 25–30 in #201 · RQ4–RQ5 · T7–T8 · P08, P10, P12–P14, P21, P28 · PFL-167, PFL-168