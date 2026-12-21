# [RUST9] Measure isolated decisions and complete protected reads

[GitHub #124](https://github.com/tyree88/ephemeral-agents/issues/124) · [Milestone spec](spec.md) · [Prompt](prompt-124.txt)

Part of #1 · [Rust M4 · Performance and migration decision](https://github.com/tyree88/ephemeral-agents/milestone/11)

Blocked by: #123

## Scope

Add a repeatable local benchmark using identical synthetic workloads for Python, native Rust and Python calling Rust. Separately measure a protected read including invocation, provider and release. Use the approved budget.

## Acceptance

- [x] Publish the reproduction command, machine, profile, sample counts, p50/p95/p99, throughput, memory, errors and clean-install cost. Repeat the run and include cancellation under contention.
- [x] Reject runs with different work, silent fallback, unexpected releases or unequal call counts. Report all budget misses, including native wins erased by binding overhead.

## Verification

```sh
cargo test --manifest-path rust/Cargo.toml --locked --offline --release && python3 -B -m unittest discover -s tests -v
```

These commands check correctness. Include the exact benchmark command and raw summary separately. Use synthetic inputs. Record revision, environment, redacted observations and any skipped paths. Review PFL-011–014 in PITFALLS.md.

## Verification for #124

[PR #158](https://github.com/tyree88/ephemeral-agents/pull/158) · [Results and commands](https://github.com/tyree88/ephemeral-agents/blob/102510dafee59d646afda4b81a51aee097e0d5e5/docs/rust-m4-results.md) · [105 trials](https://github.com/tyree88/ephemeral-agents/blob/102510dafee59d646afda4b81a51aee097e0d5e5/rust/bench/m4-v1.jsonl) · [CI](https://github.com/tyree88/ephemeral-agents/actions/runs/50236034729)

The frozen [v1 comparison](https://github.com/tyree88/ephemeral-agents/blob/ae302bddebb4ccf853b671a76c3577086e436e5c/docs/rust-m4-comparison.md) ran at `bd66a49b6c8968c89d164e8bdcc2ea0fe74da729` on Apple M5, 10 cores, 32 GiB, macOS arm64, CPython 3.12.3 and Rust 1.97.0 release. Each engine and load used five trials with 1,000 warmups and 10,000 measured attempts each. Warm dependency caches, fresh environments and empty targets produced binding install times of 7.49 s and 7.26 s.

All 450,000 isolated decisions and 600,000 protected attempts matched the specified behavior. Both paths withheld all 315,000 cancellations during reads. No observed unauthorized reads, unauthorized disclosures, errors or fallback. The isolated native throughput gain did not survive the validated binding. PFL-067 explains the timer floor.

**Ten budget comparisons passed and two are inconclusive.** Successful read p95 at one worker was 1.1357× with 2/5 pairs inside the limit. Dedicated cancellation p99 at ten workers was 1.0939× with 3/5 inside. The report lists all individual misses. Both complete paths used the Python memory host. SQLite, external providers and an independent Rust process were outside this measurement.

The 122 shared Python tests, 34 binding tests, six Python broken-SDK controls, eight Rust unit tests, offline parity and six benchmark controls passed. The machine-readable results regenerate all tables. Both review axes cleared the final revision `102510dafee59d646afda4b81a51aee097e0d5e5`. The performance budget remains unproven. #125 stays open for the maintainer and M5 has no approval.

## Agent prompt

```text
Work in https://github.com/tyree88/ephemeral-agents on [RUST9] Measure isolated decisions
and complete protected reads. https://github.com/tyree88/ephemeral-agents/issues/124

Reverify this completed issue. Report drift without reopening it. Read AGENTS.md, ADR
0001, BUILD_PLAN.md, ARD.md, SPEC.md, the relevant principles and PITFALLS.md. Verify the
issue, comments and dependencies on GitHub against current main. Check prerequisites #123.

Validate all 105 archived trials with the report tool. Reconcile authorization totals and
calculate all 12 paired budget outcomes. Distinguish reanalysis from any fresh run. Use
the frozen procedure for new timings and retain all samples.

Follow the issue’s acceptance and verification sections. Use isolated fixtures and compare
independent observations. Stop on unexplained differences. Return a reviewable diff or
evidence report with revision, commands, expected and observed outcomes, skips, risks and
next eligible issue. Redact credentials and payloads. Do not merge, deploy, change
defaults or approve decisions.
```
