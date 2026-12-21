# [RUST1] Capture Python invocation and release decisions as reproducible test vectors

[GitHub #116](https://github.com/tyree88/ephemeral-agents/issues/116) · [Milestone spec](spec.md) · [Prompt](prompt-116.txt)

Part of #1 · [Rust M1 · Portable authorization core](https://github.com/tyree88/ephemeral-agents/milestone/8)

## Change

Pin the input and outcome contract for the two protected checks in authorization.py. Use an offline synthetic clock and the existing Python Authority to generate cases for known and missing assignments, both phases, different workers, changed scope, terminal states and time on either side of the exact deadline. Capture the decision, restricted reason and whether the check newly expired an assignment. Include overlapping failures to establish precedence.

## Acceptance

- [ ] Run `python3 -B rust/tests/reference.py` twice. The same inputs yield identical vectors without handles or raw data.
- [ ] Show that a wrong worker at the deadline does not expire the assignment and an eligible caller at the deadline does. A cancelled release stays cancelled.
- [ ] Run `python3 -B -m unittest discover -s tests -p test_authorization.py`. The existing Python suite stays green.

Document PFL-009 through PFL-013 and the limits of a decision-only test. Keep the public tool tests and SQLite work in #106 separate.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST1] Capture Python invocation
and release decisions as reproducible test vectors.
https://github.com/tyree88/ephemeral-agents/issues/116

Reverify this completed issue. Report drift without reopening it. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main.

Reproduce synthetic Python decision vectors twice and compare output byte for byte.
Include overlapping faults, invocation versus release, missing assignments, and times just
before, at and after expiry. A wrong caller must not advance expiry.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
