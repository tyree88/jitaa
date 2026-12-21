# [RUST16] Authorize specialist launch and binding independently in Rust

[GitHub #131](https://github.com/tyree88/ephemeral-agents/issues/131) · [Milestone spec](spec.md) · [Prompt](prompt-131.txt)

Part of #1 · [Rust M7 · Commissioning and finding publication](https://github.com/tyree88/ephemeral-agents/milestone/14)

Blocked by: #130

## Scope

Port independent owner approval, the one-launch reservation and the distinct launch and bind checks from examples/delegation/review.py. A supplied alias alone cannot establish a bound execution. Keep the original deadline and retire partial starts.

## Acceptance

- [ ] Duplicate approval or concurrent start attempts produce at most one actual launch. Denied work starts zero workers. Independently approved siblings can finish separately.
- [ ] Cancel or expire during startup, replay a private channel and try self-approval. Fail before any provider read and verify cleanup even after a binding failure.

## Verification

```sh
python3 -B -m examples.delegation.demo && python3 -B -m unittest discover -s tests -p test_delegation.py -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-024, PFL-026–029 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST16] Authorize specialist
launch and binding independently in Rust.
https://github.com/tyree88/ephemeral-agents/issues/131

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #130. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Separate commissioning permission, one-time launch and verified execution binding in Rust.
Prove zero starts on denial, one start on duplicate or concurrent approval and no
inherited authority on replacement. Preserve independent siblings.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
