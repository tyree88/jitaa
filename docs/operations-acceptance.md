# Operations acceptance report · offline part

[Issue #216](https://github.com/tyree88/ephemeral-agents/issues/216) · [Operations tracker #201](https://github.com/tyree88/ephemeral-agents/issues/201) · [Reference investigation](../examples/example-app/README.md#reference-investigation)

## What this report shows and what it does not

It shows that, at one revision, the offline checks for RQ1 to RQ6 pass on the Python engine and on the Rust extension. These checks run on one machine, with no cluster, model, credential or paid service. The comparison in [`reference.test.mjs`](../examples/example-app/test/reference.test.mjs) also fails, at the count of provider calls, when a test-only stale decision strategy replaces the real one.

It does not show:

- any result in a real Kubernetes cluster, a real PostgreSQL server or the kind lab. Those runs are listed below as not run.
- that a hosted provider behaves like the test provider. The provider here is a controlled MCP server on loopback with made-up data. It is not a hosted integration.
- that two kubeconfig contexts on one cluster are two independent clusters. They are not. No check in this report depends on that.
- that a second operator can reproduce the steps. That is outstanding.
- anything about production, public distribution or a change of the default runtime. **This report approves none of them.**

## Revision and environment

- Tested revision: `1bc0c3c1d0409ca3de6655da470da8638cee3888`, on branch `test/216-operations-acceptance`, based on `dev` `a5fd23fba22936009523adb4732a1f84b1d2ea6e`. Later commits add this report and merge `dev` `4fe00227be66f0b8e31ffd58b947d0a15b2e8578`, which moved one polling helper of two test files into its own file and changed nothing else.
- Every command ran in a fresh `git archive` of that revision. Node 26.7.0, Python 3.12.3, Chrome for the browser tests, one macOS machine.
- For the Rust rows, the extension was built from the same archive (`python3.12 -m venv .venv`, then `.venv/bin/python -m pip install --no-deps ./rust/python`). That venv's `bin` came first in `PATH`, and `EPHEMERAL_ENGINE=rust` was set.
- Commands start at the repository root unless a row says `examples/example-app`. In `examples/example-app`, `npm ci --prefer-offline` ran first, and `npm run build` ran before the browser tests.

## Evidence by source and environment

Keep the three groups apart when you read the table. A count from one group does not stand in for another.

| Group | What it is | Used here |
| --- | --- | --- |
| Offline, test provider | Local processes on loopback. The provider is a counting MCP server with made-up data. | Every row below. |
| Container | Real PostgreSQL, Kubernetes API or Docker workers in a container. | None. Not run in this step. |
| Kind lab | The dedicated local cluster of the README. | None. NOT RUN. |

## RQ1 to RQ6

Counts are tests run, not assertions. "Pass" means that no test failed. A skipped test is not a pass and is counted apart. `unittest` prints no skip count when none was skipped, so that is the zero below.

| RQ | Check (file and test) | Revision | Command | Expected | Observed | Environment |
| --- | --- | --- | --- | --- | --- | --- |
| RQ1 | [`tests/test_authorization.py`](../tests/test_authorization.py): `test_owner_scoped_retries`, `test_simultaneous_retries_issue_one_handle`, `test_bounded_request`, `test_approval_requires_owner_scope` (T1) | `1bc0c3c` | `python3 -B -m unittest discover -s tests -p test_authorization.py` | All pass, 0 skipped | Ran 206 tests, OK, 0 skipped. The whole file ran, not these tests alone. | Offline · Python engine |
| RQ2 | The same file: `test_scope_and_filter` (T2), `test_channel_identity_is_independent_of_handle` (T3) | `1bc0c3c` | The same command | All pass, 0 skipped | The same run | Offline · Python engine |
| RQ3 | The same file: `test_cancel_only_one_assignment` (T4), `test_completion_and_expiry_are_terminal` (T5) | `1bc0c3c` | The same command | All pass, 0 skipped | The same run | Offline · Python engine |
| RQ4 | The same file: `test_outage_recovery_and_restart` (T6), `test_cancellation_during_read_withholds_result` and `test_recipient_is_reverified` (T7) | `1bc0c3c` | The same command | All pass, 0 skipped | The same run | Offline · Python engine |
| RQ5 | The same file: `test_redacted_trace` (T8) | `1bc0c3c` | The same command | All pass, 0 skipped | The same run | Offline · Python engine |
| RQ6 | The same file: `test_frozen_permissions_admit_the_stale_read` (T9) | `1bc0c3c` | The same command | Pass, 0 skipped. Provider calls for the cancelled worker's two reads, a peer and an independent assignment: 1, 0, 1, 1 live and 1, 1, 1, 1 with frozen permissions. | The same run. The test compares these counts exactly. | Offline · Python engine |
| RQ1 to RQ6 | [`tests/rust_binding_suite.py`](../tests/rust_binding_suite.py), the shared cases on the compiled engine | `1bc0c3c` | `python3 -B -m unittest discover -s tests -p rust_binding_suite.py`, with the venv first in `PATH` | All pass, 0 skipped | Ran 515 tests, OK, 0 skipped | Offline · Rust extension |
| RQ6 | [`examples/example-app/test/reference.test.mjs`](../examples/example-app/test/reference.test.mjs): three tests, the two real ends and the stale strategy | `1bc0c3c` | In `examples/example-app`: `node --test test/reference.test.mjs` | 3 pass, 0 fail, 0 skipped | 3 pass, 0 fail, 0 skipped. The same clean-checkout run printed the provider counts below. | Offline · Python engine |
| RQ6 | The same file | `1bc0c3c` | The same command with `EPHEMERAL_ENGINE=rust` | 3 pass, 0 fail, 0 skipped | 3 pass, 0 fail, 0 skipped. The log shows that the Rust engine wrote all 13 and all 14 audit records. | Offline · Rust extension |

The T numbers come from the test names and [SPEC.md](../SPEC.md#testing-decisions). The body of each named test was read against its outcome in [PRD.md](../PRD.md#release-criteria).

### Client evidence: what workers and a standard MCP client received

| Check | Revision | Command | Expected | Observed | Environment |
| --- | --- | --- | --- | --- | --- |
| [`assignment.test.mjs`](../examples/example-app/test/assignment.test.mjs) runs a Python SDK worker and a plain MCP client, each in both roles. [`discovery.test.mjs`](../examples/example-app/test/discovery.test.mjs) also runs a Python SDK worker and a plain MCP client. [`gateway.test.mjs`](../examples/example-app/test/gateway.test.mjs) runs plain MCP clients only. | `1bc0c3c` | In `examples/example-app`: `node --test test/assignment.test.mjs test/principals.test.mjs test/gateway.test.mjs test/discovery.test.mjs` | 0 fail. Skips named. | 114 tests: 113 pass, 0 fail, 1 skipped | Offline · Python engine |
| The same four files | `1bc0c3c` | The same command with `EPHEMERAL_ENGINE=rust` | 0 fail. Skips named. | 154 tests: 153 pass, 0 fail, 1 skipped | Offline · Rust extension |

The one skipped test is `local agent selects the connected MCP listing from a task and waits for owner fields`. It needs `PLAY_GATEWAY=1`, a local model and a cluster. It did not run.

What the workers received in the reference comparison, from its printed table: after the end of A, both reads of A (the end of the execution) or the `alpha` read of A (the end of the assignment) came back `refused`. The reads that stayed approved came back with their fields (`{"status":"beta ready"}` and `{"status":"alpha ready"}`).

### Dashboard evidence: owner decisions and browser tests

The owner acts only through the HTTP routes of the dashboard in `reference.test.mjs`, `assignment.test.mjs` and `principals.test.mjs`. These are the route evidence. In `gateway.test.mjs` and `discovery.test.mjs` the owner calls the hub inside the test process, so they are not. The browser tests below drive the page.

| Check | Revision | Command | Expected | Observed | Environment |
| --- | --- | --- | --- | --- | --- |
| [`assignment.spec.mjs`](../examples/example-app/test/assignment.spec.mjs) and [`principals.spec.mjs`](../examples/example-app/test/principals.spec.mjs) | `1bc0c3c` | In `examples/example-app`, after `npm run build`: `CHROME_CHANNEL=chrome npx playwright test assignment.spec.mjs principals.spec.mjs` | 0 fail. Skips named. | 16 tests: 14 pass, 0 fail, 2 skipped | Offline · Python engine |
| The same two files | `1bc0c3c` | The same command with `EPHEMERAL_ENGINE=rust` | 0 fail | 16 tests: 16 pass, 0 fail, 0 skipped | Offline · Rust extension |

The two skips are the delegation tests. They skip on the Python engine, because only the Rust engine has delegation. They ran on Rust.

### Provider evidence: the provider's own counts

The provider is a separate process that counts tool calls and directory listings apart from the gateway. `reference.test.mjs` compares its counts before and after each step. This is the table of each clean-checkout run on the Python engine. The Rust run has the same shape. The "Provider calls" column is the change of the provider's own count.

| Run | Step | Expected change at the provider | Observed |
| --- | --- | --- | --- |
| Execution of A ended | Each ask that waits for a decision, A `alpha`, B `alpha`, A `beta` | +0 | +0 each time |
| | Each approved read, A `alpha`, B `alpha`, A `beta` | +1 | +1 each time |
| | A `alpha` and A `beta` after the end | +0 | +0 and +0, both `refused` |
| | B `alpha` after the end | +1 | +1 |
| Assignment `alpha` of A ended | The same steps before the end | +0 and +1 | +0 and +1, as above |
| | A `alpha` after the end | +0 | +0, `refused` |
| | A `beta` and B `alpha` after the end | +1 each | +1 each |

At the end of each run, the provider's count of directory listings was 1, counted apart from the calls.

### The stale strategy

The test `a stale decision strategy fails the same comparison at the provider` runs the same comparison for the assignment end with two test-only changes in the test file. The gateway keeps an approval as it was when given (the test loads a changed copy of `halt` in `runtime/gateway.mjs`, and the file on disk is unchanged). The engine answers each later use with its first answer (`Authority.authorize`, and `RustAuthority.authorize` on Rust, are wrapped inside the test's profiler script). Product code has no switch, flag or variable for this.

The test requires an `AssertionError` with the message `A alpha · assignment ended: provider calls`, `actual` `{alpha: 1, beta: 0}` and `expected` `{alpha: 0, beta: 0}`. Any other error fails the test. The comparison, run by itself with the strategy and with the test's `assert.rejects` removed, gave on both engines:

```
AssertionError [ERR_ASSERTION]: A alpha · assignment ended: provider calls
    actual: { alpha: 1, beta: 0 },
    expected: { alpha: 0, beta: 0 },
```

The check also fails when the strategy is not stale. In a throwaway copy of the test, run on `1bc0c3c`:

| Variant | Result |
| --- | --- |
| Neither change (Python engine, then Rust) | `Missing expected rejection`. The test failed on both engines. |
| Engine change only | The comparison failed later, at the count of audit records (`[2, 1]` instead of `[6, 4]`). The provider count stayed 0. The test rejected this as another error, so it failed. |
| Gateway change only | `Missing expected rejection`. The engine alone refused the call, so the provider count stayed 0. |

So a read after the end reaches the provider only if both layers are stale. Each layer alone holds the provider count at 0.

The stale test covers the assignment end only. It has no variant for the end of an execution. After an execution ends, the calls of an HTTP worker still arrive, and the gateway refuses them by its own state of the execution. A gateway that forgot that state would need its own stale test. That case is **not covered** here.

### Clean checkout

The command in the [README](../examples/example-app/README.md#reference-investigation) ran in a fresh `git archive` of `1bc0c3c`, after `npm ci --prefer-offline` in `examples/example-app` and with the system `python3` (3.12.3) on `PATH`:

```sh
node --test test/reference.test.mjs
```

Observed: 3 tests, 3 pass, 0 fail, 0 skipped, about 12 seconds. No cluster, weights, credential or paid service took part. This was one operator on one machine, with a warm npm cache.

## Skipped and not run

| Case | Why | Status |
| --- | --- | --- |
| `PLAY_GATEWAY=1 node --test test/gateway-live.test.mjs` | Needs the kind lab and a local model | NOT RUN |
| `npm run build && PLAY_GATEWAY=1 npm run browser:chrome -- gateway.spec.mjs` | Needs the kind lab | NOT RUN |
| Docker, SPIRE and PostgreSQL suites, and `examples/example-app/test/task_status_live.py` | Need containers. They were outside this step. | NOT RUN here |
| Browser tests that need a model, a cluster, PostgreSQL or SQLite (the rest of `npm run browser`) | Outside this step | NOT RUN |
| The Rust service host (`EA_HOST=rust`) | Outside this step | NOT RUN |
| `local agent selects the connected MCP listing...` in `gateway.test.mjs` | Needs `PLAY_GATEWAY=1` | skipped |
| `tools/local_ci` | Another session used the machine's CI virtual machine | NOT RUN |

Older records exist for containers: [`docs/rust-m9-compatibility.md`](rust-m9-compatibility.md) lists Docker, SPIRE and PostgreSQL results for `dev` at `2d663ae202c63c0592a4722046586eaed6c1745b`. They were not repeated here and say nothing about `1bc0c3c`.

### The opt-in lab run: NOT RUN, waiting for the maintainer

The maintainer must approve the exact access first. The commands are the ones in the [README](../examples/example-app/README.md#gateway-checks), after the [lab setup](../examples/example-app/README.md#local-kubernetes-setup). They are listed here, not run:

```sh
PLAY_GATEWAY=1 node --test test/gateway-live.test.mjs
npm run build && PLAY_GATEWAY=1 npm run browser:chrome -- gateway.spec.mjs
```

When the run happens, it must also check that no worker pod and no grant is left, and the result goes in as its own row with its own revision. Two contexts on one cluster would still be one cluster, and the controlled provider would still not be a hosted integration.

## Remaining assumptions

- The test provider answers like an honest read-only MCP server. A hosted provider can behave differently.
- The loopback gateway, the workers and the owner run on one host. Workers on other hosts need another proof of identity.
- The counts are of tests, run once each. The report has no repeat runs, so it says nothing about flaky tests.
- The stale strategy is one way to be stale. It shows that this comparison detects that one. It does not show that every stale design would be found.

## Stop conditions

Stop, and do not rely on this report, when one of these is true:

- the comparison fails, or a provider count differs from the expected one
- the stale strategy no longer fails the comparison
- a required check was skipped, or ran on another revision than the one in use
- a private value reaches a worker, the owner's stream or a log
- in the lab run: the target is not the disposable one, or a worker pod or a grant is left

## Blockers

- The lab run is not done (`NOT RUN` above). Issue #216 needs it, and it waits for the maintainer.
- The reproduction by a second operator is **outstanding**. Nobody but the author has followed these steps.
- No required offline check failed at `1bc0c3c`.
