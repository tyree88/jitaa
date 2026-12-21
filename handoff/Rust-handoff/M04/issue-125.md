# [RUST10] Decide whether Rust should own the runtime

[GitHub #125](https://github.com/tyree88/ephemeral-agents/issues/125) · [Milestone spec](spec.md) · [Prompt](prompt-125.txt)

Part of #1 · [Rust M4 · Performance and migration decision](https://github.com/tyree88/ephemeral-agents/milestone/11)

Blocked by: #124

## Scope

Review the measured end-to-end and packaging results, the broken-client evidence and remaining trust assumptions. Compare retaining the Python host with transferring complete protected execution.

## Acceptance

- [ ] Record the maintainer’s decision and rationale against the predeclared budget with reproducible results. Proceed to M5 only on explicit approval and zero unexplained behavioral differences.
- [ ] Hold M5 on unresolved discrepancies or a decision to retain the Python host. A faster native microbenchmark alone is insufficient.

## Verification

```sh
cargo test --manifest-path rust/Cargo.toml --locked --offline --release && python3 -B -m unittest discover -s tests -v
```

These commands check correctness. Include the exact benchmark command and raw summary separately. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-012, PFL-014 in PITFALLS.md.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST10] Decide whether Rust should
own the runtime. https://github.com/tyree88/ephemeral-agents/issues/125

Prepare evidence for the maintainer. Do not decide or close the issue. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #124.

Prepare the maintainer’s decision packet. Check current native coverage and installation,
review broken-client evidence and explain both inconclusive M4 comparisons. Compare
retaining Python with a bounded independent Rust trial. Recommend a scope with risks and
stop conditions. Leave the decision and M5 untouched. Review the test inventory in #217 as
evidence for the decision.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
