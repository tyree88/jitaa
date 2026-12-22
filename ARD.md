# Architecture requirements · Ephemeral Agents

**Design decision.** Keep one portable authorization core behind a protected tool. Start in a single trusted host with two real client processes and an in-memory authority. A service boundary does not require multiple deployed services.

## Vocabulary

| Term | Definition |
|---|---|
| Principal | An identity established by a trusted verifier, scoped to its issuer. |
| Worker | A particular authenticated executing instance. An agent name alone cannot distinguish instances. |
| Owner | The principal allowed to approve and revoke an assignment under the host's policy. |
| Assignment | An immutable permission for a worker to perform one operation on one canonical resource until a deadline, with a named result recipient. Its lifecycle state may change. |
| Handle | An opaque reference to one assignment. It cannot establish caller identity. |
| Protected tool | The enforcement point that controls provider access and result release. |
| Provider | The system holding the resource. The local provider is synthetic and counts method calls. |

## Contract at the trust boundary

| Operation | Trusted inputs and checks | Observable outcome |
|---|---|---|
| Approve | Verify owner and policy. Bind owner, worker, operation, canonical resource, recipient, deadline and request key. | Create one active assignment. Repeat identical owner-scoped requests idempotently. Return a conflict on changed inputs. Never reactivate a terminal assignment. While a P29 requirement applies to the owner and resource, refuse new approvals and retries alike. |
| Read budget | When a read pool applies, the approval names its read limit. Reserve that limit from the organization pool and the owner's pool in the same step, or refuse. | Each approved invocation spends one read before the provider call, so the last read goes to one request only. A withheld release still spends its read. An ended assignment keeps only the reads it spent, confirmed or uncertain; the rest returns to the pools. |
| Invoke | Resolve the caller independently from the channel. Derive the action from the tool method and the resource from the validated arguments actually used. Match the complete tuple to current state. | Execute only the checked operation against that exact resource. Denial makes zero provider calls. A P29 requirement denies `narrower_required` before any read is charged. |
| Release | Verify the intended recipient, worker binding, live state and deadline again. Filter to permitted fields. | Return an approved finding or withhold it, including when a P29 requirement settles during the read. No raw provider payload crosses the boundary. |
| Write | The write method fixes the operation as `metadata.write`; invoke never performs it. Check as for Invoke, have the store stage the value out of sight, then check as for Release before commit. | Commit only after both checks pass. A failed second check aborts the staged value, so a cancellation before commit leaves no effect. An ending (cancel, surrender, restrict, suspend) waits, for a bounded time and without holding the authority lock, for commits already decided, so none lands after the ending is acknowledged. A commit still running at the bound is kept as a provider failure that may land late. When the store offers `revoke`, the ending first asks it to refuse each such write, and is acknowledged only once the store has answered for every one; otherwise the host ends access and raises `Unconfirmed`, and ending the assignment again asks again. A commit that fails is asked about too: a refusal answered within the bound leaves no failure to review, and while the outcome is unknown the assignment's next write is denied. A worker's surrender is never told the difference. A read approval never writes and a write approval never reads. |
| Cancel or complete | Authenticate the owner for closure. Serialize changes with decisions. Repeated close requests return the recorded terminal outcome. | Acknowledge only after commit. Unauthorized callers cannot change state. |
| Restrict or lift | Authenticate a steward that organizational policy names for this level and resource. Serialize with approvals, closures and decisions. | Restricting commits the restriction and revokes every active assignment on the resource in one step. Approvals and retries fail while any restriction applies. Lifting removes only that level's restriction and revives nothing. An unconfirmed change blocks the host. |
| Suspend or resume | A named steward suspends a resource; the assignment's owner resumes one assignment. Serialize with approvals, closures and decisions. | Suspending restricts the resource and moves its active assignments to `suspended`, withholding pending releases. Lifting resumes nothing. Resuming needs no restriction on the resource and keeps the original deadline and remaining budget; after the deadline it records expiry. A revoked assignment never resumes. |
| Converse | An owner permits one directed conversation that policy allows: sender, recipient, purpose, deadline, question and reply counts. Resolve each caller from its channel. Check participant, direction, deadline and counts when a message is sent and again before delivery. | Deliver each permitted message once to its one recipient, at most one per receive. Discard queued messages on revocation and withhold them once the conversation has lapsed. Grant no resource access. Record decisions and permit terms, never message text. |
| Recover | Keep a provider failure, cancellation or malformed result on its assignment until the owner reviews it, identified by the host's own request ID. Read the resource's recovery policy, retry or review, at every retry. | A mandatory review denies the retry with no read charged and no provider call; other assignments continue. Review restores no deadline, budget or access. SQLite journals failures and reviews, fences if it cannot, and refuses a preapproved request while a failure is unreviewed. Replay disputes a failure, review or approval that the journal does not support. |
| Declassify | A verified proposer submits an output computed from host-recorded evidence that it read, by an approved transformation, for one recipient, purpose and source that policy allows. | Approve only the host's own exact result, at most one live decision per question. Deliver it once, before its deadline, with provenance that is not a usable evidence reference, to the bound recipient after rechecking policy, evidence age and the host's release check. Withhold it for good if any check fails. Record decisions, never the answer or the source value. |
| Limit together | Organizational policy names protected sources and shared limits. Before approving a disclosure, combine what its recipient has received and may still receive from every proposer. Reserve shared capacity under one lock across workers. | Refuse a question when either possible answer, with the declared range and earlier or pending answers, would reveal a protected exact value or contradict them, so a refusal never depends on the value. Recheck at release with current policy. Changing proposers does not reset it, and an expired answer can never be collected. Of concurrent reservations that together exceed a shared limit, commit only those that fit. |
| Limit through relays | Host configuration names the verified recipient each relay serves. Apply every protected source's limit to that ultimate recipient. | Combine answers delivered to a relay and to the recipient it serves, in any order and across unrelated proposers. Count each answer against the recipient it served when delivered. Refuse relays that serve relays. Limit only answers about the protected source. Refuse with the same denial, revealing no other participant. |
| Identify agents | The host maps a trusted issuer and subject to an organizational agent and records the agent of each execution it starts. | The agent stays identifiable after all its executions retire, and holds no authority itself. Each execution needs its own approval and cannot use another's handle. A subject from an unmapped issuer is never verified, so it is refused before any provider call. A host with a mapping starts no execution without an identity, and the mapping cannot change while it runs. |
| Recall | A verified requester asks whether a retained finding answers a threshold question for one purpose. Check the current reuse policy and any protected limit, then whether the newest retained observation establishes the answer and its age. | Answer only what the newest unwithdrawn findings establish without disagreeing, with source, transformation and observation time. Refuse after permission is withdrawn or for another purpose. Transfer no assignment and never release the underlying value. |
| Discover | A verified worker lists the registered capabilities that policy names for it and one resource. Refuse an unverified caller and a fenced or stopped host. | Return each capability's reference and fields. Create no assignment, call no provider and confer no eligibility. Answer no permission, an unknown resource and an unregistered version identically. A clock fault only loses the timestamp. |
| Relate | A verified worker invites another under a preapproval that current policy allows: purpose, direction, deadline and counts. The host delivers the invitation; the invited worker accepts. Either participant may decline or end it; an owner-permitted conversation ends only by its owner. Recheck the preapproval and its policy at acceptance, at every message and before every delivery. | Nothing is sent before acceptance. One preapproval holds at most one live relationship, and an ended one is forgotten when the next opens. A withdrawal stops sending and withholds queued messages. Ending discards only that relationship's queued messages, even on a broken clock. A replayed invitation, a third worker or any clock fault cannot open or join it. |
| Hand off | A conversation's owner moves one participant's place to a different running execution, verified on its own channel, that current policy allows in that direction. A later disclosure decision by the owner releases what was waiting. | The deadline and counts stay; a replacement recipient answers only questions it is shown. A never-started, exited or retiring execution is refused. Withdrawn policy for the current pair stops sends, deliveries and disclosure. The previous execution can neither send nor receive through the conversation. Messages queued for it are held until the owner discloses them to the current participants, and revocation discards them. An ended conversation is never reopened. |
| Resume | A reply arrives after the asking execution exits. The owner hands the place to a fresh execution and discloses what waited. | Each step succeeds once, and a refused handoff discards nothing. The fresh execution gets only the waiting messages and none of the previous assignments. Revoking, ending or replacing a lapsed relationship before release withholds them and records how many, never their text. |
| Retire | Before a planned retirement, the host asks whether the execution leaves anything unresolved: a live conversation, or a message waiting for it or held for its place. A yes also clears it, so nothing new reaches it before exit. | Retire only on an exact yes. A failed, unavailable or ambiguous answer, or a clock fault, keeps the execution running, reports no handoff and discards nothing. Waiting never extends a deadline. |
| Justify | A verified worker names a resource and the question it cannot answer. Owners who could grant it review open cases, then offer terms or decline. The worker takes an offer through a fresh approval under current policy. | The case grants nothing and always returns only a fresh reference; a worker holds a bounded number. Other owners neither see nor answer it. A declined, withdrawn or restricted offer grants nothing, nor one that would step around a mandatory review. One offer issues one assignment, and a retry after it ends returns nothing. Every outcome short of a grant is the same denial to the worker; the reason stays in the host's record. Under a P29 requirement a take is refused like any approval, so an explanation grants nothing. |
| Sign | Given a keyring and a store identifier from host configuration, sign every journal, restriction and rotation record in one chain that starts from the store identifier. Verify every record under the trusted keyring before replaying its meaning. Write a signed rotation record when the signing key changes. | A rewritten, reordered, removed, copied, stripped or unverifiable record fences the store as a dispute that names why; a running host also detects removal of its own records. Earlier keys keep history verifiable. A key a successor has followed never signs again, and a host configured with one refuses to start. |
| Capability | When the approval names a registered, versioned capability, pin its digest in the assignment. At invoke and release, verify that the same definition is still registered and that the tool's adapter is approved for it, before any read is charged or the provider is called. | Release only the pinned definition's fields. A new version, extra adapter output or a rewired host projection cannot widen an existing assignment. An unverified definition or adapter denies with zero provider calls. |
| Status | Resolve the caller from the channel. Match the assigned worker before any time comparison. Report current state. If the deadline has passed, record the expiry first, so a clock that steps back cannot revive the assignment. Change nothing else. | Tell the assigned worker whether its own assignment is active. Give the ended reason only if policy discloses it. Any other caller gets the same denial as an unknown handle. An unverifiable status denies without claiming an end. A row that disagrees with its journal is a dispute and blocks the host. |
| Request | Resolve the caller from the channel. Find a preapproval for that worker and resource. Approve on the owner's behalf with the preapproved duration and read limit, under the owner's permissions, restrictions and pools. | Return a new or retried handle to the requesting worker only. One preapproval issues one assignment until it is withdrawn, so a fresh key cannot chain deadlines or drain pools. No preapproval, a second issue or a failed approval gives the same denial and issues nothing. A withdrawal that returns stops every later issue. The journal records the requesting worker. A P29 requirement refuses the request. |
| Surrender | Resolve the caller from the channel. Match the assigned worker before any time comparison. Serialize with closure and decisions. | End only that assignment, as `surrendered`, or record expiry if the deadline has passed. Repeated or late surrender changes nothing and gives the same reply. Any other caller is denied without a state change. |
| Minimize | Host configuration sets, per resource, whether policy recommends or requires the narrower operation. Only the trusted host records that its verified evidence settled an owner's commission without another read of a resource. | A recommendation changes no decision. A requirement refuses approvals, retries, requests, takes, invokes and releases on that owner's resource before any read is charged or provider called. Surrender stays available. No policy-defined exception exists yet. The settled context is owner-wide and in host memory: a restart forgets it and replay cannot confirm the denial (PFL-121). |

The authority delivers a handle to the assigned worker through a trusted channel. A commissioning flow must keep the handle away from the requester. A caller may operate multiple assignments. Each request names exactly one and never combines privileges across them.

## Lifecycle and timing

- Approval creates an active assignment. Cancellation, completion, surrender by the assigned worker, revocation by an emergency restriction or reaching the deadline ends authority. The first terminal transition wins. At exactly the deadline, deny. Server time controls the comparison.
- Serialize the final admission check and state changes at the decision service. Every invocation gets an independent decision. Never cache an allow across calls. A cancellation acknowledgement guarantees that subsequent decisions see the updated state.
- An operation admitted earlier may finish. Recheck before releasing its result. Already released data cannot be recalled. If release was authorized before cancellation, delivery may still finish. Do not promise atomic cancellation of external effects.
- Unknown identity, ambiguous resource, missing assignment, verifier error or unavailable state denies the operation. An outage is not a terminal transition. Recovery must preserve prior cancellations. A local authority restart invalidates all outstanding handles. Reapproval requires a fresh handle.
- External denial should reveal no other worker's assignment details. A worker denied under P29 sees the generic denial; the reason stays in the owner's record. A live choice prompt may tell the worker's model the verified finding that settles the commission, never the value behind it (PFL-124). Restricted audit events include request ID, non-secret assignment reference, principal, operation, resource alias, decision, reason, timestamp and provider correlation ID when admitted. Never record usable handles or tokens.

## Restart boundaries

The default Python host keeps authority in memory. In the [opt-in SQLite experiment](docs/sqlite-recovery.md), the host owns the live binding and the database retains the approval and subsequent decisions. The synthetic resource provider remains separate from the SQLite authority store. Narrowing policy and the P29 settled context are host configuration and host memory, not journal records: after a restart the host reapplies policy and settles again from its own verified evidence (PFL-121).

```mermaid
flowchart TD
    Start[New host with empty live bindings] --> Mode{Backend}
    Mode -->|Memory| Ready[Await verified execution and owner approval]
    Mode -->|SQLite| Replay[Take exclusive lease and replay journal]
    Replay --> Compare{Rows and retries agree with history?}
    Compare -->|No or unresolved dispute| Fence[Block work and preserve evidence]
    Fence --> Repair[Independent repair and audited reconciliation]
    Repair -->|Shutdown and restart| Start
    Compare -->|Yes and no dispute| Ready
    Ready -->|Fresh key and approval| Live[New assignment and live handle]
    Live --> Invoke[Verify invocation]
    Invoke -->|Allowed| Provider[Read provider outside transaction]
    Provider --> Release[Recheck identity, scope, state and time]
    Release -->|Allowed| Worker[Deliver filtered field to worker]
    Worker --> Publish[Check evidence, worker and completion before publication]
```

The diagram shows the Playground recovery path. Failed checks withhold the protected effect. A recorded authorization alone proves neither delivery nor publication. During provider I/O another connection can commit cancellation. If cancellation wins before release, the tool withholds the pending result. Replay never supplies a worker binding or a finding.

### Principle coverage on one host

The [principles register](docs/architecture-principles.md) distinguishes verified local behavior from broader proposals. The [identifier crosswalk](docs/architecture-principles.md#stable-identifiers) maps earlier working titles to permanent IDs.

| Principle | Evidence and remaining limit |
| --- | --- |
| P03 execution identity, P06 fresh decisions and P20 trusted time | [Shared tests](tests/test_authorization.py) check invocation, recipient and exact expiry. The host authenticates the replacement. Old deadlines never authorize a new generation. |
| P17 portability | [T1–T9](SPEC.md#persistent-authorization-and-recovery) run with two local stores on Python. The Rust host is compared with the Python engine in memory only. Its tests use the local launcher and do not establish equivalent storage. |
| P22 revocation precedence and P32 finality | [Failure and restart tests](tests/test_sqlite_authorization.py) show that uncertain withdrawal blocks the running host. An optional SQLite revocation registry confirms a restriction or suspension when the journal fails, for one host. Automatic resumption is not implemented. |
| P37 surrender | [Shared tests](tests/test_authorization.py) and the [SQLite replay](tests/test_sqlite_authorization.py) show that only the assigned worker can end its own assignment and that a pending release is withheld. Access requests under preapproved policy remain proposed. |
| P27 history verification | [Local replay](docs/sqlite-recovery.md#reconcile-a-dispute) detects conflicting records. Coordinated rollback and independent checkpoints remain outside the experiment. |
| P25 reference lifecycle and P28 separation of history, authority and disclosure | [Playground recovery](examples/example-app/runtime/recovery.mjs) exposes a receipt to the local owner. A replacement worker sees only a generic refusal on retry. General policy-controlled history disclosure remains proposed. |

## Local implementation choices

Use Python's standard library for the first local slice unless an existing project constraint emerges. A trusted parent owns state and gives each child an independent private communication channel. The parent binds each channel to the worker it started and derives the principal from that channel. Client-supplied identity fields have no authority. Keep simulated owners and clock controls outside the worker interface. Run the local suite with `python3 -m unittest discover -s tests`.

The synthetic provider holds alpha and beta and allows both to the tool. This prevents provider restrictions from masking a missing authorization decision. Its counter sits at provider entry. Pause a controlled response to test cancellation during a read. Keep the frozen-permissions comparator confined to test fixtures.

## What changes outside the local host

| Deployment concern | Required invariant |
|---|---|
| Identity adapter | Produce independently verified instance evidence. A host or shared service account alone is insufficient. |
| Transport | Protect caller evidence and assignment handles. Verify peer and intended audience. |
| Distributed state | Preserve ordering between cancellation acknowledgement and subsequent decisions. Fail closed on uncertainty. |
| Provider adapter | Only the protected tool has provider permissions. Check the same canonical target that the adapter executes. |
| Result delivery | Recheck before release and return only approved fields to the authenticated recipient. |

The host, verifier, authority, clock and tool are trusted. This design does not isolate hostile processes sharing host privileges, prevent theft of both identity proof and handle, or control alternate provider credentials. The tool's standing privilege remains a residual risk.

## Deferred decisions

No wire format, network API, production identity provider, database, task runner or cloud is required by the contract. Evaluate a second deployment before extracting runtime abstractions. A2A may transport assignments. WAG may establish independent access grants. Neither supplies the owner's authorization decision.

## Worker binding

The host and in-memory authority share a lifetime. The host reserves a fresh alias for each execution and pins the launcher’s instance evidence. Only the trusted adapter may establish that a live channel belongs to that execution. Reject missing or ambiguous evidence. Recheck on admission and release. Unbinding prevents further use even while the worker drains. Never reuse a retired alias while the authority retains assignments.

Workload identity alone can span instances. A renewed credential may keep its binding only with independent continuity evidence from the launcher. A replacement needs fresh approval even when its workload identity matches. The authority sees worker aliases and never parses provider credentials.
