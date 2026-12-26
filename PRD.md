# Product requirements · Ephemeral Agents

**Release target: local reference implementation.** The primary user is a developer adding revocable access to an existing agent tool. The operator who approves work needs to stop one assignment without taking another offline.

## The outcome

A developer can keep their agent, identity provider and orchestration framework. They connect a protected tool to an authorization decision, approve one action on one resource, and demonstrate exactly when that permission ends. An operator can trace the decision to an agent and assignment without collecting prompts, credentials or resource contents.

**First use case.** A and B both review metadata for bucket alpha. A's assessment is cancelled. Both agents stay online with valid sessions. A loses access while B continues. The provider sees only B's post-cancellation read.

## Release criteria

All rows are required for the local release. Each links the user outcome to black-box checks in the [implementation spec](SPEC.md#testing-decisions) and work in the [build plan](BUILD_PLAN.md).

| ID | Developer or operator outcome | Checks | Work |
|---|---|---|---|
| RQ1 | An owner approves a bounded assignment. Duplicate delivery cannot expand it. | T1 | A1–A5 |
| RQ2 | The tool distinguishes authenticated workers and rejects exchanged handles, wrong operations and other resources. | T2, T3 | A6, A9 |
| RQ3 | Revocation, expiry and completion stop the next call. Another valid assignment keeps working. | T4, T5 | A7, A10 |
| RQ4 | Missing authority denies access. Previously admitted work cannot publish after revocation if release is checked afterward. | T6, T7 | A7, A11 |
| RQ5 | A reviewer can reconstruct decisions and count provider calls without seeing secrets. | T8 | A8, A11 |
| RQ6 | A new contributor can reproduce the comparison offline using one command after setup. | T9 | A12, P1–P3 |

## Boundaries

The core owns assignment decisions. The integrating application owns authentication infrastructure, worker lifecycle, resource credentials and the protected access path. The local example supplies a trusted launcher and synthetic provider so the boundary is visible. Existing agents may remain running across tasks.

The first release makes no claim of universal compatibility. Claim portability only for runtime pairs that pass the same checks. The A2A specialist example, cloud deployment and independent OAuth issuer experiment each have their own opt-in milestone. None changes the local release criteria.

## Core product primitives

These are the intended developer-facing contracts for the task-oriented engine. They describe product behavior, not claims that every capability is implemented today. The [core primitives index (#261)](https://github.com/tyree88/ephemeral-agents/issues/261) organizes the related acceptance work.

### Task

A task is the owner-controlled lifecycle of a bounded piece of work. Starting it grants no access. The owner starts and permanently ends it; grants, conversations and evidence may be attached while it is active. The local Rust task has an owner and a shared live flag. It is not a persistent or distributed task service.

**Object contract (developer-facing; not a storage schema).** The fields below describe the desired model. On `dev`, a Rust task has `owner`, a shared live flag, an optional host-local reference for callers in another process (#263) and a random label used only in records (#257). None of them is a persistent identifier.

| Field | Type / accepted meaning | Authority and delivery boundary |
| --- | --- | --- |
| Task reference | Opaque, host-issued reference to one task | Current host-local object identity, and for workers of the Rust service a random reference that lasts as long as that service process; a stable, distributed identifier is future. Caller text does not prove identity. |
| Owner | Verified owner reference | Required; only the owner may end the task in the current scope. A mismatched owner is refused. |
| Lifecycle | Active / ended | Current shared live flag, engine-owned; creation starts active; end is permanent. Never infer workflow completion from ending. |
| Relationships | References to attached grants, conversations and evidence; participating executions derived from those records | Engine-owned membership/evidence, not a second mutable permission list. No authority from attachment alone. |
| Lifecycle evidence | Start/end event, accountable actor, decision and trusted time when available | Engine-observed evidence, not additional required storage fields for #250–253. Unavailable time must not restore access. |
| Descriptive metadata | Optional human-readable name, purpose or external work reference | Future display/context only; not an authorization rule or required for the current demo. |
| Parent task reference | Optional reference to an explicitly authorized parent | #255, on `dev`: the owner names a live parent when it starts the task and cannot change it later, so there are no cycles, and no child outlives its parent. The parent's grants do not limit a child's (#262 limits only what a worker delegates). |
| Task deadline | Optional validated deadline | Future; #250–253 retain individual grant deadlines and do not add task deadlines. |

- Ending a task refuses new attached grants and protected actions, withholds pending reads and undelivered messages or disclosures, and leaves unrelated tasks running.
- A grant retains its own operation, resource, expiry and other constraints. Ending a task never extends a grant or grants authority to an agent.
- Already delivered information and committed effects cannot be taken back. A write already admitted to commit must be reconciled under the existing ending rules; an uncertain outcome is not a confirmed rollback.
- Ending is permanent. Resuming the work requires a new task and fresh grants.
- Nested tasks (#255, on `dev`) give each child its own lifecycle. Ending a child preserves its siblings; ending a parent ends every descendant. Only the owner starts a child task. The owner approves each grant of a child, or gives a worker an allowance to delegate within one task (#262, on `dev`). The parent's grants do not limit those of a child.

### Agent

An organizational agent has a stable principal, while each running execution has its own verified identity. The same execution may participate in more than one task only under explicit policy and demonstrated retained-state isolation, including memory, files, connections and model context ([P15](docs/architecture-principles.md#p15), [P47](docs/architecture-principles.md#p47)). Identity and authority are independent: registration establishes the execution, not standing permission. The agent can invoke only explicitly authorized actions, and retirement concerns the execution itself. Roles such as orchestrator, specialist or reviewer are descriptive metadata, not authority.

**Object contract (developer-facing; not a new identity registry).** Keep the organizational principal and verified running execution distinct. Existing host identity bindings are the foundation; one running execution in two tasks is verified on `dev` for reads (#256).

| Field | Type / accepted meaning | Authority and delivery boundary |
| --- | --- | --- |
| Organizational principal | Stable reference with trusted issuer and subject, scoped to the organization; optional only in legacy/local unmapped mode | Established by the trusted integration under P47, not agent-supplied text. Current host configuration mapping is partial; federated proof and a registry outside the host are future. |
| Execution reference | Opaque host-bound instance reference; local worker alias is never reused within that host generation | Required for enforcement; independently verified instance/channel. Concurrent or replacement executions cannot inherit another execution's grants. |
| Accountable owner | Trusted owner/principal mapping | Attribution and governance context; not a grant. Each approval still identifies its actual approving owner. |
| Runtime identity | Trusted instance and proof/binding reference | Engine checks the bound channel; missing, ambiguous or unavailable proof is refused. Do not export credentials or proof secrets. |
| Lifecycle / connection | Bound and verified running execution, unbound/retired or unavailable proof; connection state is observational | Engine controls binding and refusal; an unavailable proof is not evidence of retirement. No new state enum is required for #256. |
| Descriptive metadata | Optional display name, role (e.g. orchestrator, specialist, reviewer), framework, version, environment | Descriptive only; values are extensible, no label implies authority. |
| Task/grant relationships | References derived from live engine records, delegation lineage when supported | An execution may participate in independent tasks under distinct grants only when policy and demonstrated retained-state isolation permit reuse (P15). No mutable agent permission list or ambient authority. |
| Activity evidence | Registration/binding, lifecycle decisions, attempted actions and scoped outcomes observed by the engine | Traceable references and actual decisions, not prompts, handles, credentials or raw payloads. Rich fleet telemetry is future. |

- The same verified running agent loses authority for task A while continuing task B without restarting or reconnecting (#256). The #250–253 demo checks separation between two tasks using separate agents. Both are verified on `dev` only, with synthetic inputs. They show separate authority, not the retained-state isolation that policy still requires for reuse.

### Action

An action is a named, bounded business operation on a governed resource that the engine can mediate. It describes what is requested, not who may do it, what tool implements it or whether an effect occurred. The same operation can have distinct trusted adapters; an action definition identifies the operation, version, accepted inputs and permitted effect/output boundaries. The existing local `metadata.read` and `metadata.write` operations are the foundation, not proof of a general action registry.

- A task may contain many actions; the orchestrator decides their sequence. Chaining an action to another tool or agent does not convey authority. Every downstream protected operation independently requires an applicable grant, verified execution and live task. Creating or registering an action grants nothing.
- Each grant authorizes explicit operation/resource/constraints and a permitted execution path. Adding or approving another adapter cannot silently expand an existing grant. On `dev` a grant for a pinned definition covers one configured adapter, bound at approval (#257); an unpinned grant has no bound route. A compatible replacement within explicitly authorized scope follows [P46](docs/architecture-principles.md#p46); a new route outside that scope requires explicit approval.
- The engine distinguishes action definition, attempt, authorization decision and independently verifiable outcome. An invocation denied before admission must not reach the protected provider; a later release denial withholds the result and does not imply no provider access. An allow does not prove a committed effect. A timeout may leave an outcome unknown. Ending a task stops new authority and pending protected releases, but does not undo a committed effect. Reconciliation evidence may resolve uncertainty without restoring authority or delivering protected data to the ended task. A new protected lookup, retry or compensation requires its own applicable authority.
- Rust owns enforceable authority and records; SDKs expose the contract, and orchestration owns workflow progression. Do not treat an agent's claim, a dashboard or a workflow loop as a second source of truth.

The local proof in #257, on `dev` only, exercises chained authorization, adapter expansion and uncertain effects independently. Relevant principles are [P05–P08](docs/architecture-principles.md#p05), [P10](docs/architecture-principles.md#p10), [P18](docs/architecture-principles.md#p18), [P21](docs/architecture-principles.md#p21), [P23](docs/architecture-principles.md#p23) and [P46](docs/architecture-principles.md#p46). No new architectural principle or change to existing task issue scope.

### Grant

A grant confers explicit, bounded, expiring authority for one verified execution to perform one Action on a governed Resource. It is issued by the trusted engine after independent owner approval or an applicable owner-approved policy. A grant is distinct from the request that proposes it, and from the action's attempt or outcome. The issued scope is immutable; a broader or different permission requires a fresh approval. Never pass provider credentials or another agent's handle to confer authority.

| Field | Type / accepted meaning | Enforcement / delivery boundary |
| --- | --- | --- |
| Grant reference, handle | Opaque audit reference and separate unguessable secret handle | Currently Rust `Receipt`; do not expose handles in telemetry, logs or dashboard. |
| Owner, requester, recipient execution | Trusted owner and requester references; verified execution and permitted result recipient | Currently `Approval` and `Request`; local recipient must equal worker. Owner approval is independent of requesting agent. Labels and metadata do not establish identity. |
| Task reference | Host-local task reference or none for legacy unscoped calls | On `dev` since #251; optional for current compatibility only. A task supplies lifetime, not permission. |
| Action, resource, capability | Registered operation and canonical resource; optional pinned versioned definition | Current local values: `metadata.read` or `metadata.write`, valid resource alias, optional `name@version`; existing capability digest/projection bounds output. Other domains and richer constraints are future. |
| Permitted execution route | Explicit trusted adapter/configuration identity or other independently enforced approved path | P46 and #257, on `dev`: a grant for a pinned definition binds one approved adapter and its configuration. Every read, write and published finding needs that adapter and current policy's approval of it. Unpinned grants bind no route. |
| Duration, deadline | Current duration integer 1–300 seconds; trusted derived deadline | Current Rust issues a finite deadline from the trusted clock. Do not accept agent-supplied expiration; no widening or revival on replay. |
| Budget, constraints | Current optional read budget integer 1–1000; future typed operation-specific and hierarchical limits | Reserve/check applicable budgets under Rust authority; count admitted effects separately from release. No arbitrary free-form text as enforceable policy. |
| State | Active, suspended, cancelled, completed, expired, revoked, surrendered | Existing Rust assignment states; end/expiry are final, suspension is conditional and cannot extend deadline. End of an attached task terminates that grant's authority. |
| Idempotency and provenance | Owner-scoped request key, separate audit ID, requester/approver, version/digest and future delegation lineage | Existing key reuse refuses changed request; identical retry does not issue new authority. Parent dependency and policy revision fields are future where not already implemented. |
| Usage / evidence | Charges, remaining budget, decisions, attempt references, effect and release evidence | Engine-maintained facts; an allow does not prove provider execution or a committed effect. Purpose/labels are optional descriptive context only. |

### Delegation

Delegation is the explicit authority for a verified execution to request or provision narrower downstream grants under independent resource-owner approval or owner-approved policy ([P23](docs/architecture-principles.md#p23), [P24](docs/architecture-principles.md#p24), [P37](docs/architecture-principles.md#p37)). Direct resource permission is separate from permission to delegate. A delegator must hold the specific delegation allowance, not merely an orchestrator role; it can delegate only within that allowance even if it has no direct execution grant for the operation. An agent can ask for broader work, but cannot approve its own request. The trusted engine issues the downstream grant under current policy.

| Field | Type / accepted meaning | Enforcement / delivery boundary |
| --- | --- | --- |
| Delegation reference and upstream dependency | Opaque engine reference; one authoritative parent allowance for the initial chain proof | Explicit lineage to owner approval; no cycles or implicit authority from an agent relationship. |
| Delegator and recipient | Verified execution references; recipient eligibility explicitly bounded | Identity is proved independently; role labels do not confer permission. Record requester and approving owner separately. |
| Task and scope | Task reference, allowed Actions, canonical Resources, routes, recipients and constraints | Every downstream grant must be within the approved allowance and live task/current policy. No raw provider credentials or reused handles. |
| Expiry and capacity | Trusted deadline, finite allocatable budget, depth/fan-out limits | Child cannot outlive parent or task; atomic reservation prevents sibling over-allocation. Further delegation denied by default, explicit and bounded if allowed. |
| State / termination | Engine-owned active/ended authority, conditioned by current upstream authority | An ended branch refuses new grants and protected calls, withholds pending protected releases before cleanup; independent grants survive. Revocation/surrender permissions are themselves bounded. |
| Evidence | Correlation references for delegation, grants, decisions, provider effects and release | Trace original authority and each hop without exposing credentials, raw payloads or making metadata an authority source. |

Task lineage describes bounded work; delegation lineage describes authority dependencies. They may relate but neither substitutes for the other. The supporting Resource and Policy objects constrain delegated scope; Action Attempt and Evidence records explain its actual use. An orchestrator can organize the work without its own direct resource access; the trusted engine or adapter mediates each protected operation. The #262 proof is on `dev` only, for at most two allowances in one Rust host process.

### Product outcome tracking

Retain completed outcomes and link the evidence; do not infer a verified product outcome from a closed issue alone. GitHub owns implementation work and its live state. This table tracks the task-oriented product contract without changing the first release criteria.

| Product outcome | Milestone / delivery boundary | Linked issues | Status | Verification evidence |
| --- | --- | --- | --- | --- |
| End one task across grants, messages and disclosure; unrelated work continues | Single-task lifecycle | [#250](https://github.com/tyree88/ephemeral-agents/issues/250), [#251](https://github.com/tyree88/ephemeral-agents/issues/251), [#252](https://github.com/tyree88/ephemeral-agents/issues/252), [#253](https://github.com/tyree88/ephemeral-agents/issues/253) | Verified on `dev` only | At [5a799f8f](https://github.com/tyree88/ephemeral-agents/commit/5a799f8f2ba999191dc57ba22c230b95b5fca4eb), `python3 -B -m examples.task.demo` produced the [twelve-line proof](https://github.com/tyree88/ephemeral-agents/issues/253#issuecomment-8043789642) with synthetic inputs on the local Rust engine. Ending task A once stopped its reads, messages and disclosures while task B continued on all three paths. |
| End a child independently; end the parent and all descendants | Nested-task lifecycle | [#255](https://github.com/tyree88/ephemeral-agents/issues/255) | Verified on `dev` only | Merged at [63783a89](https://github.com/tyree88/ephemeral-agents/commit/63783a896bf76c2812f22e077f82ab94ea24fde5) ([#295](https://github.com/tyree88/ephemeral-agents/pull/295), [CI](https://github.com/tyree88/ephemeral-agents/actions/runs/51734739335)). At [0399309c](https://github.com/tyree88/ephemeral-agents/commit/0399309cf77de67023ddc16df34ec69f6c470682), `python3 -B -m unittest discover -s tests -p rust_binding_suite.py -k RustNestedTaskTests -v` passed on the local Rust engine with worker processes and a separate provider process ([review](https://github.com/tyree88/ephemeral-agents/pull/295#issuecomment-8057259595), [review of the final commit](https://github.com/tyree88/ephemeral-agents/pull/295#issuecomment-8057386489)). Ending one child stopped its pending result, message, answer, finding and new work, and its sibling continued. Ending the parent stopped every task below it, and an unrelated task continued. Not covered: the parent's allowance does not limit a child's grants (#262), only the owner starts child tasks, and every child ends with its parent. This is the Rust host inside the Python process only: the separate Rust service and its clients have no child tasks. |
| One verified running execution participates in independently revocable tasks | Agent primitive; after single-task lifecycle | [#256](https://github.com/tyree88/ephemeral-agents/issues/256), after [#250](https://github.com/tyree88/ephemeral-agents/issues/250); [#10](https://github.com/tyree88/ephemeral-agents/issues/10) and [#11](https://github.com/tyree88/ephemeral-agents/issues/11) (identity/assignment foundation) | Verified on `dev` only | At [0ee7824b](https://github.com/tyree88/ephemeral-agents/commit/0ee7824b280b0194d04fa9dd510860e9a8ec5142), `python3 -B -m unittest discover -s tests -p rust_binding_suite.py -k one_running_worker -k same_reads_all -v` passed on the local Rust engine with synthetic inputs ([evidence](https://github.com/tyree88/ephemeral-agents/issues/256#issuecomment-8045861963)). Ending task A withheld one worker's read in progress and denied its next, while its task B reads continued on the same process and channel. This shows separate authority for reads, not separate memory. |
| Each chained protected action is independently authorized; route expansion and uncertain effects do not silently widen authority | Action primitive; after single-task lifecycle | [#257](https://github.com/tyree88/ephemeral-agents/issues/257), after [#250](https://github.com/tyree88/ephemeral-agents/issues/250) | Verified on `dev` only | At [4de3e1ad](https://github.com/tyree88/ephemeral-agents/commit/4de3e1ada1e5bc8acf067d8064c39a1a24a41659), `python3 -B -m unittest discover -s tests -p rust_binding_suite.py -k RustChainTests -v` passed on the local Rust engine with verified worker processes and a local provider process ([evidence](https://github.com/tyree88/ephemeral-agents/issues/257#issuecomment-8051010117)). A refund needed its own grant, an adapter approved later gave an old grant nothing, and no grant repeated a named effect that was unknown or had landed. Ending the task stopped its unused refund while another task continued. Naming the effect is optional: a write without a name can still be repeated by a fresh grant. Names live in one host's memory. |
| Delegated task-scoped grants cannot widen upstream authority; ending a delegated branch stops only dependent work | Delegated authority chains | [#262](https://github.com/tyree88/ephemeral-agents/issues/262), related #255–257 | Verified on `dev` only | Merged through [#302](https://github.com/tyree88/ephemeral-agents/pull/302) and [#305](https://github.com/tyree88/ephemeral-agents/pull/305), verified at [9d309180](https://github.com/tyree88/ephemeral-agents/commit/9d3091807789c247c9519de19a33c61cd517967e) ([CI](https://github.com/tyree88/ephemeral-agents/actions/runs/51762754976)). [`rust_delegation_cases.py`](tests/rust_delegation_cases.py) ran on the local Rust engine with worker processes and a separate provider process that counts calls and effects. A worker with an allowance issued a grant that it could not use itself. A request outside the allowance caused no grant and no call. Ending a link stopped what was below it and nothing beside it. Limits: at most two allowances, in one host process, for at most 300 seconds, without persistence. The Python engine and the Rust service have no delegation. |
| Existing Python client invokes a protected operation bound to a task, with independent task termination | [Product M3 · Prove integrations and developer adoption](https://github.com/tyree88/ephemeral-agents/milestone/26); after #250 | [#263](https://github.com/tyree88/ephemeral-agents/issues/263) | Verified on `dev` only | At [69a561f7](https://github.com/tyree88/ephemeral-agents/commit/69a561f7c8078b00a3cb85d6e1d0fad8078966fe), `python3 -B -m unittest discover -s tests -p rust_client_suite.py -k PythonClientTests.test_one_task_ends -k PythonClientTests.test_the_host_refuses_what -k PythonClientTests.test_a_grant_expires -v` passed against the compiled Rust service with a fixture provider ([evidence](https://github.com/tyree88/ephemeral-agents/issues/263#issuecomment-8046797065)). A missing or wrong task was denied before the provider; `test_a_task_grant_answers_only_under_its_own_task` in `rust_service_suite.py` shows the same for a wrong resource. Ending task A withheld its pending read, and the same worker's task B reads continued. Reads only; the JavaScript client cannot name a task. |
| Two contrasting adapter paths enforce the same task-scoped contract and declare actual coverage | Product M3; after lifecycle and chained-action proof | [#264](https://github.com/tyree88/ephemeral-agents/issues/264), [#265](https://github.com/tyree88/ephemeral-agents/issues/265), [#267](https://github.com/tyree88/ephemeral-agents/issues/267) | In progress; not verified as a whole | Only the Kubernetes read (#265) is done, on `dev` only, merged at [f3abc669](https://github.com/tyree88/ephemeral-agents/commit/f3abc669bdb342adf4de0b76a7b4b1ee5e9f8066) ([#296](https://github.com/tyree88/ephemeral-agents/pull/296)). The [manual run](examples/example-app/README.md#prove-a-task-scoped-status-read) of one Deployment status read against a local Kubernetes API server gave 37 rows and 0 failures, and the [reviewer](https://github.com/tyree88/ephemeral-agents/pull/296#issuecomment-8057363282) repeated it at `6290493e`, the last commit of that pull request. Ending task A withheld its held answer, and task B read. This is mediated access with Kubernetes RBAC as the outer limit. It does not revoke a credential, and Kubernetes does not enforce the task. CI does not make this run. #264 waits for its run against a real provider, and #267 has not started. The whole row needs: independent provider or explicitly synthetic counts, bypass denial, revocation and result-release checks, unknown effects, versioned compatibility matrix; distinguish synthetic from live provider proof. |
| A developer or coding agent integrates a protected tool from public documentation and SDK alone | Product M3; after adapter compatibility | [#268](https://github.com/tyree88/ephemeral-agents/issues/268) | Future; not verified | Reproduce from clean environment; record time, undocumented steps, authorized call, denied wrong scope, selective revocation and evidence. |
| An owner sees which agent asks for what, how far each control reaches and what the engine recorded, for one investigation at a time | Product M4; Operations view of the example application | [#211](https://github.com/tyree88/ephemeral-agents/issues/211), [#212](https://github.com/tyree88/ephemeral-agents/issues/212), [#213](https://github.com/tyree88/ephemeral-agents/issues/213) | Verified on `dev` only | Merged through [#310](https://github.com/tyree88/ephemeral-agents/pull/310), [#314](https://github.com/tyree88/ephemeral-agents/pull/314) and [#315](https://github.com/tyree88/ephemeral-agents/pull/315), each after an independent review; verified at [7440a29d](https://github.com/tyree88/ephemeral-agents/commit/7440a29dc9df0b08e5a88d152063eb58bb372b26) ([CI](https://github.com/tyree88/ephemeral-agents/actions/runs/51787334273)). Browser tests ran on both engines with real MCP servers on loopback. The raw text of a task is hidden unless the owner asks for it. Limits: the engine's records end with the host process. The AWS connection is a labelled fixture. In Safari a double click on an End control can also end the next item, which removes access only. |
| An owner denies one request, ends one read, disconnects one source or ends one execution, and each stops only what it names | Product M4; MCP gateway of the example application | [#207](https://github.com/tyree88/ephemeral-agents/issues/207), [#208](https://github.com/tyree88/ephemeral-agents/issues/208), [#209](https://github.com/tyree88/ephemeral-agents/issues/209), [#210](https://github.com/tyree88/ephemeral-agents/issues/210) | Verified on `dev` only | Verified at [e8368fd4](https://github.com/tyree88/ephemeral-agents/commit/e8368fd4009c77862a2a9c02834ea6b73a50bfda) ([CI](https://github.com/tyree88/ephemeral-agents/actions/runs/51777856221)): `test/assignment.test.mjs` ran on both engines, with calls counted at real MCP servers on loopback. An ended read made no new call, and its pending result was withheld while the worker's other read and the other worker went on. A command that the engine did not confirm was reported as unconfirmed. Limits: the gateway only reads. A provider can finish a read that has started, and its result is withheld. The gateway identifies a worker by its key and MCP session; the engine compares that and does not prove it. |
| A verified owner decides, a verified execution acts, and a restart of the host ends all access | Operations M1 and M5; MCP gateway of the example application | [#203](https://github.com/tyree88/ephemeral-agents/issues/203), [#204](https://github.com/tyree88/ephemeral-agents/issues/204), [#214](https://github.com/tyree88/ephemeral-agents/issues/214) | Verified on `dev` only | #204 and #214 merged through [#328](https://github.com/tyree88/ephemeral-agents/pull/328) and [#326](https://github.com/tyree88/ephemeral-agents/pull/326), verified at [fd67d9dd](https://github.com/tyree88/ephemeral-agents/commit/fd67d9dd0407425f2c687fc56166fbcd8456f504) ([CI](https://github.com/tyree88/ephemeral-agents/actions/runs/51853594983)). #203 merged through [#332](https://github.com/tyree88/ephemeral-agents/pull/332), which holds its review and its CI run. [`principals.test.mjs`](examples/example-app/test/principals.test.mjs), [`verified.test.mjs`](examples/example-app/test/verified.test.mjs) and [`restart.test.mjs`](examples/example-app/test/restart.test.mjs) run on both engines with real processes and calls counted at real MCP servers on loopback. An owner sees and decides only in permitted workspaces. A missing verifier or an expired session stops new decisions and ends no grant. Limits: one machine. Without a configured verifier the page runs in local evaluation mode, where the owner is not verified, and it says so. The channel proves which process the host started, not its program or model. |
| A worker finds only the connections that its owner chose, and a listing gives no read | Operations M2; MCP gateway of the example application | [#205](https://github.com/tyree88/ephemeral-agents/issues/205) | In progress | [`discovery.test.mjs`](examples/example-app/test/discovery.test.mjs) compares two workers on one inventory of two MCP servers and a made-up workload listing, a stale listing and a worker with no permission. The lists of a worker are fixed at registration. Limits: reply timing is not measured, and the choice is per connection, not per tool. |
| Operator traces task-scoped authority and intervenes at the smallest authorized scope | [Product M4 · Scalable supervision](https://github.com/tyree88/ephemeral-agents/milestone/27); after composition and evidence | [#266](https://github.com/tyree88/ephemeral-agents/issues/266) | Verified on `dev` only | Merged through [#320](https://github.com/tyree88/ephemeral-agents/pull/320), verified at [fd67d9dd](https://github.com/tyree88/ephemeral-agents/commit/fd67d9dd0407425f2c687fc56166fbcd8456f504) ([CI](https://github.com/tyree88/ephemeral-agents/actions/runs/51853594983), [review](https://github.com/tyree88/ephemeral-agents/pull/328#issuecomment-8076975229)). An owner follows a delegated attempt from the records of the engine and ends only the grant, the allowance or the task that covers it, while independent work continues. Limits: delegation needs the Rust host inside the Python process, and the records end with that process. |
| Read-only supervisor explains fleet authority and recommends bounded intervention | Product M4; after operator view and compatibility | [#269](https://github.com/tyree88/ephemeral-agents/issues/269) | In progress; the agent is not verified | The facts are on `dev` through [#325](https://github.com/tyree88/ephemeral-agents/pull/325): the owner page says who can do what now, why, until when and what an end takes along, with the engine records and gateway events that show it, and names the narrowest end. Code writes them, not a model. [`assignment.test.mjs`](examples/example-app/test/assignment.test.mjs) compares them with an expected set for live, spent, delegated and ended grants, and with missing records, a changed state and exporter reports. Still open: an agent that answers questions. The local model in a trial had 14 of 16 right and is not included. |

## Supporting objects

Supporting objects represent resources, rules, attempts and evidence that connect the five core primitives. They are not additional sources of authority. The [supporting objects index (#260)](https://github.com/tyree88/ephemeral-agents/issues/260) tracks existing and future acceptance work; detailed fields and implementation scope are agreed separately for each object.

| Object | Product responsibility | Boundary |
| --- | --- | --- |
| Resource | Canonical governed target of an action, resolved through a trusted integration. | Display names and agent-supplied selectors do not prove resource identity; no implicit access. |
| Policy | Independently governed constraints on issuance and use of grants, including applicable restrictions. | Rust enforces applicable current policy; configuration and agent recommendations cannot confer authority outside it. No new policy language proposed here. |
| Action Attempt | One invocation correlated to a verified execution, task, action, grant, resource and actual execution route. | Distinguish admission, provider call, effect and release; a timeout is not proof of failure, and a later retry needs applicable authority. |
| Evidence | Attributable record of an observed decision, delivery or independently established outcome, including uncertainty. | Evidence can outlive authority without restoring it; disclosure remains separately governed. Preserve required security records independently of telemetry export (P21); never grant access on missing evidence. Do not collect secrets or sensitive payloads by default. |

These are intended object contracts, not claims of a general registry, event store, policy service, or fleet-wide enforcement. Existing local controls provide foundations; proof remains scoped to the associated delivery issues. Preserve the first release criteria.

## Long-term product direction

**Scalable supervision: one agent to supervise all your agents, with a deterministic engine that controls authority.**

The supervisory agent may observe, investigate and recommend or request actions; it never bypasses the engine or acquires authority merely by supervising. The engine remains the authority for permission decisions and enforcement. This is future product direction, not a change to the current local release criteria or implementation scope.

The product builds upward in this order:

1. **Engine:** deterministic task-scoped authority and authoritative lifecycle/decision events.
2. **SDK:** developer-friendly access to the primitives in existing agents and orchestrators; roles are metadata and all permissions remain explicit.
3. **Governance dashboard:** views of tasks, agents, grants, delegation and policies connected by the engine's evidence. An operator can trace a permission to its originating task and revoke the smallest necessary scope. Observational metadata alone does not prove enforcement.
4. **Scalable supervision:** an operator agent investigates across the fleet, recommends interventions and may execute only within explicit bounded authority. It uses the same engine, not a second source of truth.

The intended commercial direction is an open-source engine and SDK with a lightweight reference UI, and a supported fleet-management platform. The dashboard and supervisor are product direction, not commitments to build them before the preceding contracts are proved.

### Reference architecture and agent flow

This is the intended end-to-end product shape, not a claim of implemented interfaces or a commitment to a specific REST, SDK, dashboard, cloud or orchestration technology. The engine remains the single authority. A customer keeps their existing agent/orchestrator and chooses a compatible integration.

```text
Owner / organizational policy
    | explicit task + bounded authority / authorized revocation
    v
Agent / orchestrator -> SDK or protocol client -> Rust authority engine
    |                                           | Task, Agent, Grant,
    | verified execution + scoped Action        | Delegation, Resource/Policy
    |                                           |
    |                                 authorize before provider call
    |                                           v
    |                                    trusted integration adapter -> provider
    |                                           |
    |                                 verify result / effect evidence
    |                                 recheck before release or commit admission
    |                                           v
    +---------------- permitted result <-------+
                                                |
                        redacted authoritative decision / outcome events
                                                v
                   governance dashboard -> supervisory agent
                         ^                       |
                         |     bounded recommendations or approved action
                         +------- via same engine/authorized control path
```

**Reference scenario:** an existing orchestrator updates one record in a SaaS workspace via a trusted read/write integration (synthetic fixture first). This shows the intended lifecycle, not verified Notion support.

1. **Connect the integration.** The authorized owner configures the approved provider route and its credential in the trusted adapter. Specify canonical resources and supported Action definitions; the worker never receives the provider secret on the mediated path.
2. **Verify the execution.** The existing runtime initializes an agent and the trusted integration binds its execution proof. The SDK exposes a reference, not a self-declared identity or permission.
3. **Start a task.** An owner starts bounded work. The task grants nothing itself. The orchestrator can request a read grant and, only under an independent owner-approved allowance, provision a narrower write grant to a different verified execution. Task and delegation lineage remain separately enforceable.
4. **Attempt an action.** The agent uses the issued protected grant handle, task reference and operation/resource arguments through its SDK or protocol client; the engine resolves its separate audit reference. Do not expose the handle in telemetry. The trusted boundary checks the live grant, verified requester, task, applicable policy, actual route and constraints before admitting the provider call. An invocation denied before admission never reaches the provider; an adapter/engine failure never bypasses enforcement.
5. **Handle the outcome.** The trusted adapter translates the approved operation to the provider API, correlates the attempt to observed provider/effect evidence, and applies the required release or commit-admission check. A later denial may withhold the result after a call already ran; a timeout may leave an effect unknown. Never report an allow, task end or cancellation acknowledgment as proof of success or rollback.
6. **Make supervision scalable.** The authority engine's redacted, correlated events feed the platform. Overview shows observed fleet state and coverage; Task is the bounded-work investigation view; Agent shows its verified execution and live authority; Actions/attempts distinguish decisions and effects; Grants plus Delegations show permission scope, lineage and revocation; Resource/Policy describe enforced boundaries. The supervisor investigates and recommends the smallest affected authority scope, operating only with explicit permission through the same engine. External metadata and unobserved routes are labeled as such.
7. **End or revoke.** An authorized owner or bounded control action ends one task or revokes one grant/delegated branch. New protected requests are denied, undelivered protected results are withheld, dependent authority ends as specified, and independently authorized tasks continue on their original execution where policy and demonstrated retained-state isolation allow reuse. Already delivered information and confirmed effects are not recalled. Separately authorized reconciliation may establish uncertain outcomes without reopening ended authority.

**Trust and adoption boundary:** the provider's native permissions are an outer limit, not a substitute for task-scoped enforcement. Observational-only integrations cannot claim revocation. A public adapter contract and agent-readable examples must let customers reproduce the compatibility proof without rewriting their orchestration or using undisclosed setup. The single-task work (#250–253), the shared execution (#256), the task-bound Python client (#263), chained actions (#257) and nested tasks (#255) and delegated grants (#262) are proved locally on `dev` only. The full UI/supervisor and reference scenario are product direction after these measured guarantees, not new implementation scope.

### Integration adapter strategy

The core remains provider-neutral: adapters translate external systems' public interfaces into the same Task, Agent, Action, Grant and Delegation contracts. Use public documentation and standard developer-access routes first; no commercial partnership is required for initial candidates, though provider-specific onboarding and restrictions may apply. Treat listed families as candidates, not supported claims.

| Adapter family | Candidate technologies / purpose |
| --- | --- |
| Provider-native | AWS, Azure, Google Cloud, Kubernetes scoped API permissions and temporary credentials where enforceable. |
| SaaS / REST | Public APIs, OpenAPI descriptions, OAuth connections; e.g. Notion, GitHub, Slack, Salesforce. |
| Database | PostgreSQL and other data sources reached through a trusted scoped provider. |
| Tool and agent protocols | MCP and A2A gateways or application adapters; map protected actions and communication to the core. |
| Gateway / service interfaces | HTTP proxies, Envoy and gRPC authorization hooks; require non-bypassable checks instead of trusting connection identity alone. |
| Event / streaming | Webhooks, queues and WebSockets carry requests, progress and outcome evidence. Cancellation acknowledgments are not proof of revoked authority or rolled-back effects. |

SPIFFE/SPIRE verifies workloads; OAuth and temporary credentials authenticate/authorize at provider boundaries, and token exchange may support a provider-specific delegation flow. Transport alone does not confer authority. Default to mediated access: trusted adapters hold provider credentials, call only approved operations on governed resources, check live authority before invocation and before applicable release/commit, and prevent direct bypass. Provider-native credentials are optional only where their scope and lifecycle meet [P16](docs/architecture-principles.md#p16); if required enforcement is unavailable, mediate or deny rather than advertise unsupported revocation.

**Compatibility gate:** for each claimed route, verify caller identity, exact action/resource/route bounds, independent pre-call authorization, permitted output/effect boundary, expiry/revocation and unrelated work continuation, provider/outcome evidence and bypass/failure behavior. Record version and configuration, tested runtime, provider/call/commit/release counts, and observable-only versus enforceable, partial, skipped or unsupported capability. A connection, protocol, tool catalog or event stream is not proof of enforcement; missing telemetry is unknown. Required security evidence is recorded in the authoritative engine journal independently of dashboard/export sampling, lag or failure (P21). If mandatory recording is unavailable, deny or fence affected work according to policy; only explicitly permitted bounded buffering may defer export. An exporter outage never grants access. Reuse the existing provider/client compatibility and integration coverage work (#140, #213) without expanding those issues. The [compatibility record](docs/rust-m9-compatibility.md) (#140) lists which routes run on the Rust engine. Future product direction: prove the task contract across contrasting provider-native and mediated SaaS routes before scaling a community adapter catalog.

### Agent-readable developer experience

The open engine and SDK should be usable by both engineers and coding agents through public documentation: compact versioned object and request schemas, explicit allowed values and trust boundaries, runnable minimal examples, predictable error/denial behavior, configuration and supported integrations, and reproducible acceptance checks. Prefer existing protocols and reusable adapter examples; do not create a second authorization model, undocumented setup dependency or framework-specific credential bypass. The dashboard and supervisor consume structured, redacted authoritative engine evidence; descriptive or external telemetry is marked as such.

**Future adoption proof:** give a coding agent a clean environment, only the public docs/SDK and one isolated synthetic provider, and ask it to integrate one protected tool. Require successful authorized action, a denied action before provider invocation, scoped revocation with another task continuing, and separately observed provider/release evidence. No undisclosed manual setup, credentials, implementation changes to the engine or paid service. Record completion time, undocumented questions and failures as friction; compare with the existing quickstart before setting a performance target. This is a product acceptance criterion to scope after the task lifecycle and adapter contract are verified, not an implementation task today.

## How to judge a proposed change

Ask which requirement it satisfies and what a caller could observe if it were missing. Keep framework, protocol and cloud decisions outside the core. Record the evidence for a completed task in its change review. If an experiment needs live credentials, external services or spend, keep it out of the offline suite.

## Document ownership

- This document defines who benefits and what qualifies for release.
- The [spec](SPEC.md) defines user stories and observable behavior.
- The [architecture requirements](ARD.md) define trust assumptions, decision order and failure handling.
- The [build plan](BUILD_PLAN.md) tracks dependencies and delivery. [GitHub Issues](https://github.com/tyree88/ephemeral-agents/issues/1) tracks live implementation status.
