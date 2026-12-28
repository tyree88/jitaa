# Rust M10 · Controlled cutover and rollback

[Issue #142](https://github.com/tyree88/ephemeral-agents/issues/142) · [Build plan, M10](../BUILD_PLAN.md#m10--switch-the-default-and-retire-duplicate-enforcement) · [Architecture decision](adr/0001-trusted-runtime.md) · [Rehearsal](../tests/cutover_rehearsal.py)

A trusted host switches between the Python engine, which is the previous compatible build, and the Rust candidate. The switch goes in both directions with one rule: **the active authority is retired, and confirms it, before the other one starts.** A request never changes engines. The engine that admitted it decides its release, and a retired engine releases nothing.

This page covers the in-memory host on synthetic work. [What is not covered](#what-is-not-covered) lists the rest.

## The contract

Both engines have the same two calls. Python has them on `Authority`. Rust has them on the [host](../rust/host/src/retire.rs), and `Authority(..., engine="rust")` passes them through. The shared cases compare their answers, states and records. Two things differ and change no answer: a repeated `retire` reads the clock once on Rust and not on Python, and the text of the `TypeError` below is each engine's own.

| Call | What it does |
| --- | --- |
| `authority.retire(abandon=())` | Stops the authority for good. One clock reading ends every open assignment: it is `revoked`, or `expired` if it had lapsed. No approval and no retry of an approval is accepted again. Returns `None` only when no call that this authority admitted is in flight, every store call that it allowed has reported, no store that was asked still owes an answer about a write, and no record is owed. Otherwise it raises `Unconfirmed`, and it is safe to call again. One case is outside what it can see: [a commit that failed on a store with no `revoke`](#when-retirement-is-uncertain). |
| `authority.unsettled()` | Returns what is not settled, as lists of request IDs under `invoked`, `committing`, `late`, `failing`, `fences`, `asking` and `ending`, the phases of the records under `owed`, and the `restrictions` in force. It holds no handle. `retire` waits for `invoked`, `committing`, `late` and `owed`. The other lists are for reading: after a confirmed retirement `ending` can still name a write that its store refused and whose call has not returned. It lists nothing of a preapproval, a case, an offer or a read pool, and nothing that a mediator of messages, a disclosure gate or a commission holds: see [What the switch does with other state](#what-the-switch-does-with-other-state). |

The records of a retirement are `retire`, then one `revoked` or `expired` for each assignment in the order of issue, all with the same time and with no principal. Every existing rule then applies to the ended assignments: a read or a write with an old handle is denied with `revoked` before the provider or the store is called, a held result is withheld at release, and a commit that returns after the end has its receipt quarantined. A retired authority also issues nothing under a preapproval, lets no offer be taken, and lets no owner make or withdraw an offer: each is denied, and its list of cases is empty.

`retire` raises `Unconfirmed` with one of three messages, and changes nothing back:

| Message | Meaning |
| --- | --- |
| `Access ended, but a write may still land` | A commit was allowed before the end and its store call has not reported, or a store that was asked has not answered whether the write landed. This includes a commit that an earlier closure, surrender, restriction or suspension stopped waiting for, also when an interrupt stopped that ending while it kept the failure. |
| `Access ended, but a call is still in flight` | A call that this authority admitted has not returned. |
| `Access ended, but its record is not written yet` | The log refused a record of the retirement or of a kept failure. |

`abandon` names the request IDs of calls that will never return, for example because their client process is gone. Each is kept as a failure with a `failed` record. A commit that was already allowed is never abandoned, because only its store knows whether it landed.

Four other errors mean that nothing was confirmed:

- A clock without a usable reading raises `ValueError("Invalid authority time")` on the first call, and nothing changes: the authority is still live.
- An `abandon` that is not a collection of request IDs as text raises `TypeError` before anything ends. One ID as bare text is refused too, because its letters would each be taken as an ID. An ID that cannot be written as text, such as a lone surrogate, raises `UnicodeEncodeError`, which is a `ValueError`, on both engines and before anything ends.
- `retire` called from the authority's own log or clock raises `ConnectionError("The host cannot decide")` on both engines and changes nothing. The retirement that was running goes on. On Rust the same error also means that an earlier decision was cut short and the host can decide nothing more.
- On a Rust authority, `retire` and `unsettled()` raise `ValueError("This authority has no Rust engine")` like every other call while a limit that Rust has its own copy of is changed on `Authority`, or a rule that Rust decides was replaced ([PFL-238](../PITFALLS.md)). Nothing ends and no record is written. The authority works again once the shipped value is back.

## Procedure

The steps are the same in both directions. Only the engine names change.

1. **Install the candidate: both packages from one build, in a new environment.**

   [`rust/package.sh`](../rust/package.sh) builds the [package](../rust/README.md#build-and-rehearse-both-packages) from the current commit and rehearses it in new environments ([#141](https://github.com/tyree88/ephemeral-agents/issues/141)). `D` is a new directory, and `<sha>` is the revision that you install:

   ```sh
   git clone https://github.com/tyree88/ephemeral-agents.git D/fresh && cd D/fresh && git checkout <sha>
   rust/package.sh D/pk     # Needs pypi.org, files.pythonhosted.org and crates.io once.
   python3 -m venv D/env
   D/env/bin/python -m pip install --no-index D/pk/package/ephemeral_agents-*.whl D/pk/package/ephemeral_authorization_python-*.whl
   ```

   - **Install both wheels from one build.** No Rust class starts on a pair from two builds that `rust/package.sh` made ([PFL-198](../PITFALLS.md)). Two builds from a checkout have no commit to compare.
   - **Use a new environment, and keep the package of the build you leave.** A plain `pip install` of another pair over an installed one exits 0 and changes nothing, for both wheels.

   The rehearsal on this page used a build from the checkout instead, as the [Rust guide](../rust/README.md#run-the-protected-tool-with-rust) does:

   ```sh
   python3 -m venv .venv
   .venv/bin/python -m pip install --no-deps ./rust/python
   ```

2. **Retire the active authority. Stop if it does not confirm.**

   ```python
   active.authority.retire()  # Raises Unconfirmed while anything is uncertain. See "When retirement is uncertain".
   ```

   Two things come first on the active side, and one can follow:

   - **Repeat a restriction or suspension whose call was interrupted.** If an interrupt such as Ctrl-C reached the caller of `restrict` or `suspend`, make that call again. The Python engine may not have applied it, and step 5 then finds nothing to carry over. The Rust host has applied it, and the repeat only adds a second `restrict` or `suspend` record. The rehearsal fails without the repeat when Python is the engine that retires.
   - **Revoke each open conversation**, if the host runs a mediator of messages. `retire` ends none, and the revocation is the only record of what went undelivered. See [What the switch does with other state](#what-the-switch-does-with-other-state).
   - **A store with no `revoke` needs one more step afterwards.** There `retire` confirms although a commit that failed, for example with a timeout, can still land. Settle each such write at the store before step 4. The row "`retire` returned `None`" in [that table](#when-retirement-is-uncertain) says how.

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

   **If this step raises `ValueError("This authority has no Rust engine")`, no engine is live.** The retired one stays retired. Something in the process changed a limit that Rust has its own copy of ([PFL-238](../PITFALLS.md)): `QUESTION_LIMIT` or `ESCALATION_LIMIT` on `Authority`. A Rust mediator and a Rust gate raise the same error with their own name for a limit of `Conversations` or `Declassifier`. Put the shipped value back and repeat this step, or repeat it with `engine="python"`. The rehearsal runs the first, for the authority.

5. **Apply the restrictions again, then bind each client again and approve again.** The next authority is new, so it knows no restriction or suspension of the retired one, and the switch does not carry them over. `unsettled()["restrictions"]` of the retired authority lists each one in force as `level/resource`. Before the first approval, give the next authority the same steward policy and restrict each one again, as a steward of it:

   ```python
   authority.stewards = stewards                  # The same (actor, level, resource) policy as before.
   for restriction in retired.unsettled()["restrictions"]:
       level, resource = restriction.split("/", 1)
       authority.restrict(steward, level, resource)  # `steward`: an actor of that policy for this level and resource.
   ```

   A suspension is applied again as a restriction. Every assignment of the retired authority has ended, so none is left to suspend, and its steward lifts the restriction on the new authority when it no longer applies. **If this step is skipped, the next engine approves on a resource that was restricted**: nothing checks it. The rehearsal applies a restriction and a suspension again in both directions, and the approvals are denied as before until each is lifted.

   **What the retired side issued and counted is not carried over either.** Read it from the retired logs and give the next side less. The records are the same on both engines:

   | The next side would otherwise | Before the first request, give it | Read from the retired log |
   | --- | --- | --- |
   | Issue a second assignment under a preapproval that already issued its one | A `preapproved` policy without that worker and resource | Each `request` record with reason `approved`: its `principal` and `requested_resource` |
   | Approve reads that a pool no longer had | `organization_reads`, and each owner's pool, less what was spent | The `invoke` records with reason `approved`. For an owner's pool, those whose `assignment` that owner approved |
   | Answer a second question about a protected source, which with the first answer gives the value away | A disclosure gate with no `policy` entry for that source | The gate's log: each `collect` with reason `approved`, whose `decision` names the `propose` record that has the `source`, and each `recall` with reason `approved` |

   **If a row is skipped, the next engine issues, reads or answers what the retired one had refused**: nothing checks it. The rehearsal runs each row in both directions and fails without it. For the pools it runs the organization's pool only.

   No handle of the retired authority works: the new one denies it with `unknown_assignment` and calls neither the provider nor the store. No reference of a case, a conversation, a disclosure decision or a piece of evidence works either.

6. **Keep both logs, and keep the retired one writable.** The retired authority's `events` and the new one's together hold every decision. The retired log can still grow after `retire` returned: a call that was abandoned and returns after all gets its `release` record with reason `revoked` (for a write, the store then sees `prepare, abort` and keeps its value), and a commit that its store refused and that returns anyway gets `commit` with reason `quarantined`. In memory both logs are lost when the process exits.

### What the switch does with other state

`retire` and `unsettled()` are about the assignments, calls and writes of one authority. This table is everything else that a host can hold when it switches: what ends it, what is dropped, and what the next engine would allow again unless step 5 takes it away. Each row was run on both engines and in both directions. The last column says where.

| State | What the switch does with it | On the next engine | Run |
| --- | --- | --- | --- |
| **A preapproval** (`preapproved` policy of the authority) | `retire` ends the assignment it issued. The retired authority answers a further request with `approval_denied`. | **It is new and issues one more assignment**, unless step 5 leaves that worker and resource out. | Rehearsal. It fails without the step, both directions. |
| **A worker's case for broader authority, pending or offered** | `retire` writes no record for it and `unsettled()` does not list it. On the retired authority an offer cannot be taken, made or withdrawn, and `escalations` is empty. A worker can still file a case there: it gets a reference and a `pending` record, and nothing can answer it. | The reference is unknown: `take` is denied with `unknown_case`. The worker files the case again and the owner decides again. **A case is dropped with no record of the switch.** | [Shared case](../tests/test_authorization.py) on both engines, and a probe |
| **A read pool** (`organization_reads`, `owner_reads`) | `retire` ends every assignment. Each keeps what it spent. | **It has spent nothing and has the whole pool again**, unless step 5 gives it what is left. | Rehearsal, the organization's pool. It fails without the step, both directions. |
| **A commissioned run** of the [delegation example](../examples/delegation/review.py): approved, started, or with its finding waiting for publication | With Rust one compiled host has every run, so one `retire` ends them all: a run that was approved and not started is refused at launch, a started run reads nothing, and a finding that waited is never published. With Python each run has its own authority: **retire each one**. The Python commissioner is host code and builds a new authority for a new proposal, so the host stops taking proposals itself. | It knows no run. A run is commissioned again there, and the M7 outcomes hold. | Rehearsal: a run retired before its read and one with its finding waiting, `(0,0,0)` and `(1,1,0)`. A run that was not started, and a new proposal on the retired side: a probe. |
| **An open conversation and its undelivered messages** (the mediator `Conversations`, its own object with its own engine) | **`retire` does not end it: the mediator still takes and delivers messages.** Step 3 ends it: with the client registry closed, no channel proves a worker and every call is denied with `unverified`. A message that was sent and not received is then gone with no record. So its owner revokes each conversation before step 2, and the `revoke` record has the count under `withheld`. | The reference is unknown: `unknown_conversation`. Nothing of the old conversation is delivered. The owner permits a new one, and current policy decides it. The clearance of an execution to retire ([P45](architecture-principles.md#p45)) is not carried: that execution stopped with the old registry. | Rehearsal, both directions |
| **A disclosure decision that waits for its recipient, evidence, and a retained finding** (the gate `Declassifier`, its own object with its own engine) | **`retire` does not end it: a recipient can still collect.** Step 3 ends it: `collect` is denied with `unverified`. A decision that waited is never delivered, and its 60 seconds run out. | All three are unknown: `unknown_decision`, `unknown_evidence`, and `not_established` for a retained finding. The reader records the evidence again. | Rehearsal, both directions. The retained finding: a probe. |
| **What each audience already knows about a protected source** (the same gate) | Nothing ends it and nothing lists it. | **The next gate has learned nothing and answers a question that the retired one refused with `inference_limit`**, unless step 5 gives it no policy for that source. | Rehearsal. It fails without the step, both directions. |

Anything else that the host set on the retired authority while it ran is the host's to set again, for example a settled context for a narrower operation ([PFL-121](../PITFALLS.md)). That was not rehearsed at a switch.

### Going back to the previous build

The rollback to the Python engine needs no install: steps 2 to 6 with `engine="python"` run on the pair that is installed, and that is what the rehearsal does. Going back to the previous build is a [switch between two installed builds](#switch-between-two-installed-builds), and the first command below is its install. `rust/package.sh` runs both commands: the first also from a mixed pair back to the pair of its own commit, and then the second, to Python alone. `OLD` is the `package` directory of the previous build:

```sh
D/env/bin/python -m pip install --no-index --force-reinstall OLD/ephemeral_agents-*.whl OLD/ephemeral_authorization_python-*.whl    # Without --force-reinstall, pip exits 0 and changes nothing.
D/env/bin/python -m pip uninstall -y ephemeral-authorization-python       # Or remove the extension only.
```

Without the extension, `Authority(..., engine="rust")` raises `ModuleNotFoundError` and the default engine is Python. That part was checked on this branch, in an environment that never had the extension. The in-memory logs are lost when the process stops (step 6).

### Switch between two installed builds

A running process keeps the modules it loaded, so a switch to another build stops the host process. The rule is the same, and the stop comes after the retirement:

1. Retire the active authority (step 2). **While it raises `Unconfirmed`, install nothing and leave the process running.** It admits nothing, and it is the only one that can still say what is in flight. On a store with no `revoke`, also settle each failed write there, as step 2 says.
2. Close its client registry (step 3). Then copy its logs, its `unsettled()["restrictions"]` and what step 5 reads out of the process. All of it is lost when the process stops.
3. Stop the process and wait until it has exited.
4. Install both wheels of the other build. Forward, use a new environment (step 1). Going back, use the command above with `--force-reinstall`. [Ask the environment](../rust/README.md#go-back-to-an-earlier-build) which build it holds.
5. Start the new host process on that environment. Then steps 4 to 6 as before: apply restrictions, spent pools and issued preapprovals again by hand, bind each client again and approve again.

[`installed_switch.py`](../tests/installed_switch.py) runs this with real processes: one host process for each build, its client processes, and the provider, the store and the clock in a third process that outlives both hosts and counts for itself. It runs the held read and held commit case of the rehearsal, forward into a new environment and back over the installed pair. It does not run step 5, because that case has no restriction, pool or preapproval.

`rust/package.sh` runs it in CI. CI checks out one commit, so the second pair there is **the same source with another commit written into its three files**. It is another build, not other code. With two real builds, run it from a folder that has the tests and no engine, such as `suite` in the directory of the package script, on an environment that has either pair:

```sh
cd D/pk/suite
EA_PREVIOUS=OLD EA_CANDIDATE=D/pk/package ../rust/bin/python -B -m unittest discover -s tests -p installed_switch.py -v
```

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

Do not start the other engine while `retire` raises. Access has already ended on the active one, so waiting costs availability. Read `unsettled()`, act as below, and call `retire` again. A confirmed retirement covers what the authority can see. The row "`retire` returned `None`" names the one case that it cannot see, which the operator checks by hand. The table is about one authority. [What the switch does with other state](#what-the-switch-does-with-other-state) covers the rest.

| `retire` raised | `unsettled()` shows | What to do |
| --- | --- | --- |
| `a call is still in flight` | The request IDs under `invoked` | Wait for the calls to return, then retire again. Their results are withheld. If a call will never return, retire with `abandon=[request_id]`. It is kept as a failure, and a result that still arrives late is withheld. |
| `a write may still land` | The request IDs under `committing` or `late` | Retire again. Each call asks a store that offers `revoke` to refuse the write, one question at a time for each write. It confirms when the store answers that it refused the write, which adds a `commit` record with reason `revoked`, or when the commit itself returns, which quarantines its receipt. A write under `late` is one that an earlier closure, surrender, restriction or suspension stopped waiting for. On a store with no `revoke`, only its own store call clears it: when that call returns or fails. `abandon` never clears a write. |
| `a write may still land`, and either the store offers no `revoke` and the call never returns, or the call has returned and `committing` or `late` still names the write | The same request ID on every call | No call confirms this case. The second form follows an interrupt on the Python engine between that write's commit check and its store's report, for example while the log took the record of the commit check. The tool aborted the write, or the write landed and only its receipt was lost, and the authority still lists it. It is under `late` once a later closure, surrender, restriction or suspension stopped waiting for it. On the Rust engine the same follows when a host that drives the steps of a write itself reports its commit while a limit is not Rust's own: the report is refused with `ValueError`, and the write stays listed until that host reports it again. The protected tool of this repository runs a whole write in one compiled call and has no such step. Stop the host process, so nothing in it can still deliver the commit. **That does not stop a commit that a store outside the process already took** ([PFL-264](../PITFALLS.md)): the write can still land after the next engine has written, and a check that finds no effect does not show that none will come. So have the store finish or refuse that request ID first, check its effect and record what you find. Then start the other engine. While the store can do neither, do not start it. This step is manual and has no test. |
| `retire` returned `None`, and the store offers no `revoke` | Nothing | **This confirmation does not cover a write whose commit failed. Before the other engine starts, have the store finish or refuse every write that the retiring log shows as failed, or cannot show as settled, then check its effect.** A check alone is not enough: the store can still apply a write after a check that found nothing ([PFL-264](../PITFALLS.md)). While the store can do neither, do not start the other engine. The writes are every write with a `failed` record, and every write with a `commit` record and reason `outcome_unknown` that no later `committed` or `revoked` record settles: the Rust host writes that one for a [named effect](../rust/README.md#named-effects). The next engine knows no effect name, so it would allow the same effect again. After an interrupt reached the host on the Python engine it is also every write whose commit check was allowed: a `release` record with reason `approved` and operation `metadata.write`. A commit whose store call failed, for example with a timeout, is kept as `failed`. On a store with no `revoke` nothing can ask what became of it, so the authority waits for nothing, and the store may still apply the write after the other engine has written. An interrupt on the Python engine while that failure is kept can lose the `failed` record. The write then has the two records of a write that committed, `invoke` and `release`, and the log cannot tell them apart, so both are settled at the store. The Rust host keeps the record. No code checks this, and no test covers it. A probe on both engines showed the first part: `retire` returned `None`, `unsettled()` was empty, and the value appeared afterwards. The [third review](https://github.com/tyree88/ephemeral-agents/pull/242#issuecomment-8000110073) showed the lost record, and its script prints the same on this revision. |
| `TypeError` | Nothing | Nothing has ended. Pass `abandon` as a list of request IDs, each as text, and never one ID as bare text. |
| `ConnectionError: The host cannot decide` | Not readable from the log or the clock | Nothing was confirmed by that call. Call `retire` from the host's own code, never from the log or the clock. If it raises this from there, the Rust host can decide nothing more, and allows nothing. Stop the host process, so nothing in it can still deliver a commit, and check the store as in the row for a call that never returns. Then start the other engine. That last case was read in the code and not rehearsed. |
| `its record is not written yet` | The phases under `owed` | Restore the log, then retire again. The owed records are written oldest first, before any later one. |
| `ValueError: Invalid authority time` | Nothing | Nothing has ended. Repair the clock, then retire. |
| `ValueError: This authority has no Rust engine`, from a Rust authority | Not readable: `unsettled()` raises the same | Nothing has ended, and the authority allows nothing while it raises this: every call does. Put back the limit that was changed on `Authority`, or take away the rule that a subclass replaced, then retire again. A store's answer about a write that arrives meanwhile is not taken, and the next `retire` asks the store again. If the value cannot be put back, stop the host process and check the store as in the row for a call that never returns. Then start the other engine. That last case was not rehearsed. |
| An interrupt, such as Ctrl-C, reached the caller | Whatever is left | Retire again, and act on what it raises. The engines differ in two places. **Between two endings of a retirement:** the Python engine leaves the later assignments open until the repeat, which ends them before it confirms. The Rust host ends them all in one call. **While a closure, surrender, restriction or suspension gives a slow commit up:** the Rust host has applied that ending and written its records. The Python engine has not: the assignment is still active, and a restriction or suspension is not in force and not under `restrictions`. **Repeat an interrupted restriction or suspension before you retire** (step 2). Without the repeat, step 5 has nothing to carry over and the next engine approves on that resource: the rehearsal shows it for both, when Python retires. An interrupted closure or surrender needs no repeat, because the retirement ends every assignment. On both engines the write stays under `late`, and `retire` raises `a write may still land` until its store call reports, as in the row above. On the Python engine an interrupt while the failure of that write is kept can lose its `failed` record: it is owed when the interrupt came in the log, and lost when it came in the clock reading or at another step of keeping it. If the store call then fails too, the log has no outcome record for that write: see the row "`retire` returned `None`". |
| `NotImplementedError: SQLite retirement API required` | Not applicable | The SQLite authority refuses retirement. See [What is not covered](#what-is-not-covered). |

## Recorded runs

Revision: this change on base `a150338`, with the stack of [PR 237](https://github.com/tyree88/ephemeral-agents/pull/237) (`f633499`) and the head of [PR 248](https://github.com/tyree88/ephemeral-agents/pull/248) (`9f272f8`) merged in. Host: macOS 26.6.2 on arm64 with 10 cores, Python 3.12.3, rustc 1.97.0. Each extension was built in release mode from the revision it ran on. The machine ran other work throughout: the one-minute load average was between 93 and 95 at the full rehearsal run on this revision. Each run used real client processes ([`LocalWorker`](../tests/scenario.py)) behind [`workers.Host`](../src/workers.py), one synthetic provider and one synthetic store shared by both engines.

### Both directions

`cutover_rehearsal.py` ran 24 tests, 12 in each direction, and all passed. The table gives what each direction observed. The two columns are equal, except where a row says what the retiring engine had applied.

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
| A restriction, and in a second run a suspension, whose call an interrupt stopped while it gave a slow commit up | The retiring Python engine listed none under `restrictions` after the interrupt, and the one after the repeat of step 2. The switch was refused with `a write may still land` until the commit reported. After step 5 the next engine denied a new approval until the restriction was lifted. With the repeat left out, the next engine approved at once: both tests fail with `PermissionError not raised`. | The retiring Rust host listed it after the interrupt already. The repeat added one `restrict` or `suspend` record. The rest is the same, and these two tests pass without the repeat. |
| A preapproval that had issued its one assignment, which its owner then closed | The retiring engine refused a second request with `already_issued`. With that worker and resource left out (step 5), the next engine refused it with `not_preapproved` and issued one assignment to the peer, which read once. With the step left out it issued a second assignment: the test fails with `PermissionError not raised`. | The same |
| A read pool of two, with one read spent | Given the one read that was left (step 5), the next engine approved one read and refused the next approval. Given the whole pool, it approved that one too: the test fails with `PermissionError not raised`. | The same |
| An open conversation with questions sent and not received | The authority retired and the mediator still took a second question. Its owner revoked the conversation, and the record has `withheld: 2`. After the switch the old mediator denied a message on an old channel with `unverified`. The next mediator denied the old reference with `unknown_conversation` and delivered nothing of it. A newly permitted conversation delivered its question. No record holds the text. | The same |
| A protected source that one audience had an answer about, and a decision that waited for its recipient | The authority retired and the recipient still collected the first answer. The retiring gate refused the second question with `inference_limit`. After the switch it denied the waiting decision on an old channel with `unverified`. The next gate answered `unknown_decision` and `unknown_evidence`. With no policy for that source (step 5) it refused the second question with `not_permitted` and answered a question about another source. With the step left out it approved the second question: the test fails. | The same |
| A limit of a case changed on `Authority`, so that the Rust engine refuses every call | Step 2 confirmed on the Python engine. Step 4 raised `ValueError: This authority has no Rust engine`, no second authority was built, and the retired Python authority denied an approval: no engine was live. With the shipped value back, the same steps ran through. | Step 2 raised that error, and so did `unsettled()`. Nothing ended and no record was written. With the shipped value back the Rust authority read again with its old handle, and the switch then ran through. |
| A commissioned run of the retiring engine, retired before its read and, in a second run, with its finding waiting for publication: provider reads, releases, findings | `(0,0,0) (1,1,0)`. Each retirement confirmed. | The same |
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

The M7 runs use the trusted host that the [delegation example](../examples/delegation/review.py) has for each engine since [#131](https://github.com/tyree88/ephemeral-agents/issues/131): `Commissioner` builds one Python authority for each run, and [`RustCommissioner`](../examples/delegation/rust_review.py) gives every run one compiled host, which also decides which worker a channel proves. Nothing is replaced, and a run stops with `wrong engine` if its authority is not of the engine asked for. Before the merge of that stack the rehearsal bound `engine=` into the example's `Authority`. On the merged example that fails with a `KeyError`, because the Python example now reads the Python engine's own state.

**The audit of the new cases**, as phase and reason, Python to Rust. Rust to Python has the same records with the engines exchanged, except in the restriction and the suspension run, where the retiring Rust host also has `failed retry_permitted` before the first `restrict` or `suspend`, and a second `restrict` or `suspend` for the repeat:

```text
restriction   retired: approve · invoke · release · restrict · revoked · retire · commit quarantined
              next:    restrict · lift · approve · invoke · release
suspension    retired: approve · invoke · release · suspend · suspended · retire · revoked · commit quarantined
              next:    restrict · lift · approve · invoke · release
preapproval   retired: approve · request · invoke · release · cancelled · request already_issued · retire
              next:    request not_preapproved · approve · request · invoke · release
read pool     retired: approve · invoke · release · retire · revoked
              next:    approve · invoke · release
conversation  retired: permit · ask · ask · revoke · ask unverified
              next:    ask unknown_conversation · permit · ask · deliver
disclosure    retired: propose · collect · propose inference_limit · propose · collect unverified
              next:    collect unknown_decision · propose unknown_evidence · propose not_permitted · propose · collect
```

A record with no reason shown has `approved`. In the restriction and the suspension run the Python engine has no `failed` record for the write: the interrupt came in the clock reading that dates it, which is the lost record of the table above.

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
- **Memory.** Peak resident memory of the Rust host was 1.67 to 2.00 times Python's in all five mixed pairs, 112 to 115 MB against 56 to 67 MB, above the 1.20 ceiling. It does not come from retirement: the base revision `c85a5b2` with its own extension, without this change, measured 108.3 MB in the same mixed trial. The [M4 decision](rust-m4-decision.md) recorded 1.02 for the earlier binding at one worker. The cause was found later, and part of it is fixed.
- **Memory after the fix.** The binding built a new Python string for each field name and each fixed value of every record. For 10,000 approvals it held 140,000 name objects against 14 in Python. Records now share them. The same trials ran at one worker on `9d30918` and on that commit with the fix, six pairs each, every trial in a fresh process, with a one-minute load average between 5.0 and 9.6 on 10 cores:

  | Trial | Rust before (MB) | Rust after (MB) | Python (MB) | Ratio before | Ratio after |
  | --- | ---: | ---: | ---: | ---: | ---: |
  | Mixed | 119.8–124.7 | 88.4–93.3 | 65.7–68.2 | 1.80–1.86 | 1.32–1.38 |
  | Cancellation | 145.0–149.9 | 102.8–106.6 | 71.8–75.7 | 1.98–2.07 | 1.42–1.47 |

  **This still misses the 1.20 ceiling**, as [the five pairs](#the-five-pairs-of-the-m4-budget) confirmed later. What is left is mostly in the compiled host. A host with 11,000 approvals like those of the trial keeps 20.3 MiB, of which 14.3 MiB are the nodes of the tree that holds them: 7.3 MiB of approvals and 7.0 MiB of empty room, because approvals are only added at the end. Their text takes another 3.9 MiB and the lookup tables 2.1 MiB. The Python heap at the end of a trial is 3.9 MiB larger than with the Python engine in the mixed trial and 8.9 MiB in the cancellation trial, because every record still has its own copy of names such as the worker and the resource. Those are not interned like the field names: Python 3.12.3 never frees an interned string.

### The five pairs of the M4 budget

The complete [M4 recipe](rust-m4-results.md#reproduce) ran with no other build or test on the machine: on `dev` at `0d14475`, on `cb8375c` (interpreter-lock repair), and on `f296d86` (compact host storage, fixed permission-string reuse per host, and interned worker attribute/method lookups). All three ran on macOS 26.6.2 on arm64, 10 cores, Python 3.12.3 and Rust 1.97.0. The one-minute load at the start was 4.3 (`0d14475`), 5.6 (`cb8375c`), and 4.6 (`f296d86`), rising to 11–19 during the 100-worker trials. Every trial passed the benchmark's own checks, with equal work on both engines. Median of five paired ratios, Rust divided by Python, with the pairs that missed in parentheses:

| Threads | Metric | Limit | `0d14475` | `cb8375c`, lock repair | `f296d86`, compact + cache |
| ---: | --- | ---: | --- | --- | --- |
| 1 | Read p95 | ≤ 1.10 | 0.95 · pass | 0.96 · pass (3) | 1.01 · pass (4) |
| 1 | Cancel p99 | ≤ 1.10 | 0.99 · pass (5) | 1.09 · **inconclusive** (1, 2) | 0.77 · pass (3) |
| 1 | Attempts/s | ≥ 0.90 | 1.04 · pass | 1.03 · pass | 0.95 · pass (4) |
| 1 | Peak RSS | ≤ 1.20 | 1.35 · **miss** (all) | 1.37 · **miss** (all) | 1.03 · pass |
| 10 | Read p95 | ≤ 1.10 | 2.57 · **miss** (all) | 0.96 · pass | 0.66 · pass |
| 10 | Cancel p99 | ≤ 1.10 | 1.70 · **miss** (all) | 0.40 · pass (1) | 0.39 · pass |
| 10 | Attempts/s | ≥ 0.90 | 0.37 · **miss** (all) | 1.10 · pass | 1.51 · pass |
| 10 | Peak RSS | ≤ 1.20 | 1.35 · **miss** (all) | 1.37 · **miss** (all) | 1.04 · pass |
| 100 | Read p95 | ≤ 1.10 | 17.42 · **miss** (all) | 1.46 · **miss** (all) | 1.29 · **miss** (all) |
| 100 | Cancel p99 | ≤ 1.10 | 13.94 · **miss** (all) | 0.28 · pass | 0.40 · pass |
| 100 | Attempts/s | ≥ 0.90 | 0.05 · **miss** (all) | 1.04 · pass | 1.13 · pass |
| 100 | Peak RSS | ≤ 1.20 | 1.36 · **miss** (all) | 1.32 · **miss** (all) | 1.04 · pass (1) |

**Verdict: the original M4 budget is NOT passed (100-thread `Read p95` remains a `miss` at `1.29×` vs. `≤ 1.10×`), and Python remains the default engine (`engine="python"`) until [#143](https://github.com/tyree88/ephemeral-agents/issues/143)'s separate route, retirement, and recovery gates are met.** On `2026-12-26`, the maintainer (`tyree88`) recorded a **narrow exception for the 100-thread `Read p95` tradeoff on this synthetic M4 reference workload only** (`+3.91 ms`, `12.70` → `16.61 ms`, alongside overall p99 improving `95.02` → `23.49 ms`, faster cancellation, near-parity peak RAM, and `+13%` throughput). Every other M4 threshold remains intact, and this exception does not switch the default.

- **Memory (within budget):** Peak RSS passes `≤ 1.20×` at every concurrency level (`1.03×` at 1 thread, `66.83` vs. `64.91 MiB`; `1.04×` at 10 threads, `67.41` vs. `64.80 MiB`; `1.04×` at 100 threads, `71.27` vs. `68.41 MiB`, 4 of 5 pairs passing). Unbudgeted cancellation Peak RSS also dropped to `1.05×–1.07×` (`73.20–79.12` vs. `69.70–73.97 MiB`).
- **Read p95 with 100 threads (recorded `miss`, `1.29×`, narrow reference-workload exception):** On `f296d86`, absolute successful-read p95 is **`16.61 ms` on Rust against `12.70 ms` on Python (`+3.91 ms`)** (p50 `6.39` vs. `4.35 ms`; p99 `22.90` vs. `18.23 ms`; range `1.19×–1.55×`, all 5 pairs above `1.10×`). In the exact same 100-thread trials, overall attempt latency is faster on Rust (`All µs` p95 **`17.04 ms` vs. `26.60 ms`**, p99 **`23.49 ms` vs. `95.02 ms`**), throughput is higher (`12,706` vs. `11,198` attempts/s, `1.13×`), and an ending took `0.71 / 5.09 / 8.73 ms` (p50 / p95 / p99) against Python's `67.87 / 108.22 / 117.84 ms`. Stage profiling supports CPython GIL/IPC scheduling redistribution (Python's starved cancel thread parking pending worker threads off-CPU while Rust keeps all 100 threads active) as a **plausible explanation on this synthetic local-process workload, not a causal guarantee across deployments**.

**What the repairs changed.**
- **`cb8375c` (interpreter lock):** The binding let go of Python's interpreter lock for every call into the host. A thread then took it again for its clock and its log while it held the host, and every other thread waited for both. Now a call lets go only while it waits for its turn on the host or for a commit, it has its turn before it asks for the interpreter lock again, and it looks for its turn by itself every 20 ms (PFL-207 and PFL-268 in [PITFALLS.md](../PITFALLS.md#rust-authorization-core)). The standalone service has no interpreter and was not measured here.
- **`f296d86` (compact host + per-host record strings):** `rust/host` replaces the append-only `BTreeMap<u64, Approval>` with 256-entry chunked `Approvals`, compacts `Approval` to 136 bytes on arm64 (boxing rare `Extra` fields out of line, storing raw `[u8; 32]` handles and `[u8; 12]` references with strict lowercase hex decode, and seeding an immutable `Host::strings` interner once from `permissions`), and nests `RequestIndex` by owner. `rust/python` adds a per-`Host` immutable `HashMap<String, Py<PyString>>` seeded once via `PyString::new` from `permissions` and fixed operations (freed with the host rather than globally interned on Python 3.12.3, and never grown on caller input) and uses `intern!` for `Client`'s `instance_id`/`proves` lookups.

**Closes under contention, through client processes.** [`revocation.py`](../rust/bench/revocation.py), the run of [#130](rust-m6-races.md#revocation-latency), was repeated on all three commits ([`0d14475`](../rust/bench/m10-revocation-0d14475.jsonl), [`cb8375c`](../rust/bench/m10-revocation-cb8375c.jsonl), [`f296d86`](../rust/bench/m10-revocation-f296d86.jsonl), printed by `revocation.py --table`). Close p99, Rust divided by Python, median of five pairs:

| Workers | `0d14475` | `cb8375c`, lock repair | `f296d86`, compact + cache |
| ---: | --- | --- | --- |
| 1 | 0.85 · pass (3) | 0.93 · pass | 0.74 · pass (`17.6` vs. `28.0 µs`) |
| 10 | 1.84 · **miss** (all) | 0.41 · pass | 0.47 · pass (`371.4` vs. `897.5 µs`) |
| 100 | 12.81 · **miss** (all) | 0.31 · pass | 0.16 · pass (`3.48` vs. `21.10 ms`) |

**An ending by a thread of its own.** In the trials above the threads end their own assignments and pause at pipes. In a probe that is not in the repository, 100 threads called `authorize` without a pause for three seconds while an owner's thread ended other assignments. One to three runs with other work on the machine, so read them as sizes only:

| Log | `0d14475` | `cb8375c`, repaired | Python engine |
| --- | --- | --- | --- |
| In memory | median 0.6 ms, longest 5 ms | median 1.0 ms, longest 6 ms | median 4 ms, longest 100 ms |
| One flushed line for each record | median 0.6 ms, longest 5 ms | median 1.0 ms, longest 16 ms | median 294 ms, longest 998 ms |

The longest ending is the least stable number. On a busier machine a reviewer measured 45 to 131 ms with the log in memory.

With the log in memory, the busy threads made 133,000 calls on `0d14475`, 146,000 on `cb8375c` and 943,000 on the Python engine. So with threads that do nothing but decide, the Rust engine is still much slower. The table uses the `Authority` class. Threads that call the bare binding, with a flushed line for each record, press harder: an ending then took 10 to 31 ms at the median and up to 0.33 s.

`python3 -B rust/bench/report.py < rust/bench/m10-0d14475.jsonl`, `m10-cb8375c.jsonl`, and `m10-f296d86.jsonl` print the complete tables.

### Between two installed builds

Real builds of two commits, each from `git archive`: earlier `0399309` ↔ `337944e`, and repeated for `b470a08` (`dev`) as the previous build and `f296d86` (compact host + per-host record strings) as the candidate, each built cleanly with `rust/package.sh`. Run on macOS 26.6.2 on arm64 with Python 3.12.3, Rust 1.97.0, setuptools 84.2.1, maturin 1.16.0, and Node 26.7.0. Both directions passed (`installed_switch.py`: 2/2 OK, `provider reads: [1, 0, 1, 1]`, `store: ["prepare", "commit", "prepare", "commit"]`, held commit quarantined, held read revoked, old handles denied with `unknown_assignment`). The host process told the commit of all three of its files, and that they come from its environment:

| Observation | `0399309` → `337944e` | `337944e` → `0399309` |
| --- | --- | --- |
| Switch tried with a read and a write held | Refused: `a write may still land`, then `a call is still in flight` once the write had landed. Each time the old process still ran, it refused a new approval, and nothing was installed or started. | The same |
| Old process before the next install | Exited with 0 | The same |
| Reads counted at the provider: before the end, old handle, fresh approval, peer | `1, 0, 1, 1`, and one for the held read, whose client got a denial | The same |
| Results that a client got | 3 of the 4 reads, and 1 of the 2 write receipts | The same |
| Steps counted at the store | `prepare, commit, prepare, commit`. None for the old write handle. | The same |
| Records of the two hosts against these counts | Every provider read and store step has one admitting host, and those of the old host all come first. No request ID is in both logs. | The same |

The two builds kept the same records, with the held read and the held write in either order as [above](#both-directions). The pair with another commit stamp gave the same. No other difference between the builds shows in this case.

**What an ignored refusal does.** In a probe outside the tests, the old host process was killed while `retire` raised `a write may still land`, and the next build was started. The next host wrote `new`. The store then finished the commit it had taken from the old host: the value was `old`, with the steps `prepare, prepare, commit, commit`. The process was gone, and the write still landed.

## What is not covered

- **Persistence.** The SQLite authority refuses `retire` with `NotImplementedError("SQLite retirement API required")` and ends nothing, because a retirement there must be recorded in the store for every generation that opens it. That is [#139](https://github.com/tyree88/ephemeral-agents/issues/139). The shared retirement cases are skipped on SQLite, and one SQLite test checks the refusal.
- **The rest of the rehearsal across two installed builds.** [One case](#between-two-installed-builds) ran with a stop of the process: a held read and a held commit, stale handles and fresh approvals. The other cases switch engines inside one process on one build. So step 5, the mediator, the gate and an interrupt were not run across two builds, nor were the service and its clients. The two real commit pairs were run by hand. A successful local packaging and rollback rehearsal does not establish production readiness across every route; switching the default waits on [#143](https://github.com/tyree88/ephemeral-agents/issues/143)'s separate route, retirement, and recovery gates.
- **The build of a service.** An installed pair of wheels compares its commits. The standalone service and its clients compare only the version of their protocol, so a service of another commit starts and nobody is told. It decides everything itself, by the rules of its own commit. [What was tried](../rust/README.md#build-and-rehearse-both-packages).
- **One live writer is a procedure, not a lock.** Two in-memory authorities do not know each other. The rule holds because the switch calls `retire` first and builds the next authority only after it returns, as `cutover()` in the rehearsal does. A host that builds a second authority without retiring the first is not stopped, and it sees nothing: in a probe with two live authorities on one store, in all four engine pairs, three writes were all allowed, with no denial and no record of the other authority in either log.
- **A store that cannot refuse a write.** Two manual steps in the table above have no code and no test: a commit whose call never returns, and a commit whose call failed and that the store applies later. In both the next host can write first, and the old write then replaces its value.
- **Nothing that the retired side learned is carried over.** Step 5 applies restrictions and suspensions again by hand, leaves out the preapprovals that issued, reduces the read pools and takes the answered protected sources out of the next gate's policy. Nothing checks that any of it was done, and each skipped part lets the next engine allow what the retired one had ended or refused. Whether `retire` should hand this state to the next authority in code is an open design point of [#142](https://github.com/tyree88/ephemeral-agents/issues/142): it needs a new call on both engines, on the mediator and on the gate.
- **The mediator and the gate have no retirement of their own.** `retire` and `unsettled()` belong to the authority. What ends a conversation or a waiting disclosure at the switch is the closing of the client registry in step 3, and the only record of it is a revocation that the owner makes first. A host that keeps the old registry open keeps them live.
- **The Python commissioning example has one authority for each run.** Each is retired by itself, and the example's commissioner goes on building authorities until the host stops it. The owner pools of step 5, a run that was never started, a retained finding and a settled context were not in the rehearsal: the first and the last were not run at a switch at all, the others in a probe only.
- **An interrupt on the Python engine.** An interrupt while a failure is kept can lose its `failed` record ([PFL-184](../PITFALLS.md)). An interrupt between a write's commit check and its store's report leaves the write listed for good, though its store call reported. An interrupt in a restriction or suspension that gives a commit up leaves it unapplied. All three are in the table above. The tests raise the interrupt from the log, the clock and the host's own steps, which is one point of each. The [third review](https://github.com/tyree88/ephemeral-agents/pull/242#issuecomment-8000110073) raised it at every point where CPython can deliver a signal, on the head before this one: the record was lost at 17 source lines and the write stayed listed at 30, and the end states were the ones in the table. That sweep was not repeated here.
- **A log or a clock that calls the authority from another thread.** `retire` refuses a call from the thread that is deciding. A log that waits for another thread which calls the host hangs the Rust host (PFL-201). It was not tried with `retire`.
- **The performance budget of the standalone service**, which adds a process and a transport. [The five pairs](#the-five-pairs-of-the-m4-budget) time the extension inside a Python process, and they miss the budget.
- **What the rehearsal uses.** Owner approvals, protected reads and writes, one preapproval, one read pool, one conversation, one disclosure gate and the commissioned runs of M7. Since #131 the Rust engine decides requests, cases and offers too. An offer that is taken, a handoff of a conversation and a recalled finding were not run at a switch. Nor was a Rust mediator or a Rust gate whose limit was changed: each refuses every call as the authority does, so its owner can revoke nothing before step 2 until the value is back. That was read in the code of PR 248.
- **Other launchers.** The Docker and SPIRE suites inherit the shared cases. They were not run for this change.
