# [RUST3] Compare Rust with the Python reference in offline CI

[GitHub #118](https://github.com/tyree88/ephemeral-agents/issues/118) · [Milestone spec](spec.md) · [Prompt](prompt-118.txt)

Part of #1 · [Rust M1 · Portable authorization core](https://github.com/tyree88/ephemeral-agents/milestone/8)

## Change

Exercise the same synthetic decisions from RUST1 against RUST2. Fail on any difference in outcome, denial reason or new expiry transition. Add a separate offline check and reproduction instructions. Keep the existing Python-only checks independent of Cargo.

## Acceptance

- [ ] `cargo test --manifest-path rust/Cargo.toml --locked --offline` compares both implementations, rejects empty coverage and reports the failing case on mismatch.
- [ ] Demonstrate that a deliberate exact-deadline regression in a disposable copy fails the comparison. Restore the baseline and run the full Python offline suite.
- [ ] Document the build plan, relevant PFL-008 through PFL-014 checks and untested boundaries. Report local evidence separately from hosted CI. No native bindings, SDK or end-to-end Rust enforcement claims.

Depends on #117 using the vectors from #116.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST3] Compare Rust with the
Python reference in offline CI. https://github.com/tyree88/ephemeral-agents/issues/118

Reverify this completed issue. Report drift without reopening it. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #117
using the vectors from #116.

Reproduce offline parity against Python and verify case uniqueness after conversion.
Reconcile the 1,344 reference scenarios with 1,128 distinct Rust inputs including 72
missing-assignment inputs. Explain any drift.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
