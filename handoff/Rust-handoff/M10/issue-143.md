# [RUST28] Approve the Rust default and retire duplicate live enforcement

[GitHub #143](https://github.com/tyree88/ephemeral-agents/issues/143) · [Milestone spec](spec.md) · [Prompt](prompt-143.txt)

Part of #1 · [Rust M10 · Default runtime and rollback](https://github.com/tyree88/ephemeral-agents/milestone/17)

Blocked by: #142

## Scope

Review build, parity, integration and rollback evidence before switching supported paths. Keep the Python test reference. Update the support matrix, architecture, quickstart and pitfalls. Retirement waits for all supported consumers and the separate SQLite gate when applicable. SQLite requires #139 before switching that backend.

## Acceptance

- [ ] Verify clean CI and install results on the exact candidate revision. Repeat the M4 comparison and the M3 and M7 outcomes with Python live authorization absent. Record the maintainer decision per path.
- [ ] Do not retire an implementation still required by a supported route. Hold cutover if performance, recovery or evidence is insufficient. External release or deployment requires separate authorization.

## Verification

```sh
cargo test --manifest-path rust/Cargo.toml --locked --offline --release && python3 -B -m unittest discover -s tests -v && (cd examples/example-app && npm ci && npm test && npm run build && npm run browser)
```

Include the exact clean-install and cutover commands for the candidate in addition to these regression checks. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-014–015, PFL-023, PFL-045 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST28] Approve the Rust default
and retire duplicate live enforcement.
https://github.com/tyree88/ephemeral-agents/issues/143

Prepare evidence for the maintainer. Do not decide or close the issue. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #142.
Check #125 for explicit maintainer approval covering this work before implementation. A
closed ticket is insufficient. If blocked, return the missing decision or evidence and
stop.

Prepare a default-switch review for the exact candidate. Verify clean installation,
support matrix, rehearsed rollback, M3, M4 and M7 results, and recovery evidence per
backend. List blockers and recommend go or hold. Leave the final decision, switch and
retirement to an explicitly authorized follow-up.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
