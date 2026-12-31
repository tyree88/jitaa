# Issue [#1](https://github.com/tyree88/ephemeral-agents/issues/1) acceptance

Baseline 544e364. Methods are in [authorization.py](../src/jitaa/authorization.py) on MetadataTool (invoke) or Authority. Run each named check with `PYTHONPATH=src:tests python3 -B -m unittest test_authorization.AuthorizationTests.test_NAME`, substituting the suffix below. Rows 1 and 8 use ExistingAgentTests. Row 22 also requires the Docker suite. [Shared cases](../tests/test_authorization.py) use trusted channels, synthetic metadata and controlled time. Limits apply throughout. These tests cover host mediation only, exclude alternate provider access, and do not establish external identity, trace safety outside the host, or timing indistinguishability. Row 8 initially relied on the trace and inspection. Its new test captures both inputs to the spawned worker. Row 19 also uses `test_durable_intent_precedes_provider_and_distinguishes_failure` in [SQLite tests](../tests/test_sqlite_authorization.py). Row 4 is limited to the assigned worker as recipient. Row 3 also uses `test_read_and_write_approvals_do_not_cross`.

| Exact story | Method | Test suffix | Expected | Before | After |
|---|---|---|---|---|---|
| 1. As an integrator, I want to protect an existing tool, so that I can keep my agent framework. | invoke | `existing_worker_requires_approval` | Existing process works after approval | Pass | Pass |
| 2. As an owner, I want to approve a named worker, so that other workers cannot inherit its assignment. | approve | `approval_requires_owner_scope` | Only authorized tuples issue | Pass | Pass |
| 3. As an owner, I want to specify one operation and resource, so that approval for metadata cannot authorize content reads or writes. | invoke | `scope_and_filter` | Other targets and actions add zero calls | Pass | Pass |
| 4. As an owner, I want to select the recipient, so that findings reach only the approved party. | invoke | `recipient_is_reverified` | Only the assigned worker may receive. Unbinding withholds release | Pass | Pass |
| 5. As an owner, I want a server-enforced deadline, so that a worker cannot extend its own access. | authorize | `completion_and_expiry_are_terminal` | Deadline equality denies | Pass | Pass |
| 6. As an operator, I want safe retries of approval requests, so that delivery retries cannot create extra authority. | approve | `simultaneous_retries_issue_one_handle` | Concurrent retries share one handle | Pass | Pass |
| 7. As an integrator, I want changed requests under a reused key rejected, so that approval cannot silently change. | approve | `owner_scoped_retries` | Changed terms conflict | Pass | Pass |
| 8. As a worker, I want to reference my assignment without receiving storage credentials, so that provider secrets stay outside my context. | invoke | `worker_input_excludes_provider_credentials` | Handle and public arguments in, filtered finding back | Indirect | Pass |
| 9. As a tool developer, I want to verify the caller separately from the handle, so that copying a handle confers no access. | invoke | `channel_identity_is_independent_of_handle` | Copied handle and missing proof deny | Pass | Pass |
| 10. As a tool developer, I want to authorize the actual resource arguments, so that a different target cannot be substituted. | invoke | `scope_and_filter` | Only exact alpha reaches storage | Pass | Pass |
| 11. As an owner, I want to cancel one active assignment, so that an authenticated worker loses access before its session expires. | close | `cancel_only_one_assignment` | Cancelled retry adds zero calls | Pass | Pass |
| 12. As a second reviewer, I want my independent assignment to continue, so that another worker's cancellation cannot disrupt my review. | close | `cancel_only_one_assignment` | Peer and same-worker sibling each add one | Pass | Pass |
| 13. As an operator, I want completion to close access, so that jobs cannot continue using a finished assignment. | close | `completion_and_expiry_are_terminal` | Completion survives retry | Pass | Pass |
| 14. As an owner, I want repeated cancellation to be safe, so that retries cannot reopen access. | close | `cancel_only_one_assignment` | Both closures return cancelled | Pass | Pass |
| 15. As an operator, I want closure requests authenticated, so that unrelated users cannot interrupt work. | close | `cancel_only_one_assignment` | Backup owner cannot close | Pass | Pass |
| 16. As a recipient, I want a filtered finding, so that I receive only authorized fields. | invoke | `scope_and_filter` | Only region released | Pass | Pass |
| 17. As an owner, I want release checked after a slow read, so that a cancelled assignment cannot release a newly evaluated result. | invoke | `cancellation_during_read_withholds_result` | One admitted read and no finding | Pass | Pass |
| 18. As an operator, I want unavailable state to deny access, so that stale permissions never substitute for a decision. | authorize | `outage_recovery_and_restart` | Outages deny and old handles fail on restart | Pass | Pass |
| 19. As an auditor, I want correlated decision and provider records, so that I can distinguish a blocked read from a failed provider call. | authorize | `redacted_trace` | Match decision to provider request | Pass | Pass |
| 20. As an operator, I want sensitive data excluded from traces, so that debugging does not disclose credentials or payloads. | authorize | `redacted_trace` | No raw payload or credential in events | Pass | Pass |
| 21. As a contributor, I want an offline comparison against permissions frozen at issuance, so that I can see what live checks change. | authorize | `frozen_permissions_admit_the_stale_read` | Frozen retry adds one versus live zero | Pass | Pass |
| 22. As a maintainer, I want the same behavioral suite across runtimes, so that compatibility claims have reproducible evidence. | invoke | `cancel_only_one_assignment` | Shared T1–T9 on processes and Docker | Python only | Pass |

## What changed

The story wording comes from the issue body. Each named check can cover several stories. Docker reruns the shared cases with an independent worker launcher, while SQLite and Rust change storage or evaluation on the trusted host.

| Area | Before | After and regression |
|---|---|---|
| P32, PFL-178 | Replay could accept resumption with a restriction still active. | `test_resume_before_last_lift_is_disputed_even_at_equal_times` checks both levels. `test_legacy_resumption_at_restart` loads real 544e364 exports. [Unsigned legacy resumes require operator review](../docs/sqlite-recovery.md#check-compatibility-before-opening-a-v1-store). |
| P24, PFL-078 | The signed rewrite test left a failure record that could itself cause rejection. | `test_a_consistent_rewrite_is_disputed_only_when_signed` changes the same interrupted invocation in both modes. Unsigned replay accepts the returned charge. Signed replay disputes it. Offline truncation to a valid prefix still needs an independent checkpoint. |
| P46, PFL-081 | Changing a tool could change a live assignment’s fields. | `test_unpinned_projection_follows_approval_across_rewiring` covers mutation, replacement, conflicting defaults, retry and fresh approval. The authority owns the default. A host that names no default takes the first tool’s field once, for earlier approvals too. A second conflicting field raises at setup. A field name cannot establish provider semantics. |
| P06, PFL-090 and PFL-179 | A host with its own read had to make both checks itself. Early verifier failure could leave a pending read. | `test_host_read_checks_both_boundaries_and_recovers` and `test_host_read_refuses_clock_fault_and_pinned_or_write_grants` cover live review, invalid clock, verifier failure, expiry and incorrect grants. [Quickstart tests](../tests/test_quickstart.py) check errors and count production guard entries. |
| P07, PFL-160 | A timed-out commit may still land. | Changed separately in [PR #198](https://github.com/tyree88/ephemeral-agents/pull/198), where a store can refuse a late write. A store without that support still gives no promise of rollback. |

## Limits

SQLite runs can print timing warnings for closure reasons, suspension versus revocation, preapproval and offer refusals (PFL-107, PFL-108, PFL-135). The replies match in the checked cases, but elapsed time can differ, so these tests give no constant-time guarantee. Only synthetic data was used. No live model, cloud identity, external storage or production enforcement was tested.
