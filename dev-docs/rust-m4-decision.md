# Rust M4 · Decision packet for #125

[Issue #125](https://github.com/tyree88/ephemeral-agents/issues/125) · [Coverage check #217](https://github.com/tyree88/ephemeral-agents/issues/217) · [Handoff #218](https://github.com/tyree88/ephemeral-agents/issues/218) · [Archived M4 results](rust-m4-results.md) · [Frozen plan](rust-m4-comparison.md) · [ADR 0001](../docs/adr/0001-trusted-runtime.md)

**Status: decided on 2026-12-21.** The maintainer [approved the full transfer](https://github.com/tyree88/ephemeral-agents/issues/125#issuecomment-7931789923), with the missing rules added to #126–#132 first and without SQLite (#139). Python stays the default until #143. The rest of this packet is the evidence as it stood before the decision.

**Recommendation: option A now, which keeps the Python host and holds M5. Choose option B if an independent Rust host remains the goal.** No tested behavior differed between the engines. The obstacle is scope. Since M4 was timed, the host gained rules that Rust never evaluates, and no migration issue names them. A Rust host could meet #126–#130 as written and still omit them.

## What changed since M4 was timed

`authorization.py` had 256 lines at the timed revision `bd66a49` and has 2,045 at `cb875da`, after 61 commits to that file. The Rust evaluator still decides one thing: a metadata read at invocation and release. Under `engine="rust"`, Python alone decides:

- every decision on a write assignment, at invocation and commit
- specialist launch and binding
- after a native allow: the approved definition and adapter, a required narrower operation, an undecided write, a mandatory review, the read budget, and a suspension since the invocation even if the assignment was resumed
- approvals, shared read pools, preapproved requests, offers, discovery, and every change of state, including restriction, suspension and surrender, except an expiry found by a read decision

Issues #126–#130 name owner permissions, handles, deadlines, retry keys, closure, audit and worker binding. #131 covers launch and binding. The scope and acceptance text of #126–#143 does not mention writes, read budgets, suspension, mandatory review, pinned adapters, narrower operations, preapproval or offers.

## Coverage of the native suite (#217)

| Local class pair | Python cases | Rust cases | Missing from Rust | Rust only |
| --- | ---: | ---: | --- | ---: |
| Authorization at `cb875da` | 158 | 164 | `test_a_cancelled_provider_keeps_the_channel_in_step` | 7 |
| Authorization at `e2d604b` | 158 | 165 | none | 7 |
| Broken SDK, both revisions | 7 | 7 | none | 0 |

The missing case was defined on the Python class alone. It passed at `cb875da` when run by hand with the native binding, so this was a coverage gap and not a wrong decision. It is now shared, with its Python name and body unchanged. A new check fails when a local reference case is missing from its Rust class. It failed on the earlier selection and passes now.

**Rust-only cases.** All seven test the binding itself: decision facts at both phases, the deadline trace against Python, faulty native results, launch and bind staying on Python, and three stale or widened native allows.

**Not paired.** `EngineSelectionTests` (1) checks startup without the binding. `ExistingAgentTests` (2) checks approval receipts and an existing worker on the default engine. SQLite and Docker are separate backends that use the Python evaluator.

**A shared name does not mean Rust decided anything.** A profile of all 172 paired Rust cases at `e2d604b` found:

| Compiled calls observed | Cases |
| --- | ---: |
| Invocation and release | 78 |
| Invocation only | 16 |
| None: every decision concerns a write | 32 |
| None: the case asks for no protected decision | 42 |
| None: the test replaces the native function | 3 |
| None: specialist launch and bind | 1 |

### Two kinds of cancellation

| Event | Native decisions | Provider calls | Worker receives |
| --- | --- | ---: | --- |
| The provider abandons its own call | invoke active → approved | 1 | A denial. The next read on the same session succeeds after a new invocation and release. |
| The owner cancels during a held read | invoke active → approved, release cancelled → cancelled | 1 | A denial. A retry adds no provider call. |

The shared contract from #218 gave the same result on both engines. With A's alpha read held, the owner cancelled only A/alpha. That attempt made one provider call and released nothing. Retrying A/alpha, A/beta and B/alpha on the original sessions added 0, 1 and 1 calls.

### Completed work rechecked (M1–M3)

All 1,344 parity scenarios agree. Each control below was changed in a disposable copy, and the matching test failed as required.

| Change | Detected by |
| --- | --- |
| Deadline `>=` becomes `>` | Parity, at exactly 10.25 seconds |
| Duplicate reference target | Parity uniqueness check |
| Missing-assignment inputs collapsed | Parity distinct-input count |
| Release check removed | Broken SDK, both engines, on disclosed bytes |
| Provider file left reachable | Direct route probe, both engines |
| Provider cancellation not answered | Channel case, both engines |
| Broken SDK case dropped from Rust | New coverage check |

## Performance against the frozen budget

The archived trials pass the integrity check in `report.py` and reproduce the published table: ten passes and two inconclusive. They describe a host that has since changed, so the complete recipe ran **once** more on clean `cb875da`. These are separate results. Nothing was pooled, dropped or repeated, and the limits are unchanged.

| Workers | Metric | Limit | Archived `bd66a49`, 2026-12-18 | Current `cb875da`, 2026-12-22 UTC |
| ---: | --- | ---: | --- | --- |
| 1 | Read p95 | ≤ 1.10 | 1.1357 · **inconclusive** (2, 3, 4) | 0.9571 · pass |
| 1 | Cancel p99 | ≤ 1.10 | 0.9628 · pass | 1.0821 · **inconclusive** (3, 4) |
| 1 | Attempts/s | ≥ 0.90 | 0.9631 · pass (2) | 0.9870 · pass |
| 1 | Peak RSS | ≤ 1.20 | 1.0230 · pass | 1.0084 · pass |
| 10 | Read p95 | ≤ 1.10 | 1.0321 · pass (2) | 1.0155 · pass |
| 10 | Cancel p99 | ≤ 1.10 | 1.0939 · **inconclusive** (2, 5) | 1.0143 · pass |
| 10 | Attempts/s | ≥ 0.90 | 0.9836 · pass | 0.9891 · pass |
| 10 | Peak RSS | ≤ 1.20 | 1.0268 · pass | 0.9958 · pass |
| 100 | Read p95 | ≤ 1.10 | 0.9498 · pass (1) | 1.0217 · pass |
| 100 | Cancel p99 | ≤ 1.10 | 0.9314 · pass (4) | 0.9252 · pass |
| 100 | Attempts/s | ≥ 0.90 | 1.0140 · pass | 0.9859 · pass |
| 100 | Peak RSS | ≤ 1.20 | 1.0338 · pass (1) | 1.0054 · pass (1) |

Median of five paired ratios, binding divided by Python. Numbers in parentheses are the pairs that missed. Neither run meets the whole budget. All 105 current trials passed the work, call count and disclosure checks.

**Why the archived pairs split.**

- **One worker, read p95.** The added time was 9.4, 8.8 and 4.8 µs in the pairs that missed, and 1.5 and −1.5 µs in the others. The median ratio at p50 was 1.022. Python's own p95 varied by 1.18× between pairs, more than the 10% the rule allows.
- **Ten workers, cancel p99.** The ratio was 1.000 at p50 and 1.017 at p95. The gap appears only at p99, where Rust varied by 1.20× between pairs and Python by 1.03×.
- **Reading.** Both splits are mostly in the tail, and neither recurred in the current run. A different tail comparison split instead, by about 2 µs. This is consistent with scheduling noise near the limit, but five pairs cannot prove it. A small cost from the binding remains possible: at one worker the current cancel p99 was slower with Rust in all five pairs.

**The current run is less stable, so treat its passes with care.** Ratios ranged from 0.47 to 1.02 for read p95 at one worker, 0.61 to 1.03 for cancel p99 at 100 workers and 0.97 to 1.25 for peak RSS at 100 workers. Python itself varied by 2.47× and 2.05× between pairs on the first two. `report.py` prints every range.

The current run shared the machine with other work. The load average was 5.3 on 10 cores before it started, and the archived run recorded no load figure. The binding shows no consistent speed advantage in either run. Neither run predicts an independent Rust host, which adds a process boundary and transport.

## Installation and operational cost

| | Archived | Current |
| --- | ---: | ---: |
| Build and install, warm dependency caches | 7.49 s | 7.99 s |
| Bytes added to the environment | 505,756 | 505,752 |

The binding needs a Rust toolchain to build and has no published wheel. The Python default needs neither. An independent host would also add process supervision, an authenticated owner channel, versioned transport and a second release artifact ([ADR 0001](../docs/adr/0001-trusted-runtime.md#alternatives-and-limits)). Those costs have not been measured.

## Options for the maintainer

| Option | Gains | Risks |
| --- | --- | --- |
| **A. Keep Python, hold M5. Recommended now.** | One enforcement implementation today, with full policy. No new process. | Other languages still depend on a Python host. |
| **B. Amend the M5–M6 scope, then approve a bounded trial. Recommended if the Rust host remains the goal.** | Tests the language-independent boundary with every current rule either ported or refused. | More work than #126–#130 describe. Policy keeps moving in Python meanwhile. |
| **C. Approve M5 as written.** | Fastest start. | The Rust host can pass its issues while omitting current rules. |

**Proposed bounds for B.** In-memory authority, synthetic data, metadata reads only, #126–#130, then stop. First add a rule inventory to #126. The trial host must refuse any assignment that needs a rule it does not implement. Python stays the default, with no dual dispatch and no fallback.

**Stop the trial if** a behavior difference is unexplained, an unsupported rule is ignored instead of refused, a cancelled read is released, a closure is acknowledged before it is confirmed, or the M6 workload with transport misses the frozen budget.

**Record on #125:** the option chosen, the reason, whether the inconclusive comparisons are accepted, and for B the approved scope. Closing the issue without that record does not permit M5.

## Reproduce

Apple M5, 10 cores, 32 GiB, macOS 26.6.2 arm64, CPython 3.12.3, rustc and Cargo 1.97.0. Coverage and correctness ran from a clean export of `e2d604b` with a newly built binding. Timing ran from a clean export of `cb875da`. The commits between them change tests only.

| Check at `e2d604b` | Result |
| --- | --- |
| `python3 -B -m unittest discover -s tests -v` | 796 passed |
| `.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -v` | 173 passed |
| `cargo test --manifest-path rust/Cargo.toml --locked --offline --release` | 11 passed |
| `python3 -B -m unittest discover -s rust/bench -v` | 7 passed |

```sh
python3 -B rust/bench/report.py < rust/bench/m4-v1.jsonl       # archived
python3 -B rust/bench/report.py < rust/bench/m4-cb875da.jsonl  # current
```

The [M4 recipe](rust-m4-results.md#reproduce) produces a new timing run.

**Not run.** Docker, SPIRE, PostgreSQL and Playground browser suites, Linux timing, SQLite under Rust and any independent Rust host. The profile that counted compiled calls was a one-off script and is not kept in the repository. The coverage check compares names. It would not notice a case that is skipped or overridden without calling the shared body.

Pitfalls checked: PFL-012, PFL-014, PFL-057, PFL-062 and the new PFL-177. Principles: P06 and P30.
