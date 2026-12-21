# [RUST15] Replay T1–T9 and broken clients against Rust enforcement

[GitHub #130](https://github.com/tyree88/ephemeral-agents/issues/130) · [Milestone spec](spec.md) · [Prompt](prompt-130.txt)

Part of #1 · [Rust M6 · Worker binding and protected execution](https://github.com/tyree88/ephemeral-agents/milestone/13)

Blocked by: #129

## Scope

Run the full permission boundary suite and M3 controls against the Rust host. Repeat the M4 revocation workload with concurrent workers. Document the trusted local deployment boundary.

## Acceptance

- [ ] Report T1–T9 individually, including live provider deltas 1,0,1,1 and frozen deltas 1,1,1,1. Confirm direct provider access remains blocked and the Python authority is absent from live decisions.
- [ ] Race cancellation against paused I/O, replay an old handle and disconnect a worker. No canary reaches an unauthorized recipient. Record revocation latency against M4.

## Verification

```sh
python3 -B -m unittest discover -s tests -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-001–002, PFL-011–013, PFL-022–023 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST15] Replay T1–T9 and broken
clients against Rust enforcement. https://github.com/tyree88/ephemeral-agents/issues/130

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #129. Check #125 for explicit maintainer approval
covering this work before implementation. A closed ticket is insufficient. If blocked,
return the missing decision or evidence and stop.

Reproduce T1–T9 and broken-client controls through the Rust process. Compare live provider
deltas 1,0,1,1 with frozen 1,1,1,1. Hold one response, cancel before release, and
demonstrate independent sibling and peer progress. Measure the complete transport path
under the M4 workload.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
