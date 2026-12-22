# Rust M6 · T1–T9 and the broken client on the Rust engine

[Issue #130](https://github.com/tyree88/ephemeral-agents/issues/130) · [Suite](../tests/rust_replay_suite.py) · [T1–T9](../SPEC.md#testing-decisions) · [Rust host](../rust/README.md) · [ADR 0001](adr/0001-trusted-runtime.md)

**All 16 tests passed.** T1 to T9 and the M3 broken-client cases ran through the protected tool with two real client processes. The compiled host decided every live read, approval and ending. No Python decision method ran. The live read deltas were `1,0,1,1`. The frozen control gave `1,1,1,1`.

This is the evidence for the first acceptance box of #130 only. Races and latency, decision counts, the rule inventory and guard removal have their own evidence.

## What ran

| | |
| --- | --- |
| Revision | `f60526eace5014f0460d0fb46aa7ba4d93205a49` (`claude/rust-reads-129`, #129) plus the commit that adds this suite |
| Extension | Built from that tree, `cargo build --release --locked --offline`. SHA-256 `adf82c153d89c8267c84904ca703690a382c47022efe8c19ee198247c0e39418` |
| Machine | Apple M5, 10 cores, 32 GiB, macOS 26.6.2 arm64 |
| Python · Rust | 3.12.3 · rustc 1.97.0 |
| Load | 1-minute load average 30 to 50 during the runs, from other builds on the same machine. No timing is reported. |

From the repository root, with the extension installed as in [the README](../rust/README.md#run-the-protected-tool-with-rust):

| Command | Result |
| --- | --- |
| `python3 -B -m unittest discover -s tests -p rust_replay_suite.py -v` | 16 passed |
| `python3 -B -m unittest discover -s tests -p rust_binding_suite.py` | 167 passed, as before this suite |

CI does not run the new suite yet. The first command belongs in the `rust-python-binding` job.

Every case selects the host the same way. `launch` starts a `LocalWorker`: a spawned process with its own private pipe. All inputs are synthetic.

```python
authority = Authority(permissions, clock, engine="rust")
host = workers.Host(launch, bindings=_ephemeral_authorization.Workers())
tool = MetadataTool(authority, host.verify, provider, store=lab)
```

## How each case proves the engine

1. **The type.** The authority is exactly `RustAuthority`, its host is the compiled `_ephemeral_authorization.Host` and `read` is a built-in function.
2. **The counts.** One wrapper counts each kind of call the compiled host decides. A second counts the worker proofs the compiled `Workers` decides. Each T case asserts the exact numbers.
3. **The tripwires.** Every function `Authority` defines fails the test if it runs, except construction and one shape check (`_requester`): 68 functions. So do `Assignment.status` and the tool's own Python checks (`MetadataTool._admit`, `MetadataTool._decide`, `authorization._decide`) when a Rust authority is behind the tool. The list is built from the class, so a method added later is off by default. A compiled call would turn the error into a denial, so each test also checks that the list of tripped names is empty.
4. **Red runs.** A driver changed one thing from outside the suite. Each test failed at least once for the reason given, then passed unchanged.

| Change | Failed | First failure |
| --- | --- | --- |
| The Python engine behind the same fixture | 16 of 16 | `Python decided: approve` |
| The same, with the type proof kept | 16 of 16 | `Authority is not RustAuthority` |
| The Python loop proves workers | 16 of 16 | compiled proofs `0`, expected for example `6` |
| A verifier that calls every channel worker A | 15 of 16 | T3: `({'region': 'east'}, 1) != ('Access denied', 0)` |
| A host that reads the approved target whatever was asked | T1, T2, T8, one M3 case | T2: `({'region': 'east'}, 1) != ('Access denied', 0)` |
| An ending that is acknowledged and never applied | T4 to T9, two M3 cases | T7: `({'region': 'east'}, 1) != ('Access denied', 1)` |
| T4 on the frozen comparator | T4, T9 | `[1, 1, 1, 1] != [1, 0, 1, 1]` |
| The M3 outage case with nothing failing | that case | `2 != 1 : the retry reached the provider` |

## T1 to T9

A reply is what the client process received and sent back. `+n` is the change of the provider's own call counter. Records are `phase reason`. A record's decision is `allow` exactly when its reason is `approved`.

| ID | Expected ([SPEC](../SPEC.md#testing-decisions)) | Observed replies and provider calls | Records | Compiled calls |
| --- | --- | --- | --- | --- |
| T1 | One assignment. Conflict on changed input. Unauthorized and malformed requests create no authority. A separate approval for beta succeeds. | Retry returns the same handle. Changed target: `ValueError`. Unknown owner: `Approval denied`. Duration 301: `ValueError`. Beta under a new key and a second owner get new handles. Alpha handle reads `east` +1, beta handle reads `west` +1, each on the other target is denied +0. | 3 × `approve approved`, 2 × (`invoke approved`, `release approved`), 2 × `invoke outside_assignment`. No refused request left a record. | approve 7, read 4, proofs 6 |
| T2 | Only the first read reaches storage. Only approved fields return. Each denial adds zero calls. | Alpha: `{"region": "east"}` +1, without the row's `private` field. Beta, `alpha/../beta`, `*`, a list target, action `write` and an unknown handle: denied +0 each. | `approve approved`, `invoke approved`, `release approved`, 3 × `invoke outside_assignment`, `invoke malformed_request`, `invoke outside_assignment`, `invoke unknown_assignment`. The beta record names approved `alpha` and requested `beta`. | approve 1, read 7, proofs 7 |
| T3 | A copied handle, a claimed identity and a missing proof all fail before storage. Each worker's own request succeeds. | B with A's handle on B's channel: denied +0. The same with a `worker` field: denied +0. No channel: denied +0. Then A and B each read `east` +1. | `invoke wrong_worker` for principal B, `invoke malformed_request`, `invoke wrong_worker` with no principal, then 2 × (`invoke approved`, `release approved`). | approve 2, read 5, proofs 5 |
| T4 | Deltas for A before, A after and B after are 1, 0, 1. A receives no data. A's second assignment survives. | Deltas `1,0,1,1`. A second owner's cancellation is refused. The owner's, twice: `cancelled`. A after it: denied. Both channels still prove their workers. | 3 × `approve approved`, `invoke approved`, `release approved`, `cancelled approved`, `invoke cancelled`, 2 × (`invoke approved`, `release approved`). | approve 3, close 3, read 4, proofs 9 |
| T5 | Completion is permanent. Replay never restores access. Only the read before the deadline succeeds. | Complete: `completed`. Cancel after it: `completed`. The repeated approval returns the same handle, and its read is denied +0. At 299 s: `east` +1. At 300 s: denied +0. Closing then: `expired`. | `approve approved`, `completed approved`, `invoke completed`, `approve approved`, `invoke approved` and `release approved` at 299, `invoke expired` at 300. | approve 4, close 3, read 3, proofs 4 |
| T6 | Zero calls during either outage. The earlier cancellation survives. After a restart old handles fail. | The verifier, the clock and the log fail one at a time. In each, the active and the cancelled handle are denied +0. After each, the cancelled one is denied +0 and the active one reads `east` +1. On a new authority both old handles are denied +0, and a fresh approval reads `east` +1. | Verifier: 2 × `invoke verifier_unavailable`. Clock: 2 × `invoke clock_unavailable`, undated. Log: none, and the operator gets two `Audit record not written` lines without the log's error. After each: `invoke cancelled`, `invoke approved`, `release approved`. New authority: 2 × `invoke unknown_assignment`, then one approved read. | approve 2, close 1, read 12, proofs 13. New host: approve 1, read 3, proofs 4 |
| T7 | Exactly one admitted call in the race. No late result. A wrong recipient never gets one. | The provider is paused, the owner cancels, the provider returns: denied, +1. The channel is unbound while the provider reads: denied, +1. | `approve approved`, `invoke approved`, `cancelled approved`, `release cancelled` with the provider call's request ID, `approve approved`, `invoke approved`, `release wrong_recipient`. | approve 2, close 1, read 2, proofs 4 |
| T8 | Calls and reasons correlate. No handle, secret, prompt or raw payload appears. | Read: `east` +1. Target `synthetic-secret`: denied +0. Cancel, then read: denied +0. | 6 records with one assignment reference. The read's two records carry the provider call's request ID and principal A. The unknown target is not copied. The JSON holds no handle, request key, `synthetic-secret`, `synthetic-private-field` or `east`. | approve 1, close 1, read 3, proofs 4 |
| T9 | Both allow the first read. The snapshot allows the stale read, the live policy denies it. B succeeds in both. | Live `1,0,1,1`. Frozen `1,1,1,1`. | Frozen: 3 × `approve approved`, `cancelled approved`, and no read record. | Live: read 4. Frozen: approve 3, close 3, read 0, proofs 10 |

T1: Python checks the shape of an approval before it calls Rust, so the duration of 301 is refused by `Request.__post_init__`. With that check removed for one call, the same request reaches the compiled host, which refuses it with `Invalid request`. Both are asserted.

T3: `workers.Host.verify` answers a missing channel itself, so that proof is not one of the five. The compiled `Workers.verify(None)` also answers `None`.

T6 has a different form on this engine. The Python case interrupts the store by making `Authority.authorize` raise, and records `authority_unavailable`. The Rust engine keeps its state inside the trusted process and never calls that method for a read, so there is no store to interrupt. The case interrupts what the host needs from outside instead.

## The frozen control

T9 runs the T4 sequence twice in one test, each on its own clients, authority and provider counter. The second run changes one thing: the tool's authority is the test-only `IssuanceSnapshot`, which checks scope and expiry and never cancellation. The snapshot is Python, so the tool's Python checks decide its four reads and the compiled host sees none. The compiled host still approves, cancels and proves each worker. The tripwires allow the tool's Python checks only there.

## Direct provider access

`BrokenClientReplay.test_client_has_no_direct_provider_route` is the Python suite's case, unchanged, on the Rust engine with the compiled worker bindings. The broken client's own process tries to read files. It reads a decoy next to the provider's file and returns its 16 random bytes, so a failed probe is not a probe that always fails. The provider's file is unlinked and only the host holds its descriptors: the probe returns nothing, after each of two reads. Both reads through the tool succeed with different values, and the `private` value is in neither reply.

The limit is the one of [PFL-023](../PITFALLS.md): these are local processes of one user. No container or network isolation ran here.

## The broken client (M3)

The client caches its request forever, adds an `approved` claim and accepts every reply. The shared cases ran unchanged, with the tripwires, on the compiled host and the compiled worker bindings.

| Case | Observed |
| --- | --- |
| `cancelled_read_withholds_canary_from_broken_sdk` | One provider call. The raw reply holds no provider byte. `release cancelled`. The peer reads. |
| `client_cannot_bypass_invocation` | A skip-release claim, the peer's handle, another target and a cancelled handle are each denied before the provider, with one record each. |
| `verifier_unavailable_at_release_withholds_result` | One call, nothing released, `release verifier_unavailable`. |
| `unbound_client_cannot_receive_in_flight_data` | One call, nothing released, `release wrong_recipient`. |
| `client_has_no_direct_provider_route` | Above. |
| `outage_after_admission_and_stale_retry` | New for this engine, below. |

The Rust class of the binding suite leaves out two shared cases. Both replace `Authority.authorize`, which this engine never calls for a read.

- **`control_trusting_cached_allow_discloses_canary`** stands for this: a host that trusts the client's cached allow and skips the release check leaks the value to a cancelled client. It shows that the withheld case can fail. On Rust the control is a build without the release check. That is guard-removal work, recorded in `docs/rust-m6-rules.md`. This suite does not run it.
- **`outage_after_admission_and_stale_retry`** stands for this: when the authority cannot answer after a read was admitted, the result in flight is withheld from a client that ignores release, and its stale retry is denied before any provider read. The substitute named for it, `verifier_unavailable_at_release_withholds_result`, covers one outage and no retry. Nothing on the #129 branch showed the rest for the broken client, so this suite adds it. The verifier, the clock and the log each fail after the provider has answered. Each time the client gets `Access denied` twice, the provider is called once, and neither reply holds a provider byte. The records are `invoke approved`, then `release` and `invoke` with `verifier_unavailable` or `clock_unavailable`. While the log refuses, only `invoke approved` is recorded and the operator gets two lines. When service returns, the peer and the same client read again: the outage revoked nothing.

## Skipped and not run

- The cached-allow control, as above.
- A host that cannot decide at all: a log or clock that calls the host back, or a panic during a decision. It keeps no record and allows nothing. `test_a_log_or_clock_that_calls_the_host_back_is_refused` and `gate_tests.rs` cover it. This suite does not.
- Writes, status, surrender, discovery, restrictions and suspensions. T1 to T9 have none. `MetadataTool.status`, `surrender` and `discover` still run the tool's Python checks before they call the compiled host: under these tripwires each one fails with `Python decided: _admit`.
- The store. T1 to T9 only read.
- Docker, SPIRE, PostgreSQL and SQLite. Those suites use the Python authority.
- Rust unit tests, Clippy and the Python-engine suites. This change adds one test file and this page.
- The red runs are not in the repository. They patch the suite from a driver script.

## The trusted local deployment boundary

[ADR 0001](adr/0001-trusted-runtime.md) trusts the supervisor, the runtime distribution, the clock and the host, and does not contain a privileged host administrator. This run fits that model and no stronger one. The compiled host is a library inside one trusted Python process. It is not a separate process, so nothing here shows a boundary between Python and Rust: any code in that process can call the host. This section describes the code at this revision and adds no guarantee.

The trusted host process must protect:

- **Owner commands.** `approve` and `close` take the owner's name as an argument. The host checks the name against policy and cannot tell who supplied it.
- **Handles.** `approve` returns the handle to its caller. Records carry a separate reference, never the handle.
- **Channels.** A channel proves a worker by being that worker's own pipe to a live process. The process alone chooses which channel it hands to the tool.
- **The provider's route.** The provider's descriptors and credentials stay in the host process. A worker with its own credentials is outside what this host can stop.
- **Its memory and the extension it loads.** Assignments, states, counts and owed records are in memory. The log is a Python list. A restart loses them with every handle.

Rust calls the Python code below and believes the answer. It denies when the code raises. It cannot detect a wrong answer.

| Python code | What Rust takes from it | What this run saw |
| --- | --- | --- |
| Clock: `Authority.clock` | One reading for each decision. It decides and dates the change. | A clock that raises is denied and recorded undated (T6, M3). A wrong reading that is still a number is believed. |
| Log: `RustAuthority._write` into `Authority.events` | An allow waits until the record is taken. | A log that raises withdraws the allow and the operator gets a line (T6, M3). A log that returns and drops the record is believed. |
| Worker proof: `tool.verify` → `workers.Host.verify` → compiled `Workers` → each client's `instance_id` and `proves(channel)` | The one alias the channel proves now, before the provider call and again before release. | A verifier that raises is denied (T6, M3). An unbound channel proves nobody (T7). A `proves` that answers for another worker's channel is believed: the red run with such a verifier let B read with A's handle. |
| Adapter name: `authorization.binding` | The name of the implementation as configured now. | Not exercised. T1 to T9 pin no capability. |
| Provider: `tool.provider(resource, request_id)` | A mapping. Rust calls it once after the invoke decision, without its lock, and releases only the approved fields. | The synthetic provider checks nothing itself and returns a private field on every call. Rust never limits what a provider does with its own access. |
| Store: `tool.store` | Stage, commit and abort of a write. | Not exercised. |
| Shape checks and the reply: `Request`, `RustAuthority`, the client transport | The arguments Rust decides on. After `read` returns, Python sends the fields on the channel. | Python refused one malformed approval before Rust saw it, and Rust refused the same one alone (T1). Rust does not see what Python sends after the call returns. |

## Pitfalls reviewed

| ID | In this suite |
| --- | --- |
| PFL-001 | Not covered. No client exits during a call here. The Docker, SPIRE and PostgreSQL exits run on the Python authority. |
| PFL-002 | Covered. T7 and `unbound_client_cannot_receive_in_flight_data` unbind the real binding while the provider reads, and the compiled `Workers` checks the recipient again at release. A verifier is replaced only in the outage cases. |
| PFL-011 | Covered. T4 and T9: `1,0,1,1` live, `1,1,1,1` frozen, both workers alive at the end. |
| PFL-012 | Covered for cancellation: T7 and the cancelled broken-client case, one provider call and no result. Not covered for expiry during a read. `test_deadline_reached_during_read` in the binding suite covers that. |
| PFL-013 | Covered. T6: every outage denies before the provider, the cancellation survives recovery and a restart rejects every old handle. The M3 outage case: the client's cached allow changes nothing. |
| PFL-022 | Covered for the synthetic provider. The provider counts its own calls, apart from the host's decisions. Each case has an allowed read that adds exactly one, and the calls are serial. Not covered for a database: the PostgreSQL measurement runs on the Python authority. |
| PFL-023 | Partly. The broken client finds no route to the provider's file, with a readable decoy as the control. The limit stays local: no container, network or credential isolation ran. |

## Findings in the #129 suites

1. `test_two_clients_work_with_every_python_decision_disabled` turns off 22 of the 68 functions. The other 46 are 23 helpers of a decision, among them `_logged`, `_settled_log`, `_revoke`, `_confirm`, `_apply`, `_resumption`, `_status_step` and `_surrender_step`, and the 23 base methods that `RustAuthority` overrides. It leaves on `Assignment.status`, `MetadataTool._admit`, `MetadataTool._decide` and `authorization._decide`.
2. The same test patches `workers.Host._prove` with `create=True`. `workers.Host` has no such method, so that patch can never fail.
3. `RustBrokenSDKTests` builds `Host(launch)` without `bindings`. Its workers are proved by the Python loop in `workers.Host.verify`, not by the compiled `Workers`.
4. Its `NOT_SHARED` substitute for the outage case covers the verifier only, and no stale retry.

None of them hid a failure: every case passes here with all of it off and the compiled bindings in place.
