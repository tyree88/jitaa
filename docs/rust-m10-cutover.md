# Rust M10 · Controlled cutover and rollback

[Issue #142](https://github.com/tyree88/ephemeral-agents/issues/142) · [Build plan, M10](../BUILD_PLAN.md#m10--switch-the-default-and-retire-duplicate-enforcement) · [Architecture decision](adr/0001-trusted-runtime.md) · [Rehearsal](../tests/cutover_rehearsal.py)

A trusted host switches between the Python engine, which is the previous compatible build, and the Rust candidate. The switch goes in both directions with one rule: **the active authority is retired, and confirms it, before the other one starts.** A request never changes engines. The engine that admitted it decides its release, and a retired engine releases nothing.

This page covers the in-memory host on synthetic work. [What is not covered](#what-is-not-covered) lists the rest.

## The contract

Both engines have the same two calls. Python has them on `Authority`. Rust has them on the [host](../rust/host/src/retire.rs), and `Authority(..., engine="rust")` passes them through. The shared cases compare their answers, states and records. Two things differ and change no answer: a repeated `retire` reads the clock once on Rust and not on Python, and the text of the `TypeError` below is each engine's own.

| Call | What it does |
| --- | --- |
| `authority.retire(abandon=())` | Stops the authority for good. One clock reading ends every open assignment: it is `revoked`, or `expired` if it had lapsed. No approval and no retry of an approval is accepted again. Returns `None` only when no call that this authority admitted is in flight, every store call that it allowed has reported, no store that was asked still owes an answer about a write, and no record is owed. Otherwise it raises `Unconfirmed`, and it is safe to call again. One case is outside what it can see: [a commit that failed on a store with no `revoke`](#when-retirement-is-uncertain). |
| `authority.unsettled()` | Returns what is not settled, as lists of request IDs under `invoked`, `committing`, `late`, `failing`, `fences`, `asking` and `ending`, the phases of the records under `owed`, and the `restrictions` in force. It holds no handle. `retire` waits for `invoked`, `committing`, `late` and `owed`. The other lists are for reading: after a confirmed retirement `ending` can still name a write that its store refused and whose call has not returned. |

The records of a retirement are `retire`, then one `revoked` or `expired` for each assignment in the order of issue, all with the same time and with no principal. Every existing rule then applies to the ended assignments: a read or a write with an old handle is denied with `revoked` before the provider or the store is called, a held result is withheld at release, and a commit that returns after the end has its receipt quarantined.

`retire` raises `Unconfirmed` with one of three messages, and changes nothing back:

| Message | Meaning |
| --- | --- |
| `Access ended, but a write may still land` | A commit was allowed before the end and its store call has not reported, or a store that was asked has not answered whether the write landed. This includes a commit that an earlier closure, surrender, restriction or suspension stopped waiting for, also when an interrupt stopped that ending while it kept the failure. |
| `Access ended, but a call is still in flight` | A call that this authority admitted has not returned. |
| `Access ended, but its record is not written yet` | The log refused a record of the retirement or of a kept failure. |

`abandon` names the request IDs of calls that will never return, for example because their client process is gone. Each is kept as a failure with a `failed` record. A commit that was already allowed is never abandoned, because only its store knows whether it landed.

Three other errors mean that nothing was confirmed:

- A clock without a usable reading raises `ValueError("Invalid authority time")` on the first call, and nothing changes: the authority is still live.
- An `abandon` that is not a collection of request IDs as text raises `TypeError` before anything ends. One ID as bare text is refused too, because its letters would each be taken as an ID.
- `retire` called from the authority's own log or clock raises `ConnectionError("The host cannot decide")` on both engines and changes nothing. The retirement that was running goes on. On Rust the same error also means that an earlier decision was cut short and the host can decide nothing more.

## Procedure

The steps are the same in both directions. Only the engine names change.

1. **Install the candidate: both packages from one build, in a new environment.**

   <!-- PACKAGING (#141) API REQUIRED: `rust/package.sh` is on branch `claude/rust-package-141` (PR 238) until that work and this branch share a base. -->

   **Packaging (#141) required.** The clean install comes from [#141](https://github.com/tyree88/ephemeral-agents/issues/141). Its script, `rust/package.sh`, is on branch `claude/rust-package-141` ([PR 238](https://github.com/tyree88/ephemeral-agents/pull/238), head `89d7a89` or later) and not on this branch, so no revision has both the script and `retire` yet. The reviewer of PR 238 ran the commands below on macOS arm64 with CPython 3.12.3, rustc 1.97.0 and maturin 1.16.0. **This rehearsal did not run them.** `D` is a new directory, and `<sha>` is a revision that has the script:

   ```sh
   git clone https://github.com/tyree88/ephemeral-agents.git D/fresh && cd D/fresh && git checkout <sha>
   CARGO_BUILD_JOBS=2 rust/package.sh D/pk     # Needs pypi.org and files.pythonhosted.org. It took 97 s there.
   python3 -m venv D/env && D/env/bin/python -m pip install --no-index D/pk/wheels/*.whl
   ```

   - **Install both packages from one build.** `D/pk/wheels` holds the Python package and the compiled extension of one revision. Install the whole directory, never one wheel. Nothing checks today that an installed pair comes from one build, so a mixed pair is a risk of the cutover and this step is its only guard. #141 is adding a version check.
   - **Use a new environment, and keep the wheels of the build you leave.** A plain `pip install` of another pair over an installed one exits 0 and changes nothing, for both packages.

   The rehearsal on this page used a build from the checkout instead, as the [Rust guide](../rust/README.md#run-the-protected-tool-with-rust) does:

   ```sh
   python3 -m venv .venv
   .venv/bin/python -m pip install --no-deps ./rust/python
   ```

2. **Retire the active authority. Stop if it does not confirm.**

   ```python
   active.authority.retire()  # Raises Unconfirmed while anything is uncertain. See "When retirement is uncertain".
   ```

3. **Close the old client registry**, only after step 2 returned. Its clients go with it.

   ```python
   active.host.close()
   ```

4. **Start the other engine** with a new client registry and a new protected tool. Use `engine="rust"` for the cutover and `engine="python"` for the rollback. With Rust, the compiled host also decides which worker a channel proves.

   ```python
   from _ephemeral_authorization import Workers

   authority = Authority(permissions, clock, engine="rust")
   host = Host(launch, bindings=Workers())  # For Python: Host(launch)
   tool = MetadataTool(authority, host.verify, provider, store=store)
   ```

5. **Apply the restrictions again, then bind each client again and approve again.** The next authority is new, so it knows no restriction or suspension of the retired one, and the switch does not carry them over. `unsettled()["restrictions"]` of the retired authority lists each one in force as `level/resource`. Before the first approval, give the next authority the same steward policy and restrict each one again, as a steward of it:

   ```python
   authority.stewards = stewards                  # The same (actor, level, resource) policy as before.
   for restriction in retired.unsettled()["restrictions"]:
       level, resource = restriction.split("/", 1)
       authority.restrict(steward, level, resource)  # `steward`: an actor of that policy for this level and resource.
   ```

   A suspension is applied again as a restriction. Every assignment of the retired authority has ended, so none is left to suspend, and its steward lifts the restriction on the new authority when it no longer applies. **If this step is skipped, the next engine approves on a resource that was restricted**: nothing checks it. The rehearsal applies a restriction and a suspension again in both directions, and the approvals are denied as before until each is lifted.

   No handle of the retired authority works: the new one denies it with `unknown_assignment` and calls neither the provider nor the store.

6. **Keep both logs, and keep the retired one writable.** The retired authority's `events` and the new one's together hold every decision. The retired log can still grow after `retire` returned: a call that was abandoned and returns after all gets its `release` record with reason `revoked` (for a write, the store then sees `prepare, abort` and keeps its value), and a commit that its store refused and that returns anyway gets `commit` with reason `quarantined`. In memory both logs are lost when the process exits.

### Going back to the previous build

The rollback to the Python engine needs no install: steps 2 to 6 with `engine="python"` run on the pair that is installed, and that is what the rehearsal does. Going back to the previous build is a separate step. Do it after step 2 confirmed and with the host process stopped, because a running process keeps the modules it loaded. The reviewer of PR 238 tried both ways below, and both worked there. This rehearsal ran neither. `OLD` is the wheel directory of the previous build:

```sh
D/env/bin/python -m pip install --no-index --force-reinstall OLD/*.whl    # Without --force-reinstall, pip exits 0 and changes nothing.
D/env/bin/python -m pip uninstall -y ephemeral-authorization-python       # Or remove the extension only.
```

Without the extension, `Authority(..., engine="rust")` raises `ModuleNotFoundError` and the default engine is Python. That part was checked on this branch, in an environment that never had the extension. The in-memory logs are lost when the process stops (step 6).

### Run the rehearsal

Run the rehearsal of steps 2 to 6 from the repository root, with the binding installed. CI runs the same command in the job `rust-python-binding`:

```sh
.venv/bin/python -B -m unittest discover -s tests -p cutover_rehearsal.py -v
```

The contract itself runs in the shared cases, on Python and through the binding suite on Rust, and in the Rust host's own tests:

```sh
python3 -B -m unittest discover -s tests -p test_authorization.py -k retire -v
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k retire -v
cargo test --manifest-path rust/host/Cargo.toml --locked retire
```

The [coverage run](../tests/rust_coverage.py) counts the compiled `retire` calls in each of those shared cases. The two Python-only cases, an interrupt between two endings and an interrupt as a failed commit is kept, name their Rust checks there.

## When retirement is uncertain

Do not start the other engine while `retire` raises. Access has already ended on the active one, so waiting costs availability. Read `unsettled()`, act as below, and call `retire` again. A confirmed retirement covers what the authority can see. The row "`retire` returned `None`" names the one case that it cannot see, which the operator checks by hand.

| `retire` raised | `unsettled()` shows | What to do |
| --- | --- | --- |
| `a call is still in flight` | The request IDs under `invoked` | Wait for the calls to return, then retire again. Their results are withheld. If a call will never return, retire with `abandon=[request_id]`. It is kept as a failure, and a result that still arrives late is withheld. |
| `a write may still land` | The request IDs under `committing` or `late` | Retire again. Each call asks a store that offers `revoke` to refuse the write, one question at a time for each write. It confirms when the store answers that it refused the write, which adds a `commit` record with reason `revoked`, or when the commit itself returns, which quarantines its receipt. A write under `late` is one that an earlier closure, surrender, restriction or suspension stopped waiting for. On a store with no `revoke`, only its own store call clears it: when that call returns or fails. `abandon` never clears a write. |
| `a write may still land`, and either the store offers no `revoke` and the call never returns, or the call has returned and `committing` still names the write | The same request ID on every call | No call confirms this case. The second form follows an interrupt on the Python engine while the log took the record of that write's commit check: the tool aborted the write, and the authority still lists it. Stop the host process, so nothing in it can still deliver the commit. Check the store for the effect of that request ID and record what you find. Then start the other engine. This step is manual and has no test. |
| `retire` returned `None`, and the retiring log has a `failed` record for a write | Nothing | **Check the store for every write with a `failed` record on the retiring log, before the other engine starts.** A commit whose store call failed, for example with a timeout, is kept as `failed`. On a store with no `revoke` nothing can ask what became of it, so the authority waits for nothing, and the store may still apply the write after the other engine has written. No code checks this, and no test covers it. A probe on both engines showed it: `retire` returned `None`, `unsettled()` was empty, and the value appeared afterwards. |
| `TypeError` | Nothing | Nothing has ended. Pass `abandon` as a list of request IDs, each as text, and never one ID as bare text. |
| `ConnectionError: The host cannot decide` | Not readable from the log or the clock | Nothing was confirmed by that call. Call `retire` from the host's own code, never from the log or the clock. If it raises this from there, the Rust host can decide nothing more, and allows nothing. Stop the host process, so nothing in it can still deliver a commit, and check the store as in the row for a call that never returns. Then start the other engine. That last case was read in the code and not rehearsed. |
| `its record is not written yet` | The phases under `owed` | Restore the log, then retire again. The owed records are written oldest first, before any later one. |
| `ValueError: Invalid authority time` | Nothing | Nothing has ended. Repair the clock, then retire. |
| An interrupt, such as Ctrl-C, reached the caller | Whatever is left | Retire again, and act on what it raises. On the Python engine an interrupt between two endings leaves the later assignments open until then, and the repeat ends them before it confirms. The Rust host ends them all in one call. An interrupt can also stop an earlier closure, surrender, restriction or suspension while it gives a slow commit up. That ending is then not applied, the write stays under `late`, and `retire` raises `a write may still land` until its store call reports, as in the row above. On the Python engine the `failed` record of that write is owed when the interrupt came in the log, and lost when it came in the clock reading: if the store call then fails too, the log has no outcome record for that write. |
| `NotImplementedError: SQLite retirement API required` | Not applicable | The SQLite authority refuses retirement. See [What is not covered](#what-is-not-covered). |

## Recorded runs

Revision: this change on base `a150338`. Host: macOS 26.6.2 on arm64 with 10 cores, Python 3.12.3, rustc 1.97.0. Each extension was built in release mode from the revision it ran on. The machine ran other work throughout: the one-minute load average was 9 and 24 at the two full rehearsal runs on this revision. Each run used real client processes ([`LocalWorker`](../tests/scenario.py)) behind [`workers.Host`](../workers.py), one synthetic provider and one synthetic store shared by both engines.

### Both directions

`cutover_rehearsal.py` ran 10 tests, 5 in each direction, and all passed. The table gives what each direction observed. The two columns are equal.

| Observation | Python → Rust | Rust → Python |
| --- | --- | --- |
| Switch tried with a read held in the provider and a write held in the store's commit | Refused: `a write may still land`. No second authority was built. `unsettled()` named both calls under `invoked` and the write under `committing`. | The same |
| Held commit released | It landed in the store before the next engine existed. The client got a denial. The switch was refused again: `a call is still in flight`. | The same |
| Held read released | The client got a denial. The switch then confirmed. | The same |
| Switch tried after the owner's closure stopped waiting for a slow commit, with `COMMIT_WAIT` shortened to 0.3 s | The closure returned `cancelled`. The switch was refused, twice: `a write may still land`. `unsettled()` named the write under `late`, the store held its old value and no second authority was built. | The same |
| That slow commit released | It landed before the next engine existed, and the client got a denial. The switch then confirmed. The next engine wrote `new`, and the store kept `new`. Store steps: `prepare, commit, prepare, commit`. | The same |
| A suspension and a restriction in force on one resource at the switch | The retired authority denied a new approval and listed both under `restrictions`. The next engine listed none. After both were applied again there (step 5), a new approval was denied, and denied again with one of the two lifted. With both lifted it was approved and read once. With the step left out, the next engine approved at once: the same test then fails with `PermissionError not raised`. | The same |
| Old read handle on the new engine | Denied, 0 provider reads | The same |
| Old write handle on the new engine | Denied, 0 store steps | The same |
| Fresh approvals on the new engine | Read returned `{"region": "east"}`. Write returned `{"committed": true}` and the store held the new value. | The same |
| Provider reads (M3): before the end, old handle, fresh approval, peer | `1, 0, 1, 1` | `1, 0, 1, 1` |
| Store steps | `prepare, commit, prepare, commit` | The same |
| In-flight read interrupted during the switch | The switch was refused while it ran. The interrupt reached the host, the client got a denial, and the admitting engine kept a `failed` record. The switch then confirmed, and a fresh approval on the new engine read once. | The same |
| M7 on the engine that took over: provider reads, releases, findings when cancelled before invocation, during provider I/O, after release and never | `(0,0,0) (1,0,0) (1,1,0) (1,1,1)` | The same |

**Audit of the retired engine**, as phase and reason, in the held read and commit run. Python and Rust keep the same records:

```text
approve approved · approve approved · invoke approved · release approved      (the first read)
invoke approved                                                                (the held read)
invoke approved · release approved                                             (the write and its commit check)
retire approved · revoked approved · revoked approved
failed retry_permitted · commit quarantined                                    (the commit landed after the end)
release revoked                                                                (the held read is withheld)
```

The held read and the write run at the same time, so their three records before `retire` come in either order from run to run. The rehearsal asserts the records of each request, not that order.

**Audit of the retired engine** in the run where a closure stopped waiting for the commit. Python and Rust keep the same records, and the engine that took over has `approve approved · invoke approved · release approved`:

```text
approve approved · invoke approved · release approved                          (the write and its commit check)
failed retry_permitted · cancelled approved                                    (the closure stops waiting, then ends)
retire approved                                                                (refused twice, then confirmed)
commit quarantined                                                             (the commit landed before the switch)
```

**Before the fix.** On the previous head of this change, `f0583b2` with base `a150338` merged, that rehearsal case failed in both directions with `Unconfirmed not raised`. The [reviewer's reproduction](https://github.com/tyree88/ephemeral-agents/pull/242#issuecomment-7973720496) printed the same in both directions: the closure returned `cancelled`, `retire` returned `None` with every list of `unsettled()` empty, the store held `new` after the next engine wrote and `old` after the old commit returned. On this revision the same script stops at `retire`, which raises `a write may still land` and names the write under `late`.

**An interrupt while an ending gives a commit up** ([second review](https://github.com/tyree88/ephemeral-agents/pull/242#issuecomment-7996899653)). On the head before this one, `2791ec7`, the Python engine lost the write when Ctrl-C reached the host while a closure kept a slow commit as a failure. The reviewer's reproduction printed `close: KeyboardInterrupt`, then `retire: None` with every list of `unsettled()` empty, the store `new` after the next authority wrote and `old` after the old commit returned. On this revision the same script prints `retire raised: Access ended, but a write may still land` and names the write under `late`. The shared case that covers it, with the interrupt in the log and in the clock for a closure, a surrender, a suspension and a restriction, failed in all 8 combinations on `2791ec7` with `Unconfirmed not raised` and passes on both engines now. Rust was not affected: the host finishes its call before the interrupt reaches the caller.

**Audit of the engine that took over**, the same list for Rust and for Python:

```text
invoke unknown_assignment · invoke unknown_assignment                          (the two old handles)
approve approved · invoke approved · release approved                          (three times: read, peer read, write)
```

**Correlation.** The rehearsal asserts, for both logs of each run: every allowed invoke has an outcome record (`release`, `failed` or `commit`) with the same request ID in the same log; no request ID is in both logs; every provider read and store step belongs to one admitted call, and those of the retired engine all come first; the retired engine allows nothing after its `retire` record; the new engine has no record dated before it; and no record holds a handle.

The M7 run selects the engine by replacing the `Authority` name that the [delegation example](../examples/delegation/review.py) imports with the same class bound to `engine=...`. The example has no engine switch of its own until [#131](https://github.com/tyree88/ephemeral-agents/issues/131). Nothing else is replaced. So the example still builds its client registry without `bindings=`: in the M7 run on Rust, the compiled host decides each authorization and the Python registry decides which worker a channel proves. The other rehearsal runs follow step 4, where the compiled host decides both.

### M4 workload in both orders

The [M4 benchmark](rust-m4-comparison.md) ran unchanged: `rust/bench/run.py 1 <pair> <mode> <engine>`, with one worker, 1,000 warm-up attempts and 10,000 measured ones in each trial, and each trial in a fresh process. Pair 1 runs Python then Rust, which is the cutover order. Pair 2 runs Rust then Python, which is the rollback order. One trial ran at a time.

Both pairs ran twice, on 10 cores:

- **Set A** ran on base `c85a5b2` with this change, before the later commits of the base were merged. The one-minute load average was between 41 and 53.
- **Set B** ran on base `978bb6b` with this change, before the later commits of the base. The load average was between 20 and 28.

Neither set was run again after the review fixes of this change. Those fixes touch an ending that stops waiting for a commit, a failed commit and `retire` itself. The measured workload makes no write and no retirement, so it runs none of them.

Every trial of both sets passed the benchmark's own validation, with equal work on both engines: the mixed run made 6,500 provider reads, delivered 6,000, refused 3,500 early and withheld 500; the cancellation run made 10,000 reads and withheld them all. Rust decided 16,500 and 20,000 calls in the compiled host, and Python none.

Rust divided by Python:

| Metric | Budget | A · pair 1 | A · pair 2 | A · rerun of its misses, alone | B · pair 1 | B · pair 2 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Read p95 | ≤ 1.10 | 0.5713 | 1.3418 | 0.6198 (pair 2) | 1.5150 | 0.5908 |
| Cancel p99 | ≤ 1.10 | 1.6727 | 0.9952 | 0.7567 (pair 1) | 1.5447 | 1.1174 |
| Attempts/s | ≥ 0.90 | 1.9283 | 0.8745 | 1.5400 (pair 2) | 0.6968 | 1.6086 |
| Peak RSS | ≤ 1.20 | 1.9985 | 1.7253 | 1.6743 (pair 2) | 1.7181 | 1.7236 |

| Trial, in the order run | Read p50 / p95 / p99 (µs) | Cancel p50 / p95 / p99 (µs) | Attempts/s | Peak RSS (MB) |
| --- | ---: | ---: | ---: | ---: |
| A · pair 1 mixed, Python | 205 / 2,691 / 14,956 | 50 / 568 / 2,127 | 1,082 | 56.4 |
| A · pair 1 mixed, Rust | 178 / 1,537 / 4,673 | 51 / 398 / 1,339 | 2,086 | 112.8 |
| A · pair 1 cancellation, Python | — | 44 / 335 / 1,005 | 1,642 | 72.6 |
| A · pair 1 cancellation, Rust | — | 41 / 418 / 1,681 | 1,270 | 120.8 |
| A · pair 2 mixed, Rust | 197 / 2,043 / 6,324 | 57 / 620 / 2,121 | 1,797 | 114.3 |
| A · pair 2 mixed, Python | 201 / 1,523 / 4,907 | 56 / 394 / 1,249 | 2,055 | 66.3 |
| A · pair 2 cancellation, Rust | — | 48 / 391 / 1,200 | 1,431 | 140.6 |
| A · pair 2 cancellation, Python | — | 32 / 310 / 1,206 | 1,264 | 67.6 |
| A · rerun, pair 1 cancellation, Python | — | 37 / 289 / 1,249 | 1,128 | 66.8 |
| A · rerun, pair 1 cancellation, Rust | — | 34 / 224 / 945 | 1,471 | 123.5 |
| A · rerun, pair 2 mixed, Rust | 140 / 654 / 2,062 | 44 / 198 / 373 | 3,535 | 111.6 |
| A · rerun, pair 2 mixed, Python | 151 / 1,055 / 3,726 | 47 / 222 / 582 | 2,295 | 66.7 |
| B · pair 1 mixed, Python | 125 / 514 / 1,325 | 44 / 142 / 339 | 4,935 | 66.8 |
| B · pair 1 mixed, Rust | 136 / 779 / 2,731 | 47 / 236 / 748 | 3,439 | 114.9 |
| B · pair 1 cancellation, Python | — | 33 / 188 / 605 | 2,639 | 72.1 |
| B · pair 1 cancellation, Rust | — | 32 / 225 / 934 | 1,780 | 134.1 |
| B · pair 2 mixed, Rust | 134 / 461 / 1,318 | 45 / 159 / 478 | 5,023 | 114.9 |
| B · pair 2 mixed, Python | 152 / 781 / 3,283 | 47 / 242 / 1,178 | 3,123 | 66.7 |
| B · pair 2 cancellation, Rust | — | 29 / 200 / 955 | 2,464 | 138.2 |
| B · pair 2 cancellation, Python | — | 25 / 201 / 855 | 1,802 | 72.1 |

**No budget verdict follows from these runs.** The M4 rule needs the median of five paired ratios at 1, 10 and 100 workers. These are two pairs in each order at one worker, on a loaded machine.

- **Timing.** The timing ratios fall on both sides of their budgets, with no direction: read p95 went from 0.57 to 1.52 over the five mixed pairs. In set A the engine that ran first in a mixed pair was the slower one. In set B it was the engine that ran second. The three misses of set A were rerun once, alone, and none missed again. The four misses of set B were not rerun. Treat every timing ratio here as noise.
- **Memory.** Peak resident memory of the Rust host was 1.67 to 2.00 times Python's in all five mixed pairs, 112 to 115 MB against 56 to 67 MB, above the 1.20 ceiling. It does not come from retirement: the base revision `c85a5b2` with its own extension, without this change, measured 108.3 MB in the same mixed trial. The [M4 decision](rust-m4-decision.md) recorded 1.02 for the earlier binding at one worker. This needs the full five-pair run and a cause before M10 can claim the performance budget.

## What is not covered

- **Persistence.** The SQLite authority refuses `retire` with `NotImplementedError("SQLite retirement API required")` and ends nothing, because a retirement there must be recorded in the store for every generation that opens it. That is [#139](https://github.com/tyree88/ephemeral-agents/issues/139). The shared retirement cases are skipped on SQLite, and one SQLite test checks the refusal.
- **Clean install and build rollback.** The commands of step 1 and of [the build rollback](#going-back-to-the-previous-build) come from [#141](https://github.com/tyree88/ephemeral-agents/issues/141) and were run by the reviewer of PR 238, not here: `rust/package.sh` is not on this branch. The rehearsal used one build from the checkout, with both engines, and switched engines inside one process. A switch across two installed builds, with a process stop between them, was not rehearsed.
- **A mixed pair.** Nothing checks that the Python package and the extension come from one build, until the version check of #141 lands.
- **One live writer is a procedure, not a lock.** Two in-memory authorities do not know each other. The rule holds because the switch calls `retire` first and builds the next authority only after it returns, as `cutover()` in the rehearsal does. A host that builds a second authority without retiring the first is not stopped, and it sees nothing: in a probe with two live authorities on one store, in all four engine pairs, three writes were all allowed, with no denial and no record of the other authority in either log.
- **A store that cannot refuse a write.** Two manual steps in the table above have no code and no test: a commit whose call never returns, and a commit whose call failed and that the store applies later.
- **Restrictions and suspensions are not carried over.** Step 5 applies them again by hand, and nothing checks that it was done. A skipped step lets the next engine approve on a restricted resource. Whether `retire` and the next authority should carry them in code is an open design point of [#142](https://github.com/tyree88/ephemeral-agents/issues/142).
- **An interrupt on the Python engine.** One interrupt can lose one record ([PFL-184](../PITFALLS.md)), and an interrupt while the log takes the record of a commit check leaves a write listed that its tool aborted: both are in the table above. A real signal was not sent in a test: the tests raise the interrupt from the log, the clock and the host's own steps.
- **A log or a clock that calls the authority from another thread.** `retire` refuses a call from the thread that is deciding. A log that waits for another thread which calls the host hangs the Rust host (PFL-201). It was not tried with `retire`.
- **The performance budget.** Only the trials above ran. The five-pair rule at 1, 10 and 100 workers did not.
- **What Rust refuses.** Requests under a preapproval and cases for broader authority are refused on the Rust engine until #131, as before this change. The rehearsal uses owner approvals, protected reads and protected writes.
- **Other launchers.** The Docker and SPIRE suites inherit the shared cases. They were not run for this change.
