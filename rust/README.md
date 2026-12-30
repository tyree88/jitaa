# Portable metadata authorization

This directory holds four crates and one benchmark.

| Path | What it is |
| --- | --- |
| [`src`](src/lib.rs) | The decision library from [Rust M1](https://github.com/tyree88/ephemeral-agents/milestone/8). It decides one read from facts it is given and keeps no state. It uses only Rust core. |
| [`host`](host/src/lib.rs) | The host. It keeps approvals and their state in memory, decides every call, writes each record and runs a whole protected read or write ([#126](https://github.com/tyree88/ephemeral-agents/issues/126) to [#129](https://github.com/tyree88/ephemeral-agents/issues/129)). |
| [`python`](python/src/lib.rs) | A private [PyO3](https://pyo3.rs) extension that puts the host behind the Python API. |
| [`service`](service/src/main.rs) | The host as [its own process](#the-rust-host-as-a-process), with no Python in it. Workers reach it over a versioned protocol ([#133](https://github.com/tyree88/ephemeral-agents/issues/133)). |
| [`bench`](bench/run.py) | The M4 comparison and its archived results. |

The default Python engine does not use Rust. With `engine="rust"` the Rust host decides every call, and the Python checks that remain can allow none ([below](#run-the-protected-tool-with-rust)).

See the [M4 results and reproduction steps](../dev-docs/rust-m4-results.md) for the archived timings. They were measured at an older revision, when Python decided each call beside Rust, so they do not describe this host. [Decision timing on this branch](#decision-timing-on-this-branch) has one new run. Run `python3 -B rust/bench/report.py < rust/bench/m4-v1.jsonl` from the repository root to check the archived comparison without a Rust installation.

## Reproduce from the repository root

Use rustup. It installs the Rust version, rustfmt and Clippy that [rust-toolchain.toml](../rust-toolchain.toml) names. The comparison also requires Python 3.12 on the path as `python3`.

```sh
cargo test --manifest-path rust/Cargo.toml --locked --offline --lib
cargo test --manifest-path rust/Cargo.toml --locked --offline --test parity
python3 -B -m unittest discover -s tests -v
```

The [parity test](tests/parity.rs) compares the outcome, restricted reason and change to assignment state for all **2,304 Python scenarios**. It separately checks the **2,088 distinct inputs** passed to Rust after parsing the [reference rows](tests/reference.py). The matrix covers invocation and release, eight assignment conditions, including an expiry seen before the clock steps back, two workers, two buckets, changed operations, an ambiguous target and the adjacent floating-point values around the deadline.

| Assignment | Python scenarios | Distinct Rust inputs | Comparisons per input |
| --- | ---: | ---: | ---: |
| Present | 2,016 | 2,016 | 1 |
| Missing | 288 | 72 | 4 |

When the handle is unknown, Rust receives `None`. The two approved workers and two approved resources in the Python setup produce the same decision input for each fixed request. All four comparisons still run. Run `python3 -B rust/tests/reference.py` to inspect the rows without handles or provider data.

To challenge the comparison, change `>=` to `>` at the deadline in a disposable copy of [the library](src/lib.rs). The parity test must fail at exactly 10.25 seconds with a Rust allow and a Python expiry denial.

Check each coverage guard in a fresh disposable copy and rerun the parity test.

- Replace the target `"alpha "` with `"alpha"` in the Python generator. The 2,304 rows now contain only 1,536 distinct scenarios. The test must reject a duplicate reference input.
- In the Rust test's `Input` construction, replace `resource: target,` with `resource: if assignment.is_none() { "alpha" } else { target },`. All reference rows remain distinct and all decisions still agree. The test must detect only 24 distinct missing-assignment inputs where it expects 72.

This comparison covers the decision library only. The host is compared with the Python engine [call by call](#how-the-host-is-checked).

## Run the protected tool with Rust

From the repository root, use Python 3.12 and rustup. The first build downloads maturin and the locked Cargo dependencies. Reinstall after changing any Rust crate.

```sh
python3 -m venv .venv
.venv/bin/python -B -m unittest discover -s tests -p test_authorization.py -v
.venv/bin/python -m pip install --no-deps ./rust/python
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -v
```

Select the engine once when constructing the authority. Workers keep the same protected tool interface.

```python
authority = Authority(permissions, clock, engine="rust")
tool = MetadataTool(authority, host.verify, provider)
```

**One engine decides each call** ([#129](https://github.com/tyree88/ephemeral-agents/issues/129)). `Authority(..., engine="rust")` returns a [`RustAuthority`](../src/_rust_authority.py). It holds no assignment, no state and no count, so no Python check can stand in for one that Rust lacks. The Python engine in [`authorization.py`](../src/authorization.py) stays the default and is the reference in the tests. No call is decided by both.

A green suite is not the coverage. [`tests/rust_coverage.py`](../tests/rust_coverage.py) runs each shared case alone and counts the compiled decisions in it. A case without one is uncovered, never passing. The [M6 coverage record](../dev-docs/rust-m6-coverage.md) holds the table, the cases that are not shared and the rules it still lacks.

```sh
PYTHONPATH=src:.:tests .venv/bin/python -B tests/rust_coverage.py
```

The engine is fixed at construction and never falls back ([PFL-205](../dev-docs/PITFALLS.md#rust-authorization-core)):

- Without the extension, `engine="rust"` raises `ImportError`. So does an installed pair whose files are [from more than one build](#build-and-rehearse-both-packages).
- Any other engine name raises `ValueError("Unknown authorization engine")`.
- A subclass of `Authority` that is not a `RustAuthority` raises `ValueError("This authority has no Rust engine")`, so its own checks are never skipped. The SQLite store is one such class. A subclass that passes `engine="rust"` to `Authority.__init__` from its own constructor gets the same error. `Authority.__new__` never sees that choice.
- A `RustAuthority` built with any other engine raises `ValueError("This authority has only the Rust engine")`.
- A subclass of `RustAuthority` that replaces `authorize`, `status`, `surrender` or `discover` raises `TypeError("Rust decides <name>, so a subclass cannot replace it")` when the class is defined. Rust runs a worker's whole call and never asks these methods, so a rule added to one of them would be skipped without an error.

What the Rust host decides:

| Call | Decided in |
| --- | --- |
| `approve` | [Approvals](#approvals-in-the-rust-host) |
| `close`, `surrender`, `status`, `resume`, `restrict`, `suspend`, `lift` | [Assignment state](#assignment-state-in-the-rust-host) |
| `tool.invoke` and `tool.write`, `authorize` for `invoke`, `release`, `launch` and `bind`, `discover`, `settle`, `fail`, `review` | [Reads, writes and other uses](#reads-in-the-rust-host) |
| `tool.status`, `tool.surrender` and `tool.discover`: the worker's message, the proof, the decision and which ending the worker is told | [A worker's own requests](#reads-in-the-rust-host) |
| `request`, `escalate`, `escalations`, `offer`, `decline`, `take` and the `preapproved` policy | [Requests, cases and offers](#requests-cases-and-offers-in-the-rust-host) |
| `allow_delegation`, `delegated` and `tool.delegate` | [Delegation](#delegation-in-the-rust-host) |
| Which worker a channel proves, when the host is built with the compiled `Workers` | [Worker binding](#worker-binding-in-the-rust-host) |
| Every audit record | [Records](#records-in-the-rust-host) |

What Python still runs on the Rust path. None of it can allow a call: each step either refuses or hands the call to Rust.

- **Shape checks before Rust.** `approve` builds the Python `Request`, which checks the fields of an approval, and checks the name of a requester. `settle` checks that the owner is text. Each policy setter checks the shape of its value before Rust gets it. The host crate holds the same [rules for the values](#policy-in-the-rust-host), so the setters repeat them until the switch ([#143](https://github.com/tyree88/ephemeral-agents/issues/143)). A policy that Rust refuses changes neither side.
- **The policy it was given, for reading back.** Rust decides from its own copy.
- **`reading`, and `bind_read` which is built on it.** Python checks the shape of the target, calls the verifier and runs the block. Python refuses a malformed target or a failed proof, and Rust writes the denial. Rust decides both boundaries through `authorize`. So "Rust runs the whole call" holds for `MetadataTool` only.
- **Records and replies.** It appends each record that Rust writes to `authority.events`, gives each reply the shape of the Python engine and turns the two "access ended" errors into `Unconfirmed`.

For `tool.invoke`, `tool.write`, `tool.status`, `tool.surrender`, `tool.discover`, `tool.request`, `tool.escalate` and `tool.take`, Rust reads the worker's message, asks the verifier and decides. The tool's Python checks do not run for them.

The SQLite store has no Rust engine. `Conversations` has [its own](#messages-between-agents-in-the-rust-host), and so has [`Declassifier`](#disclosure-in-the-rust-host). Docker, SPIRE, PostgreSQL, the Playground and the delegation walkthrough use Python unless you [select Rust](#run-the-integration-suites-on-rust). The [compatibility record](../dev-docs/rust-m9-compatibility.md) gives the result of each route on Rust.

## Run the integration suites on Rust

Set `EPHEMERAL_ENGINE=rust` in the shell that starts the trusted host. The Docker and SPIRE worker suites, the PostgreSQL example and the Playground read it in one place, [workers.py](../src/workers.py), and pass it to `Authority`. The delegation walkthrough and its PostgreSQL check read it there too and commission through [`RustCommissioner`](../examples/delegation/rust_review.py). The live model walkthrough, `examples.delegation.live`, has no Rust engine and stops. The default is `python`. Any other value stops the host, and so does `rust` without the extension. Nothing falls back to Python. `Authority` never reads the variable: your own host passes `engine=`.

`EA_HOST` is another setting. The JavaScript client ([#135](https://github.com/tyree88/ephemeral-agents/issues/135)) reads it to choose which host process to start. These suites start a Python host, which stops when `EA_HOST` names an engine other than `python` and the selected one. So `EA_HOST=rust` alone never gives you a Python decision.

From the repository root, with the extension installed as above:

```sh
. .venv/bin/activate
export EPHEMERAL_ENGINE=rust
python3 -B -m unittest discover -s tests -p docker_suite.py -v
./lab/run.sh
examples/postgres/run.sh
cd dashboard && npm ci && npm test && npm run postgres && npm run build && PLAY_DB=1 npm run browser
```

`lab/run.sh` builds the extension inside the lab image. That build downloads Debian's Cargo, maturin and the locked crates.

CI repeats the PostgreSQL suite, `npm test` and `npm run browser` on Rust for each pull request. The Docker and SPIRE suites run on Rust for a pull request into `main`. CI does not run `npm run postgres` or `PLAY_DB=1`.

Each suite proves which engine ran. [The proof](../tests/engine.py) keeps each record that the compiled host itself hands to the log. Every entry in the log must be one of them, and fixed cases list the exact decisions. With Python selected, the extension must not be loaded. The Playground host counts the checks that the compiled host allowed. Its Node and browser tests compare that count with the log.

These suites run fewer cases on Rust:

- The Docker and SPIRE suites leave out the shared cases that the [binding suite](../tests/rust_binding_suite.py) leaves out. It names, for each one, the Rust test of the same rule.
- The Playground's SQLite recovery page has no Rust engine. A Rust host refuses to open that store.

Both engines apply the same rules before the Playground publishes a finding ([PFL-199](../dev-docs/PITFALLS.md#playground)). With Rust the [host](#publishing-a-finding) decides alone, and it also records the refusal of a report that the read does not support.

## Build and rehearse both packages

[package.sh](package.sh) builds one local package from the current commit. Commit first, because it reads nothing else. Give it a directory that does not exist yet.

```sh
rust/package.sh /tmp/ephemeral-packages
```

The folder `package` in your directory then holds seven files:

| File | Who needs it |
| --- | --- |
| `ephemeral_agents-*.whl` | A trusted Python host: the Python package |
| `ephemeral_authorization_python-*.whl` | The same host: the Rust extension |
| `ephemeral-service` | A supervisor that runs the [Rust host as a process](#the-rust-host-as-a-process) |
| `ephemeral_agents_local-*.whl` | A Python worker: [its client](../sdk/python/README.md#read-through-the-rust-host) for the service |
| `client.mjs` | A JavaScript worker: the same client as one plain file, with no npm package |
| `LICENSE` | Apache License 2.0 text for the packaged files |
| `NOTICE` | Attribution notices for the packaged files |

It needs Python 3.12, rustup, Git and Node. CI tests the JavaScript client on Node 26, and the client suite also passed on 24.24.0. [rust-toolchain.toml](../rust-toolchain.toml) names the Rust version, and rustup installs it if it is missing. The package stays on your machine. No registry has it, and no source distribution is built.

The script uses the network for three things, and the repository vendors none of them. Its first step downloads setuptools and maturin from PyPI, at the versions that `pyproject.toml` and `rust/python/pyproject.toml` pin, into `tools` in your directory. Every build then takes them from there, with no package index. Before the first build Cargo downloads the locked crates that its cache lacks, and rustup the Rust version. The builds themselves run Cargo offline. With no network and no tools the script stops at that first step:

```text
The build tools are missing: setuptools==84.2.1 maturin==1.16.0
pip takes them from PyPI. With no network: PIP_NO_INDEX=1 PIP_FIND_LINKS=FOLDER_WITH_THEIR_WHEELS
```

To build with no network, prepare while you have one: install the Rust version, fill Cargo's cache, and keep a folder with the two tool wheels. The `tools` folder of an earlier run is such a folder.

```sh
cargo fetch --locked --manifest-path rust/python/Cargo.toml
cargo fetch --locked --manifest-path rust/service/Cargo.toml
PIP_NO_INDEX=1 PIP_FIND_LINKS=/tmp/earlier-packages/tools CARGO_NET_OFFLINE=true rust/package.sh /tmp/ephemeral-packages
```

The script stops unless all of this holds:

- Two builds give the same seven files, and none of them holds a path of your machine.
- In a new environment, without a package index, [the installed pair](rehearse.py) reads, withholds a read that is cancelled while it runs, and denies the next one with no provider call.
- After a restart in a new process, an old handle is denied with no provider call, even once the same request is approved again.
- The installed pair runs every class that `engine="rust"` returns. The [mediator](#messages-between-agents-in-the-rust-host) delivers a question, and nothing after the owner revokes. The [disclosure gate](#disclosure-in-the-rust-host) releases one answer once. The authority [commissions a specialist](#specialists-in-the-rust-host), which publishes one finding, to its recipient only.
- The installed files hold the table of Rust's own limits and the rule that asks it at each call ([PFL-238](../dev-docs/PITFALLS.md#rust-authorization-core)). For each of the three classes, a limit changed on the class builds no Rust object and stops the calls of one that exists, a limit that is only equal as a float does the same, and a copy raises `TypeError`.
- The extension holds no compiled class that the rehearsal does not name. It names `Workers`, the compiled worker table, and does not run it: no installed module uses it.
- Without the extension, `Authority`, `Conversations` and `Declassifier` each start on the Python engine, and none starts on Rust.
- None of the three starts on Rust when one installed file is from another build. The script builds `authorization.py`, `_rust_authority.py` and the extension as another commit, one at a time, installs each with the rest of this build, and checks that only that file differs.
- Going back to a pair, and then to Python alone, works as [below](#go-back-to-an-earlier-build).
- The [M3 and M7 outcomes](../dev-docs/rust-m9-compatibility.md#the-m3-and-m7-outcomes) hold on the installed pair. The provider reads are `1,0,1,1`, beside `1,1,1,1` for the control that keeps the old permissions. The broken client gets nothing after a cancellation. The commissioned runs read, release and publish `(0,0,0) (1,0,0) (1,1,0) (1,1,1)`. These are 12 cases of the [replay suite](../tests/rust_replay_suite.py) and the [cutover rehearsal](../tests/cutover_rehearsal.py).
- A host [switches between two installed pairs](../dev-docs/rust-m10-cutover.md#switch-between-two-installed-builds), in both directions, with a stop of its process between them. The second pair is built from the same source with another commit in its three files.
- The whole [client suite](../tests/rust_client_suite.py) passes for both clients against the packaged service. It includes the M7 outcomes, and a restart after which the old handle is denied without a lookup and a fresh approval works. The environment of the clients has the SDK and no engine, so no Python there could decide.
- No client starts when the service, the SDK or `client.mjs` is missing, and none when it speaks another version of the protocol than the service.
- At the end the package still equals the second build, so no step of the rehearsal changed it.

The tests run from the folder `suite`, outside the checkout. It holds the tests, `src/workers.py`, the SQLite modules that one test file imports and the examples. They come from the same commit and are not in the package. It holds no engine, SDK or service, and its `client.mjs` is the packaged one.

It ends with the versions it used and a SHA-256 hash of each file of the package and each file in the wheels. `SHA256SUMS` in your directory keeps the hashes. Compare them only for the same commit, directory, Rust version and platform: Rust still derives part of the extension's bytes from the build path. The hash is also the only way to tell which commit a service or a client is from.

The script builds from `git archive`, which writes the commit into `src/authorization.py`, `src/_rust_authority.py` and the extension. Those three files hold every rule, limit and compiled class of the Rust engine. Every Rust class loads through `_rust_authority.py`, which compares the three and raises `ImportError` when one differs. An install from a checkout has no commit to compare, so reinstall the extension after each change there. [PFL-198](../dev-docs/PITFALLS.md#reproducibility-and-release) lists what the comparison does not cover.

Run on 2026-12-25 from a clean clone, with macOS 26.6.2 on arm64, CPython 3.12.3, pip 24.0, Rust 1.97.0, setuptools 84.2.1, maturin 1.16.0 and Node 26.7.0: every check passed, with a network and again without one. [PR #238](https://github.com/tyree88/ephemeral-agents/pull/238) records an earlier run, when the package held the first two wheels only. The `rust-decisions` job in CI runs the script on Linux for each pull request.

The first two wheels hold `authorization.py` and `_rust_authority.py` in one and the extension in the other. A host with these two alone has the authority with its protected tool, the mediator and the disclosure gate, each on either engine. [Worker processes](../src/workers.py), the SQLite store and the examples are in no file of the package. The extension fits one Python version and platform, and pip refuses another. The service fits one platform.

**The service and the clients compare the protocol version and not the build.** The version has been 1 since the first service. A service of another commit with the same version therefore starts, and nobody is told. The client decides nothing, so every decision follows the rules of the service that runs, also when they are older. Tried on 2026-12-25:

| Pair | Client suite |
| --- | --- |
| Today's clients, services of `4a849ee` and `aba634e` | 60 of 60 passed, so nothing showed the difference |
| Today's clients, service of `fb9e9f7`, from before tasks | 57 of 60 passed. The service refused every command of a task, so the other three got no grant. |
| Clients of `fb9e9f7` and `218cb4c` with their own test programs, today's service | Only cases failed that need something that these clients or test programs lack. The host denied a task's grant that was sent without its task. |
| Today's clients, a service changed to version 2 | It refused a supervisor that offers version 1. Under one that offers 2, neither client started. |

Check the [hashes](#install-and-verify-a-build) before you start a service. The script repeats none of these four pairs.

### Install and verify a build

Install the two wheels of the host into a new environment. It needs no package index.

```sh
cd /tmp/ephemeral-packages/package
python3.12 -m venv NEW_ENV
NEW_ENV/bin/python -m pip install --no-index ephemeral_agents-*.whl ephemeral_authorization_python-*.whl
```

```text
Processing ./ephemeral_agents-0.1.0-py3-none-any.whl
Processing ./ephemeral_authorization_python-0.1.0-cp312-cp312-macosx_11_0_arm64.whl
Installing collected packages: ephemeral-authorization-python, ephemeral-agents
Successfully installed ephemeral-agents-0.1.0 ephemeral-authorization-python-0.1.0
```

Give a Python worker of the service an environment of its own, with the SDK and no engine. A JavaScript worker imports `client.mjs` from where you put it. The service is one program that the supervisor starts, and it needs no install.

```sh
python3.12 -m venv WORKER_ENV
WORKER_ENV/bin/python -m pip install --no-index ephemeral_agents_local-*.whl
```

Check the package against the hashes of their build, for example after you copy the directory to another machine. The command prints one line for each file of the package and for each file in the wheels, and exits 0 when all match.

```sh
(cd /tmp/ephemeral-packages && shasum -a 256 -c SHA256SUMS)
```

```text
files/_ephemeral_authorization/__init__.py: OK
files/_ephemeral_authorization/_ephemeral_authorization.cpython-312-darwin.so: OK
files/_rust_authority.py: OK
files/authorization.py: OK
...
package/LICENSE: OK
package/NOTICE: OK
package/client.mjs: OK
package/ephemeral-service: OK
package/ephemeral_agents-0.1.0-py3-none-any.whl: OK
package/ephemeral_agents_local-0.1.0-py3-none-any.whl: OK
package/ephemeral_authorization_python-0.1.0-cp312-cp312-macosx_11_0_arm64.whl: OK
```

Ask the environment which build it holds. The import works only when its three files are from one build, and then the command prints that commit.

```sh
NEW_ENV/bin/python -I -c "import _rust_authority; print(_rust_authority.BUILD)"
```

```text
cb66c46c3ef5f9cf264d5eed3d3c0729c00bcb23
```

Then rehearse what is installed. Every build has the same two version numbers, so the commit and the rehearsal are what tell one build from another.

```sh
NEW_ENV/bin/python -I /tmp/ephemeral-packages/source/rust/rehearse.py
```

```text
.......
----------------------------------------------------------------------
Ran 7 tests in 0.298s

OK
```

### Installation and execution beside M4

Measured on 2026-12-25 on an Apple M5 with 10 cores, macOS 26.6.2, CPython 3.12.3 and rustc 1.97.0, while other builds ran on the machine. **This is no verdict on the M4 budget**, which needs five pairs at 1, 10 and 100 workers. M4 timed a host that decided in Python beside Rust.

| Install into a new environment, three times | [M4](../dev-docs/rust-m4-decision.md#installation-and-operational-cost) | This package |
| --- | ---: | ---: |
| Build and install the extension from source, warm caches | 7.49 s and 7.99 s | 9.84, 9.49 and 9.51 s |
| Bytes that the extension adds | 505,756 and 505,752 | 1,724,317 |
| Install the two built wheels of a host, no build | Not measured | 0.29, 0.33 and 0.32 s |
| Bytes that the two wheels add | Not measured | 2,098,038 |

The load average was 6.9, 8.9 and 9.8 before the three rounds. The service has 804,960 bytes and `client.mjs` 5,072.

```sh
cd /tmp/ephemeral-packages/source
CARGO_TARGET_DIR=NEW_TARGET python3 -B rust/bench/install.py NEW_DIRECTORY                   # From source
CARGO_TARGET_DIR=NEW_TARGET python3 -B rust/bench/install.py NEW_DIRECTORY \
  "$PWD"/../package/ephemeral_agents-*.whl "$PWD"/../package/ephemeral_authorization_python-*.whl  # Built wheels
```

The M4 trials then ran on the installed wheels, two pairs at one worker, at a load average of 5.2 to 5.5. For this `source/rust/bench` was copied to `rust/bench` in a copy of `suite`, which holds no engine. Every trial passed the benchmark's own checks: 6,500 reads with 6,000 delivered in the mixed run, 10,000 reads with none delivered in the cancellation run.

| Rust divided by Python, one worker | M4 budget | M4, archived and later run | Pair 1 | Pair 2 |
| --- | ---: | ---: | ---: | ---: |
| Read p95 | ≤ 1.10 | 1.1357 and 0.9571 | 0.81 | 0.62 |
| Cancel p99, cancellation run | ≤ 1.10 | 0.9628 and 1.0821 | **9.43** | **9.86** |
| Attempts/s, mixed run | ≥ 0.90 | 0.9631 and 0.9870 | 0.88 | 0.89 |
| Peak memory, mixed run | ≤ 1.20 | 1.0230 and 1.0084 | **1.98** | **1.97** |

**The slow cancellation of this run is repaired, and packaging was not the cause.** From commit `812a051` every ending looked through all approvals for grants below it, so its time grew with the approvals that the host holds. Now only the end of an allowance does. In three pairs after the repair, the median was 7.5 µs beside 7.7–8.1 µs on Python ([PFL-263](../dev-docs/PITFALLS.md#rust-authorization-core)). The memory is [known](../dev-docs/rust-m10-cutover.md) and part of [#142](https://github.com/tyree88/ephemeral-agents/issues/142).

M4 measured no service. A read through the packaged service took 71 µs at the median and 94 µs at p95 from the Python client, and 72 and 153 µs from the JavaScript one. That is one run of 3,000 reads for each client, with the time to steer the client's process in it.

### Go back to an earlier build

Both packages keep version `0.1.0` until the next release. A plain `pip install` of another pair therefore exits 0 and changes nothing. For each wheel it prints that the package `is already installed with the same version as the provided wheel`. Use a new environment, or name both old wheels with `--force-reinstall`:

```sh
python -m pip install --no-index --force-reinstall OLD/package/ephemeral_agents-*.whl OLD/package/ephemeral_authorization_python-*.whl
```

It uninstalls both packages and ends with `Successfully installed ephemeral-agents-0.1.0 ephemeral-authorization-python-0.1.0`. Ask [which build is installed](#install-and-verify-a-build) again: it prints the commit of the old pair.

To go back to the Python engine, leave out `engine` or pass `engine="python"`. To remove the Rust engine, uninstall it. `engine="rust"` then raises `ModuleNotFoundError`:

```sh
python -m pip uninstall -y ephemeral-authorization-python
```

Restart the host after either step. A host that already runs Rust keeps the build it loaded. A host that has not selected Rust yet keeps the `authorization.py` it loaded and finds the other files of the new pair, so `engine="rust"` raises the `ImportError` for another build until the restart. A restart forgets every approval, so approve again.

## Approvals in the Rust host

The [host crate](host/src/lib.rs) keeps live approvals in memory for one host generation ([#126](https://github.com/tyree88/ephemeral-agents/issues/126)). With `engine="rust"`, `Authority.approve` keeps its interface and Rust does the following:

- checks the request fields, the owner's permission and that the recipient is the worker
- pins the registered capability by digest, and refuses a version whose meaning changed
- issues the handle, the public reference and the deadline from one clock reading
- returns the first receipt for an identical retry, without a clock reading, and refuses a changed one

Rust also refuses an approval on a restricted or suspended resource, one that does not fit a [read pool](#reads-in-the-rust-host), one whose owner must use a narrower operation, and a preapproved one that would step around a failure waiting for review.

The record is written before the approval is stored. If the log refuses it, there is no approval and nothing to withdraw, and a retry is a new decision with its own handle and deadline. An approval that Rust refuses writes no record.

A receipt is kept for the life of the host, so a retry of a finished approval can never issue a second one. Memory grows with the number of approvals, as in the Python engine.

```sh
cargo test --manifest-path rust/host/Cargo.toml --locked
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k RustHostTests -v
```

## Tasks in the Rust host

With `engine="rust"`, start a local task with `task = authority.task(owner)`. It grants nothing.
Pass `task=task` to `approve_read` or `approve` on that authority. Omitting it leaves the grant independent.
`authority.end_task(owner, task)` permanently stops new uses and withholds pending reads.
It waits for admitted commits as closing a grant does. An uncertain write may still land.
The task stops before `end_task` waits for the host, so a host that is busy, has no clock or cannot decide keeps no grant, message or evidence of it usable. `end_task` still raises when the host fails. The ending is then not confirmed: retry it. The retry records a cancellation for each grant that is still open. A grant whose deadline has passed is recorded as `expired`, and one that its worker surrendered stays `surrendered`. Until then the stored state of an open grant still says `active`. The worker's `status` answers `{"active": false}` as soon as the host can decide again. While the clock is out or the host cannot decide, it answers `Access denied`. A host whose decision was cut short by a panic never confirms.
A call to `end_task` from the host's own log or clock is refused and stops nothing.
What was decided before the ending still arrives: a read, message or answer whose last record is being written. An approval or a conversation `permit` in progress at that moment can still return its handle. The handle gives no access: every use of it is denied, and the ending cancels the approved grant.
Pass `task=task` to the Rust mediator’s `permit` to stop new messages and drop queued messages when the task ends.
Pass `task=task` to the Rust disclosure gate’s `record` to withhold pending answers and prevent new disclosures or recall from that evidence after ending.
One running worker can hold separately approved grants in several tasks. Ending one task leaves its grants in the others usable on the same channel.
This separates authority only. A result that was already delivered stays with the worker, and nothing isolates what its process remembers.
A task made with `Task::named` has a reference that a worker in another process states with each read. The host denies a read as `wrong_task` when the stated reference is not that of the grant's task, and also when a grant outside every task is used with one. The reference grants nothing.
Only the [service](#the-rust-host-as-a-process) uses such references. Tasks made in Python have none.
Run `python3 -B -m examples.task.demo` from the repository root after installing the extension.

**A task under a parent.** `authority.task(owner, parent=task)` starts a child task ([#255](https://github.com/tyree88/ephemeral-agents/issues/255)). A child can be the parent of another. Ending a task ends every task below it in the same step: their grants, messages, pending answers and findings stop as above, and one wait covers the writes of all of them. Ending a child leaves its parent and its siblings alone.

- **Who can make one.** Only the trusted host, for the owner of a parent that is still live. Another owner's parent, and one that ended or has an ended task above it, raise `PermissionError("Task denied")`. A worker has no message that makes a task. The parent is fixed when the task starts.
- **A child gets nothing from its parent, and no limit either.** Each grant of a child needs its owner's approval, as any grant does. That approval is not compared with the grants of the parent, so the owner can approve for a child what the parent never had. A worker passes on a part of its authority only under [an allowance](#delegation-in-the-rust-host).
- **Every child ends with its parent.** Use a separate task for work that must outlive it.
- **What an ending cannot undo.** Data that was delivered and effects that landed stay. `end_task` on the parent raises `Unconfirmed` until the store has said what became of an uncertain write of a task below it, also when that task ended first. A store that has no `revoke` cannot be asked. Its uncertain write is recorded as `failed`, or as `outcome_unknown` when the effect has a name, and the ending does not raise.
- **Limits.** Tasks live in the memory of one host process and are lost with it. All tasks of a tree have one owner, so another owner's specialist cannot join. A grant from a preapproval or from an accepted case belongs to no task. Starting a task, and ending one that has no grants, writes no record. The records of messages and disclosures name no task. The Python engine has no tasks, and the [service](#the-rust-host-as-a-process) and its clients have no parent field.

## Delegation in the Rust host

An owner can let one worker ask for grants for others ([#262](https://github.com/tyree88/ephemeral-agents/issues/262)). The [host](host/src/delegation.rs) treats the allowance as an approval that permits no use, and sends every grant under it through its own approval.

```python
task = authority.task("ann")
allowance = authority.allow_delegation(
    "ann", delegator="lead", recipients={"stock", "audit"}, grants=3, task=task, resource="order-1",
    action="metadata.read", capability=ORDER.reference, duration=60, reads=4, request_key="review")
# The worker `lead` sends this through its own channel and gets {"reference": ...}.
tool.delegate(channel, {"handle": allowance, "worker": "stock", "resource": "order-1", "action": "metadata.read",
                        "capability": ORDER.reference, "duration": 30, "reads": 2, "request_key": "stock-1"})
authority.delegated("ann")  # The host finds the handle for `stock` here.
```

- **The owner allows only what it could approve.** It needs a permission for every recipient. The delegator needs none and gets no access: every use of the allowance is denied as `delegation_only`. The owner, the delegator and the recipients must be different. A definition, a read limit, a task and at least one grant are required.
- **A request can only be narrower.** The recipient must be listed. The action, resource and definition must be those of the allowance. An `adapter` may be left out or must be the one the allowance is bound to. The grant may not end later than the allowance. The task and the name of the effect come from the allowance, and a message that states either is refused. Permissions, restrictions, definitions, adapters and a mandatory review are checked again for each grant.
- **A failure to review stops new grants of the branch.** When policy demands a review for the resource and a grant under the allowance failed, no new grant is issued under it, whatever worker the request names, until the owner has reviewed that grant. A grant that was already issued to another worker stays usable. While the review is outstanding, a repeat of a request that was already answered is refused too. With the policy `retry` nothing is refused. As for any grant, the owner can review only while the failed grant is open. After that, the worker whose grant failed gets a new grant on the resource only from the owner's own approval, and the other recipients need that or a new allowance. Another allowance of the same owner is not stopped for other workers. A repeated effect is stopped apart from this: every grant under the allowance has the name of its effect, so an unknown outcome permits no second write.
- **Siblings share one limit.** Open grants hold their whole read limit and ended ones what they spent. A new grant must fit what is left, and `grants` counts every grant ever issued. Both are checked in the decision that issues the grant, so two requests at once cannot exceed them. An open allowance holds its reads in the owner and organization pools, and the grants under it are not counted a second time.
- **The delegator gets a public reference only.** It never gets the handle of the grant, and cannot use, ask about or end the grant. It hears `Access denied` for every refusal. The record of its call names the reason. The same key with the same request gets the same reference, and a changed request is refused.
- **Ending the allowance ends every grant under it.** `close` by the owner, a surrender by the delegator, the ending of its task and its expiry all do. The branch stops first and the ending waits for running commits afterwards, so no grant under it starts or releases anything meanwhile and no request is granted. `close` raises `Unconfirmed` until the store has said what became of an uncertain write under it. Each open grant gets one record, `cancelled` or `expired`. `close` with the handle of one grant ends that grant alone.
- **An ending that a failed clock refused leaves the branch stopped**, as `end_task` does. The stored states still say `active` until the owner ends the allowance again, and each use, `status` and `resume` already answers that it is over. Unlike `end_task`, the stop needs the host's lock to find the allowance, so it waits for a decision that is being recorded.
- **A suspension does not end the allowance.** It suspends the allowance and the grants on its resource, and the owner resumes each.
- **Records.** `allow` is the owner's approval of the allowance, `delegate` is the delegator's request, and `approve` is the grant with the delegator as `requester`. Each record of a grant names the reference of its allowance as `upstream`. The `allow` record does not list the recipients or the number of grants.
- **Limits.** The longest chain is an allowance, [one under it](#a-second-allowance-under-the-first) and a grant. The allowance lives in the memory of one host process for at most 300 seconds. The delegator's keys for `request` and `delegate` are one set per owner, so a key used for one is refused for the other. Messages and recorded evidence follow the task and not the allowance: end the task to stop them. What was delivered is not recalled. The Python engine denies `delegate`, and the [service](#the-rust-host-as-a-process) has no such call.

### A second allowance under the first

A recipient cannot delegate further unless the owner approves an allowance for it as well. `under` puts that one below the first:

```python
lower = authority.allow_delegation(
    "ann", under=allowance, delegator="stock", recipients={"audit"}, grants=1, task=task, resource="order-1",
    action="metadata.read", capability=ORDER.reference, duration=30, reads=2, request_key="review-stock")
# The worker `stock` names this handle in its own `tool.delegate`.
```

- **Only the owner makes one, and a chain has at most two.** No message of a worker creates an allowance. An allowance that is under another cannot have one under it. What is above was approved earlier, so no cycle can be built.
- **It must fit in the upper one.** The owner, task, action, resource, definition and name of the effect are the same, and it takes the route of the upper one. Its delegator and all its recipients are recipients of the upper one. The upper delegator is never its own recipient, so it cannot get access further down either. It ends no later, and its `grants` is no larger. A call that does not fit raises `PermissionError`. One that is malformed, for example with its delegator among its recipients, raises `ValueError`.
- **Its reads are held in the upper one.** It takes its whole read limit there, and the grants below it draw on that. When it ends, the upper one gets back only what nobody below it spent. The pools still count the first allowance once.
- **Its grants count at both levels.** It is one of the `grants` of the upper one, and so is every grant below it, ended ones too. So the number that the owner gave the first allowance bounds the whole chain. Nothing is set aside: the grants that `lead` asks for can leave `stock` fewer than its own number.
- **Ending a link ends what is below it and nothing beside it.** The end of the first allowance stops the second and every grant before it waits. The end of the second stops its grants and leaves the other grants of the first usable. Each open link gets one record. An uncertain write at any level below is waited for and reported.
- **A failure to review stops new grants of the whole chain**, at both levels and for every worker, until the owner has reviewed it. Grants already issued stay usable. The owner may add another allowance under the first meanwhile, and it issues nothing before the review. If the failed grant ends unreviewed, the chain issues nothing more, also when only the second allowance ended.
- **The first allowance must be active.** After a suspension the owner resumes each link alone. While the first allowance is suspended, no new grant is issued at either level.
- **The chain can be read back.** Each record names the reference directly above it as `upstream`. `delegated` does too, and it lists the second allowance, because the host gives `stock` its handle. Neither delegator can use, ask about or end a link below its own.

[Delegation cases](../tests/rust_delegation_cases.py) run both levels with worker processes and a separate SQLite provider process.

## Policy in the Rust host

The host crate refuses a policy outside the rules of the Python setters ([#130](https://github.com/tyree88/ephemeral-agents/issues/130)). The Python binding and the [service](#the-rust-host-as-a-process) call the same functions, so both refuse by one rule. Each function checks its whole value first: one entry outside the rule refuses the others with it, and the host keeps the policy it had.

| Function | Python setter | Refused with `Malformed` |
| --- | --- | --- |
| `Host::govern` | `stewards` | A steward with an empty actor, with a level other than `owner` and `organization`, or with a resource outside the identifier form |
| `Host::project` | `projection` | A field other than `region` and `status` |
| `Host::define` | `capabilities` | Fields other than `region` and `status`, out of order or repeated, or none. A reference outside `name@version`. A digest that is not the digest of the definition |
| `Host::require_review` | `recovery` | A resource that no permission names |
| `Host::require_narrower` | `narrower` | A resource that no permission names |
| `Host::disclose` | `discoverable` | A worker or a resource outside the identifier form, or a reference outside `name@version` |
| `Host::adapt` | `adapters` | An adapter outside `id@sha256:<64 hex digits>`, or a digest outside `sha256:<64 hex digits>` |

Through the binding, `Malformed` is `ValueError("Invalid request")`. Behind the Python API the setter still runs first and raises its own `ValueError`, such as `Invalid steward policy`.

**The digest of a definition.** An owner approves a pinned assignment by the digest of its definition, and an adapter is approved for a digest. So `Host::define` takes no digest on trust. It computes the digest from the reference and the fields, by the rule of `Capability.digest` in [`authorization.py`](../src/authorization.py): SHA-256 of the JSON `{"fields":["region"],"name":"region","version":1}`, with the keys in that order and no spaces, written as `sha256:` and 64 hexadecimal digits. A definition that comes with any other text is refused with `Malformed`, so the digest that an owner approved cannot stand for other fields, another name or another version. With its own digest, a changed definition of a registered version is refused with `Redefined`, as before.

The locked offline dependencies have no SHA-256, so the host crate has [its own](host/src/sha256.rs), 64 lines, and no new dependency. It is for this public digest only and is not constant-time. The [host tests](host/src/tests.rs) hold digests from `hashlib` and from `Capability.digest`. The [binding suite](../tests/rust_binding_suite.py) gives the compiled host 4,000 generated definitions, with every length of a name: the host takes the text of `Capability.digest` for each, and refuses that text with one digit changed.

What the host still accepts, as the Python setters do:

- **A steward's actor is any text that is not empty.** It need not have the identifier form.
- **A steward's resource and a discovery entry's resource need the form only.** No permission has to name them. A reviewed or narrower resource must be one that a permission names.
- **A discovery entry may name a version that is not registered.** Discovery then lists nothing for it.
- **Permission triples of any text,** also empty text.
- **An adapter approved for a digest that no definition has.** `Host::adapt` checks the form of the digest only. A pinned read needs an approval for the digest of its own definition, so such an approval allows nothing.

What only Python checks:

- **The type of a value.** The binding converts its arguments before the host sees them. A value of the wrong type raises `TypeError` there, where the setter raises `ValueError`. The binding also converts a subclass of `str` or of `tuple`, which the setter refuses. Rust stores the text itself, so such an object decides nothing.
- **The mode of a recovery or narrowing rule, and an adapter without a digest.** The facade gives Rust only the resources under `review` and `require`, and one pair for each digest.

What only Rust checks:

- **That a definition's reference is its own.** The `capabilities` setter takes a subclass of `Capability`. A subclass that gives the digest of another definition is refused on both engines: the setter computes the digest from the name, the version and the fields and raises `ValueError("Invalid capability")` before Rust is asked. A subclass that gives a false `reference` is different. The Python engine takes it under a version that is not registered yet. Behind the Rust engine `Host::define` computes the digest from the reference and the fields and refuses it with `ValueError("Invalid request")`, and the facade keeps the definitions it had.

## Assignment state in the Rust host

The same host keeps the state of each assignment, the restrictions in force and the stewards who may impose them ([#127](https://github.com/tyree88/ephemeral-agents/issues/127)). It decides these changes itself, from its own state:

- The owner cancels, completes or resumes. The assigned worker surrenders or asks for status. A steward restricts, suspends or lifts.
- The first ending stays. Time ends an open assignment before any other act can, and a clock that steps back revives nothing.
- A restricted or suspended resource refuses new approvals, retries and resumption. Lifting revives nothing. Only a suspended assignment resumes, and none whose task has stopped, even if the ending is not confirmed yet.
- A new host knows no earlier handle.

There is one copy of this state. A use that finds the deadline makes the expiry final in the same call, whatever the phase and although the call is denied (PFL-183).

## Reads in the Rust host

The host runs the whole protected read ([`Gate::read`](host/src/gate.rs)). It asks which worker the channel proves and which adapter is configured, decides, calls the provider, asks both again, decides again and releases only the approved fields. The approved fields are those of the pinned definition, or the one field chosen for unpinned approvals. A result that lacks one of them releases nothing.

Each decision checks the following from what the host holds, in this order. Each step gives one restricted reason.

1. The [decision contract](#decision-contract): identity, state, time and scope. The asked operation must be the approved one, so a write approval never reads and a read approval never writes.
2. No ending that covers this grant waits for a running commit ([#294](https://github.com/tyree88/ephemeral-agents/issues/294)). Such a grant is refused with `authority_unavailable` until that ending is over.
3. No suspension since this request's invoke, even if the owner has resumed since. The request ID pairs the two phases.
4. A pinned definition is still registered, and the named adapter is the one bound at approval and still approved for it.
5. Policy does not require the narrower operation for this owner's settled commission.
6. No earlier write of this assignment has an unknown outcome. The host asks its store again each time. For a write with a [named effect](#named-effects), no grant has landed that effect on this resource or may still land it.
7. At invoke, no provider failure waits for a mandatory review.
8. At invoke, a read is left. It is charged before the provider call. A failed read, a withheld read and an allowed invoke whose record the log refuses all spend it.

**Writes.** [`Gate::write`](host/src/gate.rs) decides a write in the same order, and a write spends from the same limit. The store stages the value, the host decides again, and only then the store commits. A denied second decision aborts the staged value. An ending waits for a write that was already allowed to commit, for two seconds at most behind the Python API, and asks a store that can refuse it. While it waits, each grant that it covers starts nothing new: a launch, an invoke, a release, a commit and a publication are refused with reason `authority_unavailable`. Only a bind goes on, because it reads nothing and its refusal would end the run. An ending that is then refused, for example because the clock fails, leaves the grant usable again. A grant that is approved during the wait of a restriction or suspension can start a write, and the ending waits for that write too (PFL-254). The worker gets its receipt only when the commit returns to an assignment that is still active before its deadline. Any other commit gets `Access denied` and is kept for review (PFL-152).

<a id="named-effects"></a>
**Named effects.** An owner can name the one external effect that a write may cause, for example `approve(..., action="metadata.write", effect="refund-1")` ([#257](https://github.com/tyree88/ephemeral-agents/issues/257)). The name is an identifier like a resource alias, it belongs to the resource, and it is part of the approved request. The host allows one attempt at a time for it, whichever grant, task, owner, worker or adapter asks:

- The attempt starts with the allowed commit check. Two writes can both be staged; only one passes that check.
- While its outcome is unknown, every write for it is denied as `outcome_unknown`. The host asks the store again when nothing waits for the commit any more.
- Once it landed, every write for it is denied as `effect_committed`.
- Only a store that answers `revoked`, or a commit check that could not be recorded, frees the name. A review, a new grant or the end of a task does not.

A lost reply is recorded as `commit` / `outcome_unknown`, not as `failed`, and policy can still require a review. A landed effect is recorded once as `commit` / `committed`, also after its task ended. That record reopens nothing.

Limits: the names live in memory, for the life of one host. A write without a name can be repeated by another grant, as before. A store that cannot be asked keeps the name blocked until the host ends. Any holder of a grant for the same effect can cause the question to the store. The Python engine has no named effects and refuses the argument with `TypeError`. The service approves reads only, so it has none either.

**Launch and bind.** `authorize` with the phase `launch` or `bind` checks step 1 only and charges nothing. Any other phase name raises `ValueError("Invalid metadata phase")` before a decision.

**Discovery.** `discover` lists the registered definitions that policy lets this worker discover for a resource. It grants nothing. A list that is not empty needs its record. A caller that no channel proves is refused, and Rust records it as `discover` / `unverified`.

**A worker's own requests.** For `tool.status`, `tool.surrender` and `tool.discover` the host reads the worker's message, asks the verifier and decides ([`Gate::caller`](host/src/gate.rs), and `worker_status`, `worker_surrender` and `worker_discover` in the [binding](python/src/lib.rs)). A message with other keys, or with a value that is not text, is recorded as `malformed_request` before any proof. A verifier that fails is recorded as `verifier_unavailable`. The worker gets `Access denied` for each of these, and also when the host cannot decide. Rust holds the list of endings a worker may be told (`disclosed`). A status reply names how the assignment ended only for an ending on that list ([`Host::told`](host/src/lib.rs)).

**Pools.** A pool caps the reads that one owner, or the whole organization, may hold. An approval reserves its whole limit, and only its unspent reads come back when it ends. A new approval first makes every due expiry final, so a clock that steps back cannot free the same reads twice. The host refuses a pool while an open assignment has no read limit, because it could not count it. That includes one past its deadline whose expiry no call has found yet, as in the Python engine.

**Failures.** A failure is kept only for an invoke that Rust allowed. Its owner's review clears it and returns no read, deadline or access.

## Worker binding in the Rust host

[`Workers`](host/src/workers.rs) decides which worker a channel proves. It is separate from the engine: the trusted host passes it when it starts.

```python
host = workers.Host(launch, bindings=_ephemeral_authorization.Workers())
```

An alias names one live instance and is never used again, not even after its worker is gone. A channel that proves no worker, or more than one, names nobody. A worker that is unbound during a read finishes without its result.

With `bindings`, `workers.Host.verify` asks the compiled table first, so the table also decides that a missing channel proves nobody. The table keeps the `instance_id` object that a worker was bound with and compares the current one to it with Python `==`. Until `7cf3af9` it compared the text of the two IDs, so a replaced instance whose ID printed the same still proved its alias ([PFL-220](../dev-docs/PITFALLS.md#rust-authorization-core)). No worker class of this repository has such an ID: `DockerWorker` uses the container ID, a string, and the local workers use the process ID, an integer.

`workers.Host` still decides in Python that an identity which no trusted mapping names is never verified. It unbinds that alias in the compiled table when the worker starts. Without `bindings`, the Python `workers.Host` makes every one of these decisions under either engine.

## Records in the Rust host

The host writes a restricted [record](host/src/audit.rs) of each decision in the same call that makes it ([#128](https://github.com/tyree88/ephemeral-agents/issues/128)). An approval or a closure that it refuses writes none, as in Python. A record has the fields of a Python event: the time, the request ID, the public reference, the requested and approved aliases, the reason, the pinned definition, the adapter and the requester. The record of a pinned approval names the bound adapter, and each decision names the adapter that asked. A grant in a task adds `task`, a random label that is not the task's reference and gives no access. When that task has a parent, the record adds `parents`, the labels of the tasks above it with the outermost first. A `cancelled` record names the grant's own task and its parents, not which of them the owner ended. The [service](#the-rust-host-as-a-process) always sends `task`, null without one. A write with a [named effect](#named-effects) adds `effect`. The host itself never puts a handle, a request key, message text, a resource name that policy does not know, or an error from the log into a record. The name of the calling worker and the name of the adapter come from trusted host callbacks and are written as given ([F9](#review-findings-and-this-branch)). One clock reading decides and dates a change. A denial without a usable reading has no time.

- **What grants access waits for its record.** If the log refuses it, there is no approval, read, release, resumption, lift or review. A settled commission stays settled, because it only narrows, but the caller is told that the record failed.
- **What ends access never waits.** The change is applied first, for every assignment it covers. A refused record is owed and written before any later one. Until then `close`, `restrict` and `suspend` raise `Unconfirmed`. Repeating the call writes it. A surrender, a kept failure and an expiry that another call finds do not raise: they answer as usual while their record is owed.
- **An interrupt** while the log writes counts as a refusal, and then reaches the caller. If the log had already stored the record, an approval can have a record but no assignment, and an ending can be recorded twice.

With `engine="rust"` the log is `authority.events`. The facade appends each record to it. Replace it with any object whose `append` raises to refuse a record. When `append` raises an ordinary error, the facade writes one line to the `authorization` logger with the phase, the reason and the request ID, and never the error's text. The bare compiled host takes a callable as its log and gives no such signal.

The log and what is owed live in memory, so a restart loses both, with every handle.

## Retirement in the Rust host

A host that hands over to another authority retires this one first ([#142](https://github.com/tyree88/ephemeral-agents/issues/142)). [`retire`](host/src/retire.rs) reads the clock once, ends every open assignment and removes every permission, so nothing is approved, read, released or committed here again. Its records are `retire`, then `revoked` or `expired` for each assignment, and they are owed like those of any ending.

It returns `Ok` only when no admitted call is in flight, every store call that the host allowed has reported, no store that was asked still owes an answer about a write, and no record is owed. `InFlight` means that an admitted call has not returned, `MayLand` that an allowed commit has not reported or its store has not answered, and `Unconfirmed` that a record is owed. A commit that an earlier ending stopped waiting for still counts until its store call returns or fails, also on a store that cannot be asked. Each call asks the store of an unknown write again. The caller names the calls that will never return, and each is kept as a failure. An allowed commit is never given up, because only its store knows whether it landed. `retire` does not wait, so the caller repeats it.

One case is outside what the host can see: a commit whose call failed on a store that cannot be asked is kept as `failed`, or as `commit` / `outcome_unknown` for a named effect, nothing waits for it, and that store may still apply it. The [cutover page](../dev-docs/rust-m10-cutover.md#when-retirement-is-uncertain) has the manual step: the store finishes or refuses that write before another host starts.

`Authority(..., engine="rust").retire()` and `.unsettled()` pass through to the host, and the Python authority has the same two calls. The [shared cases](../tests/test_authorization.py) run them on both engines and compare answers, states and records: both refuse a `retire` from their own log or clock with `ConnectionError("The host cannot decide")`, and both check `abandon` before anything ends, and refuse one ID as bare text and an ID that is no text, such as a lone surrogate. A repeated `retire` reads the clock once on Rust and not on Python, which changes no answer. The [cutover page](../dev-docs/rust-m10-cutover.md) has the procedure, the recovery steps and the recorded rehearsal in both directions.

While a limit is not Rust's own, `retire` and `unsettled()` raise `ValueError("This authority has no Rust engine")` like every other call and end nothing ([PFL-238](../dev-docs/PITFALLS.md#rust-authorization-core)). A store's answer about a write that arrives then is not taken, and its question ends, so the next `retire` asks the store again.

A retired host also issues nothing under a preapproval and lets no offer be taken, made or withdrawn. Every [commissioned run](#specialists-in-the-rust-host) is in this one host, so one `retire` ends them all: a run that was not started is refused at launch, and a finding that waited is not published. `retire` knows nothing of the [mediator](#messages-between-agents-in-the-rust-host) or the [disclosure gate](#disclosure-in-the-rust-host), which are their own objects and stay live until the host closes its client registry. The next host is new: it has issued nothing under any preapproval, spent nothing of a read pool and restricted nothing. The cutover page lists [what a switch drops and what the operator takes away by hand](../dev-docs/rust-m10-cutover.md#what-the-switch-does-with-other-state).

## Requests, cases and offers in the Rust host

A worker can ask for access itself ([#131](https://github.com/tyree88/ephemeral-agents/issues/131)). The [host](host/src/requests.rs) decides each step and sends every grant through its own approval, so permissions, restrictions, read pools and a mandatory review apply as usual.

- **A preapproval issues one assignment.** Only the request key that got it gets the same handle again. Another key cannot chain deadlines or drain a pool. Withdrawal stops every later issue, and a new grant allows one more.
- **A case grants nothing.** Every ask returns a fresh reference, and asking again joins the open case. A worker holds at most 32 references. One more reads the same to the worker and names no case.
- **An offer issues one assignment.** Only an owner who could grant the case sees or answers it. Taking the offer is a new approval under current policy.
- **A worker never learns why.** A pending, declined, withdrawn, unknown or taken case gives the same reply.

A worker's request key never becomes a key of the approval, so it cannot reach an approval that its owner made.

**The worker's own call.** For `tool.request`, `tool.escalate` and `tool.take`, Rust reads the worker's message, proves the worker and decides, in one compiled call, as it does for `status`, `surrender` and `discover`. `MetadataTool` runs no Python check for them. A malformed message, a verifier that fails and a caller that no channel proves get `Access denied` and the record that the Python engine writes. A subclass of `RustAuthority` cannot replace `request`, `escalate` or `take`, because the tool would never call it. A worker's call that a log or clock makes while the host decides gets no decision, and the worker hears the same `Access denied`, not that the host is busy.

**Who may answer comes first.** An owner who cannot answer a case gets `Offer denied` whatever terms it sends, as in Python. Terms that are no whole numbers are refused only after that check.

Three differences from the Python engine remain here ([review of `5f1d62a`](https://github.com/tyree88/ephemeral-agents/pull/236#issuecomment-7996408363)). Each was run on both engines:

- **The terms of a preapproval are a tuple on Rust.** Rust refuses terms given as a list with `TypeError` and keeps the policy it had. The Python engine keeps the terms as given. Terms given as a list can therefore be edited in place there, also to `reads=None`, which its setter refuses, and the next request under them is issued. A new key added in place is refused on both engines.
- **A verifier that returns something that is not text.** On Rust the worker hears `Access denied` and the record is `verifier_unavailable`, for `tool.request`, `tool.escalate` and `tool.take`. The Python engine takes the value as the worker's name. `tool.escalate` then answers with a reference and records `pending` for that name, so the answer differs and not only a record. `tool.request` and `tool.take` deny with a record that names the value, and a value that cannot be a key, such as a list, makes `tool.request` raise `TypeError` to the host with no record. The verifier belongs to the trusted host and must return a name or nothing.
- **One error of an owner reads differently.** Terms out of range from an owner who may answer raise `ValueError("Expected 1 to 300 seconds")` or `ValueError("Expected 1 to 1000 reads")` on Python and `ValueError("Invalid request")` on Rust.

## Specialists in the Rust host

The [host](host/src/commission.rs) also decides how a commissioned specialist starts:

1. An owner answers a proposal once per request key. Whoever proposes or does the work cannot approve it. A denial is final for its key. It stands while the log is down: its record is owed, and it is written before any later record or when the owner answers again. Policy lists what an owner can approve: the role on a resource, and through `route` who proposes a run of that role and who gets its finding. A commissioned run only reads. The host refuses any other proposal.
2. The approval mints one worker alias and reserves one launch. Time runs from the approval, so a slow start spends it.
3. The started worker's private channel goes to that run. A channel serves one run ever.
4. The identity that the channel proves is bound. Until then the host refuses every read and release of that run.

A refusal in step 3 or 4 ends the assignment. Without a usable time nothing can date that ending, so the assignment stays open until its deadline, but it never binds or reads. The caller starts and stops the process and must close it after any refusal.

Only `launch` and `bind` take steps 2 and 4. The general `authorize` refuses both phases for a commissioned run, with the reason `out_of_turn`, so it cannot allow a second launch or a bind before the channel is claimed. A `launch` of an assignment that no owner commissioned is refused and recorded as `not_commissioned`.

**Who may approve comes first.** A caller who may not approve a proposal gets a `PermissionError` whatever seconds it sends, as from the Python `Commissioner`. Seconds that are no whole number, a `bool` included, are refused with `ValueError("Invalid request")` only after that check. The requester of a proposal goes into the record of its approval, so it must be a name, also when the owner says no. The recipient goes into no record. The host keeps it for the run and compares the recipient of a finding with it, and it must be a name as well.

The binding suite gives a Python authority and a bare compiled host the same random requests, cases, offers and starts. Replies, records, open cases and states must match. Rust alone records a denied proposal, a second launch, a reused channel and a start by someone other than the owner. A successful `claim` leaves no record: the `launch` before it and the `bind` after it do.

### Publishing a finding

A result released to a worker is not yet a finding ([#132](https://github.com/tyree88/ephemeral-agents/issues/132)). `publish` is a separate decision, and it completes the assignment in the same call. It decides alike for a commissioned run and for an ordinary approved read:

- The finding of a commissioned run is for the reviewer that its policy names. The finding of an ordinary read is for the recipient that its owner approved, and that is always the worker itself. A finding for anyone else needs a commission.
- The recipient, the worker that the channel proves now and the request ID must match one read that this assignment invoked and got released. The host keeps the last such read. A release that another assignment asked for is no evidence, and neither is a write or a release that the host refused.
- `addressed` asks about the recipient before the read, so a finding for anyone else spends no read.
- Rust records three refusals at publication that the Python example makes without a record: a finding for anyone else (`wrong_recipient`), a worker that exited after its finding (`wrong_worker`) and a claim that the result does not support (`unsupported_finding`). The reads, the releases and the final state are the same on both engines, and nothing is published. The `publish` record carries the request ID of the read on Rust and a random ID on Python. The seeded comparison leaves `request_id` out, so it does not see that difference. The error that the two examples raise is the same for one of the three and differs for two. A claim that the result does not support raises `UnsupportedFinding` from both: the Rust example reads the reason from the record that Rust wrote for that read, and compares no claim itself. A finding for anyone else is `PermissionError("Wrong recipient")` from the Python example and `PermissionError("Access denied")` from the Rust one. A worker that exited after its finding is `PermissionError("Worker exited")` from the Python example and its subclass `PublicationDenied` from the Rust one. Catch `PermissionError` for those two.
- Every rule of a release applies again, with the current time and policy. A suspension since the read's invoke stops the finding, even after a resumption. So does a failure that waits for a mandatory review.
- The trusted Python adapter says which one claim the result supports. A claim that differs spends the evidence, so the opposite claim cannot follow it. Neither claim is recorded.
- The record is written before anything is published. Each finding uses its evidence once, and a refusal never touches another assignment.

The [publication suite](../tests/rust_publication_suite.py) checks the ordinary read through the public call, with two worker processes and no Python decision behind it. Each change between the release and the finding stops that finding, and an independent peer still publishes.

Trace provider reads, releases and findings apart. A cancellation before the read leaves 0/0/0, during the read 1/0/0, after the release 1/1/0, and a finished run leaves 1/1/1.

```sh
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k RustRequest -k RustCommission -k RustLaunch -v
```

`Authority(engine="rust")` sends every request, case and offer to the host and adds no check of its own. [RustCommissioner](../examples/delegation/rust_review.py) runs the [delegation example](../examples/delegation/README.md) on the host. Python starts the worker processes, relays their messages and works out the supported claim. The shared delegation cases run on it with real processes and with the functions of the Python example off. The suite holds the exact names that the three Rust classes define, the exact names that their module defines and the parents of each class, so a new function in any of those places needs a reviewer ([PFL-209](../dev-docs/PITFALLS.md#rust-authorization-core)). It does not see a decision that is written inside one of the listed functions, or a name that such a function imports in its own body. Only a reviewer and a case that compares the outcome find those. It is not the default. With `EPHEMERAL_ENGINE=rust`, [`commissioner()`](../examples/delegation/review.py) returns it for the walkthrough and for the PostgreSQL delegation check. The live model walkthrough commissions in Python only, and it stops when Rust is selected.

Limits of a commissioned run in this host ([PFL-211](../dev-docs/PITFALLS.md#rust-authorization-core)):

- **No read pool.** A run has no read limit and pins no capability. A host with a read pool therefore approves no run, and a host with an open run accepts no pool.
- **Few callers commission through it.** `RustCommissioner` runs the shared delegation cases on this host in the binding suite. With `EPHEMERAL_ENGINE=rust`, the walkthrough and the PostgreSQL delegation check use it too. `test_independent_reviews` is not one of the shared cases, the live model walkthrough stops when Rust is selected, and Rust is not the default.

## Errors a developer sees

All of these are raised to trusted host code. Only `Access denied` is meant for a worker.

| Error | When |
| --- | --- |
| `ImportError` | `engine="rust"` without the extension, or with `authorization.py`, `_rust_authority.py` and the extension from more than one build. `Conversations` and `Declassifier` raise it as `Authority` does. |
| `ValueError("Unknown authorization engine")`, `ValueError("This authority has no Rust engine")`, `ValueError("This authority has only the Rust engine")` | The engine choice, above. |
| `TypeError("Rust decides <name>, so a subclass cannot replace it")` | A subclass of `RustAuthority` replaces `authorize`, `status`, `surrender`, `discover`, `request`, `escalate` or `take`, changes `QUESTION_LIMIT` or `ESCALATION_LIMIT`, or replaces `_host`, through which each call reaches Rust. Raised when the class is defined. Setting one of the two limits, `permissions` or `resources` on a Rust authority raises `AttributeError` ([PFL-226](../dev-docs/PITFALLS.md#rust-authorization-core)). |
| `ValueError("This authority has no Rust engine")` from a Rust authority | The limits and calls are no longer Rust's own. A limit changed on `Authority` itself builds no Rust authority: the Python engine would read the new value, and Rust keeps 200 characters and 32 references ([PFL-208](../dev-docs/PITFALLS.md#rust-authorization-core)). An authority that was built before the change raises the same error at each call that reaches Rust, decides and records nothing, and works again once the shipped value is back. So does a subclass that got past the refusal above: through a parent whose `__init_subclass__` does not pass the call on, or through a call assigned to the class after its statement. The limit must be the shipped whole number, so `32.0` builds no Rust authority either. The two limits read back as Rust's own numbers at all times ([PFL-238](../dev-docs/PITFALLS.md#rust-authorization-core)). The mediator and the disclosure gate raise it with their own name. |
| `TypeError("A copy would share the compiled object")` | `copy.copy`, `copy.deepcopy` or `pickle` of a Rust authority, a Rust mediator or a Rust gate. A second Python object on the same compiled one would set policy for both and read back its own. A gate of the Python engine still copies. |
| A `ValueError` of the Python API, such as `Expected 1 to 300 seconds` | The facade checks the shape of an approval and of each policy value first. |
| `ValueError("Invalid request")` | A request that Rust finds malformed, or a pool that Rust refuses: a negative limit, a limit of 2^63 or more, or a pool while an open assignment has no read limit. Also a [policy outside the rules](#policy-in-the-rust-host) that reaches the compiled host without its Python setter. |
| `ValueError("Request key already used with different inputs")`, `ValueError("Unknown capability")`, `ValueError("Capability definitions are immutable")` | An approval or a registry change. |
| `ValueError("Invalid authority time")` | An approval without a usable clock reading, or with a deadline that is not after it. |
| `PermissionError("Approval denied")`, `("Closure denied")`, `("Resumption denied")`, `("Restriction denied")`, `("Review denied")`, `("Offer denied")`, `("Decline denied")` | Policy does not allow that owner or steward act. A bad clock gives a steward or a resuming owner the same denial. |
| `PermissionError("Access denied")` | A use, a surrender, a status call, a discovery, a request, a case or a taken offer is denied, or the log refused the record of something that grants. |
| `Unconfirmed("Access ended, but its record is not written yet")`, `Unconfirmed("Access ended, but a write may still land")` | `close`, `restrict` or `suspend` ended access, but the record is owed or a store has not said what became of a write. Repeat the call. `Unconfirmed` is a `RuntimeError`. |
| `Unconfirmed("Access ended, but a call is still in flight")` | [`retire`](#retirement-in-the-rust-host) ended access, but a call that the host admitted has not returned. Repeat it, or name the call in `abandon`. `retire` also raises the two messages above. |
| `ConnectionError("The host cannot decide")` | The log or the clock called the host back, or an earlier decision was cut short. Through the protected tool the worker gets `Access denied`. |
| `ValueError("Invalid metadata phase")`, `ValueError("Invalid outcome")`, `ValueError("Unknown record name")` | A phase, a closing outcome or a record name outside the fixed lists. |
| `ValueError("Malformed provider result")` | The provider's result lacks an approved field. The failure is kept for review. |
| The provider's or the store's own error | Raised to the code that called the tool, with the failure kept. Do not relay it to the worker. |
| `OSError("Worker verification unavailable")` | The compiled `Workers` could not ask a worker for its instance or its proof. |

## The clock, locks and interrupts

**The clock.** The host reads the clock itself while it decides. A reading is usable only if it is an exact `float`, or an exact `int` no larger than 2^53 in size. Beyond that a float skips integers, so a deadline could move. A larger integer, a `bool`, text or any other type is unreadable. An approval without a usable reading raises `Invalid authority time`. A use is denied, with the reason `clock_unavailable` for an unreadable clock and `invalid_time` for NaN or infinity, and changes no state. This differs from the Python engine, which accepts any integer that a float can hold.

**No lock during provider or store I/O.** The host is locked only while it decides. The verifier, the adapter's name, the provider and the store's `prepare`, `commit` and `abort` run with the host unlocked, so a slow provider or a hung store holds up no other assignment. Behind the Python API a question to a store about a write runs on its own thread. Only the clock and the log run while the host is locked. Keep both short: every other decision waits for them.

**A log or clock that calls the host back is refused.** The host is deciding and cannot answer its own caller, so that call raises `ConnectionError("The host cannot decide")`. It neither waits for itself nor changes anything under the decision. If the log lets that error escape, its record counts as refused. The check sees only a call from the deciding thread. The Rust-side review of PR 235 hung the host with a log that waits for another thread which calls the host ([F7](#review-findings-and-this-branch)). So the log and the clock must not wait for anything that waits for the host.

**A decision that is cut short poisons the host.** After a panic inside a decision the host allows nothing: a read is denied and an ending answers that the host cannot decide. An ending that was already waiting for a write still completes. The state is in memory, so the only way on is a new host, which knows no earlier handle. A Rust test covers the denial. No Python test does.

**The interpreter lock.** A call into the host keeps Python's interpreter lock while it decides, and lets go of it only while it waits for its turn on the host, or for a commit that an ending waits for. The thread that it waits for needs the lock to finish. A thread that waited has its turn before it asks for the interpreter lock again, so an owner's ending does not queue behind every busy thread. It looks for its turn by itself every 20 ms, because on macOS a signal can make the wakeup pass one thread over (PFL-268). The registry of workers has a short lock of its own, and nothing from Python runs under it (PFL-266). Until [#142](https://github.com/tyree88/ephemeral-agents/issues/142) the binding let go for every call. A thread then took the lock again for its clock and its log while it held the host, and with many threads each waited for both ([PFL-207](../dev-docs/PITFALLS.md#rust-authorization-core)). The cost: other Python threads stand still during a long decision, as they do with the Python engine. The service has no interpreter and is not affected.

**Interrupts.** An interrupt such as Ctrl-C in Python code that the host calls is taken as a failure of that code: a refused record, an unreadable clock, a missing proof or a failed provider. The host finishes its decision first. The caller then gets the interrupt from the same call. The same review found one exception: a failure in the `adapter` callback of an assignment with no pinned capability does not stop the call ([F8](#review-findings-and-this-branch)).

## How the host is checked

```sh
cargo test --manifest-path rust/host/Cargo.toml --locked
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -v
.venv/bin/python -B -m unittest discover -s tests -p rust_replay_suite.py -v
.venv/bin/python -B -m unittest discover -s tests -p rust_race_suite.py -v
PYTHONPATH=src:.:tests .venv/bin/python -B tests/rust_coverage.py
```

The `rust-python-binding` job of [CI](../.github/workflows/offline.yml) runs the four Python lines.

- **The shared cases run on Rust alone.** `RustAuthorizationTests` runs the cases of [`tests/test_authorization.py`](../tests/test_authorization.py) with two local worker processes and a synthetic provider. While a case runs, 66 functions of the Python `Authority` class are each replaced by one that fails the case. That is every function the class defines but five: `__new__`, `__init__`, the requester check of `approve`, `reading` and `bind_read` ([what they do](#run-the-protected-tool-with-rust)). The list is built from the class, so a function added later is off as well. A function that ran fails its case also when a handler took its error ([PFL-209](../dev-docs/PITFALLS.md#rust-authorization-core)). The policy setters are properties, not functions, and stay: they are the shape checks.
- **Each case must reach a Rust decision.** Each case counts the calls that the compiled host decides, and a case that passes without one fails. A call counts only once it reached the host: one that fails while its arguments are converted does not. A call that only writes down what its caller decided (`refuse`, `fail`, `committed`, `commit_failed`) does not count either ([PFL-206](../dev-docs/PITFALLS.md#rust-authorization-core)).
- **What the count does not prove.** It shows that Rust decided something in the case. It does not show that Rust decided every rule the case names. The shared cases do not switch off the tool's own Python checks (`MetadataTool._admit`, `MetadataTool._decide` and the module's `_decide`). The two-client test and the replay suite below do.
- **Not every shared case runs.** Twenty-one cases steer the Python engine from inside: nineteen of `test_authorization.py` and two broken-client cases. They are listed in `NOT_SHARED`, each with the Rust tests of the same rule. No case is refused: Rust decides the calls that waited for #131. Seven end before any decision and are listed in `UNDECIDED`. Two checks keep the lists honest: one fails if a Python case is missing from Rust and not in `NOT_SHARED`, and one fails if a named Rust check is not a test. [`tests/rust_coverage.py`](../tests/rust_coverage.py) prints the count for each case. The [M6 coverage record](../dev-docs/rust-m6-coverage.md) holds the table.
- **Python's decisions are switched off for two real clients.** In `test_two_clients_work_with_every_python_decision_disabled` two client processes complete a read, two scoped denials, a write and an unbinding. The same 66 functions fail the test, and so do the tool's Python checks. The compiled worker table is counted too: it proved a caller 7 times. This test makes no status, surrender or discovery call.
- **T1 to T9 and the broken client, replayed.** [`tests/rust_replay_suite.py`](../tests/rust_replay_suite.py) runs them through two client processes with the same functions off and the tool's Python checks off for a Rust authority. One case sends a worker's status, discovery and surrender, and one a worker's request, case and taken offer. See the [M6 replay record](../dev-docs/rust-m6-replay.md).
- **Races.** [`tests/rust_race_suite.py`](../tests/rust_race_suite.py) races an ending against a held read or commit, ordered by events. See the [M6 race record](../dev-docs/rust-m6-races.md).
- **A random comparison.** A Python authority and a bare compiled host get the same 240,000 calls: 8,000 rounds of 30, from one fixed seed, with broken clocks and a log that refuses records. They must give the same answers, states, unsettled writes and questions to a store. They must give the same records, with one exception: generated request IDs are not compared. The test only requires that each Rust record has one and that it is not a handle. Neither host sees the other. The times are whole numbers up to 11, NaN, infinity and an unreadable clock. The list of endings a worker may be told changes at random, and a discovery comes from either worker or from a caller that no channel proves.
- **What the random comparison does not reach.** It drives the bare host step by step. It never calls the compiled `read`, `write`, `refuse` or a worker's own request, the `Workers` table or the facade. One seed does not find every difference: another seed found one that the fixed seed still does not find ([PFL-204](../dev-docs/PITFALLS.md#rust-authorization-core)).

## Decision timing on this branch

One run on 2026-12-22, on a machine that was busy with other work: 10 cores, load averages 11.9, 24.0 and 36.9. One trial for each line, 1,000 warm-up and 10,000 timed decisions, CPython 3.12.3, a release build of the extension. This is not the paired M4 method, and a single trial under this load shows the order of magnitude only.

```sh
.venv/bin/python -B rust/bench/run.py <threads> 1 decision <python|rust>
```

| Engine | Threads | p50 | p95 | p99 | Decisions per second |
| --- | ---: | ---: | ---: | ---: | ---: |
| Python | 1 | 750 ns | 834 ns | 958 ns | 1,448,445 |
| Rust | 1 | 1,750 ns | 2,875 ns | 3,750 ns | 486,803 |
| Python | 10 | 750 ns | 1,625 ns | 2,583 ns | 1,072,180 |
| Rust | 10 | 4,417 ns | 247,958 ns | 442,375 ns | 180,187 |
| Python | 100 | 709 ns | 875 ns | 1,917 ns | 1,150,075 |
| Rust | 100 | 5,167 ns | 4,757,709 ns | 9,486,625 ns | 110,458 |

All six runs made 10,000 decisions with no error, and each run checks every answer and state.

**The two lines do not time the same work.** The Python line times one check that is given the time and writes nothing. The Rust line times a whole decision of the host: it releases and takes back the interpreter lock, reads the Python clock, decides and writes its record through the Python log. The Rust decision alone is not measured here. With several threads the Rust tail is the wait for the interpreter lock and the host. The standalone Rust example (`native`) was not run.

## Review findings and this branch

Five independent reviews found defects, or claims that went further than the code: [PR 231](https://github.com/tyree88/ephemeral-agents/pull/231#issuecomment-7969101964), [PR 232](https://github.com/tyree88/ephemeral-agents/pull/232#issuecomment-7969515253) and its [second pass](https://github.com/tyree88/ephemeral-agents/pull/232#issuecomment-7970675331), and for PR 235 the [Python side](https://github.com/tyree88/ephemeral-agents/pull/235#issuecomment-7970984576) and the [Rust side](https://github.com/tyree88/ephemeral-agents/pull/235#issuecomment-7971484679). Each line below was checked against the code at `7cf3af9`. A line says so where it rests on a review's own probe or on reading alone.

Resolved:

| Finding | How |
| --- | --- |
| 231.1 An expiry was lost for launch, bind and a write's invoke. | One copy of the state. Any use that finds the deadline ends the assignment in that call. Tested for invoke and release. For launch, bind and a write's invoke it was checked by hand only. |
| 231.2 A leftover Rust approval blocked a pool. | The record comes before the approval is stored, there is no second copy to drop it, and an integer clock beyond 2^53 is unreadable. |
| 231.3 An unknown phase was allowed. | On Rust it raises `Invalid metadata phase`. No test covers it. |
| 231.4 The SQLite store accepted `engine="rust"`. | It is refused, with a test. |
| 231.5 A Rust fault spent a read without a provider call. | That mode is gone. An allowed invoke whose record is refused still spends its read, by design. |
| 231.7 Write charges never reached the Rust pools. | Rust charges every allowed invoke, writes included. The random comparison has writes and pools. |
| 231.8 and 231.9 `committed` and `forget` left Rust behind. | Both lists are Rust's own now. `forget` is gone, and the random comparison compares the lists after every call. |
| 231.10 A code comment said that only `Unconfirmed` and `MayLand` leave a change behind. | The comment in [`host/src/lib.rs`](host/src/lib.rs) now names two more cases: a settlement whose record is refused stays, and an approval under a read pool makes every due expiry final, also when it is then refused. A refused invoke record that spends its read is the denial of a use, under [Reads](#reads-in-the-rust-host). |
| 232.1 An interrupt inside a restriction lost the records of the endings already made (Python engine). | Each record is owed before the next change, with a test. Rust ends every assignment of a restriction in one call. One interrupt can still lose one record: see 232 second pass, A, below. |
| 232.4 The wording about surrender, refused approvals and a slow log. | [Records](#records-in-the-rust-host) and [locks](#the-clock-locks-and-interrupts) above. On this branch another thread waits for a slow log. It is no longer refused. |
| 232.5 `withdraw` and `undo_resume` changed state without a record. | Both are gone. The facade tells the operator when the log refuses a record. |
| `authority.preapproved` assigned after construction raised `AttributeError`. | It is refused like one given at the start, and reads back empty (`c9f1140`, `test_a_preapproval_set_later_is_refused_like_one_given_at_the_start`). |
| 235.1 An engine passed from a subclass's constructor fell back to Python without an error, and `RustAuthority` accepted `engine="python"`. | Each constructor refuses the other engine (`c9f1140`, `test_the_engine_is_chosen_once_and_never_falls_back`). The test uses a direct subclass of `Authority`. A subclass of the SQLite store that passes the engine this way was not tested. |
| 235.2 A subclass of `RustAuthority` that replaced `authorize` was skipped without an error. | A class that replaces `authorize`, `status`, `surrender` or `discover` is refused when it is defined (`c9f1140`, `test_a_subclass_cannot_replace_a_decision_that_rust_never_asks_for`). |
| 235.3 Python decided what a worker learns about an ending. | Rust holds the list and chooses the reply (`1044411`, `Host::reveal` and `Host::told`). Tests: `a_worker_asks_about_its_own_access_only_through_a_proof` in the [host crate](host/src/gate_tests.rs), `test_a_worker_asks_about_its_own_access_with_no_python_check` in the [replay suite](../tests/rust_replay_suite.py), and the random comparison. |
| 235.4 A worker's `request` or `take` raised the internal text and left no record. `offer` with keywords raised `TypeError`. | Rust decides these calls since #131, so the refusal of `c9f1140` and its two tests are gone ([requests, cases and offers](#requests-cases-and-offers-in-the-rust-host)). A denied worker call gets `Access denied` and the record of the Python engine, and `offer` takes its terms by keyword. |
| 235.5 Two of the three proofs that Rust decided accepted a Python decision. | [How the host is checked](#how-the-host-is-checked) (`c9f1140`). A worker's status, surrender and discovery run no Python check since `1044411`. The review asked for those three calls in the two-client test. They are in the replay suite instead. |
| 235.12, first half: Python decided that a missing channel names nobody. | With `bindings`, `workers.Host.verify` asks the compiled table first (`1044411`). `test_a_worker_asks_about_its_own_access_with_no_python_check` sends a status and a discovery with no channel, and counts both among the compiled proofs. |
| 235 Rust side, F1 A replaced worker instance whose ID printed the same still proved its alias. | The compiled table compares the ID objects as Python does (`7cf3af9`, `test_a_replaced_instance_proves_nobody_whatever_its_name_looks_like`). That test failed on the extension of `978bb6b` with `'worker-a' != None`, and passes on the extension of `7cf3af9`. |

Open:

| Finding | What is left |
| --- | --- |
| 231.3 and 235.9 on the Python engine | `authorize` with an unknown phase is still allowed and recorded under that name. The protected tool sends only `invoke` and `release`. The random comparison sends no unknown phase. |
| 231.6 and 232.3 An interrupt inside `fail` | `fail` keeps the failure and owes its record in one call, and raises a kept interrupt from that call. No test interrupts it. |
| 231.11 Interface differences | A pool of 2^63 or more raises `ValueError`. Changing a pool mapping in place does not reach Rust: assign a new mapping. |
| 232.2 Generated request IDs are not compared | Python's `settle` record has no request ID and Rust's has a generated one. The comparison does not see it. |
| 232.3 Four weakened guards on request IDs | The comparison now requires a request ID that is not empty and not a handle. The four changes were not run again. |
| 232 second pass, A One interrupt can lose one record (Python engine) | `_settled_log` takes a record out before its `try`. An interrupt in that moment loses that record, whichever it is. This code is older than the Rust host and is unchanged. The comments in [`authorization.py`](../src/authorization.py) and PFL-184 now say "one record". The Rust `Audit::settled` removes a record only after the log took it. |
| The 2^53 limit | No test reads a clock between 2^53 and 2^63. Reproduce it with a clock that returns `2**53 + 1`. |
| 235.6 The random comparison never reaches the path that production uses | Partly closed: it now changes the list of endings a worker may be told, compares the status reason, and sends a discovery from a caller that no channel proves. Still open: [what it does not reach](#how-the-host-is-checked). Its clock has no negative, boolean, text or raising reading. Nothing asserts that a refused pool was reached. |
| 235.7 `reading` and `bind_read` are run by Python | Unchanged. This document now says so [above](#run-the-protected-tool-with-rust). |
| 235.8 The same decision with a different surface | Not run again. By reading, the three lines it names in [`_rust_authority.py`](../src/_rust_authority.py) are unchanged: `authorize` returns a tuple of fields where Python returns `None` for an unpinned assignment, a store's answer that is a `str` subclass is dropped, and `record_denial` takes no `now`. The review also lists the key order of a reply, a verifier that returns a non-string, an ending asked from inside a log callback, and error texts that differ. |
| 235.10 The policy setters (`_pushed`) | Not run again. The code is unchanged. The review saw that an interrupt inside `define` leaves the Python copy with a definition that Rust never got, and that it fails closed. Calling `__init__` again builds a new host and forgets every handle. `copy.copy` shares the host. `deepcopy` and `pickle` raise `TypeError`. |
| 235.11 `_ending()` turns every `RuntimeError` into `Unconfirmed` | Unchanged. The review calls it a suspicion: it found no false "access ended". |
| 235.12, second half | `workers.Host` still decides in Python that an identity which no trusted mapping names is unbound. `if self._bindings:` still relies on the compiled table being truthy. |

Open from the Rust-side review of PR 235. None is fixed, and none was run again here: each line goes as far as the review's own evidence. Where the review says that the Python engine does the same, it read the Python code and did not run it. That holds for F2, F3, F4 and F9.

| Finding | What the review saw |
| --- | --- |
| F2 `settle`, [`host/src/lib.rs`](host/src/lib.rs) | With the log down, `settle` answers `Unrecorded`, the settlement takes effect and its record is not owed. The record is written only when the caller repeats the call: 0 records without a retry and 1 after it, in 2 of 2 runs. |
| F3 `authorize`, [`host/src/lib.rs`](host/src/lib.rs) | Through the raw `Host.authorize` a release is not tied to its invoke. A release with no invoke is approved, and so is one with the request ID of another assignment's invoke. `Gate::read` and `Gate::write` make their own request IDs, so the review found no way for a worker to reach this. Only the trusted facade calls `authorize`. |
| F4 [`host/src/writes.rs`](host/src/writes.rs) | The `commit` / `quarantined` record of a late commit names no assignment, worker or resource. It shares its request ID with the earlier `failed` record, which names them. |
| F5 [`host/src/gate.rs`](host/src/gate.rs) | An ending that already waits when another thread's decision panics still records the ending and returns `Ok(Cancelled)` from the poisoned host. No test pins that in either direction. Through `Gate`, a log that panics leaves a host that cannot decide, and the owed record of the ending is never written. The review found no way for the Python binding to panic there. PFL-184 now names this limit. No test was added. |
| F6 `narrow`, [`host/src/lib.rs`](host/src/lib.rs) | Each repeated restriction while the log refuses owes one more record: 1,000 identical `restrict` calls left 1,000 records owed. Only a steward can do it. |
| F7 [`host/src/gate.rs`](host/src/gate.rs), contract in [`host/src/audit.rs`](host/src/audit.rs) | A log that waits for another thread which calls the host hangs the host for good: 1 of 1 in Rust and 1 of 1 through the binding. The thread check sees only a call back on the deciding thread. The contract already forbids it, and the facade's log takes no lock. The review asked for one line of documentation. [Locks](#the-clock-locks-and-interrupts) above and PFL-201 now say that the log and the clock must not wait for anything that waits for the host. The host is unchanged. |
| F8 [`python/src/lib.rs`](python/src/lib.rs) | For an assignment with no pinned capability, an interrupt inside the `adapter` callback does not stop the read or the write: the provider still ran, a write still committed, and the caller got the interrupt and no result. An ordinary exception there is swallowed: the read returned its result, with no adapter in either record. By the review's reading, a pinned assignment is denied. |
| F9 [`host/src/gate.rs`](host/src/gate.rs), [`host/src/lib.rs`](host/src/lib.rs) | The `principal` and the `adapter` of a record are written as the trusted callbacks give them. A verifier that returns a handle as the worker name puts that handle into the `wrong_worker` record. A 1 MB name gives 1 MB records. |
| Known limit, PFL-127 | Against a store that cannot be asked, an ending is confirmed once it stops waiting, and the commit can land afterwards. The review counted 838 commits that landed after 1,500 confirmed endings, with waits of 0, 0.2 ms and 50 ms and not with the two-second default. The host records such a write as a failure that may land late. |

## Messages between agents in the Rust host

With `engine="rust"`, `Conversations` lets a [compiled mediator](host/src/conversations.rs) decide every message rule ([#131](https://github.com/tyree88/ephemeral-agents/issues/131)): permits, preapproved invitations, direction, deadlines, question and reply limits, endings, handoff, disclosure, retirement and the 2,000-byte limit. It checks policy again at each delivery. Python verifies the channel, checks a message's keys and types, and passes the data on. It keeps no conversation. It keeps a copy of the policy and of the preapprovals to read back, and no rule reads that copy. The Python engine stays the default.

- **Records follow the host's rules.** A permit, invitation, acceptance, message, handoff or disclosure waits for its record. `revoke` and `leave` end a conversation first and owe theirs. No record holds message text.
- **Nothing waiting is lost at a delivery.** A message leaves the inbox only after its delivery, or the reason it was withheld, is on record. A broken clock, a verifier fault or a refused record leaves it there. An ending drops what waits, also while its record is owed.
- **Only the class itself selects Rust** ([PFL-208](../dev-docs/PITFALLS.md#rust-authorization-core)). A subclass that asks for `engine="rust"`, passes it on from its own constructor, or takes it and does not pass it on, gets `ValueError("This mediator has no Rust engine")`. A subclass of the Rust mediator cannot replace a rule, a call or a limit: that is a `TypeError`. Each name is looked up as a call would find it, so a parent class placed before the Rust class counts too. Rust has its own byte limit and finds a conversation by its reference alone, and the Python engine reads `LIMIT` and `REFERENCE`. So neither can be set on a Rust mediator (`AttributeError`), and a class on which one was changed builds no Rust mediator (`ValueError`) ([PFL-226](../dev-docs/PITFALLS.md#rust-authorization-core)). The mediator asks again before each call that reaches Rust ([PFL-238](../dev-docs/PITFALLS.md#rust-authorization-core)). A limit changed afterwards, on the class or in the mediator's own `__dict__`, and a rule that a subclass got past the `TypeError` (through a parent whose `__init_subclass__` does not pass the call on, or assigned to the class after its statement) stop every call with the same `ValueError`. Nothing is decided or recorded, and the mediator works again once the shipped value is back. Unchanged means the shipped object or the same whole number: a value that only compares equal, such as `2000.0`, is refused. `LIMIT` and `REFERENCE` read back as Rust's own while the class differs. A copy of a Rust mediator is refused (`TypeError`), because it would share the compiled one. What remains: a value written into the mediator's own `__dict__` reads back as written while its calls are refused; a special method that a subclass replaces, such as `__getattribute__`, is not checked; and code that edits this module itself (its table of shipped values, the check, or a function of the shipped classes, which is how the binding suite turns the Python functions off) is not seen. `policy` and `preapproved` go to Rust through their setters and read back as copies that cannot be edited. The clock, the verifier and `events` are read at each call, so replacing one takes effect. `revoke` raises `Unconfirmed` while its record is owed, as the authority does.
- **Differences from the Python engine.** A time of 2<sup>53</sup> seconds or more counts as a broken clock, because a float that large skips seconds. Replace `policy` or `preapproved` to change it, since a set edited in place does not reach Rust. With a refused record, the Python engine raises the log's own error after the change, and a message it was delivering is gone. Records carry `time` and `deadline` as floats, such as `30.0`, where Python writes the reading as it got it. `revoke(None, ...)` and `retire(None)` raise `TypeError` and write no record, where Python records `not_owner` or answers. `leave` answers while its record is owed and does not say so. Seven more, each run on both engines, and none allows more on Rust ([review of `d81f179`](https://github.com/tyree88/ephemeral-agents/pull/234#issuecomment-7996054831)): `handoff` and `disclose` with `None` for the owner, the reference or the previous participant raise `TypeError` and write no record, where Python records `not_owner` or `not_participant` and denies. A verifier that returns something that is not text raises `TypeError` with no record, where Python takes the value as the worker's name and denies the worker's call with a record that names it. A verifier that returns `""` is denied on both, with the principal `""` in the Python record and none in the Rust one. Bad terms inside a preapproval raise `ValueError("Invalid conversation")` on Python and `ValueError("Invalid preapproval")` on Rust. A time of −2<sup>53</sup> seconds or less is also a broken clock. A policy that is not a set of three strings is refused when the mediator is built and at the setter, with the binding's own `TypeError` or `ValueError`, where the Python engine accepts most such values. A log that calls the mediator back gets `ConnectionError("The host cannot decide")`, where the Python engine answers it.

The mediator has its own state behind the same [gate](host/src/gate.rs) as the host. One call decides at a time, at one reading of the clock the mediator is given, and a log or clock that calls it back gets no answer. It lives in memory, so a restart ends every conversation. The binding suite runs every shared conversation case on Rust, and [`test_conversations.py`](../tests/test_conversations.py) runs the same cases on Python. On Rust each case runs with every function of the Python mediator turned off, and a function that ran fails the case even when a handler took its error ([PFL-209](../dev-docs/PITFALLS.md#rust-authorization-core)). The suite also compares the Python class with the bare compiled mediator over 60,000 random calls, with broken clocks and verifier faults mixed in. That comparison does not pass through the class that `engine="rust"` returns. The shared cases do.

Still open: the pairs of indistinguishable states in [`test_indistinguishable.py`](../tests/test_indistinguishable.py) build the Python engine only, and `revoke`, `handoff` and `disclose` record the owner that the host names without checking that it is an alias, on both engines ([PFL-181](../dev-docs/PITFALLS.md#rust-authorization-core)).

## Disclosure in the Rust host

`Declassifier(..., engine="rust")` lets the compiled [disclosure gate](host/src/disclosure.rs) alone decide what one agent may tell another ([#132](https://github.com/tyree88/ephemeral-agents/issues/132)). Rust holds the evidence, decisions, delivered answers and findings, computes the answer and writes each record of a decision. Python verifies the channel, checks the message shape and formats the reply. Rust calls Python for each record, for the clock and for the host's own release check. The Python engine stays the default.

Python writes one record itself. When the compiled call fails with anything but a denial, for example because a release check called the gate back, Python refuses the call and writes `authority_unavailable` at its own reading of the clock. That record can only refuse. Its `time` is the reading as Python got it, such as `7`, where the records that Rust writes carry `7.0`.

Only the class itself selects Rust ([PFL-208](../dev-docs/PITFALLS.md#rust-authorization-core)). The compiled gate has its own lifetime, age limit and transformations, so a subclass that asks for `engine="rust"` gets `ValueError("This declassifier has no Rust engine")` instead of a gate that ignores what the subclass changed. The class itself gets the same error when its `LIFETIME`, `MAX_AGE` or `TRANSFORMS` is no longer the one it ships with. None of the three can be set on one Rust gate either (`AttributeError`): the Python engine would read the new value and Rust would not ([PFL-226](../dev-docs/PITFALLS.md#rust-authorization-core)). The gate asks again before each call that reaches Rust, a policy setter included ([PFL-238](../dev-docs/PITFALLS.md#rust-authorization-core)). One of the three changed afterwards, on the class or in the gate's own `__dict__`, or a subclass that the gate is given once it exists, stops every call with the same `ValueError`. Nothing is decided, recorded or changed, and the gate works again once the shipped value is back. Unchanged means the shipped object or the same whole number: `60.0` and a value whose `__eq__` always agrees are refused. The three read back as Rust's own while the class differs. A copy of a Rust gate is refused (`TypeError`), because it would share the compiled one. What remains: a value written into the gate's own `__dict__` reads back as written while its calls are refused, and code that edits this module itself (its table of shipped values, the check, or a function of the class) is not seen. The mediator of messages follows the same rule for `LIMIT` and `REFERENCE`, and the authority for the two limits of a case. The four policies go to Rust through their setters and read back as copies that cannot be edited. The clock, the verifier, the release check and `events` are read at each call, so replacing one takes effect.

The rules are the ones in [`Declassifier`](../src/authorization.py), in the same order. Six things differ:

- **An approval waits for its record.** If the log refuses it, nothing is proposed, delivered or recalled, and the caller gets the generic denial. A withheld or expired answer stays closed, and its record is written before any later one. The Python engine still changes state first and shows the log's error ([PFL-188](../dev-docs/PITFALLS.md#rust-authorization-core)).
- **Numbers are 64-bit.** A larger value, parameter or bound is refused with `ValueError`. Nothing is rounded.
- **A clock reading of 2^53 seconds or more is unusable.** Past it a float skips whole seconds, so old evidence could pass as fresh.
- **Times come back as floats**, so `observed_at` is `0.0` where an integer clock gave `0`.
- **An interrupt in the release check or the clock withholds the answer for good.** `KeyboardInterrupt` there reaches the caller on both engines. Rust has recorded `release_refused` or `invalid_time` by then, and a later collection is `withheld`. The Python engine records nothing, and the next collection delivers.
- **`forget` takes text only.** A reference that is not a string raises `TypeError` on Rust and does nothing on Python.

The disclosure gate keeps its state behind the same [lock](host/src/gate.rs) as the host: one call decides at a time, at one reading of the clock. A release check, log or clock that calls it back gets an error, which counts as a refusal. Only `True` from the release check releases the answer. Everything is in memory, so a restart loses the history that the inference limit counts.

The binding suite runs every shared case with Rust. For each case it turns off every plain function, static method and class method of the Python class except the eighteen that the Rust path needs: construction, the refusal of a limit set on the object and of a copy, `_adopt`, the helper of the policy setters, the checks of a message's shape, the release check, the calls that pass a message on, and the two that write the one record above. The list is `KEPT` in [the suite](../tests/rust_disclosure_cases.py). A function that ran while it was off fails its case, also when a handler took its error ([PFL-209](../dev-docs/PITFALLS.md#rust-authorization-core)). The getters and setters of the four policies are properties, and the tripwire does not turn a property off. They stay on: each setter checks a policy in Python before Rust checks it again, which can only refuse. So does `_native`, the property that asks before each call whether the limits are still Rust's own. The suite holds the exact list of the five, so a new property fails every shared case. That shows that no Python function outside the two lists runs. It does not show that the listed ones hold no rule: a rule written inside one of them is found only by a case that compares the outcome. The suite also compares the Python class with the bare compiled gate over 240,000 random calls with broken clocks and changing policy. After you build the extension [as above](#run-the-protected-tool-with-rust):

```sh
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k RustDisclosure -k RustDeclassification -k RustCollaboration
```

Not here yet: facts that span several sources, and storage. The delegation example publishes its findings through the host, as [Publishing a finding](#publishing-a-finding) describes.

Still open, from the [review of PR 233](https://github.com/tyree88/ephemeral-agents/pull/233#issuecomment-7972325237):

- **The bare compiled gate accepts more than the class does.** Its release check takes any object that pyo3 reads as a `bool`, which includes one that poses as `numpy.bool_`, and its `recall` reads the threshold `True` as 1. Neither is reachable through `Declassifier(..., engine="rust")`, which releases only on `True` itself and checks every number before the call.
- **The gate's lock is held while the release check runs.** Another thread's proposal or policy change waits until the check returns, and a call from inside the check is refused. A release check that does slow I/O holds up every disclosure. A release check that waits for another thread which calls the gate does not return until it gives up, on both engines. The Python engine differs in two ways: a policy change from another thread does not wait there, so it can finish while the check runs and the answer is still released, and a call from inside the check is answered.
- **A denial made while the log refuses is dropped.** Only an approval waits for its record, and only a withheld or expired answer is owed one.
- **`recall` asks no release check, on either engine.** After the release check turns to `False`, a collection is refused, and a retained finding still answers a permitted `recall` until the host calls `forget`.
- **Python keeps a second copy of each policy** to read back. No decision reads it.
- **`record` words a broken clock differently**: `ValueError("Invalid evidence")` on Python and `ValueError("Invalid authority time")` on Rust.
- [`docs/architecture-principles.md`](../docs/architecture-principles.md) still links P36, P33, P34 and P09 to the Python engine's tests only.

## The Rust host as a process

The [service](service/src/main.rs) runs the Rust host on its own, with no Python in the process. The supervisor that starts it owns its standard input and output. Every other channel is a Unix socket the service inherits, named by its descriptor on the command line. One of them leads to the provider. The supervisor binds each of the others to one worker alias, and from then on the channel is that worker's identity.

The trust boundary is who holds a descriptor. The service never listens and opens no path, so nobody connects to it later. It takes a descriptor only if it is a socket above standard error, and each one once. These are the limits:

- **Standard input is fully trusted.** Whoever holds it names owners and stewards as plain text, and states the whole policy. The service authenticates none of that.
- **A worker's channel is shared with whoever holds it.** A worker that passes its end to another process shares its identity with that process. A frame has no identity field: the host compares the socket itself.
- **The operating system keeps the descriptors apart.** A process of the same user that can take a descriptor from the supervisor or from a worker acts in that role.

```sh
cargo build --manifest-path rust/service/Cargo.toml --locked
python3 -B -m unittest discover -s tests -p rust_service_suite.py -v
```

The [suite](../tests/rust_service_suite.py) runs the compiled service, the host inside it, real socket pairs and real worker processes. Its provider is a [fixture process](../tests/rust_service.py): it writes a random record to its own file, and a test can order it to hold, change or break its reply. So the suite proves the protocol and the gate. It is not an end-to-end run against a data source.

All three channels carry one JSON object per line, with a fixed set of fields. A worker may leave out only `task`, and `approve` only `task` and `reads`. A longer line is refused before it is decoded.

| Channel | Limit | Request | Reply |
| --- | ---: | --- | --- |
| Worker, first line | 256 bytes | `{"versions": [1]}` | `{"version": 1}` |
| Worker, every other line | 256 bytes | `{"serial", "handle", "action", "resource"}`, and `"task"` for a grant of a task | `{"serial", "result"}` or `{"serial", "error": "Access denied"}` |
| Supervisor | 64 KiB | `{"serial", "op", ...}` | `{"serial", "result"}` or `{"serial", "error": reason}` |
| Provider, asked by the host | 64 KiB | `{"serial", "resource", "request"}` | `{"serial", "result", "finding"}`, with a null result for a failure |

A worker can only ask for a read. It has no way to name itself, an owner or a release.

`start_task` takes an `owner` and returns the reference of a new task. `approve` binds a grant to it with `task`, and `end_task` with the same `owner` and `task` ends every grant of the task, also for a read whose provider has not answered yet. Ending it again answers the same. An unknown task, another owner's and an ended one are all `not_permitted` in `approve`, and so are the first two in `end_task`. A grant that the owner approved outside the task goes on, even for the same worker and resource. A service without tasks refuses these commands and the field, so nothing falls back to a grant without a task.

- **Undecodable lines.** A repeated or unknown field, a wrong type or text that is not strict JSON gets the generic error with a null serial. It is recorded as `malformed_request` without a principal and reaches no provider. The worker may go on, but the 32nd such line ends the channel: these records name nobody, so one worker cannot add them without end.
- **Broken framing.** A line that is too long or cut off, a second request before the first is answered, or no version in common gets the same error and ends the channel. Its alias is never used again.
- **Host loss.** The channel closes without a reply. Handles, bindings and the log live only in the process, so a new host knows none of them.

The supervisor first sends `open` with the versions it speaks, the permissions, stewards, reviewed resources, the one releasable field and the provider's descriptor. `open` refuses the policy that the in-process authority refuses, by the [rules of the host crate](#policy-in-the-rust-host): a steward with an empty actor, with a level other than `owner` and `organization` or with a resource outside the identifier form, a reviewed resource that no permission names, and a field other than `region` and `status`. It answers `malformed`, keeps no host and leaves the provider's descriptor for a correct `open` ([PFL-235](../dev-docs/PITFALLS.md)). It then has `bind`, `retire`, `approve`, `cancel`, `restrict`, `review`, `publish`, `log`, `start_task` and `end_task`. `bind` takes an alias only in the form that an approval accepts. A `bind` that is refused for its alias, because of its form or because the alias is in use, uses its channel up: the next `bind` with that descriptor answers `unknown_channel`. `retire` answers `{"retired": true}` for every alias, also for one that was never bound. `approve` needs a live channel for the worker and approves only `metadata.read`. It returns the time that is left, because the host's clock means nothing in another process.

The host's [gate](host/src/gate.rs) runs each read: it checks the channel and decides, asks the provider without holding the host, then checks the channel and decides again. The provider may say which finding its record supports. That stays in the host. `publish` first asks the host whether the caller owns the assignment. Another owner's `publish` is refused with `not_permitted` whatever it claims, and uses nothing up. The owner's `publish` compares the finding with the claim and the request ID, uses it up and completes the assignment, unless an ending came first. A wrong claim uses it up too, so the owner cannot try both values. Only the last released request of a live worker has such a finding: a later request replaces it, also a denied one, and a record that the host withheld leaves none.

The host passes a number on as the provider wrote it. A record that holds a number beyond a 64-bit float, such as `1e400` or an integer of 5,000 digits, is therefore a failed lookup, also when the number is nested or in a field that is not released. The measure is the 64-bit float because every client reads that much: the Python client refuses a float that is not finite and an integer of more than 4,300 digits, and a client whose numbers are 64-bit floats refuses every number beyond one. The release of such a number would be recorded and never received. The host records `failed` with `retry_permitted`, and the provider stays in use.

The [Python client](../sdk/python/README.md#read-through-the-rust-host) and the [JavaScript client](../sdk/js/client.mjs) wrap the worker's side of this protocol. One [suite](../tests/rust_client_suite.py) runs the same cases with each, and compares what both leave in the host's log after the same random walk. The [Playground](../dashboard/README.md#connect-an-agent) runs on this host with `EA_HOST=rust`.

The suite also looks for a way around the host. Each worker process writes a lookup to every socket it holds besides its own channel. It holds none, and the provider counts only the reads that the host released. A third worker is given a socket to a second provider, finds it and gets a lookup through, so the check can fail. Limit: it covers the sockets that a process was given. It does not show that a worker cannot reach a provider by a file, by the network or through another process of the same user.

An outage of the verifier cannot occur in this service. The socket on which a request arrives is itself the identity: the service compares it with the bound one in its own memory ([`Peer`](service/src/service.rs)) and asks nothing that could fail. A verifier can fail in the in-process host, and `test_verifier_unavailable_at_release_withholds_result` shows there that the result is withheld. The nearest failures here are a worker that is retired during its lookup (`test_a_worker_that_leaves_or_talks_out_of_turn_gets_nothing` in the [service suite](../tests/rust_service_suite.py)) and a host that stops during it (`test_a_host_that_stops_during_the_call_releases_nothing` in the [client suite](../tests/rust_client_suite.py)). Neither gives the worker the result.

The JSON decoder is [our own](service/src/json.rs), 291 lines before its tests, because the locked offline dependencies have none. Its tests feed it malformed input.

The service does not serve writes, a worker's own `status`, `surrender` or discovery, capabilities, narrower requests, read pools, `suspend`, `lift`, `resume`, a worker's own request under a preapproval, cases and offers, commissioned specialists, messages between agents, disclosure or a durable store. The `publish` above is the service's own command, with its own evidence of the read, because its protocol has not changed. The host crate's `publish`, which decides for a commissioned run and for an ordinary read ([Publishing a finding](#publishing-a-finding)), is not served. It refuses the command, frame or field instead of ignoring the rule, and `approve` refuses a write. Apart from that publication check it holds no second copy of a host check: the gate proves the channel and decides each read, and writes the record of a frame it cannot read.

Open in the service:

- **Supervisor refusals leave no record.** `malformed`, `not_open`, `unknown_channel`, `alias_used`, `unbound` and `unsupported` are answered and not recorded, and neither are `bind`, `retire`, `start_task`, the end of a task without grants and what `approve` or `end_task` refuse for their task. The Playground's host does the same for `publish` with the Python engine. So the log shows every refusal a worker got, and not when its channel began or ended ([PFL-221](../dev-docs/PITFALLS.md)).
- **The log does not name a task by its reference.** Its `task` field is a separate random label, the same in every record of one task. To find the task, the supervisor looks up the `assignment`, which `approve` returned as `reference`.
- **Tasks stay in memory until the service ends**, also ended ones. Only the supervisor can add them.
- **Tasks are flat.** `start_task` takes no parent, and the log has no `parents` field.
- **The log has no size limit.** It lives in memory. A worker's denied requests are each recorded under its alias.
- **A version mismatch looks like noise.** A client with no version in common is recorded as `malformed_request`, like any other frame outside the protocol. The provider channel has no version.
- **Linux.** The half-close cases of `retire` and of the provider were reproduced on Darwin only ([PFL-215](../dev-docs/PITFALLS.md)). Their tests also run on Linux in CI.

## Decision contract

This is the contract of the decision library in [`src`](src/lib.rs). The Rust host is its caller for the Rust engine.

The trusted host verifies the channel and supplies the caller, phase, requested action and exact resource. It resolves the handle to a current metadata read assignment or supplies `None` for an unknown handle. The host supplies finite seconds on the same clock for both time values. Verification or state outages must block access at the host.

1. Reject an unknown assignment. At release, check the recipient before the worker. Both phases check the worker before considering expiry.
2. Preserve the first terminal state. When an active assignment reaches its deadline, return `Deny` with `Expired` and `Some(Transition::Expire)`. An already expired assignment has no new transition.
3. Match `metadata.read` and the approved resource exactly. Only `Allow` admits the specific phase. Keep denial details inside the host.

The Rust tests separately check invalid host inputs that fall outside the reference comparison. Nonfinite time cannot admit an active request. Malformed approved aliases or a recipient different from the worker cannot grant access.

## Where the host is still required

The decision library keeps no state. Its caller must serialize lookup, evaluation, transition and decision recording with cancellation, release the lock for provider I/O, verify identity again and load current state for release. A read admitted at 15 seconds and cancelled at 20 must see `Cancelled` at 25. Reusing the original active facts at 25 would still yield `Allow`. The [native test](src/tests.rs) demonstrates both outcomes. With `engine="rust"` the Rust host does all of this.

The trusted Python process still supplies what the Rust host cannot know:

- an honest clock and a log, both short
- the verifier, or the workers for the compiled `Workers`
- the provider and the store, which no worker may reach by another route
- a transport that gives a worker only an approved result or a denial

The host keeps everything in memory. A restart forgets every handle, every restriction and every owed record. The [shared Python suite](../tests/test_authorization.py) covers approval retries, audit redaction, channel binding, cancellation, late release and outages (PFL-008 through PFL-013). Separate CI jobs check decision parity, the host crate and the optional binding.

## Try the broken SDK

In [M3](https://github.com/tyree88/ephemeral-agents/milestone/10), a [test client](../tests/test_broken_sdk.py) runs in a separate process. It caches its original request, keeps claiming approval and accepts every reply. The host pauses a read after the provider has generated a fresh marker for the permitted field. The owner cancels the assignment, then the host resumes the read. The client sends the exact reply bytes back to the test.

Run the Python version from the repository root. For the second command, [install the optional binding](#run-the-protected-tool-with-rust) first.

```sh
python3 -B -m unittest discover -s tests -p test_broken_sdk.py -v
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k BrokenSDK -v
```

| Host behavior during cancellation | Provider reads for the request | What the client receives |
| --- | ---: | --- |
| Test-only control trusts the cached approval at release | 1 | The fresh marker |
| Protected tool checks live authority at release | 1 | Only `Access denied` |

The tests inspect the bytes before checking the restricted audit reason. An independently approved peer still reads successfully. A copied handle, changed resource, attempted override or cancelled retry adds zero reads. Losing identity or authority after admission withholds the result.

The control in the first row replaces a decision of the Python engine, so it runs on the Python engine only. So does the case for an outage after admission. On Rust the same control is a change to the host itself, below.

The synthetic provider uses a temporary file on macOS or Linux. The host opens it after the clients start, removes its directory entry and retains the open descriptors. The client tries the original pathname and a readable decoy. This checks the fixture's file access boundary. Production deployments still need independent controls over credentials, other routes and host privileges. These tests use in-memory authority. [Persistent Authorization and Recovery](https://github.com/tyree88/ephemeral-agents/milestone/7) tracks SQLite verification separately.

To challenge the tests, work in a disposable copy.

- **Python engine.** Remove `check("release")` from [MetadataTool.invoke](../src/authorization.py) and rerun the first command. The protected client test must fail on disclosed bytes.
- **Rust engine.** Remove `check(Phase::Release)?;` from `Gate::read` in [`host/src/gate.rs`](host/src/gate.rs), reinstall the binding and rerun the second command. On this branch all five cases failed, three of them on disclosed bytes. Removing `py.detach` from `run` in the [binding](python/src/lib.rs) was tried the same way: the shared case for an ending that waits for a commit failed. `python3 rust/guards.py ../guards-copy` removes every Rust guard once in the same way, and [the rule inventory](../dev-docs/rust-m6-rules.md) names the test that failed for each.
- **Fixture.** In a fresh copy, remove `self.path.unlink()` from the test fixture. The direct access test must detect the exposed file.

None of these controls is available through the application API.
