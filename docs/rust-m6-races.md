# Rust M6 · Races and revocation latency

[Issue #130](https://github.com/tyree88/ephemeral-agents/issues/130), second acceptance item · [Race suite](../tests/rust_race_suite.py) · [Latency runner](../rust/bench/revocation.py) · [Trial summaries](../rust/bench/m6-revocation-loaded.jsonl) · [M4 budget](rust-m4-comparison.md#decision-rules) · [Decision packet](rust-m4-decision.md)

**Every race gave the expected result: 6 of 6 cases, in each of 9 runs.** No canary reached a recipient that was not authorised at release, and none reached an audit record. The same suite passes on the Python reference engine, so no behavior differs.

**Revocation latency is not settled, and it leans toward a miss.** With one worker the engines are equal. With 10 and 100 concurrent workers the Rust host confirmed a close 1.5 to 2.9 times slower than the Python host, against a limit of 1.10. The machine was overloaded during every trial, so these numbers cannot decide the budget. The direction was the same in 14 of 15 pairs, at two different loads. Repeat the run on a quiet machine before deciding.

## Revision and environment

- **Revision.** The commit that adds this file, on `f60526e` (`claude/rust-reads-129`). The compiled extension was built from that branch at `f0999eb`. The later commits change one lint attribute and one comment in Rust, so the compiled code is the same. The latency trials ran on `c85a5b2`. The suites ran again on `f60526e`.
- **Since then.** The race suite and the latency runner are unchanged at `7cf3af9`. The compiled code is not: `1044411` added a worker's own requests to the host, and `7cf3af9` changed how the worker table compares an instance. The session that made `7cf3af9` reports that the 6 race cases pass on its build, and CI runs them. The latency trials were not repeated on that build.
- **Machine.** Apple M5, 10 logical cores, 32 GiB, macOS 26.6.2 (25G83), arm64, CPython 3.12.3, rustc 1.97.0, Cargo 1.97.0, locked release build. Measured 2026-12-22, 22:35 to 22:55 UTC.
- **Load.** Other work ran on the machine the whole time. The one-minute load average was 18 to 53 on 10 cores.
- **Setup.** In-memory authority, `Authority(..., engine="rust")`, `MetadataTool`, the compiled `Workers` binding and one spawned client process per worker. No model, network, SQLite or Docker.

## Commands

```sh
python3 -m pip install --no-deps ./rust/python
python3 -B -m unittest discover -s tests -p rust_race_suite.py -v      # the races; CI runs this line
python3 -B rust/bench/revocation.py | tee m6-revocation.txt            # the latency run, about 4 minutes
python3 -B rust/bench/revocation.py --table < rust/bench/m6-revocation-loaded.jsonl   # the tables below
```

| Check | Result |
| --- | --- |
| `rust_race_suite.py`, three runs in a row, done three times | 9 of 9 runs passed, 6 cases each, 2.1 to 2.8 s, load 30 to 48 |
| `rust_binding_suite.py`, once on `c85a5b2` and once on `f60526e` | 167 passed each time, 52 s and 45 s, load 18 to 42 |
| `rust/bench` unit tests | 7 passed |

## Cases

An event orders every race. The provider or the store waits inside its call until the test has ended the access or cut the worker off. Nothing sleeps. A client process carries one exchange at a time, so what a worker does while its own read is held enters the tool on that worker's verified channel. Afterwards the same worker reads again through its client process.

Each case checks the exact bytes the client process received, the audit records in order, the provider or store calls, and that the host has nothing left to settle. Expected and observed agree in every row.

Since [#279](https://github.com/tyree88/ephemeral-agents/issues/279) the suite also ends a task, as a seventh way that access ends. Only the held assignment is in the task. The held read is `release cancelled deny`, the held commit runs against the same three stores, the old handle is replayed, and the sibling and the peer go on. Since [#255](https://github.com/tyree88/ephemeral-agents/issues/255) an eighth way ends the parent of the task that holds the assignment, with the same results. The counts and the red runs below were taken before both.

### 1 · A read is ended while its provider is held (P06.2, P06.3, P08.1)

A/alpha is held inside the provider. A/beta (the sibling) and worker B (the peer, on alpha, or on beta under a restriction) each finish a read while it is held: both get their region, the held call has not returned, and the held request has only its `invoke approved` record. Then the held assignment ends, and only then does the provider return.

| Access ends by | Records of the ending | Held read, expected and observed |
| --- | --- | --- |
| Owner cancels | `cancelled` | `release cancelled deny` |
| Owner completes | `completed` | `release completed deny` |
| Worker surrenders | `surrender` | `release surrendered deny` |
| Steward restricts alpha | `restrict`, `revoked` | `release revoked deny` |
| Steward suspends alpha | `suspend`, `suspended` | `release suspended deny` |
| Deadline passes | none | `release expired deny` |

In all six: one provider call for the held request, the client process received exactly `null`, the denial carries the request ID of that provider call, and the sibling and the peer read again afterwards.

**Suspended, then resumed before the provider returns.** The steward suspends and lifts, and the owner resumes, all while the read is held. Expected and observed: `release suspended deny`, the client receives `null`, and a new read under the resumed assignment is delivered.

### 2 · A write is ended while its commit is held (P07.2, P07.3, PFL-127, PFL-152)

A/alpha is held inside the store's commit. A/beta and B/beta each get a receipt meanwhile. The five ending calls run against three stores. A deadline makes no ending call, so nobody asks the store, and one case covers it. That is 16 cases.

| Store, when the ending asks | Receipt | Records after the two approved decisions | Store |
| --- | --- | --- | --- |
| Committed already, and says so | Yes. The ending is acknowledged only after the commit returns. | the ending's records | written |
| Refuses the write for good | No | `commit revoked deny`, then the ending's records | not written |
| Cannot tell | No. The ending raises `Unconfirmed` after its wait. | `failed retry_permitted deny`, the ending's records, then `commit quarantined deny` when the commit returns | written late |
| Deadline passes, store had committed | No | `failed retry_permitted deny`, `commit quarantined deny` | written |

The outcome kept for review is the `failed` record and the `commit` record, which carry the store's request ID. In all 16 the old handle then writes nothing (`invoke <reason> deny`, no new store call), and both others write again.

### 3 · An old handle is replayed (PFL-011, PFL-013)

For each of the six endings, after one delivered read:

| Replay | Expected and observed |
| --- | --- |
| After the ending | `invoke <reason> deny` |
| After the owner retries the same approval key | The retry returns the same ended handle, or is refused under a restriction or suspension. Replay: `invoke <reason> deny` |
| On a new authority generation, which approves the same key again | The new handle differs. Old handle: `invoke unknown_assignment deny` |

One provider call in total, the delivered one. The client process received the region, then `null` three times.

### 4 · A worker is cut off during a read (P06.3, PFL-002, PFL-019, PFL-042)

| Cut off by | Expected and observed |
| --- | --- |
| Unbinding, channel open | The client process receives `null` |
| Retirement | The pipe is closed. The host's only write to it is `null`, and it fails. The client receives nothing |
| Replacement | As retirement. The alias cannot start again. A new worker under a fresh alias presents the old handle: `invoke wrong_worker deny`, and it receives `null` |
| The client process is killed | The host's only write is `null`, and it fails with a broken pipe |

In all four: one provider call, `invoke approved allow` and `release wrong_recipient deny` with that call's request ID kept in the log, nothing left to settle, and the peer reads afterwards.

### 5 · The canary

The provider returns `private: synthetic-private-field` with every read, and each call's region value is unique, so a leak names its call. Every case above searches all bytes each client process received, all bytes the host wrote to a client pipe, and all audit records. Never found: the private value, the store's error text, the value of a withheld read. No record holds a handle.

**Control.** An authorised read's raw bytes are exactly `{"region": "east-1"}`. The same search fails when told that value was withheld, so it does see what a client receives. A second worker's process that presents the handle receives `null`, with no provider call.

### Seen failing

The cases passed on their first run, so each was made to fail on purpose. `WAIT` is shortened because an event then never arrives.

| Change | Red | Reason shown |
| --- | --- | --- |
| No ending is made | 28 cases: 6 reads, 16 writes, 6 replays | `PermissionError not raised`: the held result is delivered |
| `Host.unbind` does nothing | 1: the unbound worker | `PermissionError not raised` |
| The provider is not held | 11: 6 reads, the resumed read, 4 cut-offs | the hold is never entered |
| The Python engine decides instead | 0 of 6 | the reference engine gives the same results |

```sh
PYTHONPATH=tests python3 -B -c "import unittest, rust_race_suite as s; s.WAIT = 3; s.Races.end = lambda *a: None; unittest.main(module=s)"
```

## Revocation latency

`rust/bench/revocation.py` repeats the M4 cancellation workload on both engines in one run. Each trial is `protected.measure(engine, lanes, True)` in a fresh process: 1,000 warm-up and 10,000 measured reads, each from a client process through the tool to the host. The provider asks one owner thread to cancel that assignment and waits for the confirmed close. Five pairs alternate which engine runs first. Every trial checked 10,000 provider calls, 10,000 withheld results and no delivery. The Rust trials made 20,000 compiled calls and the Python trials none.

In M4 both sides used the Python host and only the decision changed. Here the Rust side is the whole Rust host.

| Workers | Engine | Closes | Close µs p50 / p95 / p99 | Whole attempt µs p50 / p95 / p99 | Load, 1 min |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | python | 50,000 | 39.5 / 367.6 / 1,105.5 | 321.0 / 2,254.8 / 5,151.0 | 49.2–53.4 |
| 1 | rust | 50,000 | 33.2 / 342.3 / 1,126.2 | 277.5 / 1,830.0 / 5,260.0 | 47.5–53.4 |
| 10 | python | 50,000 | 369.3 / 1,203.8 / 2,194.2 | 1,859.5 / 4,454.7 / 8,111.5 | 41.0–50.8 |
| 10 | rust | 50,000 | 763.8 / 2,162.4 / 4,335.6 | 2,686.5 / 5,528.6 / 10,050.0 | 39.6–50.8 |
| 100 | python | 50,000 | 19,817.2 / 32,299.5 / 54,869.0 | 27,818.9 / 60,738.2 / 99,585.3 | 39.6–52.1 |
| 100 | rust | 50,000 | 51,935.5 / 85,671.5 / 157,138.8 | 69,212.4 / 154,362.9 / 209,746.5 | 41.0–52.0 |

Each cell is the median of five trials. The budget is the frozen M4 rule: close p99 at most 1.10 × Python by the median of five paired ratios, with at least four pairs on the same side.

| Workers | Close | Rust ÷ Python, median of pairs | Range | Pairs over 1.10 | M4 budget |
| ---: | --- | ---: | ---: | --- | --- |
| 1 | p50 | 1.0063 | 0.6946–1.1096 | 2 | not budgeted |
| 1 | p95 | 0.9222 | 0.7469–1.3473 | 2, 4 | not budgeted |
| 1 | p99 | 1.0184 | 0.7080–1.5369 | 3, 4 | inconclusive |
| 10 | p50 | 1.9543 | 1.8898–2.5638 | 1, 2, 3, 4, 5 | not budgeted |
| 10 | p95 | 1.7338 | 1.1640–2.4625 | 1, 2, 3, 4, 5 | not budgeted |
| 10 | p99 | 1.7336 | 1.1231–2.3159 | 1, 2, 3, 4, 5 | miss |
| 100 | p50 | 2.5444 | 2.1911–3.3515 | 1, 2, 3, 4, 5 | not budgeted |
| 100 | p95 | 2.9548 | 1.5118–3.7751 | 1, 2, 3, 4, 5 | not budgeted |
| 100 | p99 | 2.8639 | 1.5802–5.0309 | 1, 2, 3, 4, 5 | miss |

A repeat at 10 workers, minutes later at load 18 to 20 ([summaries](../rust/bench/m6-revocation-loaded-10.jsonl)): p50 2.70 ×, p95 1.85 ×, p99 1.55 × (range 1.09 to 1.87, pairs 1, 2, 3 and 5 over). Miss again.

### What these numbers support

- **They cannot pass or fail the budget.** The frozen plan needs a quiet timing machine. This one ran at four to five times its core count. Python alone varied 3 × between pairs at one worker.
- **They do show a direction.** Both engines ran interleaved under the same load, and the load did not favor either: at one worker the ratio is 1.0. With concurrent workers Rust was over 1.10 at p99 in 14 of 15 pairs, and at p50 in 15 of 15. Completed attempts per second fell the same way: 3,163 against 4,508 at 10 workers and 1,116 against 3,082 at 100.
- **Cause, proven later in [#142](https://github.com/tyree88/ephemeral-agents/issues/142) and repaired.** [The five pairs of the M4 budget](rust-m10-cutover.md#the-five-pairs-of-the-m4-budget) and this run were repeated before and after. What was known here: the gap grows with the number of host threads and is absent with one. The binding gives up the interpreter lock for every host call (`run` in `rust/python/src/lib.rs`) and takes it again for each identity check, adapter check, clock reading, audit record and provider call (`ask`). That is roughly ten takes for one read and three for one close, where the Python host keeps the lock. The clock and the log are called while the host decides, so a thread can wait for the interpreter lock while it holds the host's own. No experiment here isolates this.
- **Where it stands against the decision packet.** Its stop rule names an M6 workload with transport that misses the frozen budget. This run does not establish a miss. It is reason to expect one.

**To rerun on a quiet machine**, from the repository root with nothing else running and room for 100 local worker processes:

```sh
python3 -m pip install --no-deps ./rust/python
python3 -B rust/bench/revocation.py | tee m6-revocation.txt
```

The smallest reproduction is `python3 -B rust/bench/revocation.py 10`, about 50 seconds.

## Defects

- **Authorization.** None found. Every case matches the expected result and the Python reference engine.
- **Latency.** The finding above was real and is repaired ([PFL-207](../PITFALLS.md#rust-authorization-core)).

## Seen on both engines, not changed here

- A worker that is unbound, or whose process dies, while its write commits is still sent `{"committed": true}`. The commit check ran before the cut-off, and the receipt holds no protected value. Records: `invoke approved`, `release approved`.
- When an ending stops waiting for a commit, the later `commit quarantined` record names no assignment, worker or resource. Its request ID links it to the `failed retry_permitted` record, which names all three. At a deadline the record names them.
- A surrender whose store cannot tell what became of a write answers `{"active": false}` and raises nothing. The owner's and the steward's endings raise `Unconfirmed`.

## Not covered

- Timing on a quiet machine, and 100 workers more than once.
- An ending that arrives inside the host's own decision. Events order a race only where the host is unlocked, at the provider and the store. The Rust unit tests own the interleavings under the lock.
- A second request sent by a client process while its first is held. The local client carries one exchange at a time.
- Durable recovery. The restart case is a new in-memory authority. SQLite is excluded (#139), and Postgres, Docker and SPIRE workers were not run.
- A worker cut off during a write, beyond the observation above.
- T1 to T9, decision counts and guard removal, which other work on #130 owns.
