# [RUST8] Set the end-to-end comparison budget before measuring

[GitHub #123](https://github.com/tyree88/ephemeral-agents/issues/123) · [Milestone spec](spec.md) · [Prompt](prompt-123.txt)

Part of #1 · [Rust M4 · Performance and migration decision](https://github.com/tyree88/ephemeral-agents/milestone/11)

Blocked by: #122

## Scope

Agree on the intended workload, supported machines, clean installation requirements and numeric limits for protected reads and cancellation under contention. Record the baseline method separately from benchmark results.

## Acceptance

- [x] Record an approved, versioned comparison plan with release settings, warmup, samples, concurrency, allow/deny/expiry mix, memory and repeatability criteria. Confirm both engines pass the same cases.
- [x] Leave the benchmark decision blocked if the workload, overhead budget or approver is missing. Do not derive the target from observed results.

## Verification

```sh
python3 -B -m unittest discover -s tests -p test_authorization.py -v
```

Add the relevant assertions to the indicated suites. Include the exact host selection and prove which engine ran. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-014 in PITFALLS.md.

## Approved comparison v1

The maintainer approved the security-first direction, portability requirement and budgets on 2026-12-18. [ADR 0001](https://github.com/tyree88/ephemeral-agents/blob/841701fff65bca3a5d972a61591be12e223e368f/docs/adr/0001-trusted-runtime.md) and the [frozen plan](https://github.com/tyree88/ephemeral-agents/blob/841701fff65bca3a5d972a61591be12e223e368f/docs/rust-m4-comparison.md) are recorded in #157 before any timing. Binding versus Python at each load must stay at or below 110% for complete read p95 and cancellation p99, at least 90% for throughput and at or below 120% for peak host memory. Any unexpected behavior, error, disclosure, provider call or decision fallback invalidates the comparison. The plan specifies the machine, installation checks, workload, clocks, sampling and repeatability rules.

The Python and Rust configurations passed the shared protected-tool and broken-client cases. The native trace covers both phases. #124 will report the measurements separately. #125 remains a human decision.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST8] Set the end-to-end
comparison budget before measuring. https://github.com/tyree88/ephemeral-agents/issues/123

Reverify this completed issue. Report drift without reopening it. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #122.

Audit the approved M4 v1 protocol against the archived run. Preserve the original
workload, sampling, hardware, packaging and limits. Report discrepancies separately. Only
the maintainer can amend the plan.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
