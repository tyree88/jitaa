# Rust M9 · Which routes run on the compiled engine

[Issue #140](https://github.com/tyree88/ephemeral-agents/issues/140) · [Coverage of the shared cases](rust-m6-coverage.md) · [Cutover and rollback](rust-m10-cutover.md) · [Rust host](../rust/README.md)

This page lists each supported route, the result it gave on the compiled engine, and what that result does not show. **A route counts as transferred only if its row says live or controlled. A skipped, unsupported or failing route is not transferred and keeps the Python reference.** The default engine is still Python. Switching it is [#143](https://github.com/tyree88/ephemeral-agents/issues/143).

All results are for `dev` at `2d663ae202c63c0592a4722046586eaed6c1745b`, except the row of the reference investigation. That test arrived with the next commit, `76ed39ec11b4c3709802cd66c90c183bdf224370`, which changes no product code. A later commit needs its own run.

| Status | Meaning on this page |
| --- | --- |
| **live** | The product code ran against a real external runtime or provider: Docker containers, SPIRE or PostgreSQL. The data is still made up. |
| **controlled** | The real product code and compiled engine ran, against a local instrument or made-up data. |
| **skipped** | There is no result at this commit. The checks were not run, or there are none. |
| **unsupported** | The code refuses the route on this engine. |

"Extension" means that a Python host starts and the compiled extension decides, selected by `engine="rust"` or `EPHEMERAL_ENGINE=rust`. "Service" means that the standalone program in [`rust/service`](../rust/service/src/main.rs) is the host, with no Python in it. The Playground selects it with `EA_HOST=rust`.

## Routes and results

Run each command from the repository root unless the row names a directory. The Rust commands need [the extension installed](../rust/README.md#run-the-integration-suites-on-rust) or [the service built](../rust/README.md#the-rust-host-as-a-process).

| Route | Engine and host | Status | Command | Result | Source |
| --- | --- | --- | --- | --- | --- |
| Local worker processes | Extension | **controlled** | `python3 -B -m unittest discover -s tests -p rust_binding_suite.py -v`, then the same with `rust_replay_suite.py`, `rust_race_suite.py` and `cutover_rehearsal.py` | 435, 18, 6 and 24 passed, no skips. [`rust_coverage.py`](../tests/rust_coverage.py): of 202 shared cases Rust decides 174, 7 end before a decision and 21 are not shared. | CI [rust-python-binding][binding] |
| Docker workers | Extension | **live** | `EPHEMERAL_ENGINE=rust python3 -B -m unittest discover -s tests -p docker_suite.py -v` | 165 passed, no skips | [Own run](#the-docker-and-spire-runs) |
| SPIRE workers | Extension, inside the lab container | **live** | `EPHEMERAL_ENGINE=rust ./lab/run.sh` | 172 passed, no skips | [Own run](#the-docker-and-spire-runs) |
| PostgreSQL through the protected tool | Extension, Docker workers | **live** | `EPHEMERAL_ENGINE=rust examples/postgres/run.sh` | `DatabaseTests` 9 and `CancelTests` 16 passed, no skips. 240 races between a commit and a cancellation: 119 landed, 121 were revoked in PostgreSQL. | CI [postgres][postgres] |
| PostgreSQL through the commissioner | Extension, Docker specialists | **live** | The same command | `DelegationTests` 1 passed, no skips | CI [postgres][postgres] |
| Playground, in memory | Extension | **controlled** | In `examples/example-app`: `EPHEMERAL_ENGINE=rust npm test` | Node: 162 tests, 158 passed, 4 skipped. `relay.py`: 11 tests, 1 skipped. `minimize.py`: 28 tests, 14 skipped. `research_test.py`: 7 passed. The Node skips need a `kind` cluster and a model. The 15 Python skips are SQLite. | CI [playground][playground] |
| Playground, in memory | Service | **controlled** | The same command. It includes [`rust.test.mjs`](../examples/example-app/test/rust.test.mjs). | All 34 tests of that file passed. One runs the shared run and binding cases with an empty `PATH`, so no Python can start. Twelve compare what the browser is told with the Python host. | CI [playground][playground] |
| Browser suite | Extension | **controlled** | In `examples/example-app`: `npm run build`, then `EPHEMERAL_ENGINE=rust npm run browser` | 67 tests, 31 passed, 36 skipped. The skips need PostgreSQL, a model, a cluster or, in one case, SQLite. | CI [playground][playground] |
| Browser suite | Service | **skipped** | None | No browser test runs an investigation on the service. The 6 tests of [`rust-setup.spec.mjs`](../examples/example-app/test/rust-setup.spec.mjs) passed. They cover only the words that a person sees when the service is missing, does not serve a request or is not the host named. | CI [playground][playground] |
| Python SDK, `ephemeral_agents.host` | Service | **controlled** | `python3 -B -m unittest discover -s tests -p rust_client_suite.py -v` | `PythonClientTests` 31 and `ParityTests` 1 passed, no skips | CI [rust-decisions][decisions] |
| JavaScript client, [`client.mjs`](../examples/example-app/runtime/client.mjs) | Service | **controlled** | The same command | `JavaScriptClientTests` 26 passed, no skips. `ParityTests` drives both clients through the same random walk and compares the records. | CI [rust-decisions][decisions] |
| Service protocol, no client library | Service | **controlled** | `python3 -B -m unittest discover -s tests -p rust_service_suite.py -v` | 35 passed, no skips | CI [rust-decisions][decisions] |
| MCP gateway | Extension | **controlled** | `EPHEMERAL_ENGINE=rust npm test` runs [`gateway.test.mjs`](../examples/example-app/test/gateway.test.mjs) | Passed, except the one test that needs a model. The upstream MCP server is a local one. | CI [playground][playground] |
| MCP gateway, reference investigation | Extension | **controlled** | The same command runs [`reference.test.mjs`](../examples/example-app/test/reference.test.mjs): an owner, two Python workers and a local provider in separate processes | 1 passed, no skips. Ending one worker's run stopped both its reads, and the other worker still read. | CI [playground at 76ed39e][reference] |
| Kubernetes watch, diagnosis and repair in the Playground | Extension | **controlled** | The same command runs [`workloads_test.py`](../examples/example-app/test/workloads_test.py), [`diagnosis_test.py`](../examples/example-app/test/diagnosis_test.py) and [`repair_test.py`](../examples/example-app/test/repair_test.py) | 10, 12 and 9 passed, no skips. The Kubernetes API is replaced in these tests. No pod and no cluster took part. | CI [playground][playground] |
| Gateway and workloads on a real cluster | Extension | **skipped** | `PLAY_GATEWAY=1`, `PLAY_K8S=1` or `PLAY_WORKLOADS=1` with the [example's commands](../examples/example-app/README.md) | Not run | None |
| PostgreSQL in the Playground | Extension | **skipped** | In `examples/example-app`: `EPHEMERAL_ENGINE=rust npm run postgres`, and `PLAY_DB=1` with the browser suite | Not run. CI does not run them on either engine. | None |
| PostgreSQL in the Playground | Service | **unsupported** | None | The [bridge](../examples/example-app/runtime/rust-bridge.mjs) refuses it, and the page shows `rust_unserved_postgres` in words. [`rust-setup.test.mjs`](../examples/example-app/test/rust-setup.test.mjs) checks the refusal. | CI [playground][playground] |
| SQLite store | Extension and service | **unsupported** | None | The store raises `This authority has no Rust engine`, a Rust host in the Playground refuses to open it, and the [bridge](../examples/example-app/runtime/rust-bridge.mjs) refuses it with `rust_unserved_recoveryFile` before the service starts. | CI [rust-python-binding][binding], [playground][playground] |

The Python reference passed on the same commit: 912 tests in the [acceptance][acceptance] job, 18 of them skipped because SQLite has no retirement (#139). The PostgreSQL and Playground jobs ran on Python as well before they ran on Rust.

CI is run [51728762060](https://github.com/tyree88/ephemeral-agents/actions/runs/51728762060) of [`offline.yml`](../.github/workflows/offline.yml), on Ubuntu x86-64 with Python 3.12.16 and Node 26.15.0. Every job passed.

### Optional inference

Inference grants nothing, so it has its own table. No model ran for this page.

| Route | Status | Why |
| --- | --- | --- |
| Local Qwen in the Playground, extension | **skipped** | `npm run live` and `PLAY_LIVE=1` need the pinned model. Not run. |
| Local Qwen in the Playground, service | **unsupported** | The bridge refuses it with `rust_unserved_live`. |
| Live delegation, `python3 -m examples.delegation.live` | **unsupported** | With `EPHEMERAL_ENGINE=rust` it stops with `The live walkthrough has no Rust engine`. |

## Evidence for each route

The engine must be shown by the run and not by the setting. This table gives the proof, who counted the provider's calls, how a worker was identified and what ended it.

| Route | Which engine decided | Provider counter | Identity | Cleanup |
| --- | --- | --- | --- | --- |
| Local worker processes | The suite turns 66 functions of the Python engine into failures and [counts the compiled calls](../rust/README.md#how-the-host-is-checked). | The synthetic provider's own list of calls | A private pipe to each process, proved by the compiled `Workers` | Each test ends its workers |
| Docker workers | [`EngineProof`](../tests/engine.py): the compiled host wrote every record in the log. `test_the_selected_engine_decides_identity_and_revocation` lists the exact decisions. | The same list | The attached stream and the container ID that Docker reports as running | Containers, networks and volumes were the same before and after |
| SPIRE workers | The same `EngineProof` | The same list | Mutual TLS with SPIRE certificates, a private socket and a live process. An unregistered Unix user was refused. | One container, [removed when it ends](#the-docker-and-spire-runs) |
| PostgreSQL, both routes | The same `EngineProof`, with exact decisions in the tests | PostgreSQL's own statistics for the reader role, `pg_stat_statements` | The attached stream and container ID. Workers have no network. | The fixture removes its containers and network, and a failed removal fails the run |
| Playground and browser, extension | The host counts what the compiled host allowed. [`engine.test.mjs`](../examples/example-app/test/engine.test.mjs) expects 10 of 10 and `relay.py` 9 of 9. The browser suite expects all of them in every run it asks about. | The host's list of lookups | A Unix socket whose peer process the operating system names. With [#329](https://github.com/tyree88/ephemeral-agents/issues/329), the compiled `Workers` decides which worker that channel proves in [`host.py`](../examples/example-app/runtime/host.py). | Each run waits until both workers have exited |
| Playground, service | The case with an empty `PATH`. The supervisor starts only the compiled program. | The provider in the supervisor counts each lookup | The socket that the worker inherited | Each run waits for the workers and the service |
| Python and JavaScript clients, service | The process that answers is the compiled program (`test_a_read_passes_both_checks_in_the_rust_process`). | A separate provider process reports each lookup before it answers | The socket that the worker inherited. A message cannot name a worker. | Each test ends every process it started |
| MCP gateway | `reference.test.mjs` names the engine that wrote each record: 13 of 13 by the compiled host. `gateway.test.mjs` does not show it. There the gateway passes the selected engine to [`gateway_authority.py`](../examples/example-app/runtime/gateway_authority.py), and [that choice never falls back](../rust/README.md#run-the-protected-tool-with-rust). | The local MCP server's list of requests | A random key for one MCP session. **JavaScript checks it**, in [`gateway.mjs`](../examples/example-app/runtime/gateway.mjs) and [`feeds.mjs`](../examples/example-app/runtime/feeds.mjs). Per [#329](https://github.com/tyree88/ephemeral-agents/issues/329), this route **stays outside the Rust default** with that limit stated. | Closing the session ends its grants |
| Kubernetes watch, diagnosis and repair | The same `EngineProof` | Calls to the replaced API | With [#329](https://github.com/tyree88/ephemeral-agents/issues/329), the compiled `Workers` decides which worker a channel proves in [`pod.py`](../examples/example-app/runtime/pod.py) (binding the pod UID in `PodAgent.work`, or a stand-in channel in offline unit tests). | Nothing external was started |

## The M3 and M7 outcomes

M3 asks whether cancelled work can still get data. M7 asks who may publish a finding. The numbers are the lookups, releases and published findings of one attempt.

| Route | Cancelled before the call | During the lookup | After the release | Not cancelled |
| --- | --- | --- | --- | --- |
| Expected | 0, 0, 0 | 1, 0, 0 | 1, 1, 0 | 1, 1, 1 |
| Local worker processes, [rehearsal](rust-m10-cutover.md#both-directions) | 0, 0, 0 | 1, 0, 0 | 1, 1, 0 | 1, 1, 1 |
| Python SDK and JavaScript client | 0, 0, 0 | 1, 0, 0 | 1, 1, 0 | 1, 1, 1 |
| PostgreSQL through the commissioner | Not run | 1, 0, 0 | 1, 1, 0 | 1, 1, 1 |
| PostgreSQL through the tool | 0, 0 | 1, 0 | No finding on this route | 1, 1 |
| Docker and SPIRE workers | 0, 0 | 1, 0 | No finding in these suites | 1, 1 |

The client that ignores its denial also got nothing: the broken-client cases passed on the extension and with both clients of the service. Docker and SPIRE also passed the shared sequence: A reads, A reads after its cancellation, B reads, and A reads under a second approval that was never cancelled. The lookups were `1, 0, 1, 1`. The control that keeps the old permissions gave `1, 1, 1, 1`.

On the other routes:

- **Playground.** On both hosts the browser is told the same events when the owner cancels during the lookup, or cancels and approves again.
- **MCP gateway.** A grant revoked during the upstream call releases nothing, its retry makes no request and the other session continues.
- **Kubernetes repair.** A repair revoked before the change is sent sends nothing. One revoked after it keeps the change, which cannot be undone, and does not report it as verified.

## The Docker and SPIRE runs

These suites do not run on a pull request into `dev`, so they were run once by hand for this page, one after the other.

| | Docker | SPIRE |
| --- | --- | --- |
| Date | 24 December 2026 | 24 December 2026 |
| Source | `git archive` of the commit above. The build stamps of both Python files and of the extension name it. | The same tree. A rebuild of the lab image from it carries the same stamp in its extension. |
| Machine | macOS on arm64, Linux containers | The same |
| Docker | Client 29.5.2, Engine 29.10.1 | The same |
| Python and Rust | 3.12.3, rustc 1.97.0 | 3.12.16 in the lab. The extension is built there with Debian's Cargo. |
| SPIRE | None | 1.16.1, server and agent |
| Result | 165 passed, no skips | 172 passed, no skips |
| Left behind | Nothing: containers, networks, volumes and images were compared before and after | No container, network or volume. Docker recorded the removal of the lab's container. The lab's untagged image stays, as after every `lab/run.sh`. |

Other work was starting and stopping containers on this machine during the SPIRE run. The three that appeared in the comparison did not run the lab's image and were gone minutes later. The machine was busy, so no time is reported.

SPIRE also passed the cases that only it has: a worker with a renewed certificate keeps its original deadline, and a replacement with the same SPIFFE ID needs a new approval.

## What still runs on Python only

- **The default.** `Authority`, `Conversations` and `Declassifier` without `engine="rust"`, and every example without `EPHEMERAL_ENGINE=rust` except [`examples/task/demo.py`](../examples/task/demo.py) and [`examples/task/first_tool.py`](../examples/task/first_tool.py), which always select Rust. The guide in [docs/python.md](python.md) uses the default.
- **[`quickstart.py`](../quickstart.py).** It names no engine and does not read the setting, so it always uses Python.
- **SQLite**, also the Playground's recovery page. Before it can move, SQLite needs its own recovery proof on Rust. That is [#139](https://github.com/tyree88/ephemeral-agents/issues/139), which the maintainer deferred in [#125](https://github.com/tyree88/ephemeral-agents/issues/125). No result on this page replaces that proof.
- **`examples.delegation.live`**, the live model walkthrough.
- **Your own subclass of `Authority`.** It is refused on Rust, so it stays on Python.
- **Which worker is asking, on these routes.** Rust compares the worker that it is told with the grant, but it is not the one that proves who the worker is:
  - `workers.Host` without `bindings`: Python. The map from an agent to its executions is always Python's.
  - Both MCP gateway rows: the key and session check in JavaScript ([`gateway.mjs`](../examples/example-app/runtime/gateway.mjs), [`feeds.mjs`](../examples/example-app/runtime/feeds.mjs), [`gateway_authority.py`](../examples/example-app/runtime/gateway_authority.py)). Per [#329](https://github.com/tyree88/ephemeral-agents/issues/329), the MCP gateway stays outside the Rust default until Rust proves its caller directly.

  A mistake there can let one worker use another worker's grant, and Rust would allow it. In the local, Docker, SPIRE, PostgreSQL, Playground ([`host.py`](../examples/example-app/runtime/host.py)) and Kubernetes watch/diagnosis/repair/research ([`pod.py`](../examples/example-app/runtime/pod.py)) rows, the compiled `Workers` decides which worker a channel proves when Rust is selected ([#329](https://github.com/tyree88/ephemeral-agents/issues/329)). The service decides it for its own workers.

On a Rust route Python also checks the shape of an approval and of a policy, and runs `reading` and `bind_read` around two Rust decisions. Unlike the identity checks above, none of these can allow a call. The [coverage record](rust-m6-coverage.md#python-checks-that-remain-on-the-rust-path) lists them. The Python process also supplies the clock, the log and the provider. The service has none of this, but [serves less](../rust/README.md#the-rust-host-as-a-process): reads and their findings, no writes.

## What no row proves

- **Any other commit, version or machine.** Local, PostgreSQL and Playground results are from Linux on x86-64. Docker and SPIRE results are from Linux containers on an arm64 Mac.
- **Real data or a hosted service.** PostgreSQL is a disposable local container with two made-up rows. No cloud account, cluster or commercial API took part.
- **PostgreSQL through the service.** The service does not serve it. The PostgreSQL rows are for the extension only.
- **A whole investigation in a browser on the service.** The Node tests cover the run, and the browser tests only its setup errors.
- **The live routes at once.** No run combined SPIRE identities with PostgreSQL, or a client library with a real provider.
- **More than one host, or a restart.** All Rust state is in memory and ends with the process.
- **Speed.** No time here is a measurement.
- **That the switch is safe.** The [cutover record](rust-m10-cutover.md) has that procedure and its limits.

[acceptance]: https://github.com/tyree88/ephemeral-agents/actions/runs/51728762060/job/159912570810
[binding]: https://github.com/tyree88/ephemeral-agents/actions/runs/51728762060/job/159912571275
[decisions]: https://github.com/tyree88/ephemeral-agents/actions/runs/51728762060/job/159912571247
[playground]: https://github.com/tyree88/ephemeral-agents/actions/runs/51728762060/job/159912571407
[postgres]: https://github.com/tyree88/ephemeral-agents/actions/runs/51728762060/job/159912571376
[reference]: https://github.com/tyree88/ephemeral-agents/actions/runs/51731237703/job/159920528049
