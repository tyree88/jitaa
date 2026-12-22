# Portable metadata authorization

[Rust M1](https://github.com/tyree88/ephemeral-agents/milestone/8) compares one decision at a time with [Authority.authorize](../authorization.py). The library uses only Rust core. The default Python tool remains independent of Rust.

See the [M4 results and reproduction steps](../docs/rust-m4-results.md) for isolated decision timings, protected reads, cancellation under contention and clean installation. Run `python3 -B rust/bench/report.py < rust/bench/m4-v1.jsonl` from the repository root to check the published comparison without a Rust installation.

## Reproduce from the repository root

Use stable Rust with Cargo, rustfmt and Clippy. The comparison also requires Python 3.12 on the path as `python3`.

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

## Run the protected tool with Rust

[M2](https://github.com/tyree88/ephemeral-agents/milestone/9) adds a private [PyO3 extension](python/src/lib.rs) for the trusted Python host. From the repository root, use Python 3.12 and stable Rust. The first build downloads maturin and the locked Cargo dependencies. Reinstall after changing either Rust crate.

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

The [binding suite](../tests/rust_binding_suite.py) runs the shared authorization cases with two local worker processes and a synthetic provider. It also records what the compiled host was asked and what it answered. A successful read must reach Rust twice and return only the selected field. In the paused read, Rust sees an active assignment on invocation and a cancelled assignment on release. The provider runs once and the worker gets a generic denial.

For each phase Python passes only the request: the phase, the verified alias or `None`, the handle, the requested action and resource, the request ID, the adapter's name and the current time. Rust answers with one restricted reason, [from its own state](#reads-in-the-rust-host). It never receives credentials or provider output.

The suite fails if a case in the local Python authorization or broken SDK class is missing from its Rust counterpart. It compares names, so a case that never asks for a protected read decision passes without calling Rust. Rust also checks each approval, for reads and writes ([below](#approvals-in-the-rust-host)). Decisions on the use of a write assignment and discovery stay on Python under either engine. The [decision packet](../docs/rust-m4-decision.md) counts which cases reached the evaluator before Rust issued approvals. SQLite and Docker have separate suites and use the Python authority.

A missing extension prevents Rust startup. A binding error, or any answer other than the one Python reached, denies that phase and records `authority_unavailable`. Both engines reject nonfinite time on an active read and record an unavailable timestamp as `null`. Specialist `launch` and `bind` continue to use Python.

## Approvals in the Rust host

The [host crate](host/src/lib.rs) keeps live approvals in memory for one host generation ([#126](https://github.com/tyree88/ephemeral-agents/issues/126)). With `engine="rust"`, `Authority.approve` keeps its interface and Rust does the following:

- checks the request fields, the owner's permission and that the recipient is the worker
- pins the registered capability by digest, and refuses a version whose meaning changed
- issues the handle, the public reference and the deadline from one clock reading
- returns the first receipt for an identical retry, without a clock reading, and refuses a changed one

Rust also refuses an approval that does not fit a [read pool](#reads-in-the-rust-host), one whose owner must use a narrower operation, and a preapproved one that would step around a failure waiting for review.

Python still runs its own checks first. If the two disagree, the approval is refused. The Python duplicates go when Rust covers every rule. Writes are still in Python, `Authority` still writes [the one log](#records-in-the-rust-host), and SQLite does not use the Rust host.

The binding suite sends the same requests to a Python authority and, separately, to the compiled host without any Python check. Both must give the same outcome, deadline and pinned definition for every row.

```sh
cargo test --manifest-path rust/host/Cargo.toml --locked
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k RustApproval -v
```

A receipt is kept for the life of the host, so a retry of a finished approval can never issue a second one. Memory grows with the number of approvals, as in the Python host.

If the audit log refuses the approval's record, both Python and Rust forget the approval. A retry is a new decision with its own handle and deadline. The same holds when Python and Rust disagree or an approval is interrupted: before Rust decides a request that Python has not registered, it forgets any unfinished attempt under that key. `Authority` writes the record itself until #130, so it tells Rust to withdraw the approval.

One result differs from the Python engine. The host keeps time as a 64-bit float in seconds. An approval on an integer clock above 2^53 that loses precision is refused, and the same request works once the clock gives a usable time. At a later check, such a reading can round either way. Rounded up to the deadline, Rust ends the assignment one reading early. Rounded down, Rust alone would allow one reading too many, and only Python's exact check denies it. #130 must settle this before that check goes.

## Assignment state in the Rust host

The same host keeps the state of each assignment, the restrictions in force and the stewards who may impose them ([#127](https://github.com/tyree88/ephemeral-agents/issues/127)). It decides these changes itself, from its own state:

- The owner cancels, completes or resumes. The assigned worker surrenders or asks for status. A steward restricts, suspends or lifts.
- The first ending stays. Time ends an open assignment before any other act can, and a clock that steps back revives nothing.
- A restricted or suspended resource refuses new approvals, retries and resumption. Lifting revives nothing.
- A new host knows no earlier handle.

Python decides each change too, and tells Rust at the same time. An ending therefore holds even if Rust fails, and an assignment resumes only when both agree. A failed audit record undoes a resumption or a lift in both. Before a write, a specialist launch or a bind, which Python still decides, `authorize` compares the two states and denies when they differ.

```sh
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k RustLifecycle -v
```

## Reads in the Rust host

The host decides both phases of a metadata read from what it holds, in this order. Each step gives one restricted reason.

1. The [decision contract](#decision-contract): identity, state, time and scope. An expiry that the assigned worker's call finds is final, even though the call is denied. A write approval never reads, and the host refuses every write until [#129](https://github.com/tyree88/ephemeral-agents/issues/129).
2. No suspension since this request's invoke, even if the owner has resumed since. The request ID pairs the two phases.
3. A pinned definition is still registered, and the named adapter is approved for it.
4. Policy does not require the narrower operation for this owner's settled commission.
5. At invoke, no provider failure waits for a mandatory review.
6. At invoke, a read is left. It is charged before the provider call, so a failed or withheld read still spends it.

A pool caps the reads that one owner, or the whole organization, may hold. An approval reserves its whole limit, and only its unspent reads come back when it ends. A new approval first makes every due expiry final, so a clock that steps back cannot free the same reads twice. The host refuses a pool while an open assignment has no read limit, because it could not count it.

A failure is kept only for an invoke that Rust allowed. Its owner's review clears it and returns no read, deadline or access.

Python makes the same decisions and both must agree, so either one can deny. Python also keeps an expiry that it sees while Rust fails (PFL-183). The binding suite gives a Python authority and a bare compiled host the same random calls, about 240,000 in each run, and requires the same answers and states. Neither sees the other.

```sh
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k RustUse -v
```

## Records in the Rust host

The host writes a restricted [record](host/src/audit.rs) of each decision in the same call that makes it ([#128](https://github.com/tyree88/ephemeral-agents/issues/128)). An approval or a closure that it refuses writes none, as in Python. A record has the fields of a Python event: the time, the request ID, the public reference, the requested and approved aliases, the reason, the pinned definition, the adapter and the requester. It never holds a handle, a request key, message text, a resource name that policy does not know, or an error from the log. One clock reading decides and dates a change. A denial without a usable reading has no time.

- **What grants access waits for its record.** If the log refuses it, there is no approval, read, release, resumption, lift or review. A refused invoke still spends its read. A settled commission stays settled, because it only narrows, but the caller is told that the record failed.
- **What ends access never waits.** The change is applied first, for every assignment it covers. A refused record is owed and written before any later one. Until then `close`, `restrict` and `suspend` raise an error that says access ended without its record. Repeating the call writes it. A surrender, a kept failure and an expiry that another call finds do not: they answer as usual while their record is owed.
- **An interrupt** while the log writes counts as a refusal, and then reaches the caller. If the log had already taken the record, an approval can have a record but no assignment, and an ending can be recorded twice. No allow and no ending goes unrecorded.

The log is a callable that raises to refuse a record. The host is deciding while it runs, so a log that calls the same host gets an error, and its record counts as refused. Keep it short: nothing waits for a slow log. A call from another thread while the log runs is refused with `RuntimeError`, as the log's own call is, so a caller that shares the host needs its own lock. The log and what is owed live in memory, so a restart loses both, with every handle.

With `engine="rust"`, `Authority` gives the host no log and keeps writing its own, because it still decides beside Rust. #130 switches it to the host's records. The binding suite compares every record of a bare host with Python's in the same 240,000 calls, with refused records and broken clocks mixed in.

Not in Rust yet: writes and their failures, discovery and the fields a definition releases. A release whose request ID has no recorded invoke is allowed, as in Python. The protected tool never makes one.

## Requests, cases and offers in the Rust host

A worker can ask for access itself ([#131](https://github.com/tyree88/ephemeral-agents/issues/131)). The [host](host/src/requests.rs) decides each step and sends every grant through its own approval, so permissions, restrictions, read pools and a mandatory review apply as usual.

- **A preapproval issues one assignment.** Only the request key that got it gets the same handle again. Another key cannot chain deadlines or drain a pool. Withdrawal stops every later issue, and a new grant allows one more.
- **A case grants nothing.** Every ask returns a fresh reference, and asking again joins the open case. A worker holds at most 32 references. One more reads the same to the worker and names no case.
- **An offer issues one assignment.** Only an owner who could grant the case sees or answers it. Taking the offer is a new approval under current policy.
- **A worker never learns why.** A pending, declined, withdrawn, unknown or taken case gives the same reply.

A worker's request key never becomes a key of the approval, so it cannot reach an approval that its owner made.

## Specialists in the Rust host

The [host](host/src/commission.rs) also decides how a commissioned specialist starts:

1. An owner answers a proposal once per request key. Whoever proposes or does the work cannot approve it. A denial is final for its key. Policy lists what an owner can approve: the role on a resource, and through `route` who proposes a run of that role and who gets its finding. A commissioned run only reads. The host refuses any other proposal.
2. The approval mints one worker alias and reserves one launch. Time runs from the approval, so a slow start spends it.
3. The started worker's private channel goes to that run. A channel serves one run ever.
4. The identity that the channel proves is bound. Until then the host refuses every read and release of that run.

A refusal in step 3 or 4 ends the assignment. Without a usable time nothing can date that ending, so the assignment stays open until its deadline, but it never binds or reads. The caller starts and stops the process and must close it after any refusal.

The binding suite gives a Python authority and a bare compiled host the same random requests, cases, offers and starts. Replies, records, open cases and states must match. Rust alone records a denied proposal, a second launch, a reused channel and a start by someone other than the owner.

### Publishing a finding

A result released to the specialist is not yet a finding for the reviewer ([#132](https://github.com/tyree88/ephemeral-agents/issues/132)). `publish` is a separate decision, and it completes the assignment in the same call:

- The recipient, the worker that the channel proves now and the request ID must match one read that this run invoked and got released. A release that another run asked for is no evidence.
- `addressed` asks about the recipient before the read, so a finding for anyone else spends no read. The host records that refusal. The Python example refuses it without a record.
- Every rule of a release applies again, with the current time and policy. A suspension since the read's invoke stops the finding, even after a resumption. So does a failure that waits for a mandatory review.
- The trusted Python adapter says which one claim the result supports. A claim that differs spends the evidence, so the opposite claim cannot follow it. Neither claim is recorded.
- The record is written before anything is published. Each finding uses its evidence once, and a refusal never touches another run.

Trace provider reads, releases and findings apart. A cancellation before the read leaves 0/0/0, during the read 1/0/0, after the release 1/1/0, and a finished run leaves 1/1/1.

```sh
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k RustRequest -k RustCommission -k RustLaunch -v
```

`Authority(engine="rust")` sends every request, case and offer to the host and adds no check of its own. [RustCommissioner](../examples/delegation/rust_review.py) runs the [delegation example](../examples/delegation/README.md) on the host. Python starts the worker processes, relays their messages and works out the supported claim. The shared delegation cases run on it with real processes. It is not the default, and the demo, the model runs and PostgreSQL still use Python.

## Messages between agents in the Rust host

With `engine="rust"`, `Conversations` lets a [compiled mediator](host/src/conversations.rs) decide every message rule ([#131](https://github.com/tyree88/ephemeral-agents/issues/131)): permits, preapproved invitations, direction, deadlines, question and reply limits, endings, handoff, disclosure, retirement and the 2,000-byte limit. It checks policy again at each delivery. Python verifies the channel, checks a message's keys and types, and passes the data on. It keeps no conversation, so it has nothing to decide from. The Python engine stays the default.

- **Records follow the host's rules.** A permit, invitation, acceptance, message, handoff or disclosure waits for its record. `revoke` and `leave` end a conversation first and owe theirs. No record holds message text.
- **Nothing waiting is lost.** A message leaves the inbox only after its delivery, or the reason it was withheld, is on record. A broken clock, a verifier fault or a refused record leaves it there.
- **Differences from the Python engine.** A time of 2<sup>53</sup> seconds or more counts as a broken clock, because a float that large skips seconds. Replace `policy` or `preapproved` to change it, since a set edited in place does not reach Rust. With a refused record, the Python engine raises the log's own error after the change, and a message it was delivering is gone.

The mediator has its own state behind the same [gate](host/src/gate.rs) as the host. One call decides at a time, at one reading of the clock the mediator is given, and a log or clock that calls it back gets no answer. It lives in memory, so a restart ends every conversation. The binding suite runs every shared conversation case with both engines and compares them over 60,000 random calls, with broken clocks and verifier faults mixed in.

## Disclosure in the Rust host

`Declassifier(..., engine="rust")` lets the compiled [disclosure gate](host/src/disclosure.rs) alone decide what one agent may tell another ([#132](https://github.com/tyree88/ephemeral-agents/issues/132)). Rust holds the evidence, decisions, delivered answers and findings, computes the answer and writes each record. Python verifies the channel, checks the message shape and formats the reply. Rust calls Python for each record, for the clock and for the host's own release check. The Python engine stays the default.

The rules are the ones in [`Declassifier`](../authorization.py), in the same order. Four things differ:

- **An approval waits for its record.** If the log refuses it, nothing is proposed, delivered or recalled, and the caller gets the generic denial. A withheld or expired answer stays closed, and its record is written before any later one. The Python engine still changes state first and shows the log's error ([PFL-188](../PITFALLS.md#rust-authorization-core)).
- **Numbers are 64-bit.** A larger value, parameter or bound is refused with `ValueError`. Nothing is rounded.
- **A clock reading of 2^53 seconds or more is unusable.** Past it a float skips whole seconds, so old evidence could pass as fresh.
- **Times come back as floats**, so `observed_at` is `0.0` where an integer clock gave `0`.

The disclosure gate keeps its state behind the same [lock](host/src/gate.rs) as the host: one call decides at a time, at one reading of the clock. A release check, log or clock that calls it back gets an error, which counts as a refusal. Only `True` from the release check releases the answer. Everything is in memory, so a restart loses the history that the inference limit counts.

The binding suite runs every shared case with Rust, makes any Python rule fail the test if it runs, and compares both engines over 240,000 random calls with broken clocks and changing policy. After you build the extension [as above](#run-the-protected-tool-with-rust):

```sh
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py -k RustDisclosure -k RustDeclassification -k RustCollaboration
```

Not here yet: facts that span several sources, and storage. The delegation example publishes its findings through the host, as [Publishing a finding](#publishing-a-finding) describes.

## Decision contract

The trusted host verifies the channel and supplies the caller, phase, requested action and exact resource. It resolves the handle to a current metadata read assignment or supplies `None` for an unknown handle. The host supplies finite seconds on the same clock for both time values. Verification or state outages must block access at the host.

1. Reject an unknown assignment. At release, check the recipient before the worker. Both phases check the worker before considering expiry.
2. Preserve the first terminal state. When an active assignment reaches its deadline, return `Deny` with `Expired` and `Some(Transition::Expire)`. An already expired assignment has no new transition.
3. Match `metadata.read` and the approved resource exactly. Only `Allow` admits the specific phase. Keep denial details inside the host.

The Rust tests separately check invalid host inputs that fall outside the reference comparison. Nonfinite time cannot admit an active request. Malformed approved aliases or a recipient different from the worker cannot grant access.

## Where the host is still required

Serialize lookup, evaluation, transition and decision recording with cancellation. Release the lock for provider I/O. Verify identity again and load current state for release. A read admitted at 15 seconds and cancelled at 20 must see `Cancelled` at 25. Reusing the original active facts at 25 would still yield `Allow`. The [native test](src/tests.rs) demonstrates both outcomes.

The [shared Python suite](../tests/test_authorization.py) covers approval retries, audit redaction, channel binding, cancellation, late release and outages (PFL-008 through PFL-013). Separate CI jobs check decision parity and the optional binding. Python still enforces access to the provider.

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

The tests inspect the bytes before checking the restricted audit reason. An independently approved peer still reads successfully. A copied handle, changed resource, attempted override or cancelled retry adds zero reads. Losing identity or authority after admission withholds the result. The Rust test also observes the compiled host hold the assignment active, then cancelled.

The synthetic provider uses a temporary file on macOS or Linux. The host opens it after the clients start, removes its directory entry and retains the open descriptors. The client tries the original pathname and a readable decoy. This checks the fixture's file access boundary. Production deployments still need independent controls over credentials, other routes and host privileges. These tests use in-memory authority. [Persistent Authorization and Recovery](https://github.com/tyree88/ephemeral-agents/milestone/7) tracks SQLite verification separately.

To challenge the tests in a disposable copy, remove `check("release")` from [MetadataTool.invoke](../authorization.py) and rerun the two commands. The protected client test must fail on disclosed bytes. In a fresh copy, remove `self.path.unlink()` from the test fixture. The direct access test must detect the exposed file. Neither control is available through the application API.
