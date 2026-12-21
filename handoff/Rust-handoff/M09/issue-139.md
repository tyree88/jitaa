# [RUST24] Verify SQLite recovery before switching the persistent backend

[GitHub #139](https://github.com/tyree88/ephemeral-agents/issues/139) · [Milestone spec](spec.md) · [Prompt](prompt-139.txt)

Part of #1 · [Rust M9 · Integration and recovery parity](https://github.com/tyree88/ephemeral-agents/milestone/16)

Blocked by: #128, #135, #112, #114

## Scope

Conditional on shipping SQLite. Reuse the accepted storage contract from #106–#114 and keep its implementation separate. This issue gates only the persistent backend. The in-memory route may proceed independently.

## Acceptance

- [ ] Replay the accepted recovery walkthrough, crash and contention cases using Rust. Preserve verified history across restart, reject every prior handle and require new approval.
- [ ] Reject uncertain state and mismatched history. If SQLite is outside this release, record the exclusion without claiming a passing migration. Require this issue before enabling SQLite cutover.

## Verification

```sh
python3 -B -m unittest discover -s tests -v && (cd examples/example-app && npm test)
```

Also run the accepted crash and restart commands from #112 and #114. Offline results alone do not verify recovery. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-008–013 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST24] Verify SQLite recovery
before switching the persistent backend.
https://github.com/tyree88/ephemeral-agents/issues/139

Implement this issue only after its prerequisites are satisfied. Begin with a failing
acceptance check. Read AGENTS.md, ADR 0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant
principles and PITFALLS.md. Verify the issue, comments and dependencies on GitHub against
current main. Check prerequisites #128, #135, #112, #114. Check #125 for explicit
maintainer approval covering this work before implementation. A closed ticket is
insufficient. If blocked, return the missing decision or evidence and stop.

Only for the persistent backend, verify #112, #114, #128 and #135. Replay SQLite crash,
contention, history verification and recovery against Rust. Reject every old handle and
require fresh approval. Do not expand this gate to the in-memory route.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
