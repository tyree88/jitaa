# [RUST21] Reproduce identity and revocation across local, Docker and SPIRE workers

[GitHub #136](https://github.com/tyree88/ephemeral-agents/issues/136) · [Milestone spec](spec.md) · [Prompt](prompt-136.txt)

Part of #1 · [Rust M9 · Integration and recovery parity](https://github.com/tyree88/ephemeral-agents/milestone/16)

Blocked by: #135

## Scope

Verify the Rust host across local process, Docker and optional SPIRE identity adapters. Keep transport-specific proof separate from binding and record the exact environments exercised.

## Acceptance

- [ ] Show valid reads, credential renewal on the same bound instance, copied handle denial, fresh approval on replacement and worker retirement. Report each runtime separately.
- [ ] A shared workload identity alone cannot authorize a replacement. A skipped adapter stays unverified and cannot switch to the new default.

## Verification

```sh
python3 -B -m unittest discover -s tests -v && python3 -B -m unittest discover -s tests -p docker_suite.py -v && ./lab/run.sh
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-001–007, PFL-014, PFL-017–019 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST21] Reproduce identity and
revocation across local, Docker and SPIRE workers.
https://github.com/tyree88/ephemeral-agents/issues/136

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #135. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Compare local, Docker and SPIRE execution bindings separately. Exercise renewal,
replacement, cancellation during a read, peer isolation and retirement. Capture proof and
cleanup per environment. Identify skipped routes explicitly.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
