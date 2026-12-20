# Enforce revocable task access for existing agents

Status: ready-for-agent

## Problem Statement

I operate agents that outlive individual tasks. When I cancel a review, the agent may still have a valid session and its original credential. I need the tool to stop further access for that assignment without disrupting another reviewer of the same resource. I also need evidence that a denied request never reached storage.

## Solution

Bind an independently authenticated worker to an approved operation, resource, recipient and deadline. Have the protected tool check the current assignment before each call and before releasing results. Demonstrate the behavior offline with two agents, two synthetic buckets and one instrumented provider. Existing agents keep their own runtime and communication protocol.

## User Stories

1. As an integrator, I want to protect an existing tool, so that I can keep my agent framework.
2. As an owner, I want to approve a named worker, so that other workers cannot inherit its assignment.
3. As an owner, I want to specify one operation and resource, so that approval for metadata cannot authorize content reads or writes.
4. As an owner, I want to select the recipient, so that findings reach only the approved party.
5. As an owner, I want a server-enforced deadline, so that a worker cannot extend its own access.
6. As an operator, I want safe retries of approval requests, so that delivery retries cannot create extra authority.
7. As an integrator, I want changed requests under a reused key rejected, so that approval cannot silently change.
8. As a worker, I want to reference my assignment without receiving storage credentials, so that provider secrets stay outside my context.
9. As a tool developer, I want to verify the caller separately from the handle, so that copying a handle confers no access.
10. As a tool developer, I want to authorize the actual resource arguments, so that a different target cannot be substituted.
11. As an owner, I want to cancel one active assignment, so that an authenticated worker loses access before its session expires.
12. As a second reviewer, I want my independent assignment to continue, so that another worker's cancellation cannot disrupt my review.
13. As an operator, I want completion to close access, so that jobs cannot continue using a finished assignment.
14. As an owner, I want repeated cancellation to be safe, so that retries cannot reopen access.
15. As an operator, I want closure requests authenticated, so that unrelated users cannot interrupt work.
16. As a recipient, I want a filtered finding, so that I receive only authorized fields.
17. As an owner, I want release checked after a slow read, so that a cancelled assignment cannot release a newly evaluated result.
18. As an operator, I want unavailable state to deny access, so that stale permissions never substitute for a decision.
19. As an auditor, I want correlated decision and provider records, so that I can distinguish a blocked read from a failed provider call.
20. As an operator, I want sensitive data excluded from traces, so that debugging does not disclose credentials or payloads.
21. As a contributor, I want an offline comparison against permissions frozen at issuance, so that I can see what live checks change.
22. As a maintainer, I want the same behavioral suite across runtimes, so that compatibility claims have reproducible evidence.
23. As a worker, I want to surrender my own assignment early, so that I hold no authority I no longer need.
24. As a worker, I want to learn that my own assignment has ended, so that I stop work without learning a reason policy withholds.
25. As a resource steward, I want to restrict my resource in an emergency, so that every assignment on it stops at once and none returns when I lift it.
26. As an organization, I want each assignment to reserve a bounded number of reads from shared pools, so that no worker spends more than it was given and unused reads return when it ends.
27. As a worker, I want to request access an owner has preapproved for me, so that I can start without waiting while the host still enforces every limit.
28. As a resource steward, I want to suspend a resource instead of revoking its assignments, so that their owners can resume them unchanged once the emergency is over.
29. As an owner, I want an assignment to keep the capability version I approved, so that a new definition or a changed adapter never discloses more than I approved.
30. As an owner, I want two workers to exchange a bounded question and reply only when I permit it, so that agents can collaborate without gaining each other's access.
31. As an auditor, I want the host to sign its authorization journal and rotate its keys, so that a rewritten history is detected and older evidence stays verifiable.
32. As a worker, I want to open a preapproved conversation with another worker and either of us to end it, so that we can collaborate without waiting for an owner and without reopening it later.
33. As an organization, I want to control which capabilities each worker can discover for a resource, so that discovery never reveals more than policy allows or grants access.
34. As a specialist, I want to share an approved yes-or-no answer derived from confidential data, so that a colleague learns only what policy allows.
35. As an organization, I want to require an owner's review before a failed read is retried, so that a failing provider is not retried blindly while other work continues.
36. As an organization, I want the host to stop a recipient from piecing together a confidential value from several permitted answers, and to share capacity limits across workers, so that collaboration cannot reveal or spend more than any single permission allows.
37. As an organization, I want a confidential limit to hold even when an answer reaches its recipient through a relay, so that routing a finding through another agent cannot reveal what a direct answer could not.
38. As an organization, I want each agent to keep one stable identity across its executions while only a verified, approved execution can act, so that I can attribute work to the agent without any execution inheriting another's authority.
39. As an organization, I want to reuse a verified finding after the worker that produced it has exited, so that a later task can rely on it without repeating the work or receiving more than the finding establishes.

## Implementation Decisions

- Start with a portable authorization service and a protected metadata tool in one trusted local process. Use two independently authenticated clients. Separate identity verification, assignment lifecycle, enforcement and provider access by responsibility.
- Create an owner-scoped idempotent assignment with an opaque handle. Bind the worker, approved metadata action, canonical bucket, recipient and deadline. The tool obtains identity from the trusted channel. Treat claims supplied by the model as untrusted.
- Only the owner may approve an assignment, directly or through a preapproval that names the worker, resource, duration and read limit. A worker's request under a preapproval gets a bounded assignment and never widens the owner's permissions. The owner may cancel or complete it. The assigned worker, verified from its channel, may surrender it early. A steward named by policy may restrict a resource, which revokes its assignments, or suspend it, which only its owner can undo assignment by assignment. Active assignments can end by cancellation, completion, surrender, revocation or expiry. No terminal state can transition back to active.
- Commit cancellation before acknowledging it. Check live state for each invocation. An admitted operation can finish, but release requires a new decision. Deny on unavailable evidence.
- Restrict provider access to the tool. Record structured decisions and non-secret correlations. Use a synthetic provider and deterministic time for reproducibility.

## Testing Decisions

**Primary acceptance boundary:** exercise the public protected-tool interface directly with two authenticated clients. Use owner operations for setup and cancellation. Observe returned decisions, released fields, redacted audit events and provider call deltas. Avoid testing private methods, internal storage layout or model compliance. The design's three-read example and the reviewed projects' worker binding and revocation examples supply prior art.

| ID | Exercise | Required observation |
|---|---|---|
| T1 | Approve alpha twice. Change the target under the same key. Try an unauthorized owner and invalid duration. | One assignment. Conflict on changed input. Unauthorized and malformed requests create no authority. A separate authorized approval for beta succeeds. |
| T2 | Read approved alpha, then beta with the same handle. Try an unsupported action and ambiguous target. | Only the first reaches storage. Return only approved fields. Each denial adds zero calls. |
| T3 | Have B present A's handle using B's channel. Supply a claimed A identity. Repeat with missing proof. | All fail before storage. Each worker's own valid request succeeds. |
| T4 | Approve A and B for alpha. Hold both alive. Confirm an unauthorized cancellation fails. Commit A's cancellation twice and retry before expiry. | Provider deltas for A before, A after and B after are 1, 0, 1. A receives no data. A second live assignment for A also survives. |
| T5 | Complete an assignment, repeat its approval request and test another assignment immediately before and exactly at its deadline. | Completion is permanent. Replay never restores access. Only the pre-deadline read succeeds. |
| T6 | Interrupt the verifier and store separately. Restore service, then restart the local authority. | Zero calls during either outage. Prior cancellation survives recovery. After restart old handles fail. |
| T7 | Pause an admitted response, cancel, then release it. Separately use an unauthorized recipient. | Exactly one admitted call in the race. No late finding or raw fields appear. Wrong recipients never obtain results. |
| T8 | Inspect the trace with sentinel credentials and private payload fields present in the fixture. | Correlate calls and decision reasons. No usable handles, secrets, prompts or raw payloads appear. |
| T9 | Replay T4 offline with only the decision strategy changed to a test-only issuance snapshot. | Both allow the first read. The snapshot allows the stale read and the live policy denies it. B succeeds in both. |
| T10 | Have A surrender its assignment twice, then let the owner close it. Have B, an unknown handle, a malformed message and an unavailable verifier try to surrender. Surrender A during a paused read. | A's reads stop and its other assignment and B continue. Every other caller is denied and changes nothing. Owner closure returns `surrendered`. The paused read makes one provider call and releases nothing. |
| T11 | Cancel one assignment and let another expire. Have A ask for both statuses with reason disclosure off, then on. Have B and an unknown handle ask. Make the verifier, the authority and the clock unavailable. | Both end alike with disclosure off. Only a disclosed reason appears. B and the unknown handle get the same denial. An unavailable check denies and never reports an end. No status call reads the provider. |
| T12 | Restrict alpha during a paused read. Approve and retry alpha. Read beta, and have alpha's steward try to restrict beta. Add an organizational restriction, lift the owner's, then lift both. | The paused read releases nothing. Approvals and retries fail with zero provider calls. Beta continues and the cross-resource attempt fails. Alpha stays blocked until both are lifted. The old handle stays revoked and only a fresh approval reads. |
| T13 | With an organization pool of 20, approve an assignment with 20 reads, read five times, lose two reads to provider failures, then cancel. Send two requests for the last read of a one-read assignment. | A second approval fails while the 20 are reserved. After cancellation 13 reads return, once. Of the two last-read requests, one reads and one is denied with zero provider calls. |
| T14 | Preapprove worker A for alpha for 30 seconds. A requests alpha twice, then B requests alpha and A requests beta. Withdraw the preapproval and request again. | A gets one assignment, ending at 30 seconds. B and the beta request get nothing. After withdrawal no new assignment is issued, and A's existing assignment keeps its own lifecycle. |
| T15 | Suspend alpha during a paused read. Lift the suspension and read. Resume as the owner and read; repeat after the original deadline. Suspend, then restrict, then lift both and resume. | The paused read releases nothing. Lifting alone leaves the assignment denied. The owner's resumption restores reads within the original deadline and budget; after the deadline it records expiry with zero provider calls. A revoked assignment never resumes. |
| T16 | Pin a region-only capability. Register a version that adds status and give the adapter extra output. Read; approve the new version and read; read through an unapproved adapter; withdraw the adapter during a paused read; remove the definition. | The pinned assignment releases region only and the new one region and status. The unapproved adapter makes no provider call and spends no read. The paused release is withheld. A removed definition denies. |
| T17 | Send without a permit. Permit worker A to ask worker B one question with one reply. A asks; B replies early, then after delivery; A asks again; worker C tries to ask, reply and receive. Revoke while the reply waits. | Nothing is delivered without a permit. B's early reply and A's second question are refused. C is refused and receives nothing. The pending reply is withheld, and A's resource assignment still works. |
| T18 | Open a signed store, read, restrict, then rewrite an uncertain read as a denial, and separately delete it while the host runs. Rotate to a new key and read again. Reopen with the superseded key as signer, append a backdated record with it, drop the latest restriction, copy the journal into another store, and open with an unknown key and without keys. | The rewrite is disputed as an invalid signature and the deletion as a missing record. After rotation, old records verify and new records carry the new key. The superseded signer refuses to start; every other case is disputed and names the reason. |
| T19 | Worker A invites B under a preapproval and asks before B accepts. B reads the invitation and accepts; A asks and B replies. A ends the relationship while the reply waits. B accepts the old invitation again; worker C tries to accept and leave. Withdraw the policy while a reply waits. A uses a separate owner-permitted conversation with B. | B receives the invitation through the host. A's early question is refused. The waiting reply is discarded, and the reply waiting at withdrawal is withheld. The replayed acceptance and C are refused. The other conversation still works and only its owner can end it. |
| T20 | Allow worker A to discover one capability for alpha. A discovers for alpha, beta and an unknown resource; B discovers for alpha. A then requests alpha without a preapproval. Remove the capability from the registry and discover again. Discover as an unverified caller and on a fenced store. | A sees only the allowed capability and its fields. Every other case returns the same empty list. No provider is called and the request is refused. A removed capability is no longer listed. The unverified caller and the fenced store are refused. |
| T21 | The host records a stock count of five that the specialist read, and a salary it also read. The specialist proposes "true" for order-1001's three units to sales; then a count, a public label, another purpose, another recipient and the salary. Sales collects twice; worker C collects; sales proposes from the specialist's evidence. Withdraw policy after another approval and collect; let a decision expire; restrict the source before release. | Only the exact Boolean from the named source is approved. Sales receives it once with a digest as provenance. Every other proposal and C are refused. After withdrawal, expiry or the restriction the answer is withheld, even when policy returns. |
| T22 | Give worker A an assignment on alpha with a two-read budget and one on beta. The provider fails once on alpha. Retry under a retry policy, then under a review policy; read beta; the owner reviews and A reads alpha. Cancel another failed assignment and review it. Repeat the failure while A's credential lapses, with a cancellation and with a malformed result; restart and request again under preapproval. | The permitted retry succeeds and the next read exhausts the budget. Under review, the retry is denied with no provider call while beta still reads. After review, alpha reads. Reviewing the cancelled assignment is refused. Every failure variant is kept, and the preapproved request after restart is refused. |
| T23 | Mark stock-alpha as protected. Specialist A tells sales the count is at least three; specialist B then proposes that it is not at least four. Repeat in reverse order, with the first answer still pending, concurrently, and after the first answer expired undelivered. Give two workers a shared five-read pool and approve three reads for each at once. | The second answer is refused in either order, pending or concurrent, so sales never learns the exact count. After an undelivered expiry it is approved. Only one of the two reservations commits, and new keys or workers cannot bypass the pool. |
| T24 | With stock-alpha protected, specialist A tells sales the count is at least three. Specialist B, with no contact with A, tells a relay that serves sales that it is not at least four. Repeat in reverse order. Send an answer about stock-beta through the same relay. | B's answer to the relay is refused, and in reverse order A's answer is refused. The stock-beta answer is delivered. |
| T25 | Map one issuer and subject to the sales agent and start two executions of it. Approve and read with the first; use its handle from the second. Retire the first, approve the second and read; retire it. Start an execution with the same subject from another issuer and read. | The first reads; the second cannot use its handle. The second reads only after its own approval. Both aliases still name the sales agent, and neither verifies after retirement. The other issuer's execution is refused with no provider call. |
| T26 | Sales collects "at least three" and the specialist exits. Worker C, permitted to reuse it, asks about three, two and five; then asks for another purpose, after the evidence ages, and after permission is withdrawn. With stock protected, sales recalls another recipient's "not at least four". | Three and two are answered with observation time; five is not established. Every later case is refused, and sales cannot pin the count by reuse. |
| T27 | The owner permits A two questions to B. A asks and B replies; before A receives the reply, the owner hands A's place to C. A tries to receive and ask; the owner discloses; C receives and asks once more, then a third time. Hand off by a stranger, from a non-participant, to the other participant, to an unpermitted worker, to A itself, to an execution that never started or has retired, and after expiry. Hand off and then withdraw the policy for the new pair; disclose after the deadline; hand B's place to D after B saw the question. Revoke a handed-off conversation, then disclose. | A gets nothing and is refused. C receives the reply once only after disclosure, asks once and then is refused for counts. Every other handoff is refused, the expired one as expired and the unstarted or retired one as unverified. After withdrawal C can neither ask nor receive, and nothing is disclosed; disclosure after the deadline is refused. D cannot answer the question only B saw. Nothing is disclosed after revocation, and no event holds the reply text. |
| T28 | Start workers A and B as executions of one agent, each with its own assignment. Each asks about and uses the other's handle. Start a third execution C and let it ask about every handle and receive. Permit A one question to B, then revoke a second exchange before A receives the reply. | Each is refused with the same denial as an unknown handle. C gets nothing. Only the question and the reply cross, A still cannot read beta, and the revoked reply is withheld. |
| T29 | A asks B and exits; B replies. The owner hands A's place to C and discloses, then repeats both. C receives and tries A's handle. Repeat with a refused handoff first, and with revocation before disclosure, with and without a handoff. | The repeats are refused and C receives the reply once, without A's authority. A refused handoff keeps the reply for the later one. Revocation withholds it and records one withheld message, with no text. A new invitation that replaces a lapsed, handed-off relationship records the held reply as withheld. |
| T30 | Finance holds a credit score of 720, protected for sales. Sales asks for direct access, then for whether net-60 terms are approved (at least 720). An assistant that serves sales asks whether it is at least 721, and finance proposes the exact score. Separately, finance tells sales in a conversation that net-60 is probable, and sales tries to recall that as a finding. | Direct access is refused. Sales learns "approved" with no score. The relayed and exact answers are refused. The conversation leaves nothing to recall, and nothing was proposed. |
| T31 | A asks B and B replies before A's planned exit. Retire A; hand A's place to C and retire A again; disclose twice; ask after the deadline. Separately, retire A with a check that fails, answers "yes" as text or answers nothing; retire C, which has nothing outstanding; let A's conversation lapse, retire, revoke and retire; retire under a clock fault. Let a handed-off conversation lapse with the reply held for C, retire C, revoke and retire C. Clear C to retire, then hand it a place, permit it a conversation and deliver to it. | A keeps running until C holds its place, then retires. C gets the reply once and the deadline is unchanged. Every failed check keeps A running with its reply intact. C retires at once. The lapsed reply blocks until revocation records it. The clock fault refuses. The held reply blocks C until revocation. A cleared execution takes no new place, conversation or message. |
| T32 | Worker A asks for more authority on alpha and tries to take it at once. The owner offers one read for ten seconds; A takes it, reads twice and takes again with the same and another key. Then: an offer declined before A takes it; an offer overtaken by a restriction; invalid terms. Separately, A's case is declined and B's is never answered; each tries to take, A tries B's and an unknown case, and A escalates about a resource that does not exist and with malformed questions. B and A ask again; B's two references take one offer, and A's reference with B's key takes nothing. An owner without permission, and one governing only A's case, list, offer and decline. A takes an offer while its failed alpha read awaits mandatory review. A escalates past its reference limit. A retries a take after the owner cancels the assignment. | Nothing is granted before the offer. A reads once, the retry returns the same handle and another key is refused. Every declined, withdrawn, restricted, pending, foreign or unknown case gives the same denial. The unknown resource returns a reference like any other. Every escalation returns a new reference. Owners outside the case see nothing and are refused. The review gate refuses the take. Past the limit the reply looks the same and no owner sees it. The retry after cancellation is refused and records no grant. Invalid terms and malformed cases are refused. |
| T33 | Approve A to write alpha and write once. Write again: pause after the store stages the value, cancel, resume. Write with the deadline passing while staged, and with a suspension, lift and resumption while staged. Under a review policy, fail the store at prepare and, separately, at commit; retry, review, retry. Then use a read approval to write, the write approval to read (also naming the write in the invoke message), B's channel, beta and malformed values. | One stage and one commit for the first write. The cancelled, expired and suspended writes stage once, abort and commit nothing; the resumed assignment then writes. Each store failure is kept: the retry is held for review with no store call, and after review the write commits. Every crossing attempt reaches neither the store nor the provider. The read approval still reads. |

Run T1–T26 on a clean checkout before claiming the offline milestone. Repeat the behavioral suite on a second runtime before claiming portability.

## Out of Scope

- Replacing an agent framework, deploying an orchestrator, or generating specialist code.
- Requiring A2A, MCP, OAuth grants, cloud accounts, Kubernetes, external storage or model calls for the first release.
- Production multi-tenant hosting, universal compatibility, sandboxing malicious host code, and recovery of already disclosed data.

## Further Notes

A later commissioning example may let a list-only agent request a review under an owner's separate approval. The requester's authority does not grant the specialist metadata access by itself. Each optional experiment must preserve the same tool-level checks.

## Persistent authorization and recovery

[PA1 · #106](https://github.com/tyree88/ephemeral-agents/issues/106) pins the existing memory behavior. Run `python3 -B -m unittest discover -s tests -p test_authorization.py -v`. Reuse [AuthorizationCases](tests/test_authorization.py) with the same worker and provider. Override `open_authority` for another backend and `restart_authority` when exclusive shutdown is required. A restart creates a new host generation. Opening another connection within a host does not.

| Check | Shared observation | Additional SQLite evidence required by [PA7](https://github.com/tyree88/ephemeral-agents/issues/112) |
| --- | --- | --- |
| T1 | One approval on identical live retry, unchanged deadline, conflict on changed scope | One committed receipt across connections and no partial grant on crash |
| T2 | Only the approved alpha read reaches the provider | Replayed scope matches both requested and approved aliases |
| T3 | Another execution cannot use a copied handle | A receipt or request key grants no access |
| T4 | Cancellation blocks A while B and unrelated assignments continue | A single committed terminal reason survives restart |
| T5 | Retry at 9 cannot extend a deadline of 10. Wrong worker precedes expiry, expiry precedes scope | Commit the first expiry transition once |
| T6 | Fail closed during outage. Both active and cancelled handles fail on restart | Verify history, fence discrepancies and require fresh authentication, key and approval |
| T7 | Pause after admission, cancel, resume. One read and zero disclosures | Permit cancellation on a competing connection during provider I/O |
| T8 | Correlate invocation and release by request ID without exposing secrets | Inspect stored events and recovery diagnostics as well |
| T9 | The test-only snapshot admits a stale read while live authorization denies it | Repeat the comparison with the live SQLite authority |

Memory loses history at restart. SQLite recovery covers one trusted host. A receipt never grants access. The host resolves identity and current state independently at invocation and release, orders transitions and mediates disclosure. [Rust decision parity](https://github.com/tyree88/ephemeral-agents/issues/118) checks individual decisions. A future Rust host must repeat these public effects and the [recovery walkthrough](https://github.com/tyree88/ephemeral-agents/issues/114) before claiming SQLite support. Keep the Python suite runnable without Cargo.

### PA3 · Atomic approval on one host

[Issue #108](https://github.com/tyree88/ephemeral-agents/issues/108) adds a [private SQLite approval fixture](_sqlite_approval.py). Run `python3 -B -m unittest discover -s tests -p test_sqlite_approval.py -v`. The host commits the assignment, owner-scoped retry mapping and versioned approval event before issuing a handle. A retry within the same host returns the original handle without extending the deadline. A new host has no live binding for that receipt.

Use a trusted local file and synthetic aliases. The database contains restricted scope and a SHA-256 digest of the retry key. A digest permits correlation and guessing of predictable keys. It is neither a secret nor a credential. Only the host may read these records. Keep keys, references, generations and journal details out of the [Rust M2 decision inputs](https://github.com/tyree88/ephemeral-agents/issues/119). PA6 verifies history at exclusive startup. The default authority remains in memory.

### PA4 · Order closure against each protected read

[Issue #109](https://github.com/tyree88/ephemeral-agents/issues/109) exercises the private fixture through the metadata tool. Run `python3 -B -m unittest discover -s tests -p test_sqlite_authorization.py -v`. Each phase matches the current row against the live execution binding and approved scope inside a separate write transaction. The provider runs outside both transactions. A committed cancellation during lookup permits one provider call and blocks release. A cancellation after authorized release cannot recall the result.

The first terminal transition and its event commit together. A denied read can still commit expiry. A failed terminal write blocks the current host. This fixture assumes one host with a trusted clock and storage and has no public startup path.

### PA5 · Commit decisions before acting

[Issue #110](https://github.com/tyree88/ephemeral-agents/issues/110) requires the private SQLite host to commit a decision for an identified assignment before provider access or release. An authorization event records permission to proceed. It cannot establish that the provider answered or the recipient received bytes. Compare provider calls and observed responses separately by request ID. Invalid clocks and early denials without a resolved assignment can still yield a local denial without a durable decision. They never permit access.

On an uncertain decision write or withdrawal, this fixture has no independent revocation store. It blocks the entire host under the lock shared by all its connections. An owner gets an error for an unconfirmed cancellation. A rolled-back active row cannot authorize a pending release, a retry, or a replacement host. A new host cannot reconstruct prior handles. This assumes a single trusted host and a functioning SQLite commit contract. [PA6](https://github.com/tyree88/ephemeral-agents/issues/111) checks history and exclusive startup in the private fixture.

Run `python3 -B -m unittest discover -s tests -p test_sqlite_authorization.py -v`. The tests inject a failed invocation insert, a silently skipped release insert, a deferred release commit failure and a failed cancellation while a provider response is pending.

### PA7 · Process exits and store parity

Run these separately on the Python host with the Python decision engine.

- Memory · `PYTHONPATH=tests python3 -B -m unittest test_authorization.AuthorizationTests -v`
- SQLite · `python3 -B -m unittest discover -s tests -p 'test_sqlite*' -v`

Both runs exercise the shared T1–T9 scenarios. SQLite adds competing connections, [exclusive startup and recovery](docs/sqlite-recovery.md), and process exits. A parent waits for a signal from inside the child's transaction manager, kills the child before or after commit and checks the database before retry. A committed receipt survives loss of the reply. A replacement host cannot reissue the handle.

Count provider entries even on failure. Compare each request ID with its committed decisions and check the worker's response separately. Process termination does not simulate power loss. A Rust decision library in a Python host still uses Python storage and worker bindings.
