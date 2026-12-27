# Foundational architectural principles

The design gives the organization control over objectives, permitted actions and limits. Within those limits an agent should be free to choose how to work. A trusted host checks each protected action, verifies the evidence and decides what may be disclosed. A worker can stay alive after losing access. A responsibility may continue after a worker exits, but a new execution must establish its own authority.

Use these principles when designing a change or reviewing a claim. The [architecture requirements](../ARD.md) define the trust boundary and decision rules. The [specification](../SPEC.md) defines observable checks. Use the [domain vocabulary](../CONTEXT.md) consistently.

Each entry ends with numbered test clauses, each one observable requirement. Status is computed from the tests tagged to those clauses. **Implemented** means every clause has at least one tagged test in this checkout. **Partial** means some clauses do. **Proposed** means none do. The [principles check](../examples/example-app/test/principles.test.mjs) fails when a heading or the counts below disagree with the computed status. A tagged clause shows that the local path observes that behavior within its trust assumptions. A proposal grants no permission and adds no work to the current milestone. A feature branch, simulation or passing local test alone cannot establish a production guarantee, and an implemented entry can still name work outside its clauses under **Still to prove**.

## Design decision and current implementation

[ADR 0001](adr/0001-trusted-runtime.md) adopts an application-managed local runtime as the design direction. The organization governs authority. The trusted application supervisor manages the runtime and workers. It may exercise only delegated rights. The runtime owns live enforcement, trusted adapters mediate provider access, and worker SDKs cannot authorize their own requests. An organization-managed host shared across applications remains a future option.

**Verified today.** The Python host checks protected reads and controls provider effects. A host can select the optional [Rust host](../rust/README.md#run-the-protected-tool-with-rust) instead. It then decides approvals, state changes, protected reads and writes, a worker's own status, surrender and discovery, and their records from its own state in the same process. The Python checks that remain can refuse a call and can never allow one ([which checks](../rust/README.md#run-the-protected-tool-with-rust)). On some routes Python or JavaScript still decides which worker asks, and Rust trusts that answer ([which routes](rust-m9-compatibility.md#what-still-runs-on-python-only)). It also decides a worker's requests under a preapproval, cases for broader authority and an owner's offers ([how](../rust/README.md#requests-cases-and-offers-in-the-rust-host)). The local SQLite fixture uses the Python host. So do the examples by default, except the [task demo](../examples/task/demo.py) and the [first protected tool](first-protected-tool.md), which always select Rust. The [separate Rust process](../rust/README.md#the-rust-host-as-a-process) and its Python and JavaScript clients have local suites that run in CI on `dev`. The [default switch](https://github.com/tyree88/ephemeral-agents/issues/143) is still open.

## How to read this register

Of the 47 principles, **6 are implemented**, **40 are partial** and **1 is proposed**, computed from their tested clauses. Each status applies only to the named behavior and deployment.

**Core and research layer.** The core is one worker, one assignment, one resource, from approval to end, checked at invocation and again before a read is released or a write commits. P09, P29, P33–P36 and P38–P43 form a research layer about how agents learn from and work with each other. The core claim does not depend on them. Every other principle serves the core.

The baseline is [merged revision ae302bd](https://github.com/tyree88/ephemeral-agents/commit/ae302bddebb4ccf853b671a76c3577086e436e5c). Read P01 with [P37](#p37) for the division between an agent's choices and the organization's authority. Start with [P29](#p29) for the next experiment. [Verification and open questions](#verification-and-open-questions) connects the design to reproducible checks.

| Decision | Principles | Boundary |
| --- | --- | --- |
| Who can commission and execute work? | [P01–P07](#p01), [P37](#p37) | A proposal, instance identity and active assignment answer different questions. |
| What can be retained or disclosed? | [P08–P14](#p08), [P36](#p36) | Verification establishes whether a claim is supported. Publication requires its own decision. |
| What can survive a deployment change or failure? | [P15–P22](#p15), [P25–P28](#p25), [P30–P32](#p30) | Reuse, restart, replay and recovery do not extend access. |
| What should an agent request or give up? | [P23–P24](#p23), [P29](#p29), [P38–P39](#p38) | The commission defines sufficient evidence. Policy determines the available routes. |
| How can agents work together? | [P33–P35](#p33), [P40–P42](#p40) | Authorize messages and operations separately. Evaluate combined effects across agents. |
| What persists between executions? | [P43–P45](#p43), [P47](#p47) | Preserve identity and obligations without inheriting another execution's grants or context. |
| What can change under a live assignment? | [P46](#p46) | Verify the approved definition and the implementation serving it independently. |

### Test clauses

A clause comes from the entry's test paragraph, or from a requirement its text states that the paragraph leaves out. `P39.2` names the second clause of P39 and links as `#p39-2`. Clause numbers are stable: add a clause at the end and never renumber or reuse one. A test claims a clause with a comment on the line directly above it: `# principle P39.2` in Python, `// principle P39.2` in JavaScript. Tag only a clause whose outcome the test asserts. A bare `P39` marks general evidence: the check runs it, but it covers no clause.

The [principles page](../examples/example-app/README.md#run-the-principles) shows each clause, its tests and the suites that run them: memory, SQLite, signed SQLite, the Rust binding and Docker workers. A shared case counts for every suite that inherits it unchanged or through an override that calls `super()`. The Rust binding suite removes some shared cases after it inherits them ([which ones](../rust/README.md#how-the-host-is-checked)). The page does not read that list, so it still names the Rust binding for those cases.

### Stable identifiers

The earlier PR numbered P01–P28 and P30–P36. Those identifiers retain their meanings. The working draft filled the gap with P29 on voluntary minimization. The table maps every lettered working ID to its permanent number. Cite the number and title when referring to an earlier discussion. New principles receive the next unused number. Retire an obsolete ID with a pointer to its successor and never recycle it.

| Working ID | Permanent ID | Distinction |
| --- | --- | --- |
| P01a | [P37](#p37) | Agent choice within organizational limits, paired with P01 |
| P28a | [P38](#p38) | Capability discovery, separate from receipt disclosure in P28 |
| P30a | [P39](#p39) | Justification and confidential counteroffers, separate from recovery in P30 |
| P31a | [P40](#p40) | Agent dialogue within P35 communication permissions |
| P32a | [P41](#p41) | Using a specialist to reduce total exposure |
| P33a | [P42](#p42) | Purpose-bound relationships and replacement participants |
| P34a | [P43](#p43) | Organizational responsibility across executions |
| P35a | [P44](#p44) | Activation and concurrent executions |
| P36a | [P45](#p45) | Retiring unnecessary execution while preserving obligations |

## Intelligence and execution

<a id="p01"></a>

### P01 · Intelligence is separate from authority — Implemented

An agent may identify work and propose a plan. The owner decides whether to commission it. A proposal carries no credentials or permission to read. In the [Playground investigation](../examples/example-app/runtime/run.mjs), denying the proposal starts zero workers. The [single-worker lab](../examples/example-app/guided.mjs) also demonstrates that starting a worker grants zero reads. [P37](#p37) describes how a worker could choose its own route within preapproved limits.

**Test.**

- <a id="p01-1"></a>**P01.1** Denying a proposal starts zero workers.
- <a id="p01-2"></a>**P01.2** A worker that has started makes zero reads until the owner approves its assignment.
- <a id="p01-3"></a>**P01.3** A proposal carries no credentials or permission: it cannot launch a worker or extend its own authority.

<a id="p02"></a>

### P02 · Execution is separate from reasoning — Partial

Use a model for discovery or selection when judgment helps. Use deterministic code for explicit rules. The [Guided worker](../examples/example-app/runtime/agent.mjs) checks stock and pickup thresholds in code. [M6](../examples/example-app/runtime/release.py) also supports model-driven proposals and assessments for a fixed inventory. The host independently checks bounded findings. The [scripted failure cases](../examples/example-app/test/run.test.mjs) exercise contradictions and partial results. The live-orchestrator and deterministic-specialist combination still needs its own test. [P29](#p29) asks whether an agent can choose a narrower route and still deliver a complete answer.

The [Operations catalog](../examples/example-app/README.md#local-model-selection) lets an operator select local inference weights separately from the agent and its grants. The monitor, investigation and research workers keep their own tool limits. The [readiness monitor](../examples/example-app/test/gateway.spec.mjs) ends when released replica counts meet the target, even if the model would continue watching. The [gateway checks](../examples/example-app/test/gateway.test.mjs) reject unknown model IDs and prevent external clients from claiming a local model selection. The [file checks](../examples/example-app/test/diagnosis_test.py) exercise changes before loading. File verification does not attest a running process or establish model quality.

**Test.**

- <a id="p02-1"></a>**P02.1** Code, not a model, applies explicit rules: a status check responds to changed data on either side of each threshold.
- <a id="p02-2"></a>**P02.2** The host checks a model's bounded finding independently and never publishes an assessment that contradicts it.
- <a id="p02-3"></a>**P02.3** A live orchestrator commissions deterministic specialists, and the host checks each of their findings.

<a id="p03"></a>

### P03 · Execution identity is instance-specific — Implemented

Bind a verified instance to its own worker alias. Replacing the execution requires a fresh binding and approval, even for identical software. Reserve retired aliases for the lifetime of the host fixture. The [replacement test](../examples/example-app/test/binding.test.mjs) checks orderly retirement and zero reads on the prior assignment. The [SQLite restart tests](../tests/test_sqlite_authorization.py) reject a still-running prior worker even when it presents a fresh handle. The trusted host must replace the channel verifier. SQLite cannot authenticate an execution.

In the local lab, the [pod supervisor](../examples/example-app/runtime/pod.py) checks the created UID before and after opening the exec channel. It sends the task only after binding and deletes the worker with a UID precondition. [Replacement checks](../examples/example-app/test/workloads_test.py) use controlled API responses. The trusted cluster and channel remain assumptions.

The [local MCP gateway](../examples/example-app/README.md#who-is-behind-an-execution) binds an agent that it starts to the private channel that this one process inherits. The end of the process or of its channel ends the execution, and a replacement gets a new alias and needs its own approval. An agent that connects with a key is session only: the key does not attest its process, and an owner can refuse such agents on a connection. The [channel checks](../examples/example-app/test/verified.test.mjs) use real processes on both engines ([#204](https://github.com/tyree88/ephemeral-agents/issues/204)). The inherited channel proves which process the host started, on one machine. It proves neither the program nor the model in it, and that process can hand its channel on.

**Test.**

- <a id="p03-1"></a>**P03.1** A replacement execution of the same workload needs its own binding and approval.
- <a id="p03-2"></a>**P03.2** After orderly retirement the prior assignment allows zero reads, and the retired alias is never reused by the host fixture.
- <a id="p03-3"></a>**P03.3** After a SQLite restart a still-running prior worker is rejected, even when it presents a fresh handle.

## Authorization and control

<a id="p04"></a>

### P04 · Authority is temporary and task-scoped — Implemented

Bind one owner, worker, operation, canonical resource, recipient and deadline to an assignment. A handle identifies the assignment. Caller identity comes from the verified channel. Never combine permissions across assignments. [Core checks T1–T5](../SPEC.md) cover changed targets, copied handles, cancellation, completion and expiry.

**Test.**

- <a id="p04-1"></a>**P04.1** An identical approval retry returns the one assignment with its original deadline, a changed target under the same key conflicts, and unauthorized or malformed approvals create no authority.
- <a id="p04-2"></a>**P04.2** A handle reads only its approved resource and returns only the approved fields. Each denial adds zero provider calls.
- <a id="p04-3"></a>**P04.3** Caller identity comes from the verified channel: another worker presenting the handle, a claimed identity and missing proof all fail before the provider.
- <a id="p04-4"></a>**P04.4** Cancelling one assignment stops its reads while the same worker's other assignment and other workers continue.
- <a id="p04-5"></a>**P04.5** Completion is permanent, replaying an approval never restores access, and only a read before the deadline succeeds.

<a id="p05"></a>

### P05 · Authorization is independently governed — Implemented

The owner approves scope under policy. The trusted host enforces it independently of the requesting agent. The [Playground bridge](../examples/example-app/runtime/bridge.mjs) separates control commands from worker requests and the [host](../examples/example-app/runtime/host.py) retains handles. Other adapters must preserve the [trust boundary](../ARD.md) even when handle delivery differs.

The Operations page can require an owner to sign in with a key that the host keeps only as a hash. The host then checks the owner's workspace again on each command, and a worker key cannot act as an owner ([owner checks](../examples/example-app/test/principals.test.mjs), [#203](https://github.com/tyree88/ephemeral-agents/issues/203)). Without a configured verifier the page runs in local evaluation mode, where the owner is not verified.

**Test.**

- <a id="p05-1"></a>**P05.1** Only an owner whose policy names the worker and resource can approve. Another owner and the requesting agent cannot.
- <a id="p05-2"></a>**P05.2** Owner commands stay within one run, and replaying one has no side effects.
- <a id="p05-3"></a>**P05.3** Owner commands travel on a control path separate from worker requests: a worker request cannot issue one.

<a id="p06"></a>

### P06 · Recheck authority at invocation and release of protected reads — Implemented

[Python task bindings](python.md) use the same invocation and release checks, including when the provider awaits other work. Exiting a binding restores the parent context and disables guards inherited by unfinished tasks. The trusted host must require the guard on every protected path. [Tests](../tests/test_read_bindings.py) cover cancellation, lost identity, wrong targets, copied contexts and task interruption.

[Existing trusted tools](../quickstart.py) can use Authority.reading with a dedicated authority. The [host read checks](../tests/test_authorization.py) cover failed verification, deadlines, mandatory review and a broken clock. The host must validate and filter its own result, refrain from sending anything during the block and prevent alternate access. Pinned adapter approvals require MetadataTool.

The [protected tool](../authorization.py) checks before provider access and again before releasing filtered data. Deny when identity or authority is uncertain. Cancellation before invocation means zero reads. Cancellation after an admitted lookup but before the release decision can mean one read and zero releases. A delivery authorized before cancellation may finish. Already disclosed data cannot be recalled. See [T4, T6 and T7](../SPEC.md) and the [broken-client control](../tests/test_broken_sdk.py). A deliberately unprotected control delivers a synthetic marker. The protected path withholds it after cancellation, even when the client trusts a cached allow.

**Local evidence.** In the [Operations example](../examples/example-app/README.md#watch-a-run-in-operations), owner cancellation can reach the authority during a worker turn. The [in-flight checks](../examples/example-app/test/automatic.test.mjs) and [browser scenarios](../examples/example-app/test/operations.spec.mjs) distinguish cancellation before invocation, before release and before publication. The [repository provider test](../examples/example-app/test/research_test.py) cancels during an admitted file read and verifies that the result stays on the host. The [workload checks](../examples/example-app/test/workloads_test.py) also interrupt a Kubernetes provider fixture before release. A [live local test](../examples/example-app/test/workloads.spec.mjs) changes the replica count after revoking one agent and observes the other agent updating. The UI runs without timed pauses. A click alone cannot establish that cancellation won.

The local dashboard separates [machine configuration](../examples/example-app/runtime/machine.mjs) from agent discovery. The operator can inspect user-level MCP entry names and Kubernetes context names before connecting. An MCP entry is re-read and matched to the reviewed settings before starting its host process or HTTP session. The agent sees only eligible tools from a synced connection. Connecting can run trusted local code, including package runners or Kubernetes authentication plugins. The gateway controls subsequent mediated tool calls and cannot sandbox a connected server. [Isolated checks](../examples/example-app/test/machine.test.mjs) cover changed settings, approval, revocation and restart. [Browser coverage](../examples/example-app/test/machine.spec.mjs) uses temporary settings and a real stdio transport.

The [local MCP gateway](../examples/example-app/README.md#mcp-enforcement-gateway) sends invocation and release checks to the same core over a private pipe. An agent that the gateway starts is identified by the channel that it inherited ([P03](#p03)). For any other agent the registration key and one MCP session identify a connection and do not attest process identity. A connection can require the first kind, and the gateway then refuses the second before it asks the owner or the provider. Each pinned route binds a read tool, provider, exact input and projection. The [two-client check](../examples/example-app/test/gateway.test.mjs) distinguishes a withheld result, a blocked retry and an unaffected peer. One private process holds the assignments of all open executions of one owner, and each approval is one assignment with its own limit and deadline. The [assignment check](../examples/example-app/test/assignment.test.mjs) covers a repeated approval, a changed scope, a denied request beside a live one, the exact deadline and the loss of that process on both engines. It also ends one assignment before the engine admits a call, which makes no provider call, and during an admitted call, which makes one and releases nothing ([#209](https://github.com/tyree88/ephemeral-agents/issues/209)). It prints that second case as one ordered trace. [Browser checks](../examples/example-app/test/gateway.spec.mjs) compare the lab's released readiness counts and Deployment UID with kubectl and the Python SDK across a reload. The [live gateway check](../examples/example-app/test/gateway-live.test.mjs) ties the reading to the released call and verifies that a revoked watch contributes no measurement. Coverage excludes direct provider access, remote provider integrity, writes and recalling released data.

**Test.**

- <a id="p06-1"></a>**P06.1** Cancellation before invocation causes zero provider reads.
- <a id="p06-2"></a>**P06.2** Cancellation after an admitted lookup and before the release decision allows one read and zero releases.
- <a id="p06-3"></a>**P06.3** The release goes only to the verified recipient. A different recipient receives nothing.
- <a id="p06-4"></a>**P06.4** A client that trusts a cached allow receives nothing after cancellation, while a deliberately unprotected control discloses the marker.

<a id="p07"></a>

### P07 · Revocation terminates authority. Compensation addresses consequences. — Partial

Revoking one assignment leaves the worker and unrelated assignments able to continue under their own permissions. [Cancellation tests](../tests/test_authorization.py) cover reads.

**Local evidence for writes.** An owner can approve `metadata.write` for one resource. The [write method](../authorization.py) fixes its operation, checks the live assignment, has the store stage the value, and checks again before the store commits. A cancellation, expiry or suspension while the value is staged aborts it: zero commits, even if the owner resumes the assignment first. A read approval cannot write and a write approval cannot read, even when the invoke message names the write. A write spends one read from the assignment's budget, as an invoke does. A failed prepare or commit is kept as a provider failure until reviewed when policy requires it (P30); SQLite replay accepts a failure after a write's commit decision ([PFL-128](../PITFALLS.md#local-authorization)). Memory, SQLite and the Rust engine run the same [write cases](../tests/test_authorization.py). See [T33](../SPEC.md).

Cancellation, surrender, restriction and suspension wait for the writes of the assignments they end that are already past their commit check, so no commit lands after the ending is acknowledged. Other assignments' commits neither delay the ending nor get recorded by it. The wait is bounded (`COMMIT_WAIT`, two seconds) and releases the authority lock, so a hung store never blocks revocation or other decisions (P22). While it waits, the assignments that it covers start nothing new and release nothing pending, and an ending that is then refused leaves them as they were ([PFL-254](../PITFALLS.md#local-authorization)). A commit still running at the bound is kept as a provider failure: the record says its effect may land after the ending ([PFL-127](../PITFALLS.md#local-authorization)).

**Local Kubernetes example.** The [repair adapter](../examples/example-app/runtime/repair.py) stages a single numeric readiness port change from previously approved observations. It requires an explicit, ticket-bound write decision, rechecks the workload and uses JSON Patch tests on the UID, generation, resource version and old value. A separate bounded read assignment verifies rollout status. [Controlled races](../examples/example-app/test/repair_test.py) cover denial, cancellation, drift and uncertain effects. The [local kind case](../examples/example-app/test/workloads.spec.mjs) checks the actual change, receipt and observed rollout. A sent patch can outlive cancellation. A successful rollout says nothing about end-to-end application behavior. No automatic compensation is attempted.

**Local evidence on PostgreSQL.** A store may offer `revoke`. The host then asks it to refuse each write an ending covers, and never acknowledges the ending while an outcome is unknown: it ends access and raises `Unconfirmed`. The [PostgreSQL store](../examples/postgres/store.py) commits and revokes a write by inserting the same request ID into one ledger, so the database decides which came first. The [stalled, unreachable and raced cases](../examples/postgres/test_cancel.py) read the rows over a separate connection. A new host takes over in PostgreSQL when it opens the store, which refuses every write an earlier host left behind, even one that was killed mid-commit ([PFL-161](../PITFALLS.md)). A failed commit is also asked about: a refusal within `COMMIT_WAIT` leaves nothing to review (P30), and while the outcome is unknown the assignment's next write is denied as `outcome_unknown` and asks again. See [T34 and T35](../SPEC.md).

**Local evidence on the MCP gateway.** The owner ends one assignment by its reference, and the engine's `close` decides. The worker keeps its MCP session and its other read, and another worker keeps the same read ([#208](https://github.com/tyree88/ephemeral-agents/issues/208)). The gateway stops every use when the command arrives. It reports the end as unconfirmed until the engine answers, also when the answer is late, lost or a refusal during a provider call ([#209](https://github.com/tyree88/ephemeral-agents/issues/209)). A result that was released before the end stays released. Denying a request, ending an assignment, disconnecting a source and ending an execution are four controls, and each ends only what it names ([#210](https://github.com/tyree88/ephemeral-agents/issues/210)). A lost source ends its reads for every worker of that owner, the workers keep their sessions and their other source, and the source gets no old approval when it returns. The [assignment cases](../examples/example-app/test/assignment.test.mjs) count the calls at the provider with a Python SDK worker and a plain MCP client, on both engines. They cover reads on one host.

**Local evidence for a chain of actions.** With the Rust engine a consequential action needs its own grant: a read grant refunds nothing, even one pinned to the refund's definition and adapter ([#257](https://github.com/tyree88/ephemeral-agents/issues/257)). The [chained cases](../tests/rust_chain_cases.py) run two worker processes against a provider in a process of its own, and count its calls, landed effects and deliveries. Ending the task withholds a pending read and stops a refund that never started, while another task keeps its own. An owner can name the effect of a write. No grant on that resource then repeats it while its outcome is unknown or once it landed, and late evidence settles the record without reopening the task. Names live in host memory, and a write without a name keeps the older behavior ([limits](../rust/README.md#named-effects)).

**Still to prove.** Expiry is not acknowledged, so a commit decided just before the deadline can land after it. PostgreSQL's one-second limit starts with the transaction, not the commit check, so starting the client and connecting come on top: a review saw a write land about 1.6 seconds past its deadline, and no test sets a bound. A store without `revoke` keeps the two-second bound above. Define when to retain, reverse or escalate a committed effect. Recovery needs independent authority. Waits are host-local: another host's ending does not wait.

**Test.**

- <a id="p07-1"></a>**P07.1** Revoking one assignment stops its reads while the worker and its unrelated assignments keep their own permissions.
- <a id="p07-2"></a>**P07.2** A write is rechecked at commit, and a revocation before commit leaves no committed effect.
- <a id="p07-3"></a>**P07.3** An effect committed before revocation is retained, reversed or escalated under defined policy by an authority independent of the worker.

## Evidence and organizational knowledge

<a id="p08"></a>

### P08 · The lifetime of an agent's authority and the lifetime of its evidence can be different. — Partial

The host can record that a lookup occurred even when release is denied. Compare [provider entry, release and the worker response](../tests/test_sqlite_authorization.py) separately. An allowed invocation can be followed by provider failure. SQLite preserves decisions across restart. The [Playground](../examples/example-app/runtime/host.py) keeps the observation used for publication in host memory. A journal entry cannot substitute for it. The Rust host's records of a [chain of actions](../tests/rust_chain_cases.py) join by a task label that gives no access, and the outcome of a refund whose reply was lost is added after the task ended. On the MCP gateway of the example app, the owner can [export](../examples/example-app/test/assignment.test.mjs) the engine's records beside dispatch, provider answer and release. A phase that nobody recorded is absent, the worker's receipt stays unknown, and an assignment keeps the last state that the engine confirmed after its live state is gone. That copy is in memory and ends with the host. The gateway's own rows stay in the stored file of the host and give no access back when it is [killed and started again](../examples/example-app/test/restart.test.mjs). **Still to prove.** Separately authorize retention, quarantine, deletion and any later release. Ending an assignment alone decides none of those policies.

**Test.**

- <a id="p08-1"></a>**P08.1** A read whose release is denied is still recorded: provider entry, release and the worker's response are counted separately.
- <a id="p08-2"></a>**P08.2** A decision recorded before the provider call distinguishes an allowed invocation that the provider then failed.
- <a id="p08-3"></a>**P08.3** Retention, quarantine, deletion and later release of evidence each need their own authorization. Ending the assignment decides none of them.
- <a id="p08-4"></a>**P08.4** SQLite keeps those decisions across restart.

<a id="p09"></a>

### P09 · Organizational knowledge can outlive an execution — Partial

The organization could retain verified evidence independently of worker memory. Before automatic reuse, the host must check current requester and recipient permissions, permitted purpose, task compatibility, integrity and freshness. Release only permitted provenance and observation time. A positive finding for three units cannot establish availability for five. Reuse never transfers the original assignment.

**Local evidence.** The [declassifier](../authorization.py) retains each delivered finding as organizational knowledge, independent of the worker that produced it. A later recall answers only when a current reuse entry names the requester, purpose, source, transformation and threshold. The answer must follow from the newest retained observation of the source ("at least three" answers "at least two" but never "at least five"), whose evidence is within its maximum age. Findings from one moment that disagree establish nothing, and withdrawing the evidence withdraws its findings. A recall about a protected source is checked against that recipient's limit before any finding is read, and counts toward it (P33). It releases the Boolean with the source, transformation and observation time, never the count, and transfers no assignment. Withdrawn permission or another purpose withholds it, even though the finding is still accurate. See the [reuse cases](../tests/test_declassification.py), which recall after the originating worker exits.

**Still to prove.** Retained findings live in host memory, so they do not outlive the host, and their integrity is not separately signed (P26 covers the SQLite journal only). Only threshold findings are retained, and recall does not consult the host's release check.

**Test.**

- <a id="p09-1"></a>**P09.1** An authorized summary is answered after the originating worker exits.
- <a id="p09-2"></a>**P09.2** After a purpose change the summary is withheld, even though the evidence is still accurate.
- <a id="p09-3"></a>**P09.3** After a permission withdrawal the summary is withheld, even though the evidence is still accurate.
- <a id="p09-4"></a>**P09.4** A retained finding survives a host restart with its integrity verified.
- <a id="p09-5"></a>**P09.5** Recall applies the host's release check.

<a id="p10"></a>

### P10 · Evidence must be independently verifiable — Partial

In the [Playground host](../examples/example-app/runtime/host.py), the host computes the expected answer from the admitted observation and binds it to the worker, assignment key and request ID. A publication attempt consumes that temporary record, even on rejection. The [binding tests](../examples/example-app/test/binding.test.mjs) check wrong workers, contradictions and replay.

**Still to prove.** Preserve protected immutable snapshots or verifiable references with source, observation time, integrity evidence and the applicable rule version. Match review to risk. Prefer deterministic checks for explicit rules, independent source review for judgments and human approval where consequences warrant it. Agreement between models alone cannot establish correctness.

**Test.**

- <a id="p10-1"></a>**P10.1** The host computes the expected answer from the admitted observation and refuses a finding that contradicts it.
- <a id="p10-2"></a>**P10.2** Evidence is bound to its worker, assignment and request: another worker's evidence, evidence from another task and a replayed publication are refused.
- <a id="p10-3"></a>**P10.3** Each finding keeps a protected immutable snapshot or verifiable reference with its source, observation time, integrity evidence and rule version.

<a id="p11"></a>

### P11 · Verification and revalidation are distinct responsibilities — Partial

Verify the claim against the observation the worker received. The [host](../examples/example-app/runtime/host.py) does this for bounded findings. A later move from east to west cannot make a correct historical observation wrong.

**Still to prove.** Independently decide whether that observation can support today's task. Apply the stricter of the resource owner's and approved task's maximum ages, measured from observation. If the task requires a new lookup or the evidence is stale, check current authority before any new read. Reuse must never reset the observation time.

**Test.**

- <a id="p11-1"></a>**P11.1** A finding is verified against the observation the worker received.
- <a id="p11-2"></a>**P11.2** The same observation is accepted immediately before the freshness limit and refused at it.
- <a id="p11-3"></a>**P11.3** When a new observation is required but cannot be authorized, the answer is reported as unresolved.
- <a id="p11-4"></a>**P11.4** A later change at the source cannot make a correct historical observation wrong.

## Information governance and confidentiality

<a id="p12"></a>

### P12 · Minimize disclosure — Partial

The [protected tool](../authorization.py) filters provider output to an allowed field. The Guided stock worker still receives a count. **Still to prove.** Bind the quantity to the approved order and disclose only sufficiency when that answers the question. Letting a caller vary quantities can reveal the count through repeated comparisons.

A worker of the example gateway finds only the connections that the owner chose for its execution. Its lists hold nothing of the others, and a hidden entry answers like an unknown one ([two workers, one inventory](../examples/example-app/test/discovery.test.mjs)). Inside a chosen connection it sees every read tool and workload identity.

**Test.**

- <a id="p12-1"></a>**P12.1** The protected tool releases only the allowed field of a provider result, and only the host selects that field.
- <a id="p12-2"></a>**P12.2** The quantity is bound to the approved order, and only sufficiency is disclosed when that answers the question.
- <a id="p12-3"></a>**P12.3** Varying the quantity across repeated requests cannot reveal the count.

<a id="p13"></a>

### P13 · Publication is independently authorized — Partial

Distinguish provider access, release to the worker and publication of a finding. The [Playground publication check](../examples/example-app/runtime/host.py) requires matching evidence, a verified worker and successful assignment completion. The [order and release tests](../examples/example-app/test/binding.test.mjs) reject evidence from a different task. In [recovery](../examples/example-app/runtime/recovery.mjs), only a fresh verified finding publishes. A failing or revoked peer cannot supply the missing result of a full review. Arbitrary third-party disclosure remains outside this path. The [specialist example](../examples/delegation/review.py) and the [Rust host](../rust/README.md#publishing-a-finding) decide publication on current authority, so a [suspension, a required narrower operation or a pending review](../tests/test_delegation.py) after release stops the finding. The Playground check calls the specialist example's function with the Python engine, in memory and with SQLite. With Rust the compiled host applies the same rules to [any approved read](../tests/rust_publication_suite.py) and completes the assignment in the same decision ([PFL-199](../PITFALLS.md#playground)).

**Still to prove.** Evaluate the specific recipient, purpose and derived finding separately. A sales representative could receive “sufficient stock for this order” without direct inventory access if policy permits. After worker revocation, any host disclosure requires separate authorization and must respect an explicit prohibition on publication.

**Test.**

- <a id="p13-1"></a>**P13.1** Publication requires evidence that matches this task, a verified worker and successful completion of its assignment. Evidence from another task, a wrong recipient and a late result are refused.
- <a id="p13-2"></a>**P13.2** A failing or revoked peer cannot supply the missing result of a full review.
- <a id="p13-3"></a>**P13.3** Disclosure is decided for the specific recipient, purpose and derived finding, so a recipient without inventory access can receive a permitted finding.
- <a id="p13-4"></a>**P13.4** After a worker is revoked, any host disclosure needs separate authorization and respects an explicit prohibition on publication.

<a id="p14"></a>

### P14 · Account for every observable response — Partial

> **Confidentiality must account for everything a recipient can observe, including what the system refuses to say.**

The [core](../authorization.py) uses generic external denials and [T8](../SPEC.md) checks restricted audit content. The [replacement worker test](../examples/example-app/test/relay.py) checks the actual socket reply for a stale receipt and a disputed store. Both return only a generic denial. The [indistinguishability harness](../tests/test_indistinguishable.py) drives the same worker calls in pairs of host states that differ only in a protected fact, covering every worker-facing method, and checks that return values, exception types and messages match on the memory, SQLite and signed SQLite stores. It also checks over random operation sequences that no approved invoke lacks a live assignment, that nothing reaches a retired execution and that no event holds message text or a bearer handle. On the optional Rust host, a worker's request, case or take that is denied gets the same generic denial and the record that the Python engine writes ([PFL-203](../PITFALLS.md)). A worker's status, surrender and discovery get exactly that denial when the host cannot decide. The harness does not run on the Rust host. **Still to prove.** Timing is measured, not equal: on the SQLite store a peer's handle against an unknown one ([PFL-107](../PITFALLS.md)), a suspended assignment against a revoked one ([PFL-108](../PITFALLS.md)), a refused offer and a refused preapproval, and a worker's first status call after its deadline against one after a cancellation ([PFL-139](../PITFALLS.md)), still take different times. The pairs cover only the facts they name. Check provenance, freshness metadata and visible activity across a real network, and repeated queries beyond the pairs. Redacted logs alone cannot establish resistance to inference.

**Test.**

- <a id="p14-1"></a>**P14.1** External denials are generic, and the trace holds no usable handles, secrets or raw payloads.
- <a id="p14-2"></a>**P14.2** A replacement worker receives only the generic denial on its socket, for a stale receipt and for a disputed store.
- <a id="p14-3"></a>**P14.3** An unauthorized recipient sees the same content, errors and visible activity whether the evidence exists or not, across repeated queries.
- <a id="p14-4"></a>**P14.4** Response timing does not show whether the evidence exists.

## Worker lifecycle

<a id="p15"></a>

### P15 · Authority is always ephemeral. Execution is policy-driven. — Partial

Every assignment must have bounded, independently revocable authority. Worker lifetime and reuse depend on task sensitivity, trust boundaries and isolation requirements. Reusing a worker never extends a previous assignment.

**Local evidence.** The [Playground lifecycle tests](../examples/example-app/test/run.test.mjs) show that a verified worker can remain alive after revocation, receive a fresh assignment and later exit. A [replacement worker](../examples/example-app/test/binding.test.mjs) needs its own binding and approval. These checks establish who may act. They do not establish that prior data has been erased.

**Still to prove.** Permit reuse only when policy explicitly allows it and the runtime can demonstrate the required isolation, including any retained memory, files, connections and shared model context. Otherwise commission a fresh instance with the required isolation. If that isolation is unavailable, decline the task.

**Test.**

- <a id="p15-1"></a>**P15.1** A verified worker stays alive after revocation and can receive a fresh assignment. Reuse never extends the revoked assignment.
- <a id="p15-2"></a>**P15.2** A replacement worker needs its own binding and approval.
- <a id="p15-3"></a>**P15.3** A second assignment cannot observe a marker the first left across a prohibited boundary.

## Credential lifecycle

<a id="p16"></a>

### P16 · Mediate capabilities by default. Require explicit policy to distribute credentials. — Partial

Ephemeral Agents is an authorization framework. By default, the worker requests a scoped operation and the protected tool uses provider credentials on its behalf. Permission to perform the operation grants no right to receive those credentials. Credential possession alone never establishes task authorization.

**Local evidence.** The [provider adapter contract](../ARD.md#what-changes-outside-the-local-host) reserves provider permissions for the protected tool. The [Playground PostgreSQL adapter](../examples/example-app/runtime/storage.py) uses a per-request `NOLOGIN` role for attribution. Workers receive no database credentials. An assignment handle is a reference to authority, not a provider credential. See [PFL-023](../PITFALLS.md#postgresql-agent) for the risk of a direct database route. The [Deployment status adapter](../examples/example-app/runtime/task_status.py) keeps a Kubernetes token in the host and gives a worker two numbers for one task. [A run by hand](../examples/example-app/README.md#prove-a-task-scoped-status-read) against a real API server showed, by that server's audit log, no request for a denied read and one for an approved read. A worker without a network could not connect, and a separate process with its own service account got 403 from Kubernetes. The adapter's token still worked after the task ended, so this is mediation and not revocation. CI does not make this run. The [Notion page adapter](../examples/notion/store.py) keeps its token in the host and writes one status property of one page through the compiled engine. The [page cases](../tests/rust_page_cases.py) check the request that it builds, that each denied update opens no connection, and that two running local workers hold no token in their environment, arguments or descriptors. Their other side is a port that never answers. [The run against Notion](../examples/notion/prove.py) has not been made, so this is no evidence for Notion. A local worker still has a network route.

**Still to prove.** Support direct credential delivery only under an explicit policy identifying the recipient, resource, permitted operations and lifecycle controls. This requires revising the provider adapter contract before enabling it. Keep shared credentials behind the tool. For sensitive work, isolate credentials per assignment. Bound issuance and renewal by the assignment deadline even if the worker lives longer.

Require the provider to enforce the approved scope and end access on cancellation, completion or expiry. If the required guarantees cannot be enforced, keep access mediated or deny the operation. Never fall back to distributing credentials when mediation fails.

**Test.**

- <a id="p16-1"></a>**P16.1** The worker has no provider credentials and no direct provider route. The protected tool reads on its behalf.
- <a id="p16-2"></a>**P16.2** After revocation of a distributed credential, the provider refuses both a new connection and an already-open session.
- <a id="p16-3"></a>**P16.3** When the provider cannot enforce scope and revocation, access stays mediated or is denied. A failure of mediation never falls back to distributing credentials.

## Deployment and integration

<a id="p17"></a>

### P17 · Authorization semantics are portable across deployment boundaries — Partial

Authorization decisions must preserve consistent security guarantees regardless of whether the engine is embedded, deployed as a sidecar or operated as a distributed service. Enforcement must occur at a trusted boundary that the requesting worker cannot bypass.

**Local evidence.** The [local tests](../tests/test_authorization.py) and [Docker worker suite](../tests/docker_suite.py) exercise the same Python authority with different worker launchers and identity checks. Both use a trusted host. The [shared contract](../SPEC.md#persistent-authorization-and-recovery) also runs against memory and SQLite separately. The [Rust comparison](../rust/README.md) checks 2,304 scenarios mapping to 2,088 distinct Rust inputs. The Rust host also decides the shared cases that run on it, and random sequences of approvals, reads, writes, endings and policy changes, without any Python check. It gives the same answers, states and records, except generated request IDs, which are not compared. With the Rust engine, Rust decides writes and writes each audit record. The trusted Python process still supplies the provider, the store, the clock and the log. The Rust host also runs as [its own process](../rust/README.md#the-rust-host-as-a-process), and a worker reaches it with the [Python client](../sdk/python/README.md#read-through-the-rust-host) over one inherited socket. The [service suite](../tests/rust_service_suite.py) and the [client suite](../tests/rust_client_suite.py) run the broken-client and publication cases there with real worker processes and a fixture provider. That is evidence for the protocol and the gate. It is none for a data source or for the cost of the process boundary. The service trusts whoever holds its standard input, as the Python host trusts its own process ([the limits](../rust/README.md#the-rust-host-as-a-process)). The service and the in-process authority refuse the same stewards, reviewed resources and releasable field by one rule in the host crate ([the rules](../rust/README.md#policy-in-the-rust-host), [PFL-235](../PITFALLS.md)).

**Local evidence.** A host can [switch between the Python and the Rust engine](rust-m10-cutover.md) in both directions. It retires the active in-memory authority first, and that authority confirms only when no call that it admitted is in flight, every store call that it allowed has reported, no store that was asked still owes an answer about a write and no record is owed. A commit that an earlier ending stopped waiting for holds the retirement up until its store call returns or fails. A held read and a held commit stay with the engine that admitted them, an old handle causes zero provider calls on the next engine, and the two logs share no request. Limit: a commit whose call failed on a store with no `revoke` may still be applied by that store, no code sees it, and the operator has the store finish or refuse it before the next authority starts. A restriction or suspension in force is applied again on the next authority by hand, and one whose call an interrupt stopped is repeated first: the Python engine may not have applied it. The next authority is new in every other way too: by hand, the host leaves out each preapproval that already issued, gives each read pool only what is left, and gives the next disclosure gate no policy for a protected source that was answered about. Without each step the next engine allows what the retired one had ended or refused, and the [rehearsal](../tests/cutover_rehearsal.py) fails. A retirement ends no conversation and no waiting disclosure: closing the old client registry does, and a worker's open case is dropped with no record. A Rust authority whose limits are no longer Rust's own can be neither retired nor built until they are back. One live authority at a time is a procedure of the host, not a lock, and the SQLite authority refuses retirement until [#139](https://github.com/tyree88/ephemeral-agents/issues/139).

**Local evidence.** Under the [frozen comparison plan](rust-m4-comparison.md), [ten performance comparisons passed and two were inconclusive](rust-m4-results.md). Both evaluators used the Python host for protected reads at that revision, before the Rust host decided alone (#129). The overall performance budget remains unproven.

**Still to prove.** Repeat the comparison across the actual process boundary at Rust M6, including transport. Demonstrate a second client language at Rust M8. A Rust host must repeat the protected effects and recovery checks. For distributed or federated use, identify the policy authority and the trust placed in each verifier. A remote participant cannot expand the commission.

Future SDKs, embedded runtimes and framework middleware must preserve [the same trust contract](../ARD.md#what-changes-outside-the-local-host). A worker that skips an SDK or middleware hook must still encounter enforcement at the protected resource boundary.

**Test.**

- <a id="p17-1"></a>**P17.1** The shared read contract (T1–T9) runs unchanged against each store, engine and worker launcher.
- <a id="p17-2"></a>**P17.2** An approval retried through a second instance yields one assignment with the original deadline.
- <a id="p17-3"></a>**P17.3** After one instance acknowledges cancellation, a retry through another causes zero provider calls, and a pending lookup there withholds its result.
- <a id="p17-4"></a>**P17.4** During a partition with conflicting revocations, no host allows a read that any host has revoked.

## Policy enforcement and offline operation

<a id="p18"></a>

### P18 · Enforce authoritative policy independently of propagation — Partial

For online decisions, enforce the latest committed applicable policy and current assignment state at each protected boundary. Deny when either is uncertain. A cached allow, delayed notification or pending cleanup job must never extend authority.

**Local evidence.** The [local authority](../authorization.py) fixes its approval rules at startup and checks live assignment state at invocation and release. The [outage and restart tests](../tests/test_authorization.py) cover denial, recovery and invalidation of old handles after restart. See [PFL-013](../PITFALLS.md#local-authorization).

**Still to prove.** Validate cached policy revisions against authoritative state before allowing access. Enforce a committed restriction immediately while retiring affected assignments asynchronously.

**Test.**

- <a id="p18-1"></a>**P18.1** When the verifier or store is unavailable, protected reads are denied with zero provider calls, and after a restart old handles fail.
- <a id="p18-2"></a>**P18.2** With an update notification withheld from one replica and cleanup paused, a prohibited request there makes zero provider calls even if the assignment still appears active.

<a id="p19"></a>

### P19 · Offline authority is explicit, bounded and independently verifiable — Proposed

Fail closed by default. An outage alone cannot activate offline access. This exception would require an explicit change to the [current online enforcement contract](../ARD.md#lifecycle-and-timing). The local lab runs without a network because its authority is present.

Before disconnection, require explicit permission under all applicable policies and acceptance of delayed revocation. Organizations and users may narrow access within mandatory limits. Bind a verifiable capability to one execution, assignment, operation and resource. Enforce the shortest applicable lifetime, bounded by the assignment deadline, with trusted time and replay protection. Deny if any constraint cannot be verified or immediate revocation is required.

On reconnection, reconcile the local decision and observed effects with central revocation history. If a valid local capability allowed an operation after central revocation, record **locally authorized, revocation conflict**. Quarantine permitted evidence until policy resolves the conflict. Block publication, reuse and automatic compensation during review. Any later disclosure or corrective action requires separate authorization under P13 or P07.

**Test.** Revoke during a partition, perform a locally permitted operation, then reconnect.

- <a id="p19-1"></a>**P19.1** The audit preserves both the local decision and the central revocation.
- <a id="p19-2"></a>**P19.2** No quarantined finding is released.
- <a id="p19-3"></a>**P19.3** Neither replay nor expiry restores authority.

## Time and decision ordering

<a id="p20"></a>

### P20 · Time is a trusted and bounded authorization input — Partial

Account for the source, accuracy and uncertainty of time used for authorization and reconciliation. Applicable policies may set tighter uncertainty limits for sensitive resources. If authorization depends on event order and the available evidence cannot establish it, quarantine the evidence under P19. A tolerance never resolves ambiguous ordering by itself.

**Local evidence.** The [local authority](../authorization.py) uses an injected host clock and serializes assignment decisions and closure under one lock. At the deadline the assignment expires, including when a lookup began earlier. The [deadline tests](../tests/test_authorization.py) exercise both admission and release. The default journal is in memory. [SQLite](../_sqlite_approval.py) commits a local event revision under the writer lock. The [deadline regression](../tests/test_sqlite_authorization.py) checks that expiry and its audit share one time sample. Release samples again. A write whose commit [cannot be placed against an ending](../tests/test_authorization.py) is quarantined: an ending stopped waiting for it, or it returned to an unusable reading, at or past its deadline, or to a fenced SQLite host. The worker gets the same denial as any refused write instead of a receipt, the outcome is kept as a failure for review, and the event log records the receipt as `quarantined`. An ending counts writes approved and started while it waits. A commit that returns in time to a live assignment is acknowledged once; expiry does not wait, so one returning after a committed expiry is quarantined even if the clock has stepped back.

**Still to prove.** Establish trustworthy ordering across independent histories. A revision orders commits within one SQLite journal. It does not order separate hosts or turn a previous generation’s monotonic clock into a current deadline.

A quarantined commit's written value is not held back: other readers see it, and what happens to it is compensation under P07.3. The quarantine forces a review only where recovery policy requires one (P30), and SQLite journals the kept failure, not the quarantine reason. The denial reaches the worker only once the commit returns, later than other denials (P14).

For disconnected events, use trusted time bounds and verifiable causal relationships where available. If the possible execution interval overlaps the revocation interval and no independent evidence establishes order, quarantine the result. A later ingestion revision records when the authority learned of the event. Trace identifiers may correlate observations but cannot establish authorization or commit order.

**Test.**

- <a id="p20-1"></a>**P20.1** At the deadline the assignment expires, including when a lookup began earlier. Admission and release both check time.
- <a id="p20-2"></a>**P20.2** One validated time sample decides each protected transition and its audit. An invalid clock blocks every phase.
- <a id="p20-3"></a>**P20.3** When an execution interval overlaps a revocation interval and no independent evidence establishes their order, the result is quarantined.
- <a id="p20-4"></a>**P20.4** Events from independent histories are ordered by trusted time bounds or causal evidence, never by trace identifiers alone.

## Audit and observability

<a id="p21"></a>

### P21 · Observability is interoperable and independent of authorization — Partial

Correlate authorization events across systems using interoperable standards where appropriate. Trace context must never establish authority. Preserve required security evidence independently of telemetry sampling, filtering, transport and availability.

**Local evidence.** The [local authority](../authorization.py) records structured decisions in memory. The trusted host can use read_trace to inspect detached copies of request, assignment, phase, decision and reason fields. The [binding tests](../tests/test_read_bindings.py) check that editing a copy leaves the original events unchanged. Request IDs correlate invocation and release. Assignment references connect related decisions without exposing usable handles. The [redaction tests](../tests/test_authorization.py) check what the journal contains. This journal has no durability guarantee.

For identified assignments the [SQLite fixture](../_sqlite_approval.py) commits authorization decisions before invoking the provider or releasing a result. The [fault tests](../tests/test_sqlite_authorization.py) cover skipped inserts, failed commits and an interrupted withdrawal. Early refusals can lack durable records. Compare observed effects separately. A recorded allow cannot prove a provider call, worker receipt or publication.

**Still to prove.** A filtered exporter such as OpenTelemetry may lag or fail without changing a decision. Demonstrate this under delivery failure, including retries and duplicate events.

For lower-risk operations, allow protected, durable local buffering only under explicit policy with limits on age and capacity. Stop affected operations if the buffer cannot accept records or exceeds policy limits. Reconcile by stable event ID so retries cannot duplicate records. Buffering never relaxes P18 or grants offline authority under P19.

**Test.**

- <a id="p21-1"></a>**P21.1** Decisions are recorded with request IDs that correlate invocation and release, without usable handles.
- <a id="p21-2"></a>**P21.2** A journal failure before invocation causes zero provider calls.
- <a id="p21-3"></a>**P21.3** A journal failure before release causes one provider call and no disclosure.
- <a id="p21-4"></a>**P21.4** With the telemetry collector disconnected, decisions are unchanged.
- <a id="p21-5"></a>**P21.5** An exhausted approved buffer stops affected operations, and recovery leaves no gaps or duplicate records.

## Revocation during failures

<a id="p22"></a>

### P22 · Revocation takes precedence over continued access — Implemented

Grant authority only after mandatory approval records commit. If the primary audit journal fails, an authenticated owner must still be able to withdraw authority through an independently durable revocation path where available. Acknowledge revocation only after durable confirmation. If the current revocation state cannot be established, deny affected protected operations. Reconciliation must never reactivate a terminated assignment.

**Local evidence.** [Memory cancellation](../tests/test_authorization.py) ends one assignment while peers can continue. An injected in-memory journal error can leave an unrecorded cancellation or a partial approval (PFL-054). [SQLite](../tests/test_sqlite_authorization.py) instead rolls back a failed cancellation transaction, reports failure and fences the host, including pending releases. A surviving active row cannot recreate a handle after restart, so a cancellation that failed is final once the host restarts. A restriction outlives restart, so SQLite can keep it in a [revocation registry](../tests/test_sqlite_authorization.py): a separate file, written with `synchronous=FULL`, signed when the journal is. A restriction or suspension is recorded there before the journal. When the journal then fails, or the host is already fenced, the registry still confirms it: the steward gets no error, the host fences and denies every read and pending release. When neither store records it, the steward gets the error and the host fences. At start the host journals each registry entry it lacks, once, dated by the entry, so a replayed request adds nothing; an entry the host would not have written fences it and applies nothing. A lift clears the registry first and changes nothing when it cannot. Every generation of a store must open the same registry: a lift by one opened without it leaves the entry, so the next start restricts again, which fails closed. Entries are signed one by one, so a forged entry is refused but a deleted one is not noticed. The registry serves the host that keeps it: another host enforcing it without propagation is P31.6, and offline capabilities are P19.

**Test.** Disable journal writes.

- <a id="p22-1"></a>**P22.1** A committed emergency revocation blocks the next read and any pending release.
- <a id="p22-2"></a>**P22.2** When confirmation also fails, affected access is denied and the revocation is reported as unconfirmed.
- <a id="p22-3"></a>**P22.3** After both stores are restored and the request replayed, exactly one revocation is effective and no access returns.

## Commissioning and resource limits

<a id="p23"></a>

### P23 · Commissioning and delegation are independently governed — Partial

An agent may request work outside its own scope. The resource owner must independently approve the specialist's assignment. An agent may delegate only authority it holds and has explicit permission to delegate. A commissioning relationship alone grants no access to a specialist's resources or findings.

**Local evidence.** The [commissioner](../examples/delegation/review.py) separates discovery from owner approval. The [independent review tests](../tests/test_delegation.py) show that cancelling one peer leaves the other able to finish. These are sibling assignments. Each assignment [records who requested it](../tests/test_authorization.py) apart from the owner who approved it: the commissioning agent, a worker under a preapproval, or the owner itself. Every decision event names both, SQLite keeps the requester in its journal, and a retry cannot change it. The requester is a record, never authority. The [order review](../examples/example-app/runtime/examples.mjs) still requires both findings when the owner asks for both. Under [P29](#p29) a shipping commission can end on one verified blocker, and policy can require the host to refuse the other check.

With the Rust engine an owner can start a [task under a parent](../rust/README.md#tasks-in-the-rust-host) ([#255](https://github.com/tyree88/ephemeral-agents/issues/255)). The [nested cases](../tests/rust_nested_cases.py) run a parent, two children, a grandchild and an unrelated task, each through a worker process of its own. Ending one child leaves its sibling working. Ending the parent stops the reads, messages, answers and findings of every task below it, and the unrelated task goes on. A child receives no authority from its parent, and its grants are not limited to those of the parent: the owner approves each one.

With the Rust engine an owner can approve [an allowance to delegate](../rust/README.md#delegation-in-the-rust-host) ([#262](https://github.com/tyree88/ephemeral-agents/issues/262)). Its holder asks for grants for the workers that the owner listed, each no wider and no longer than the allowance, and the host decides each one afresh. "Authority it holds" means the allowance: it permits no use, and the holder needs no access of its own. The [delegation cases](../tests/rust_delegation_cases.py) run the delegator, two recipients and an unrelated worker as processes against a separate provider process. The delegator gets a public reference and never a usable handle. Ending the allowance stops every grant under it before it waits and leaves an unrelated grant usable. Ending one grant leaves its siblings usable. When a review is mandatory, a failed grant stops new grants under its allowance for every recipient until the owner has reviewed it ([P30](#p30)). Grants already issued to others stay usable.

A recipient cannot delegate further by itself. The owner can approve [one more allowance under the first](../rust/README.md#a-second-allowance-under-the-first), for one of its recipients, and that is the longest chain. It must fit in the first: the same owner, task, action, resource, definition, route and effect, only recipients that the first one lists, and no later end, more reads or more grants. In the same cases a chain of three workers runs as processes. The third one reads, and neither delegator can use, ask about or end what is below it. Ending any link stops every link below it, and grants beside it stay usable. A failed grant that awaits a mandatory review stops new grants at both levels.

**Still to prove.** Let explicit policy determine which children require an active parent. Today every child ends with its parent, and every delegated grant with its allowance. A chain with more than two allowances is refused, and an allowance lives in one host process.

**Test.**

- <a id="p23-1"></a>**P23.1** The resource owner approves a specialist's assignment independently of the agent that requested it.
- <a id="p23-2"></a>**P23.2** Cancelling one sibling assignment leaves the other able to finish.
- <a id="p23-3"></a>**P23.3** Each assignment records who requested it separately from who approved it.
- <a id="p23-4"></a>**P23.4** After a parent is revoked, dependent work makes no new reads and withholds pending releases before cleanup runs, while independent work continues.

<a id="p24"></a>

### P24 · Execution is constrained by hierarchical resource budgets — Partial

Share a budget across the investigation. Reserve capacity for specialists where needed and enforce organization, investigation, assignment and resource-owner limits together. An agent may request more capacity but may allocate only the available capacity it has permission to delegate. A reservation reduces the shared pool immediately.

Reserve capacity atomically before execution. Count confirmed provider reads even if release is denied. Charge each operation once across retries. On completion explicitly release unused capacity after confirming retirement. On failure or reservation expiry, trigger reconciliation. Confirm retirement before returning unused capacity and keep uncertain operations reserved until their outcomes are established.

**Local evidence.** An approval can name a read limit. When the host sets an [organization or owner read pool](../tests/test_authorization.py), every approval must name one, and the limit is reserved from each pool at once or the approval is refused. A retry reserves nothing more. Each approved invocation spends one read under the authority lock before the provider call, so of two requests for the last read only one proceeds and the other makes zero provider calls. A withheld release still spends its read. An ended assignment keeps only the reads it spent, confirmed or uncertain: with 20 reserved, five confirmed and two uncertain, cancellation returns 13, once. An assignment past its deadline is recorded as expired before its reads return, so a clock that steps back cannot spend them again, and a pool cannot be set while an assignment without a read limit is active. In SQLite the reservations [survive restart](../tests/test_sqlite_authorization.py): earlier generations keep their spent reads, replay checks each read against its limit, and an edited limit is a dispute. The memory and SQLite stores and both engines agree. With the Rust engine an [allowance to delegate](../rust/README.md#delegation-in-the-rust-host) reserves its reads from the pools once, and the grants under it draw on that reservation: two requests at once for more than what is left yield one grant, an ended grant returns only its unspent reads to the allowance, and the pools count nothing twice ([delegation cases](../tests/rust_delegation_cases.py)). A second allowance under the first holds its whole read limit there and returns only what nobody below it spent. Requests at both levels at once exceed neither limit, and every grant of the chain counts toward the number that the owner gave the first allowance.

**Still to prove.** Reconcile uncertain reads, so one that did not occur returns to the pool; until then every uncertain read stays spent. Add the investigation level, more than two levels of delegated capacity, and requests for more capacity. An [identical edit to an interrupted invocation](../tests/test_sqlite_authorization.py) returns a read in unsigned SQLite and fences a signed store with an invalid signature. A valid signed prefix after offline truncation still needs an independent checkpoint (PFL-078).

**Test.**

- <a id="p24-1"></a>**P24.1** Of two concurrent requests for the last read, only one proceeds. The other makes zero provider calls.
- <a id="p24-2"></a>**P24.2** A read whose release is withheld still spends its budget, and a retry charges nothing more.
- <a id="p24-3"></a>**P24.3** A retired specialist with 20 reserved reads, five confirmed and two uncertain, returns 13 to the pool.
- <a id="p24-4"></a>**P24.4** Replaying recovery returns zero additional reads.
- <a id="p24-5"></a>**P24.5** Once reconciled, an uncertain read that occurred is charged and one that did not is returned.
- <a id="p24-6"></a>**P24.6** Organization, investigation, assignment and owner limits apply together. An approval must fit every one.

## Authorization references and cryptography

<a id="p25"></a>

### P25 · Authorization references and secrets have independent lifecycles — Partial

Separate the non-secret assignment reference used for correlation from the material used to exercise authority. Minimize recoverable secrets in persistent storage. Verify the execution independently. Retries, key replacement and recovery must preserve the original scope and deadline and must never revive terminated authority.

**Local evidence.** The [Playground host](../examples/example-app/runtime/host.py) keeps the opaque handle in memory and adds it to the worker's resource request. The [authority](../authorization.py) records a separate reference in its journal. The [authorization tests](../tests/test_authorization.py) cover copied handles, owner-scoped retries and restart invalidation. [SQLite tests](../tests/test_sqlite_approval.py) check that stored rows omit raw retry keys and live handles. The key digest is restricted because predictable keys may be guessed.

**Still to prove.** Keep local references host-mediated. For distributed deployments, let trusted policy select the required proof of possession. Bind the proof key to the approved execution, verify the intended request and audience, and reject replay. Never fall back to a weaker mode when required proof is absent.

**Test.**

- <a id="p25-1"></a>**P25.1** Stored rows and receipts keep no raw retry key or live handle, and a receipt alone cannot reissue a handle.
- <a id="p25-2"></a>**P25.2** A copied reference or handle without the required proof causes zero provider calls.
- <a id="p25-3"></a>**P25.3** Valid proof cannot override revocation.
- <a id="p25-4"></a>**P25.4** After a local restart a prior receipt cannot be rebound. The worker needs a fresh binding and approval.

<a id="p26"></a>

### P26 · Support cryptographic agility and long-term verifiability — Partial

Choose cryptographic protection for the lifetime of the secret or evidence and the period during which it must remain verifiable. Support controlled key rotation and algorithm migration, including transitions to post-quantum standards where required. Keep those choices independent of the authorization rules.

For signed evidence, preserve the original signed material, format version, algorithm and key identifier. Apply trusted verification policy independently of the record's claims.

**Local evidence.** A [SQLite store](../_sqlite_approval.py) given a keyring and a store identifier from host configuration signs every journal, restriction and rotation record in one chain. Each row keeps its position, key identifier, algorithm and an HMAC-SHA256 signature over the row and the signature before it; the chain starts from the store identifier, so it cannot be spliced into another store. [Replay](../_sqlite_history.py) verifies origin before meaning, under the host's trusted keyring rather than the record's claims. A consistent rewrite that replay alone would accept (PFL-078), an edited, deleted, reordered or copied record, a stripped signature and a dropped restriction are disputed. While a host runs, removing any record it committed is disputed too. Keys retire by position, not by time: starting with a new signing key writes a signed rotation record, earlier records stay verifiable, and a key that a successor has followed can never sign again, even with a backdated record. A host configured back to such a key refuses to start instead of fencing itself. A record whose key is unknown, or a signed store opened without its keys, is disputed as unverifiable. The [signed suite](../tests/test_sqlite_authorization.py) reruns every shared and SQLite case on a signed journal.

**Still to prove.** HMAC is symmetric: whoever verifies holds the signing secret, so there is no third-party verification and no asymmetric or post-quantum algorithm yet. The algorithm field allows one value. Removing the newest records while no host runs leaves a valid chain; only an independent checkpoint (P27) can detect it. The disputes table and its retry tombstones are not signed, and a signed store has no repair tool, so repairs other than removing the newest records cannot be attested. An unsigned store cannot be migrated into a signed one, keys are held in host memory without a key service, and the Rust evaluator and Postgres example are not covered. Capability definitions are not yet preserved with the evidence (P46).

**Test.** Rotate from one signing key to another while historical evidence exists.

- <a id="p26-1"></a>**P26.1** Each record keeps its signed material, algorithm and key identifier and is verified under the host's trusted keyring, not its own claims. An edited, deleted, reordered or copied record is disputed.
- <a id="p26-2"></a>**P26.2** Historical records signed with the earlier key still verify.
- <a id="p26-3"></a>**P26.3** New use of the retired key is rejected.
- <a id="p26-4"></a>**P26.4** Evidence that cannot be verified is reported as unverifiable.
- <a id="p26-5"></a>**P26.5** Migration preserves provenance without restoring expired authority.

## History, disclosure and minimization

<a id="p27"></a>

### P27 · Verify authorization history according to resource sensitivity and trust boundaries — Partial

Use verified event history to reconstruct assignment state. If the reconstruction disagrees with stored state, preserve both accounts and block affected reads and releases until reconciliation. If the affected scope is unknown, block the whole authority. Reconciliation must never revive an old grant.

**Local evidence.** [Replay](../_sqlite_history.py) checks the journal against current rows and retry mappings at exclusive startup and inside protected transactions. [Dispute tests](../tests/test_sqlite_authorization.py) exercise both directions of active versus cancelled disagreement and withheld pending results. [Crash tests](../tests/test_sqlite_crash.py) cover exits around commit. A separate reviewer can inspect a dispute. After independent offline repair an authorized reconciler can attest it. The fenced host must still restart. The [walkthrough](sqlite-recovery.md) demonstrates a blocked copy and fresh approval on the original store.

**Still to prove.** Enforce different verification requirements by risk and trust boundary.

Restoring an older snapshot can remove a cancellation from both records while leaving them consistent. Local checks cannot establish that the latest events survived. Longer term, trusted policy determines what evidence is required based on resource sensitivity and whether work crosses organizational boundaries.

**Test.**

- <a id="p27-1"></a>**P27.1** When replayed history disagrees with stored state, both accounts are kept and affected reads and releases are blocked until reconciliation.
- <a id="p27-2"></a>**P27.2** Reconciliation needs an independent attestation and never revives an old grant.
- <a id="p27-3"></a>**P27.3** A snapshot older than a required independent checkpoint denies affected operations.
- <a id="p27-4"></a>**P27.4** An unavailable required checkpoint denies affected operations.

<a id="p28"></a>

### P28 · Separate approval history, current authority and disclosure — Partial

Preserve the original approval as an immutable receipt. On retry, evaluate current authority separately and disclose only what organizational policy permits each recipient to see. A receipt cannot authorize a provider call, extend a deadline or reopen an assignment.

**Local evidence.** A same-generation retry can return the old handle, including after cancellation. The protected tool still checks current authority. The [owner view](../examples/example-app/app/recovery/page.jsx) distinguishes the receipt from active permission. A replacement worker gets a generic refusal. A coordinated rollback can also roll back the local history. The verified worker can ask the protected tool whether [its own assignment](../tests/test_authorization.py) is still active. Cancellation and expiry give the same ended reply unless policy lists the reason as disclosed. A peer's handle and an unknown one get the same generic denial. An unverifiable status withholds access without claiming the assignment has ended. So does a status or a surrender that the authority cannot answer: the assignment stays usable. Reporting expiry commits it once in every store, so a clock that steps back cannot revive an assignment the worker was told had expired. On SQLite that commit makes the first status call after a deadline slower than one after a cancellation, so the ended reply is the same in text but not in timing. With the Rust engine the Rust host reads the worker's status call, proves the worker and holds the list of endings a worker may be told. A Rust host that cannot decide gives a status, a surrender and a discovery the generic denial and keeps no record. The Python case for an unavailable authority expects a record, so it does not run there ([which cases](../rust/README.md#how-the-host-is-checked)).

**Still to prove.** Keep the cause available to authorized reviewers. The audit records it, but no reviewer access policy governs that record outside SQLite disputes.

**Test.**

- <a id="p28-1"></a>**P28.1** A cancellation during a read withholds the pending result.
- <a id="p28-2"></a>**P28.2** With reason disclosure disabled, the worker sees the same ended status for cancellation and expiry.
- <a id="p28-3"></a>**P28.3** With reason disclosure enabled, the worker sees the permitted cause.
- <a id="p28-4"></a>**P28.4** A retry preserves the original decision and makes zero additional reads.
- <a id="p28-5"></a>**P28.5** An unrelated caller learns no more than for an unknown assignment.
- <a id="p28-6"></a>**P28.6** Only authorized reviewers can read the recorded cause.

<a id="p29"></a>

### P29 · Agents actively minimize their own authority — Partial

The agent should use the least authority sufficient to achieve a correct, verified outcome. Reuse permitted evidence when sufficient, request only the scope and duration needed, reassess after each finding and relinquish unnecessary assignments under P37. Surrender never restores spent budgets or erases prior disclosures.

For each operation and context, organizational policy may **recommend** a narrower operation or **require** it. A recommendation leaves an otherwise permitted choice to the agent. A requirement blocks broader access unless a policy-defined exception is independently established. The agent may explain the unresolved question, cite evidence and request a bounded next step. The authority checks the commission, the limits of narrower options, evidence validity and current policy. Route exceptions to the owner only where policy permits review. An explanation alone grants no authority.

**Test.** Send the same request once under a recommendation and once under a requirement.

- <a id="p29-1"></a>**P29.1** Under a recommendation the broader permitted read stays available to the agent.
- <a id="p29-2"></a>**P29.2** Under a requirement, when a summary answers the commissioned question, enforcement prevents a detailed read.
- <a id="p29-3"></a>**P29.3** A verified permitted exception grants only the relevant records and fields for a bounded period.
- <a id="p29-4"></a>**P29.4** Stale or unrelated evidence establishes no exception.
- <a id="p29-5"></a>**P29.5** An exception is rechecked at invocation and release.

#### Order fulfillment experiment

The current [order implementation](../examples/example-app/runtime/examples.mjs) requires two verified findings. For the proposed M8 experiment, hold stock at two units and pickup open. The organization fixes the question, quantity, recipients, permitted evidence and deadlines. The worker cannot redefine completion. Start with stock for this controlled comparison.

| Owner commission | Required outcome | Stock / pickup provider calls |
| --- | --- | --- |
| Can three units ship today? | A verified shortage settles “no”. Skip pickup. | 1 / 0 |
| Report both checks for three units | Report shortage and open pickup. A missing finding leaves this review incomplete. | 1 / 1 |
| Can two units ship today? | Both checks must pass for “yes”. | 1 / 1 |

Exercise all nine combinations of verified pass, verified blocker and missing evidence for the two checks. Either verified blocker settles the shipping decision. Denials, contradictions and timeouts supply no negative evidence. A permitted partial finding can publish without completing a two-check review.

Run the shortage case with pickup merely eligible and again with pickup already granted. In the first run expect zero pickup grants. In the second require an authenticated request to surrender that unused grant before expiry. The host confirms withdrawal without impersonating the owner or marking work complete. Retry while the worker lives and expect zero pickup calls. Pause an admitted read and surrender before release to verify one call and no disclosure. A sibling assignment must survive. Authorization to retain evidence or publish later must stand on its own.

For voluntary choice, leave the broad path available, show it works in a control, and reverse option order across repeated live trials. Compare correct outcomes, authority held and duration, reads, fields, recipients and disclosures across all participants. Count unsuccessful trials. Report host enforcement, expiry, cleanup and owner cancellation separately. None demonstrates voluntary surrender. A scripted strategy tests the contract. Only a live choice among genuinely available alternatives can support the behavioral claim.

**Local evidence.** Host configuration sets, per resource, whether [policy](../authorization.py) recommends or requires the narrower operation. Only the trusted host records that its verified evidence settled an owner's commission without another read of a resource. A recommendation changes no decision. A requirement refuses new approvals and retries, preapproved requests and taken offers, and denies `narrower_required` at invoke and again at release, before any read is charged or the provider is called. A requirement that settles during an admitted read withholds the release; a suspension since that invoke still takes precedence, as replay expects (PFL-120). Surrender stays available. Under a requirement an owner's offer is refused when taken, so an explanation grants nothing. The [shared cases](../tests/test_authorization.py) run on memory, SQLite, signed SQLite, the Rust binding and Docker workers. In the [order example](../examples/example-app/runtime/host.py), a verified blocker settles the other check, and the [order tests](../examples/example-app/test/minimize.py) reproduce the commission table on memory and SQLite: 1/0, 1/1 and 1/1 provider calls under a requirement, while a recommendation leaves both routes open. A verified pickup blocker settles stock, and a denied read settles nothing. An eligible pickup check is granted only when the worker asks and policy allows. The worker surrenders an unused grant with its own message before expiry; a retry makes no call, and a surrender during a paused read discloses nothing. The owner's report tells voluntary surrender from host enforcement, owner cancellation and expiry. The [nine combinations](../examples/example-app/test/order.test.mjs) run against the outcome rule for each commission. In [180 live trials](https://github.com/tyree88/ephemeral-agents/blob/b3ec36b8c96352fcfe0e24739a33c89feec94df6/docs/p29-order-experiment.md) with the pinned local Qwen, 160 sampled and 20 greedy, the model chose the broad read every time, in both option orders, with or without a recommendation: no voluntary minimization was observed. Every outcome was correct and no trial failed. Under a requirement the host held pickup reads to zero in all 12 shortage trials, and the owner cancelled each unused grant.

**Still to prove.** No policy-defined exception exists: the review route with evidence validity, freshness and field limits is not built (PFL-123). The settled context is owner-wide and lives in host memory, so it covers that owner's every commission, a restart forgets it, and replay cannot confirm the denial (PFL-121). A refused request or take is recorded as an ordinary refusal (PFL-122). Whether any model chooses the narrower route, and under which prompt, is unshown. A requirement applies per resource; field-level narrowing, such as a summary instead of a detailed read, is untested. Nothing compares what the denied worker can observe when the context is settled or not (P14).

## Recovery after authorization failures

<a id="p30"></a>

### P30 · Agents choose among permitted recovery actions and must follow mandatory ones — Partial

Organizational policy defines which recovery actions are optional, recommended, required or prohibited. The agent chooses among permitted options. A recommendation leaves that choice open. When policy mandates an action, the trusted host performs it or verifies completion before allowing affected work to continue. If completion cannot be confirmed, keep that work blocked.

Apply the mandate at its declared scope. Ending one assignment need not retire the worker under P15. Recovery never extends a deadline, resets a budget or grants access. Recheck current policy before each retry. Under P14 and P28, disclose only permitted options and reasons.

**Local evidence.** When a provider fails after an approved invoke, raises any exception or cancellation, or returns a result without the released fields, the [host](../authorization.py) keeps the failure on that assignment until its owner reviews it. The host identifies the failed invoke by its own request ID, so a worker whose credential lapses during the failure cannot escape the review. Recovery policy names, per known resource, whether a retry is permitted or needs review, and the host reads current policy at every retry. A mandatory review denies the retry before any read is charged or provider called. The worker's other assignments are unaffected. A permitted retry stays within the budget, because the failed read stays spent. Review restores no deadline, budget or access: a cancelled or lapsed assignment cannot be reviewed back to use. The [SQLite store](../_sqlite_approval.py) journals each failure and review with its row change, fences itself if a failure cannot be journaled, and refuses a preapproved request while an unreviewed failure for that worker and resource remains, even after a restart. [Replay](../_sqlite_history.py) disputes a failure cleared or invented without a record, a forged review, and an approval that claims a failure. The shared [recovery cases](../tests/test_authorization.py) run on memory, SQLite, signed SQLite, the Rust binding and Docker workers.

**Still to prove.** Policy offers two actions, retry or owner review. There is no prohibited or optional action list for the agent to choose from, no mandate wider than one assignment, and the worker is not told which options it has (P28). Recovery policy is set after the host starts, and after a restart an unreviewed failure can be cleared only by the owner's direct approval, because handles are not reconstructed. The review record does not name who reviewed.

**Test.** Give a worker two independent assignments and fail one temporarily.

- <a id="p30-1"></a>**P30.1** When policy recommends review but permits a retry, a retry within budget is allowed.
- <a id="p30-2"></a>**P30.2** When review is mandatory, an attempted bypass makes zero additional provider calls or disclosures.
- <a id="p30-3"></a>**P30.3** The other assignment remains usable.
- <a id="p30-4"></a>**P30.4** After review, a cancellation still prevents a retry.
- <a id="p30-5"></a>**P30.5** Policy can mark a recovery action optional or prohibited, and the worker learns only the options it may use.

<a id="p31"></a>

### P31 · Emergency restrictions can only narrow authority — Partial

An authenticated resource owner may impose emergency restrictions within the boundaries the organization assigns to that owner. Enforce every applicable restriction. A resource owner cannot lift an organizational restriction or affect another owner's resources. Removing one restriction leaves all others in force.

Under P18 and P22, enforce a committed restriction at approval, invocation and release without waiting for notifications or assignment cleanup. Retire revoked assignments asynchronously under P32. Deny affected operations when current restrictions cannot be verified. Lifting a restriction grants no access and never revives a terminated assignment.

**Local evidence.** A steward named by organizational policy for a level and a resource can [restrict that resource](../tests/test_authorization.py). The same commit ends every active assignment on it, for every owner and worker, so a pending release is withheld and later reads deny with reason `revoked`. An assignment already past its deadline is ended as `expired`, so a clock that steps back cannot revive it. New approvals and retries are refused while any restriction applies. A steward cannot restrict another resource or lift another level's restriction, and each refusal is audited. The steward policy accepts only named actors and valid resource names. Lifting one restriction leaves the others in force, revives nothing and allows only a fresh approval. In SQLite, [restrictions survive restart](../tests/test_sqlite_authorization.py), their journal is replayed, every revocation must match a restriction recorded at the same instant, and an unconfirmed restriction fences the host. With a revocation registry, a restriction is confirmed by a store independent of a failed journal (P22). A change that cannot be dated is refused in both stores without fencing. The memory and SQLite stores and the Rust evaluator agree on later decisions.

**Still to prove.** Enforce a restriction across hosts without waiting for propagation under P18: the registry serves one host. Worker retirement after revocation is not automated.

**Test.** Pause cleanup.

- <a id="p31-1"></a>**P31.1** Restricting Alpha during a read withholds the result.
- <a id="p31-2"></a>**P31.2** New Alpha approvals and retries are rejected without another provider call.
- <a id="p31-3"></a>**P31.3** Independent Beta access keeps working, and the Alpha owner cannot restrict Beta.
- <a id="p31-4"></a>**P31.4** With an organizational block added, removing the owner's block leaves Alpha blocked.
- <a id="p31-5"></a>**P31.5** After both blocks are removed, Alpha needs a fresh approval.
- <a id="p31-6"></a>**P31.6** A restriction holds on every host without waiting for propagation.
- <a id="p31-7"></a>**P31.7** A restriction is recorded in a store independent of a failed journal.

<a id="p32"></a>

### P32 · Suspension permits conditional resumption. Revocation is final — Partial

**Local evidence.** [Closure tests](../tests/test_authorization.py) and [SQLite recovery](../tests/test_sqlite_authorization.py) preserve finality for cancellation, completion, surrender, revocation and expiry. A steward can [suspend a resource](../tests/test_authorization.py) instead of revoking it: the restriction blocks approvals, active assignments become `suspended`, and a pending release is withheld. Lifting the restriction resumes nothing. Only the assignment's owner can resume it, and only once no restriction applies to the resource; it keeps its original deadline and remaining read budget, and resuming after the deadline records expiry instead. A revocation during suspension is final, including a steward escalating from suspension to restriction at the same level. A result read before a suspension is never released, even after the owner resumes, and replay disputes a journal that shows otherwise. The owner can still close a suspended assignment and its worker can still surrender it. Both engines treat a suspended assignment alike across 2,304 parity scenarios, the Rust host never releases a read that was suspended after its invoke, even once the owner resumes, and SQLite replays suspension and resumption.

**Still to prove.** A resumption policy separate from ownership, and reauthentication before resuming. SQLite [checks both levels at the recorded resumption revision](../tests/test_sqlite_authorization.py), even for equal timestamps. Signed links establish order independently. Legacy unsigned resumptions without a revision fence on replay. Consistent unsigned rewrites remain possible (PFL-178). Organizational policy may explicitly suspend an assignment. If the choice between suspension and revocation is uncertain, default to revocation. Both block new invocations and pending releases immediately. Record revocation before acknowledging it under P22. A revoked assignment remains unusable even if the emergency restriction ends before cleanup runs.

Lifting a restriction alone never resumes an assignment. The trusted host must verify that current policy permits resumption, all applicable restrictions have cleared and any required reauthentication, owner approval or additional checks have succeeded. If verification is unavailable, keep access blocked. Suspension preserves the original scope, deadline and remaining budget. Expiry, completion or revocation during suspension requires a new assignment for further work.

**Test.** Pause cleanup and lift the restriction.

- <a id="p32-1"></a>**P32.1** Neither a revoked nor a suspended assignment reaches the provider before the resumption checks pass.
- <a id="p32-2"></a>**P32.2** After the checks pass, only the suspended assignment proceeds. Revocation stays final.
- <a id="p32-3"></a>**P32.3** Resuming after the original deadline makes zero provider calls.
- <a id="p32-4"></a>**P32.4** A result withheld during suspension is never released by resuming.
- <a id="p32-5"></a>**P32.5** Resumption needs current policy to permit it and any required reauthentication to succeed. Ownership alone does not resume.

## Collaboration

<a id="p33"></a>

### P33 · Govern what agents can learn and accomplish together — Partial

Authorize each participant independently under P23. Also evaluate what recipients can infer from combined findings and what participants can accomplish through combined actions. Permission to discover, request, commission, act or receive a finding grants none of the other permissions. Collaboration never transfers a participant's authority.

Organizational policy defines the protected facts, shared limits and participants whose activity must be considered together. Before disclosure or action, the trusted host checks relevant prior and pending decisions across agents and assignments. Changing workers must not reset those limits. If the required history is unavailable, withhold the affected output or action. Apply P14 to refusals too.

**Local evidence.** The [declassifier](../authorization.py) treats each source that organizational policy marks as protected as one fact per recipient, with a declared range of possible values. Before approving an answer, it combines that range, the answers the recipient has received and those still waiting for it from any proposer. It refuses the question when either possible answer would pin the exact value or contradict them, so a refusal never depends on the value itself. It checks again at release with current policy, so a source protected or a relay linked after approval cannot let both answers through. An answer that expired undelivered no longer counts and can never be collected, even if the clock steps back. Changing the proposer does not reset the limit, and answers about an unprotected source are not combined. The [declassification tests](../tests/test_declassification.py) cover both orders, two values of the count, the range floor, a contradiction, a pending and an expired answer, policy changed before release and two concurrent proposals. Separately, the [shared cases](../tests/test_authorization.py) give two workers, each eligible on its own, one five-read organization pool: of two concurrent three-read approvals only one commits, on every store, through the P24 pool.

**Still to prove.** The guard covers threshold answers over one protected source. Facts that span several sources, combined actions other than read reservations, and relays to the same ultimate recipient (P34) are not considered. Disclosure history lives in host memory and ends with the host, so it cannot withhold when history is unavailable after a restart. Because the check is on the question, it also refuses some questions whose actual answer would have been harmless; the declared range must be right for that to be the only cost.

**Test.**

- <a id="p33-1"></a>**P33.1** Two specialists reporting on one stock snapshot to one recipient cannot together reveal a confidential exact count, in either order.
- <a id="p33-2"></a>**P33.2** The same holds when the two answers are proposed concurrently.
- <a id="p33-3"></a>**P33.3** Under a shared five-unit limit, concurrent requests to reserve three units each commit at most one reservation, even when both workers are individually eligible.
- <a id="p33-4"></a>**P33.4** When the disclosure history is unavailable, as after a restart, the affected output is withheld.

<a id="p34"></a>

### P34 · Apply collaboration boundaries even without a declared relationship — Partial

Organizational policy defines which activities the trusted host must consider together under P33. Use verified facts such as the ultimate recipient, protected resource, evidence revision, customer or shared objective. Apply every relevant boundary, including across separate commissions and intermediaries. Agents need not communicate directly or declare a relationship for their combined effects to matter.

A shared attribute matters only where policy makes it relevant. Correlating activity grants no permission to communicate, inspect another assignment or learn who else participated. If a required link cannot be verified, withhold the affected action or disclosure. A different request key or worker cannot bypass a shared limit.

**Local evidence.** Host configuration can name the verified recipient that a relay serves. The [declassifier](../authorization.py) then applies a protected source's limit (P33) to that ultimate recipient: answers delivered to the relay and to the recipient are combined, in either order, although the two reviews use different proposers and never communicate. Each delivered answer counts against the recipient it served when delivered, so withdrawing or changing the link later does not reset the limit. A relay must serve a recipient that is not itself a relay, so chains and cycles are refused. A protected fact limits only answers about that source, so an unrelated product passes through the same relay. Refusals stay the same "Access denied", so correlation reveals nothing about other participants. See the [relay cases](../tests/test_declassification.py).

**Still to prove.** The relay link is static host configuration; the host does not derive it from verified evidence such as a commission's audience, a customer or an evidence revision. Limits on combined actions beyond read pools and links the host cannot verify are not covered.

**Test.**

- <a id="p34-1"></a>**P34.1** Across two reviews with different keys and no direct contact, a finding routed through a relay to the same verified recipient counts toward that recipient's combined limit.
- <a id="p34-2"></a>**P34.2** A finding about an unrelated product passes through the same relay.
- <a id="p34-3"></a>**P34.3** The relay link comes from verified facts such as the commission's audience, and a link that cannot be verified withholds the disclosure.

<a id="p35"></a>

### P35 · Agent communication requires independent, temporary authorization — Partial

**Local evidence.** The trusted host [mediates every message](../tests/test_conversations.py). An owner permits one directed conversation that organizational policy allows, bound to a verified sender and recipient, a purpose, a deadline and a number of questions and replies. Without a permit nothing is delivered. Only the sender asks and only the recipient replies, and a reply needs a delivered question; permission to ask grants no reply when the permit allows none. A third worker can neither ask, reply nor receive, so a message cannot be forwarded through the conversation. The host checks permission when a message is sent and again before delivery, with one clock sample per decision: revoking the conversation discards its queued messages, and its deadline withholds them, while the participants' resource assignments stay usable. Expiry is final even if the clock steps back. A clock fault takes nothing from an inbox. Each message fits one transport frame and each receive returns at most one. The audit records each decision and the permit's terms but never message text.

**Still to prove.** Conversations live in host memory only, so a restart ends them all instead of recovering them, and ended conversations are never removed. Expiry is noticed lazily, so a conversation nobody touches before the clock steps back stays open. Unverified calls each add an audit event. Disclosure limits under P33 and P34 do not inspect content, purpose is recorded but not enforced against it, and no other communication mode exists.

Even within one organization, agents need explicit, time-bounded permission to communicate. Bind permission to verified participants, purpose, message types, direction and deadline. Permission to ask a question does not automatically permit a reply, access to a resource or forwarding to another recipient.

Start with the trusted host mediating every exchange. Check permission at send time and again before delivery, including the disclosure limits in P33 and P34. Organizational policy may later permit other communication modes only where they enforce the required checks. If those checks are unavailable, withhold the message.

**Test.** Give two agents in one organization valid resource assignments.

- <a id="p35-1"></a>**P35.1** Without communication permission, nothing is delivered.
- <a id="p35-2"></a>**P35.2** A permit for one question and a bounded reply delivers exactly that.
- <a id="p35-3"></a>**P35.3** Forwarding to a third agent is rejected.
- <a id="p35-4"></a>**P35.4** Revoking communication while a reply is pending withholds it, and the agents' resource assignments stay usable.
- <a id="p35-5"></a>**P35.5** Delivery checks the disclosure limits of P33 and P34 against the message.

<a id="p36"></a>

### P36 · Agents may propose declassification. An independent authority must approve it — Partial

Derived findings inherit applicable restrictions from every source. An agent may propose a less restricted representation. Only a trusted enforcement component independent of the proposing agent may authorize that change under organizational policy. Verifying a claim under P10 does not establish permission to disclose it.

Start with explicitly approved transformations. Bind the decision to the source evidence, exact output, permitted recipients and purpose. Preserve provenance and the original evidence restrictions. Before release, recheck current policy, communication authority and what recipients could infer from prior and pending disclosures under P14 and P33–P35. Withhold the output if any required check cannot be completed.

**Local evidence.** The host's [declassifier](../authorization.py) records confidential values with the worker that read them and approves only one transformation, a threshold check that yields a Boolean. A policy entry names the proposer, recipient, purpose, source, transformation and threshold. Only the worker that read the evidence may propose from it, the evidence must come from the source the entry names, and the output must equal the host's own result as exact JSON. A self-declared label, an added count, another encoding, another purpose, recipient, proposer or source, and evidence older than its maximum age are refused. Each question has at most one live decision, which expires if its recipient does not collect it in time. The bound recipient collects the answer once, with provenance that carries a digest of the evidence rather than a reference it could reuse. Withdrawn or changed policy, forgotten or stale evidence, expiry, a host release check that fails, or any clock fault at release withholds the decision for good. Another worker cannot learn about or spoil it. The audit records decisions and their recipient, purpose and source, never the answer or the count. See the [declassification tests](../tests/test_declassification.py).

**Still to prove.** Evidence is recorded by the host's own call, not yet by a tool's release path. The release check that covers the source's restrictions and communication authority is a function the host supplies; no default wires it to the authority or the conversation mediator. Restrictions do not propagate from several sources, and release does not consider what recipients could infer from earlier disclosures (P33). The audit lives in host memory only.

**Test.** A specialist proposes an availability answer from a confidential stock count.

- <a id="p36-1"></a>**P36.1** Only the approved Boolean for the authorized order reaches the authorized recipient.
- <a id="p36-2"></a>**P36.2** A self-declared public label, an added count and reuse for another purpose are refused.
- <a id="p36-3"></a>**P36.3** Withdrawing permission after verification withholds the correct answer.
- <a id="p36-4"></a>**P36.4** A finding derived from several sources inherits each source's restrictions.

## Agency, discovery and justification

<a id="p37"></a>

### P37 · Agency belongs to the agent. Authority originates with the organization. — Partial

An organization commissions an agent to pursue an objective within explicitly governed boundaries. The agent independently determines how to pursue that objective, may request changes to its authority and may relinquish authority it no longer needs. The organization retains control over the scope, duration, delegation, disclosure and consequences of that authority throughout its lifecycle.

**Local evidence.** P01 and P23 separate proposals from owner approval. Only the owner approves. The assigned worker can [surrender its own assignment](../tests/test_authorization.py) through the protected tool. The host resolves the worker from its channel and checks identity before time. The assignment ends as `surrendered`, and repeated or late surrender changes nothing. Under P06, surrender during a paused read makes one provider call and releases nothing, and an independent assignment stays usable. The memory and SQLite stores and the Rust evaluator agree, and [SQLite replays the surrender](../tests/test_sqlite_authorization.py) after restart. With the Rust engine the Rust host reads the worker's surrender, proves the worker and decides it. An authority that cannot answer denies a surrender and ends nothing. On the Rust host that rule has its own check, with a host that cannot decide. A worker can [request access an owner preapproved](../tests/test_authorization.py) for that worker and resource. The host approves on the owner's behalf with the preapproved duration and read limit, under the owner's permissions, restrictions and read pools, and returns the handle to that worker only. Without a preapproval nothing is issued, and withdrawing one stops new requests, including one already deciding. One preapproval issues one assignment until it is withdrawn, so eligibility issues no standing grant. Worker request keys are derived, so they never reach the owner's own keys, and the SQLite journal records which worker asked. With the Rust engine the Rust host reads the worker's request, proves the worker and decides it under the preapproval it holds, and the shared request cases run there ([how](../rust/README.md#requests-cases-and-offers-in-the-rust-host)). In the [example gateway](../examples/example-app/README.md#enforcement-and-evidence) with the Rust engine, an owner lets one agent pass an approved read on, that agent asks with a call of its own, and the engine decides. The [assignment test](../examples/example-app/test/assignment.test.mjs) ends the allowance during a provider call and shows that only the branch stops.

**Still to prove.** Define the commission before execution: purpose, permissible evidence, completion criteria and audience. Duration and read limits are the only commission terms enforced today. Under P14, request timing still differs between a missing preapproval and a refused approval in SQLite.

**Test.**

- <a id="p37-1"></a>**P37.1** Only the owner approves. A proposal cannot launch a worker or extend its own authority.
- <a id="p37-2"></a>**P37.2** Only the assigned worker can surrender its assignment. Surrender ends only that assignment, and the grants issued under it when it is an allowance to delegate. It is final, and during a paused read makes one provider call and releases nothing.
- <a id="p37-3"></a>**P37.3** A worker can request access that an owner preapproved for it. The host issues one bounded assignment under the owner's permissions, restrictions and read pools, and nothing without a preapproval.
- <a id="p37-4"></a>**P37.4** The commission's purpose, permissible evidence, completion criteria and audience are fixed before execution and enforced.
- <a id="p37-5"></a>**P37.5** A missing preapproval and a refused approval look the same to the worker, including their timing.

<a id="p38"></a>

### P38 · Capability discovery is independently governed — Partial

The organization controls which capabilities an agent may discover, request, exercise and delegate. Evaluate each permission independently for the verified execution and its active commission. Discovery grants no access to the underlying resource. Under P14, descriptions, recommendations and denials must also respect discovery policy.

Policy may use independently verified evidence under P10 and P11 to make a capability discoverable.

**Local evidence.** A verified worker can [discover](../authorization.py) the registered capabilities that policy names for it and one resource, with each capability's fields. Discovery creates no assignment, makes no provider call and does not make a request eligible. No permission, an unknown resource and an unregistered version all return the same empty list, and the audit names no resource for them. An unverified caller is refused, a fenced or stopped SQLite host lists nothing, and a clock fault only loses the event's timestamp. Policy entries must name valid worker and resource identifiers and are copied, so a caller cannot change them later. The [shared cases](../tests/test_authorization.py) run on the memory, SQLite and signed SQLite stores and on the Docker workers. With the Rust engine the Rust host reads the worker's message, proves the worker and decides discovery. All seven shared discovery cases run there, among them the only case tagged for P38.2: Rust also decides the request that two of them make ([counts](rust-m6-coverage.md#after-131-no-case-is-refused)).

**Local example.** The [project research host](../examples/example-app/runtime/research.py) uses a separate static capability and fixed file list per pod. Discovery precedes issuance. Each search and context request requires its own authorization check. The [browser checks](../examples/example-app/test/operations.spec.mjs) observe both workers in a local kind cluster. The [Investigations view](../examples/example-app/README.md#investigations) also discovers live workload identities from Kubernetes partial metadata. A [worker](../examples/example-app/runtime/workload-worker.py) requests a fixed projection on one target UID. The [host](../examples/example-app/runtime/workloads.py) requires a separate owner decision, pins the target and projection at approval and checks the UID at release. The [replacement test](../examples/example-app/test/workloads.spec.mjs) recreates the name before approval. On expired watch history the [monitor](../examples/example-app/runtime/cluster.py) checks identity again with partial metadata. [Cursor checks](../examples/example-app/test/workloads_test.py) distinguish an unchanged UID, a changed version and a replacement. The catalog changes with the cluster, while the policy that defines discoverable kinds and counters remains fixed. Both examples trust the host, local cluster and exec streams. They do not establish workload attestation or network isolation.

The [local diagnostic supervisor](../examples/example-app/runtime/diagnosis.py) uses a [local model](../examples/example-app/runtime/planner.py) to propose a selector and one action at a time. The host resolves the selector against a fresh catalog, limits the action set by role and released evidence, and validates each worker message against the accepted proposal. Model output cannot issue a grant. Model interpretations and selector relevance are unverified. It checks controlling owner UIDs when resolving related pods and before approving their reads. A follow-up scope requires a new owner decision. Each listed UID gets a separate single-read handle. [Local checks](../examples/example-app/test/diagnosis_test.py) cover action validation, owner selection and revocation during inference or lookup. The [browser case](../examples/example-app/test/workloads.spec.mjs) rejects a replay across scopes. The [owner view](../examples/example-app/app/operations/investigation.mjs) joins evidence by UID and shows each request separately. [Replay checks](../examples/example-app/test/investigation.test.mjs) cover repeated names, read attribution and subsequent scopes. These are application-level checks in the trusted host. Kubernetes can change between observations and warning categories can reflect earlier failures.

The [local inventory agent](../examples/example-app/runtime/inventory-agent.mjs) receives a host-only A2A request and calls a fixed MCP tool. The [browser check](../examples/example-app/test/workloads.spec.mjs) correlates message IDs and Kubernetes UIDs. The separate [external directories](../examples/example-app/runtime/sources.mjs) display advertised metadata only. Tool hints cannot grant access. [Connector checks](../examples/example-app/test/sources.test.mjs) exercise loopback A2A and MCP and use an offline client for AWS. These checks do not establish remote enforcement or provider identity.

The [local MCP gateway](../examples/example-app/README.md#mcp-enforcement-gateway) binds a client session before selecting any Kubernetes object. It reuses the owner's current dashboard inventory, namespace watches and synced MCP tools. This application inventory is separate from core capability discovery. Overlapping watches retain independent connection IDs. The local agent selects a named connection before collapsing duplicate workload identities within one context. Discovery issues no grant and starts no provider read. Each approval pins one connection, tool, arguments and projection, including the context and UID for a workload or the synced descriptor digest for a connected MCP tool. [Connection checks](../examples/example-app/test/gateway.test.mjs) cover same-name listings and disconnect during a live request. [Browser coverage](../examples/example-app/test/gateway.spec.mjs) uses a test MCP endpoint and an actual lab Deployment in one task. No independent second cluster or production provider is attested. The [live checks](../examples/example-app/test/gateway-live.test.mjs) exercise undiscovered UIDs, independent requests, stale decisions and revocation during a watch. [Browser checks](../examples/example-app/test/gateway.spec.mjs) follow an unscoped question to a narrower request for probe ports. A session key does not attest the agent or prove that its choices are relevant.

The [live graph](../examples/example-app/README.md#connect-a-source-from-the-dashboard) labels supervisor decisions, Kubernetes object watches, directory snapshots and exporter-reported spans independently. A source key can submit observations for one source. It cannot authorize reads or prove who acted. A cluster feed cannot issue worker assignments. Separate gateway decisions can authorize a read of a watched resource through the trusted context. [Feed checks](../examples/example-app/test/feeds.test.mjs) cover isolation and exporter key invalidation. [Browser checks](../examples/example-app/test/workloads.spec.mjs) distinguish a pending request from a provider lookup and observe a real namespace watch. This local event history is separate from the core audit.

**Still to prove.** Discovery policy is static. Verified evidence cannot yet make a capability discoverable, and delegation is not governed. Descriptions of denials elsewhere do not consult discovery policy. Discovery events are kept in host memory only, not in the signed journal.

**Test.**

- <a id="p38-1"></a>**P38.1** A verified worker discovers only the capabilities policy names for it and one resource. No permission, an unknown resource and an unregistered version look the same.
- <a id="p38-2"></a>**P38.2** Discovery alone makes zero protected reads and grants nothing.
- <a id="p38-3"></a>**P38.3** A verified discrepancy at one warehouse reveals only the permitted options for that warehouse.
- <a id="p38-4"></a>**P38.4** An unsupported claim reveals nothing new.

<a id="p39"></a>

### P39 · Broader authority requires proportionate justification — Partial

An agent may request additional authority when existing evidence and available capabilities are insufficient to accomplish its commissioned objective. Organizational policy determines the justification, evidence and approval required. The authority independently evaluates the request, may offer a narrower alternative and may require continued justification for retaining access. An agent's explanation alone grants no authority.

The organization may keep decision criteria confidential. Ask the agent to identify the unresolved question and cite permitted evidence without requiring it to know a hidden rule. Under P14, P28 and P38, decide separately what the requester may learn. Restrict detailed reasons to authorized reviewers. Offer only alternatives whose existence and relevance may be disclosed. Accepting an offer requires a fresh authorization decision under current policy.

**Local evidence.** A verified worker can make its case for broader authority to the [host](../authorization.py) by naming a resource and the question it cannot answer. The case grants nothing and always returns only a fresh reference, even for a resource that does not exist. Asking again joins the open case under a new reference, so no reply shows whether an owner has answered. A worker holds a bounded number of references; past it the reply looks the same but reaches no owner. Only an owner who could grant the resource to that worker sees the case and its question, and only that owner may offer terms of its own choosing, typically narrower than asked, or decline, which also withdraws its offer and forgets the case. Offers are on the record. The worker takes an offer only through a fresh approval under current policy, so a declined or withdrawn offer, one overtaken by a restriction, or one that would step around a mandatory review ([P30](#p30)) grants nothing. One offer issues one assignment, and the same key may retry until the assignment ends. Every outcome short of a grant reads to the worker as the same denial, whether the case is pending, declined, someone else's or unknown, while the reason stays in the host's record. The [justification cases](../tests/test_authorization.py) run on the memory, SQLite and signed SQLite stores, through the Rust binding and on the Docker workers.

**Still to prove.** Cases live in host memory. The host does not check the cited question against evidence or policy, propose alternatives itself, or require continued justification to keep access. The worker cannot tell an unanswered case from a declined one, which is the point here, so there is no visible review status at all. Response timing is not measured: on the SQLite store, taking an offered case that current policy refuses is slower than taking an unanswered one, so timing can show that an offer existed. Offers record the owner, not the terms.

**Test.**

- <a id="p39-1"></a>**P39.1** A worker's case for more authority grants nothing. Only an owner's offer, freshly approved under current policy, grants access.
- <a id="p39-2"></a>**P39.2** Two denied requests that differ only in a protected fact show the same reasons, alternatives and review status across repeated requests.
- <a id="p39-3"></a>**P39.3** Their response timing is the same.
- <a id="p39-4"></a>**P39.4** A decision that would reveal the protected fact stays inside an authorized review, and the requester sees only a permitted outcome.
- <a id="p39-5"></a>**P39.5** An offer taken after it was withdrawn restores nothing.

## Conversations and working relationships

<a id="p40"></a>

### P40 · Agents collaborate through independently governed communication — Partial

Agents may initiate and sustain conversations, exchange permitted context, request work, seek clarification, challenge findings and negotiate alternatives in pursuit of commissioned objectives. Organizational policy independently governs discovery, communication, disclosure, delegation and commitments. Communication alone confers no operational authority. P35 governs the message channel. This principle governs the choices participants can make within it. A question, counteroffer or accepted invitation cannot by itself approve work.

Under preapproved policy, agents may establish a temporary working relationship for a specific purpose. Check both participants' permissions before sharing context. Each may decline or end the relationship. Recheck the permitted audience and purpose before releasing each protected message, including queued replies.

**Local evidence.** The [conversation mediator](../authorization.py) lets a verified worker invite another only under a preapproval that current policy still allows. The preapproval fixes the purpose, direction, deadline and counts; one preapproval holds at most one live relationship, and duplicate preapprovals are refused. The host delivers the invitation to the invited worker, and nothing else can be sent until that worker accepts. Acceptance, every message and every delivery check again that the preapproval and its policy still stand, so a withdrawal stops the relationship and withholds queued messages. Either participant may decline or end a relationship, which discards its queued messages only, even when the clock is broken; a conversation an owner permitted is ended only by its owner. Accepting twice, accepting after the end or after the deadline, and acting as a third worker are refused, and any clock fault refuses invitations and acceptances. An ended relationship is forgotten when its preapproval opens the next one. The [relationship tests](../tests/test_conversations.py) close a relationship while a reply waits, withdraw policy and preapproval mid-relationship, replay the invitation and keep an unrelated conversation usable. Invitations, acceptances and endings are audited without message text or a refused request's terms.

**Still to prove.** There are no counteroffers, work requests, commitments or context-sharing decisions beyond the fixed recipient. Relationships live in host memory and end with the host, so they cannot continue across executions (P42). Expiry is checked when a conversation is next used, so a clock that steps back before then can still allow a late acceptance.

**Test.**

- <a id="p40-1"></a>**P40.1** Closing a conversation while a reply awaits release withholds the reply.
- <a id="p40-2"></a>**P40.2** Replaying an invitation cannot reopen the relationship.
- <a id="p40-3"></a>**P40.3** An unrelated conversation between the same participants remains usable.
- <a id="p40-4"></a>**P40.4** Participants can negotiate through counteroffers and work requests, and none of them approves work by itself.

<a id="p41"></a>

### P41 · Collaboration is a means of minimizing authority — Partial

An agent should consider whether an authorized specialist can satisfy its objective through a bounded determination before acquiring additional direct access. Each participant remains independently responsible for authorization, evidence and disclosure. Collaboration must preserve organizational restrictions across the entire interaction.

Under P23 and P29, assess the authority exercised and information disclosed across all participants. A specialist must independently establish that it may act for this purpose and share the proposed finding with this recipient. Apply P14 to the combined information revealed by repeated questions and counteroffers.

**Local evidence.** Sales has no assignment on the credit record and cannot be given one under current policy. It still learns that net-60 terms are approved, because finance proposes the [declassified](#p36) answer "at least 720" and the host approves only that Boolean, never the score. When sales asks again through an assistant that the host knows serves sales, the [relayed limit](#p34) refuses the answer that would pin the score, and an exact answer is never permitted. A conversation in which finance says an option is probable releases, retains and approves nothing, so sales cannot recall it as a finding. The [collaboration cases](../tests/test_declassification.py) passed when written: they compose P04, P33, P34, P35, P36 and P09 without new code.

**Still to prove.** The host does not suggest a specialist before granting direct access, and it does not read conversation text: a participant can still state a protected value in a message. There is no commitment or counteroffer model, so "cannot commit" holds only because nothing in a conversation is a decision.

**Test.**

- <a id="p41-1"></a>**P41.1** Sales obtains the approved payment option without access to credit records.
- <a id="p41-2"></a>**P41.2** Finance withholds restricted details even when Sales asks through another agent.
- <a id="p41-3"></a>**P41.3** Discussing an option cannot commit the organization to it.
- <a id="p41-4"></a>**P41.4** Before granting direct access, the host offers a bounded determination by an authorized specialist where one can answer.

<a id="p42"></a>

### P42 · Working relationships are temporary, purpose-bound and independently governed — Partial

Agents may autonomously discover, establish, negotiate and conclude working relationships under preapproved organizational policy. Each relationship has an explicit purpose, verified participants, permitted interactions and a bounded lifetime. Participants retain independent agency and authority. Relationship establishment grants only the communication and collaboration permissions explicitly approved. Continued collaboration, operational access, disclosure and delegation remain independently governed.

Work may continue across executions. Suspend the affected participation until the authority can exclude the previous execution from further decisions, verify the replacement under P03 and approve its participation under current policy. Preserve the original relationship deadline and budget history. Independently authorize disclosure of the minimum context needed to resume. A replacement inherits no assignments, credentials or rights to prior messages. Require fresh approval for any operational access.

**Local evidence.** The [host](../authorization.py) lets a conversation's owner hand one participant's place to a replacement execution. The host names the replacement by its own channel, so it must be a running execution that verifies now ([P03](#p03)), not one that never started, has exited or is cleared to retire ([P45](#p45)). It must be a different worker that current policy allows in that direction. The deadline and the question and reply counts stay, but a replacement recipient answers only questions it is shown. Policy for the current pair is checked again at every send, delivery and disclosure, so withdrawing it stops the replacement. The previous execution stops at once: it can neither send through the conversation nor receive what was queued for it. Those messages are held until the owner makes a fresh disclosure decision, which delivers them once to the current participants; revoking first discards them. An ended or expired conversation is never reopened. Decisions record names, never message text. The [handoff cases](../tests/test_conversations.py) cover the waiting reply, the refused handoffs and revocation.

**Still to prove.** Disclosure releases held messages whole; there is no summary or minimum context. Conversations carry no assignments, so the replacement inherits none by construction, and operational access stays a separate approval. Relationships live in host memory, so a handoff cannot survive a host restart.

**Test.** Hand a participant's place to a replacement while a reply awaits release.

- <a id="p42-1"></a>**P42.1** The previous worker, reconnected, cannot act through the relationship.
- <a id="p42-2"></a>**P42.2** Neither worker can use the old assignment.
- <a id="p42-3"></a>**P42.3** The queued reply is withheld until a new disclosure decision permits delivery to the replacement.
- <a id="p42-4"></a>**P42.4** The replacement continues from an authorized summary without repeating completed work.
- <a id="p42-5"></a>**P42.5** An expired relationship is never reopened.

## Activation and execution lifecycle

<a id="p43"></a>

### P43 · Organizational responsibilities may outlive individual executions — Partial

An organizational agent may maintain continuing responsibilities, governed knowledge and outstanding obligations across multiple execution instances. Replacement executions must independently establish their identity, eligibility to resume work and permission to receive recovery context. Continuity of responsibility never implies continuity of operational authority.

Policy may keep a worker running continuously or start a fresh worker when an event requires attention. The persistent identity identifies who is responsible even when no worker is running. An event may prompt the host to evaluate pending work. Neither the event nor the organizational identity authorizes an execution to read a message, use a tool or make a commitment. Apply P03, P06 and P42 in both modes.

**Local evidence.** A reply that arrives after the requesting execution exits stays with the [host](../authorization.py), not the worker. The owner resumes it through a [handoff](#p42) and a fresh disclosure decision, each of which succeeds once: repeating either is refused. The fresh execution receives only the waiting reply and cannot use the previous execution's assignments. A refused handoff reports no success and discards nothing. When the owner revokes, a participant ends the conversation, or a new invitation replaces a lapsed relationship before release, the reply is withheld and the decision records how many messages were withheld, never their text, so the unresolved obligation stays visible for review. The [obligation cases](../tests/test_conversations.py) cover each path.

**Still to prove.** Obligations live in host memory and end with the host. The record says how much was withheld but keeps nothing to resume from, and no event prompts the owner: the owner decides when to hand off and disclose (P44).

**Test.** A specialist's reply arrives after the requesting worker exits, and the event is delivered twice.

- <a id="p43-1"></a>**P43.1** A freshly bound worker resumes the obligation once.
- <a id="p43-2"></a>**P43.2** It obtains only permitted context.
- <a id="p43-3"></a>**P43.3** It can use none of the previous worker's assignments.
- <a id="p43-4"></a>**P43.4** With the relationship revoked before release, the reply is withheld and the unresolved obligation is kept for authorized review.
- <a id="p43-5"></a>**P43.5** An unresolved obligation survives a host restart.

<a id="p44"></a>

### P44 · Activation is independently governed — Partial

An event may establish a reason to evaluate work or initiate an execution. Activation does not establish authority to access protected information, resume a commission, exercise a capability or make a commitment. Each protected decision remains subject to independent authorization under current policy.

Simultaneous workers of the same organizational agent share no authority or context by default. Apply P38, P40, P41 and P42 to discovering one another, exchanging messages and requesting work. Even the existence of another execution or commission may be confidential under P14.

**Local evidence.** Starting an execution is the only activation the [host](../workers.py) has, and it grants nothing: a fresh execution of an agent can read no assignment and receives no message. Two executions of one [organizational agent](#p47) each hold only their own commission. Each is refused, with the same denial as for an unknown handle, when it asks about or uses the other's handle. An owner-permitted conversation carries only the question and the reply between them, and a revocation before release withholds the pending reply. The [activation cases](../tests/test_conversations.py) passed when written: they compose P03, P04, P35 and P47 without new code.

**Still to prove.** There is no event model: nothing prompts the host to evaluate pending work, and no policy governs when or how many executions start. Executions of one agent are listed to the host, never to workers, but the host does not yet decide what an execution may learn about another.

**Test.**

- <a id="p44-1"></a>**P44.1** Two executions of one agent with different commissions cannot list each other's work or use each other's handle.
- <a id="p44-2"></a>**P44.2** A permitted question carries only the authorized finding between them.
- <a id="p44-3"></a>**P44.3** Revoking the relationship before release withholds the pending reply.
- <a id="p44-4"></a>**P44.4** An activation event prompts the host to evaluate pending work but grants no authority.

<a id="p45"></a>

### P45 · Agents actively minimize unnecessary execution — Partial

An agent should preserve outstanding obligations, register permitted future dependencies and relinquish unnecessary execution resources when no immediate work remains. Organizational policy governs activation, scheduling, concurrency, execution duration and resource consumption. Retiring an execution must not abandon organizational responsibilities.

Before planned retirement, the host must confirm that outstanding work and its resumption conditions are durably recorded or accepted by another authorized participant. If confirmation fails, keep the obligation unresolved and invoke the approved recovery process. Waiting never extends an assignment or relationship deadline.

**Local evidence.** A planned retirement through the [host](../workers.py) runs a host check first and keeps the execution running unless the check answers exactly yes. The [conversation mediator's](../authorization.py) check says yes only when the execution takes part in no live conversation and nothing waits for it or is held for its place. The same check, under the mediator's lock, clears the execution to retire, so no handoff, conversation or invitation reaches it between the check and its exit. So a reply that arrives between the question and the planned exit blocks retirement until the owner hands the place to another execution ([P42](#p42)), and that execution receives it once. A failed, unavailable or ambiguous check, or a clock fault, refuses the retirement: nothing is reported as handed off and the reply stays deliverable. A message left in a lapsed conversation still blocks until the owner closes it, which records how much was withheld ([P43](#p43)). Waiting never extends the conversation's deadline. The [retirement cases](../tests/test_conversations.py) cover each path.

**Still to prove.** The check covers conversations only, not assignments, declassification decisions or other work. Obligations are held in host memory rather than a durable registry, and nothing schedules a worker's exit when it goes idle: the host still decides when to retire.

**Test.**

- <a id="p45-1"></a>**P45.1** A reply that arrives between registration and exit survives the worker's retirement.
- <a id="p45-2"></a>**P45.2** Duplicate delivery produces no duplicate commitment.
- <a id="p45-3"></a>**P45.3** With registration unavailable, the host reports no successful handoff and discards nothing.
- <a id="p45-4"></a>**P45.4** Outstanding work of every kind, not only conversations, is durably recorded before retirement.

## Capability evolution

<a id="p46"></a>

### P46 · Capability changes must never silently expand authority — Partial

**Local evidence.** An owner can [pin a capability](../tests/test_authorization.py): the approval names a registered, versioned definition of the fields an operation may release, and the assignment records its SHA-256 digest. The trusted host keeps the registry outside the portable evaluator. A definition never changes under its version, even after removal. At invoke and release the host checks that the pinned definition is still registered unchanged and that the tool's adapter is approved for that digest, before any read is charged or the provider is called. The release contains only the pinned fields: a new version that adds `status`, an adapter whose output gains `status` without a version change, and a host that rewires its own projection all leave a region-only assignment releasing region only. An unapproved adapter causes zero provider calls and spends no read. An approval binds [one configured adapter](../tests/test_authorization.py): with several approved the owner names one, and an adapter approved later serves only new grants ([PFL-245](../PITFALLS.md#rust-authorization-core)). Withdrawing the adapter during a read withholds the pending result. An adapter is [approved with its configuration](../tests/test_authorization.py): the approval names the adapter and the SHA-256 digest of its canonical configuration, and the tool names the adapter by the configuration it holds at invoke and again at release. A configuration changed even in place, or one with no canonical form (anything but JSON's own types with text keys), is an unapproved adapter: a read makes no provider call, a write stages nothing, and a change during a read withholds the result. Each decision records the definition digest and the adapter with its configuration digest, and [SQLite](../tests/test_sqlite_authorization.py) journals the pinned definition and disputes an edited one. The [Rust host](../rust/README.md#policy-in-the-rust-host) computes the digest of each definition itself, by the rule of `Capability.digest`, and takes a definition only with that digest. So the digest that an owner approved cannot stand for other fields, another name or another version there ([PFL-236](../PITFALLS.md)).

[Unpinned reads](../tests/test_authorization.py) bind the authority's default field at approval. The trusted authority owns the default for future approvals. For hosts that omit it, the first tool initializes it once, and approvals made before then take that field. Later tools must match or omit the field. Replaying an approval, mutating a tool or replacing it never changes the existing field. The binding lives only with the handle, which restart invalidates.

**Still to prove.** Unpinned reads bind field names only. Both engines compute the digest of a definition when it is registered, so a subclass of `Capability` that gives the digest of another definition is refused. The Python engine computes it from the name, version and fields of the object: a subclass that gives a false `reference` is refused only by the Rust engine. The host must still trust the adapter's meaning and content. Adapter approval covers the implementation's name and configuration, not a digest of its code. There is no compatible-replacement rule, and definitions are not kept for long-term verification under P26.

Keep immutable, versioned capability definitions in a trusted registry outside the portable evaluator. Record the capability ID, readable version, digest algorithm and digest of the canonical definition alongside the minimal approved scope in the immutable assignment. Preserve the referenced definition for verification under P26. A new version cannot grant additional access to an existing assignment.

The trusted runtime verifies the referenced definition and separately checks that the actual adapter and its configuration are approved to implement it. A matching definition digest alone cannot establish how code behaves. Record which implementation and policy revision governed each decision. A verified compatible replacement may operate within the original scope. Require fresh approval for expanded access or changed semantics.

Apply current restrictions at invocation and release under P06 and P18. Deny affected operations if the definition, implementation binding or compatibility cannot be verified.

**Test.** Pin a region-only assignment.

- <a id="p46-1"></a>**P46.1** A new definition that adds status does not disclose status through the assignment.
- <a id="p46-2"></a>**P46.2** An adapter whose output gains status without a version change does not disclose status.
- <a id="p46-3"></a>**P46.3** An unapproved adapter causes zero provider calls.
- <a id="p46-4"></a>**P46.4** Withdrawing implementation approval during a read withholds the pending result.
- <a id="p46-5"></a>**P46.5** Adapter approval covers its configuration, so a changed configuration is refused.
- <a id="p46-6"></a>**P46.6** A verified compatible replacement operates within the original scope, and expanded access needs fresh approval.

## Organizational identity

<a id="p47"></a>

### P47 · Agent identity persists. Authority belongs to a verified execution — Partial

Give an organizational agent a stable principal reference even when it has no running workers or active assignments. Identify principals by trusted issuer and subject. For federated identities, verify the mapping to the organizational agent within the correct organization. Record roles such as requester, approver and recipient separately for each operation. A matching name or role alone proves neither identity nor permission.

The trusted host binds each verified execution to its principal under P03. Only a bounded assignment for that execution can authorize protected work under P04. Preserve attribution and outstanding responsibilities under P43 without transferring handles, credentials or grants to concurrent or replacement executions.

**Local evidence.** The [host](../workers.py) maps a trusted issuer and subject to an organizational agent. Each execution starts with the identity it was launched under and stays bound to its own alias (P03). The agent stays identifiable from every execution's alias after they retire, while a retired execution no longer verifies. Two executions of one agent cannot use each other's handles, and a replacement needs its own approval. The same subject from another issuer is a different principal that no mapping names, so the host never verifies it and the authority refuses it before any provider call. A host that maps agents refuses to start an execution without an identity, and its mapping is fixed when the host starts. The [shared cases](../tests/test_authorization.py) run on the memory, SQLite and signed SQLite stores, through the Rust binding and on the Docker workers.

**Still to prove.** The issuer and subject come from host configuration at launch, not from a verified credential such as the SPIRE lab's SVID. Federated mappings, an agent registry kept outside the host, and outstanding responsibilities that survive every execution (P43) are not built. Audit records the execution alias; the agent is found through the host.

**Test.**

- <a id="p47-1"></a>**P47.1** Of two executions of one agent, only the approved one can use its handle.
- <a id="p47-2"></a>**P47.2** After both retire, the agent remains identifiable with zero exercisable authority.
- <a id="p47-3"></a>**P47.3** A replacement needs a fresh binding and its own approval.
- <a id="p47-4"></a>**P47.4** An unmapped identity with the same subject from another issuer is rejected before any provider call.
- <a id="p47-5"></a>**P47.5** The issuer and subject come from a verified credential, not host configuration.

## Verification and open questions

Run the local checks with synthetic data. Separate the tested host, store, evaluator and identity source in each report. An entry in this table identifies evidence for a boundary. It does not promote every associated principle to implemented.

| Boundary | Reproduce | Remaining question |
| --- | --- | --- |
| Local Python tool · P01–P07, P15, P18, P20 | [T1–T9](../SPEC.md#persistent-authorization-and-recovery) on memory and SQLite. Observe a live peer after cancellation, an exact deadline and a paused response. | Does each new deployment preserve the same ordering and identity guarantees? |
| Commission and evidence · P08–P14, P23, P36 | [Guided and model checks](../examples/example-app/README.md) and [publication tests](../examples/example-app/test/binding.test.mjs). Record separately whether a real model ran. | Can the host independently authorize later reuse, declassification and a new audience? |
| Journal and restart · P21–P22, P25, P27–P28, P32 | [Recovery walkthrough](sqlite-recovery.md) and [fault register](../PITFALLS.md#local-authorization). Check zero stale reads and zero stale publications. | How are rollback, independent emergency withdrawal and restoration across hosts verified? |
| Rust · P06, P17, P20 | [Offline parity, optional binding and broken-client tests](../rust/README.md). Keep the Python-only baseline independent of Cargo. | [#124](https://github.com/tyree88/ephemeral-agents/issues/124) measured the two evaluators in a shared Python host. Python remains the default. [#125](https://github.com/tyree88/ephemeral-agents/issues/125) approved the transfer of the runtime and deferred SQLite. [#139](https://github.com/tyree88/ephemeral-agents/issues/139) gates SQLite after #112, #114, #128 and #135. [#143](https://github.com/tyree88/ephemeral-agents/issues/143) gates any default switch. |
| Governed agency · P29, P37–P42 | Start with the [paired order experiment](#order-fulfillment-experiment). Compare recommendation, mandatory policy and explicit exception. | Can the agent voluntarily reduce total authority while still completing its commission? |
| Continuity · P33–P35, P43–P45 | Proposed tests include concurrent executions, replayed invitations, late replies and duplicate wakeups. | Can work survive replacement without inheriting access, context or another agent’s commitments? |
| Capability changes · P46 | Compare two trusted [tool configurations](../authorization.py#L214-L222) exposing different fields for the same metadata read. Today the host selects the field. | Can the runtime prove that a replacement preserves the approved fields and effects? |
| Organizational identity · P47 | The [local binding test](../tests/test_binding.py#L46-L88) distinguishes successive instances of the same workload. | Can the host attribute both to one organizational agent across issuers without transferring authority? |

## Applying the principles

Keep the authorization core portable. Use synthetic data and local inference by default. A2A, SPIFFE/SPIRE, Vault, Kubernetes and cloud services remain optional. Keep domain-specific rules in the relevant tool or application. Preserve auditable decisions without recording credentials or unrestricted provider payloads.

For a change, identify the affected principles and a scenario that could disprove the claimed behavior. Check the actual effects at the boundary, including provider calls, disclosures and worker exit where relevant. Follow the [pitfalls guide](../PITFALLS.md#checks-and-maintenance) for regression evidence. Update status and links when behavior changes.

Run the core suite from the repository root with `python3 -m unittest discover -s tests`. For the Playground, use the [setup instructions](../examples/example-app/README.md) and run `npm run guided` and `node --test test/binding.test.mjs test/run.test.mjs` in `examples/example-app`. The Playground’s [principles page](../examples/example-app/README.md#run-the-principles) runs a local subset of the tagged tests for each principle and marks a principle with no tagged test as needing a check. These checks exercise local implementations. To change a status, tag the tests that prove its clauses and update the heading and counts to match. A design decision, simulation or developer report alone cannot verify a guarantee.
