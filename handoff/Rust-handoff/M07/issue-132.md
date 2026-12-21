# [RUST17] Separate result release from verified finding publication

[GitHub #132](https://github.com/tyree88/ephemeral-agents/issues/132) · [Milestone spec](spec.md) · [Prompt](prompt-132.txt)

Part of #1 · [Rust M7 · Commissioning and finding publication](https://github.com/tyree88/ephemeral-agents/milestone/14)

Blocked by: #131

## Scope

Port publication checks from the delegation review and Playground host. Require the intended recipient, current worker, matching request and single-use verified evidence. Serialize completion with cancellation. Keep domain calculations in trusted adapters.

## Acceptance

- [ ] Trace provider reads, specialist releases and reviewer findings separately. Expect 0/0/0 before invocation, 1/0/0 for cancellation during I/O, 1/1/0 after release but before publication, and 1/1/1 without cancellation.
- [ ] Deny replay, wrong recipients or workers, changed request IDs, unsupported claims and late publication after cancellation or expiry. A failed peer does not suppress an independent finding.

## Verification

```sh
python3 -B -m examples.delegation.demo && python3 -B -m unittest discover -s tests -p test_delegation.py -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-025, PFL-031, PFL-047–048 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST17] Separate result release
from verified finding publication. https://github.com/tyree88/ephemeral-agents/issues/132

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #131. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Authorize publication separately from release. Bind single-use evidence to request,
verified worker, audience and claim. Compare provider/release/publication counts of 0/0/0,
1/0/0, 1/1/0 and 1/1/1 across the three cancellation points and success.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
