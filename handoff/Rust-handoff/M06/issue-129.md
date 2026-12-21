# [RUST14] Bind real workers and mediate a complete read in Rust

[GitHub #129](https://github.com/tyree88/ephemeral-agents/issues/129) · [Milestone spec](spec.md) · [Prompt](prompt-129.txt)

Part of #1 · [Rust M6 · Worker binding and protected execution](https://github.com/tyree88/ephemeral-agents/milestone/13)

Blocked by: #128

## Scope

Transfer the protected read path from workers.Host and MetadataTool. Bind trusted channel proof to one worker instance, validate the exact arguments used and select the releasable field in the host. Reverify after I/O without retaining the authority lock across it.

## Acceptance

- [ ] Two local client processes complete a valid read and scoped denial through Rust with the Python decision path disabled. Preserve client-visible results and counts.
- [ ] Reject missing or ambiguous proof and reusing a retired alias. Replace or unbind the worker during I/O and observe one read with no result delivered. Disconnect must preserve the recorded effect.

## Verification

```sh
python3 -B -m unittest discover -s tests -p test_authorization.py -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-001–002, PFL-010, PFL-016–018 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST14] Bind real workers and
mediate a complete read in Rust. https://github.com/tyree88/ephemeral-agents/issues/129

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #128. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Bind two verified local processes to distinct execution aliases in the Rust host. Check
admission and release against live proof, scope, time and recipient. Keep provider I/O
outside the authority lock. Run with Python decisions disabled and reconcile independent
provider counts.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
