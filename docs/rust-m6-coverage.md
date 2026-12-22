# Rust M6 coverage: what the Rust engine decides, refuses and lacks

This is the coverage evidence for [#130](https://github.com/tyree88/ephemeral-agents/issues/130). It answers three questions for the local memory authority with `engine="rust"`:

1. Which shared cases does the compiled host really decide?
2. Which cases does it refuse, and does each one fail only for that reason?
3. Which entry points and rules does Rust still lack?

A green suite does not answer them ([PFL-177](../PITFALLS.md#local-authorization)). The table below counts the compiled calls in each case. A case without a compiled decision is **uncovered**. It is never reported as passing under Rust.

## After #131: no case is refused

The sections below this one record `e285324`, before [#131](https://github.com/tyree88/ephemeral-agents/issues/131). At that revision Rust refused a worker's `request`, `escalate` and `take` and the `preapproved` policy, and 23 shared cases stopped at such a call. [PR 236](https://github.com/tyree88/ephemeral-agents/pull/236) lets Rust decide them. This section records that state. Where it differs from a section below, this section is the current one.

| Item | Value |
| --- | --- |
| Revision | `claude/rust-specialists-131`, with `claude/rust-reads-129` at `7cf3af9` merged in. The extension was built from `rust/` at that head. |
| Command | `PYTHONPATH=<extension directory>:.:tests python -B tests/rust_coverage.py > table.md` |
| Result | Exit 0. 187 cases, one row each. No case failed. |
| Environment | Python 3.12.3, rustc 1.97.0, macOS on arm64. The machine ran other builds. No time here is a measurement. |

| Class | Status | Cases |
| --- | --- | ---: |
| `RustAuthorizationTests` | decided by Rust | 156 |
| `RustAuthorizationTests` | not shared | 17 |
| `RustAuthorizationTests` | uncovered | 7 |
| `RustBrokenSDKTests` | decided by Rust | 5 |
| `RustBrokenSDKTests` | not shared | 2 |
| all | all | 187 |

Compiled decisions in the cases that Rust decides: approve 301, authorize 14, close 106, decline 28, lift 43, offer 26, read 311, restrict 42, resume 30, review 26, settle 12, status 2, surrender 7, suspend 28, worker_discover 17, worker_escalate 30, worker_request 28, worker_status 26, worker_surrender 29, worker_take 18, write 107. Total 1231.

What changed since the record below:

- **No case is refused.** The list `REFUSED`, the harness that ran a case up to a refused call (`Refused`, `Seen`, `run`) and `test_a_refused_case_fails_only_at_a_call_that_rust_lacks` are gone, because nothing uses them. `tests/rust_coverage.py` exits 1 only when a case fails.
- **19 of the 23 cases run as shared cases, and Rust decides each one.** The first table below gives their counts. `RustCases.tearDown` fails any of them that passes without a compiled decision.
- **4 of the 23 cases are not shared.** Each steers the Python engine from inside, so on Rust it fails, or passes without the fault it is about. The second table below names the Rust check of the same rule.
- **Rust reads, proves and decides the worker's own call.** `MetadataTool.request`, `.escalate` and `.take` give the worker's message to the compiled `worker_request`, `worker_escalate` and `worker_take`. `MetadataTool._admit` does not run for them. `test_a_worker_asks_for_its_own_access_with_no_python_check` in [`tests/rust_replay_suite.py`](../tests/rust_replay_suite.py) sends them from two client processes with every Python decision disabled, and compares the 24 records and the compiled counts. It failed first with `Python decided: _admit`.
- **Both [defects](#defects-found) are fixed.** A worker's request, case or take that is denied gets `Access denied` and its record. `preapproved` can be read, and a new policy can be assigned.
- **The seven uncovered cases are the same.**

| Case that was refused, now shared | Compiled decisions |
| --- | --- |
| `test_a_case_for_more_authority_grants_nothing_until_an_offer_is_freshly_approved` | close 1, offer 1, read 2, worker_escalate 1, worker_take 5 |
| `test_a_change_that_restores_access_needs_its_record_first` | approve 1, decline 2, lift 2, offer 2, read 2, resume 2, review 2, suspend 1, worker_escalate 1 |
| `test_a_recommended_narrower_operation_leaves_the_choice_to_the_agent` | approve 1, read 2, settle 1, worker_request 1 |
| `test_a_required_narrower_operation_blocks_broader_access_without_a_provider_call` | approve 6, read 5, settle 2, worker_request 1, worker_surrender 1 |
| `test_a_taken_offer_cannot_step_around_a_mandatory_review` | approve 1, offer 1, read 1, worker_escalate 1, worker_take 1 |
| `test_a_withdrawn_or_overtaken_offer_restores_nothing` | decline 1, offer 5, restrict 1, worker_escalate 3, worker_take 2 |
| `test_an_explanation_alone_never_makes_an_exception` | approve 1, offer 2, settle 2, worker_escalate 2, worker_take 2 |
| `test_an_owner_decision_reads_the_clock_once_and_any_fault_changes_nothing` | approve 22, close 33, decline 22, offer 11, worker_escalate 11 |
| `test_discovery_grants_nothing_and_reads_nothing` | worker_discover 1, worker_request 1 |
| `test_discovery_keeps_its_policy_and_issues_nothing` | worker_discover 4, worker_request 1 |
| `test_eligibility_is_not_a_grant` | close 1, read 2, worker_request 6 |
| `test_every_outcome_short_of_a_grant_looks_the_same` | decline 1, offer 1, worker_escalate 9, worker_take 7 |
| `test_malformed_or_unverified_requests_are_denied` | worker_request 5 |
| `test_naming_a_requester_changes_the_record_not_the_decision` | approve 4, read 1, worker_request 1 |
| `test_one_preapproval_issues_one_assignment` | worker_request 5 |
| `test_only_an_owner_who_governs_a_case_sees_or_answers_it` | decline 2, offer 3, worker_escalate 2, worker_take 1 |
| `test_preapproved_request_obeys_restrictions_and_budgets` | read 2, restrict 1, worker_request 3 |
| `test_preapproved_worker_requests_a_bounded_assignment` | read 2, worker_request 2 |
| `test_worker_request_keys_never_reach_the_owner_keys` | approve 1, read 1, worker_request 2 |

| Case that is not shared | Why it cannot run on Rust | Rust check of the same rule |
| --- | --- | --- |
| `test_a_clock_fault_after_a_grant_commits_keeps_the_handle` | It expects the second clock reading of the Python engine. Rust reads the clock once for a decision. | `test_one_reading_decides_and_dates_a_grant` |
| `test_request_survives_a_clock_fault_after_approval` | It replaces the Python `approve`, which Rust never calls. It would pass without the fault. | `test_one_reading_decides_and_dates_a_grant` |
| `test_a_worker_cannot_flood_the_owner_queue` | It reads the Python `_references`. | `host/src/requests_tests.rs: a_worker_holds_at_most_32_references` |
| `test_withdrawal_waits_for_a_request_in_progress` | It holds the Python `approve` open. Rust never calls it. | `test_a_withdrawal_waits_for_a_request_in_progress_and_stops_the_next` |

## Revision and environment

| Item | Value |
| --- | --- |
| Revision | `e285324` on `claude/rust-coverage-130`. Its parent is `f0999eb` (`claude/rust-reads-129`). |
| Rust source | Not changed by `e285324`. The extension was built from `rust/` at `f0999eb`. |
| Python | 3.12.3 |
| Rust | rustc 1.97.0, cargo 1.97.0 |
| System | macOS 26.6.2, arm64 (Darwin 25.6.0) |
| Load | The machine ran other builds. The one-minute load average was 18 to 28 during these runs. No time in this record is a measurement. |
| Data | Synthetic. Two local worker processes and the provider of `tests/scenario.py`. |

## Commands and results

From the repository root, with the extension installed as the [Rust README](../rust/README.md#run-the-protected-tool-with-rust) says:

```sh
PYTHONPATH=. .venv/bin/python -B tests/rust_coverage.py > table.md
.venv/bin/python -B -m unittest discover -s tests -p rust_binding_suite.py
```

| Command | Result |
| --- | --- |
| `tests/rust_coverage.py` | Exit 0. 185 cases, one row each. No case failed and no list was wrong. |
| `rust_binding_suite.py` | `Ran 174 tests`, `OK (expected failures=2)`. The two expected failures are the [defects](#defects-found) below. |
| `test_broken_sdk.py` and the changed case of `test_authorization.py`, on Python | `Ran 8 tests`, `OK`. |

`tests/rust_coverage.py` exits 1 when a case fails, when a case in `REFUSED` meets no call that Rust refuses, or when a case fails before that call. CI can run it as a check.

Not run: `cargo test`. This revision changes no Rust code and adds no Rust test. The Rust tests that this record names were checked to exist as `#[test]` functions, not run here. The full Python suites, Docker and SPIRE were not run either.

## Host selection, and proof of which engine ran

`Authority(permissions, clock, engine="rust")` returns `_rust_authority.RustAuthority`. It holds no assignment. Every call goes to the compiled `_ephemeral_authorization.Host`. A missing extension raises at that point, and no code path falls back to Python. `engine="python"` is the default. Any other name is a `ValueError`.

The shared cases prove the engine in four ways:

- `Inspected`, the authority that every shared case opens, asserts that its host is the compiled `Host` and that `authorize` is a built-in function. It then counts every compiled call.
- `RustCases.run` disables every method with which the Python engine decides, dates or records (`PYTHON_DECISIONS`, 22 methods). A shared case that reaches one fails with `Python decided`. This was checked: one broken-client case, given a Python authority, failed with that message.
- `RustCases.tearDown` fails a case that made no compiled decision, unless `UNDECIDED` names it. The broken-client cases were not counted before this revision. They are now.
- Each shared case gets the compiled `Workers` table as `bindings`, so Rust decides which worker a channel proves. The `verify` count in the table is that decision.

## Totals

| Class | Status | Cases |
| --- | --- | ---: |
| `RustAuthorizationTests` | decided by Rust | 137 |
| `RustAuthorizationTests` | not shared | 11 |
| `RustAuthorizationTests` | refused until #131 | 23 |
| `RustAuthorizationTests` | uncovered | 7 |
| `RustBrokenSDKTests` | decided by Rust | 5 |
| `RustBrokenSDKTests` | not shared | 2 |
| all | all | 185 |

Compiled decisions in the cases that Rust decides: approve 264, authorize 14, close 71, discover 8, fail 2, lift 41, read 291, refuse 15, restrict 40, resume 28, review 24, settle 7, status 26, surrender 32, suspend 27, write 107. Total 997.

| Status | Meaning | Cases |
| --- | --- | ---: |
| decided by Rust | The case passed and the compiled host made at least one decision in it. | 142 |
| uncovered | The case passed and the compiled host decided nothing. | 7 |
| not shared | The case steers the Python host from inside. A named Rust check covers the rule. | 13 |
| refused until #131 | The case needs a call that Rust refuses. It ran up to each such call and passed. | 23 |
| failed, or wrong list | | 0 |

The kinds `committed` and `commit_failed` were never counted in a shared case. The compiled `write` runs the commit itself. Only `RustHostTests.test_the_compiled_host_alone_decides_like_python` calls them.

## The seven uncovered cases

Each was read. None needs a host decision. They are not Rust coverage.

| Case | What it checks | Who checks it on the Rust path |
| --- | --- | --- |
| `test_bounded_request` | A malformed approval request is refused. | Python. `RustAuthority.approve` builds the Python `Request` first, so the request never reaches Rust. Rust has the same rule: `host/src/tests.rs: a_malformed_or_unauthorized_request_leaves_no_approval` and `test_the_compiled_host_alone_decides_approvals_like_python`. |
| `test_recovery_policy_is_validated`, `test_recovery_policy_names_known_resources`, `test_steward_policy_names_real_actors_and_resources` | A malformed policy is refused. | Python. A policy setter validates in Python, then pushes to Rust (`_pushed`). |
| `test_digests_cover_name_version_and_fields` | Digests and the shape of a pinned request. | Python value classes. No host. |
| `test_agent_identities_are_validated` | The agent identity map of `workers.Host`. | Python. The case builds a worker host without the compiled `Workers`. |
| `test_provider_itself_allows_both_buckets` | The synthetic provider. | No host. |

## The thirteen cases that are not shared

Each Python case was read with the Rust check that the list named. Each case was also run on Rust once, to see why it cannot be shared. `ReferenceCoverageTests.test_every_check_named_for_a_case_is_a_test` now fails when a named check is not a test.

| Python case | Why it cannot run on Rust | Rust check of the same rule | Finding |
| --- | --- | --- | --- |
| `test_a_grant_cannot_be_recorded_without_a_usable_time` | Calls the Python `_record`. | `host/src/tests.rs: an_unusable_time_leaves_no_approval`; `test_the_compiled_host_alone_decides_approvals_like_python` | **The list was wrong.** It named `tests.rs: only the host makes a record`, which is not a test. |
| `test_control_trusting_cached_allow_discloses_canary` (broken client) | Replaces the Python `authorize`. Rust never calls it, so the control exposes nothing. | `src/tests.rs: cancellation_between_checks_withholds_release`, whose last line is the same control: stale facts allow what live facts deny. | **The list was wrong.** It named a README section, not a test. Removing each Rust guard is another agent's part of #130. |
| `test_a_restriction_made_while_a_grant_is_logged_still_applies` | The log restricts from inside a decision. Rust refuses that call. | `test_a_restriction_from_another_thread_waits_for_a_record_and_still_applies` (new) | **Different rule.** The named test proved only the refusal. On Rust a restriction can arrive during a record only from another thread. The new test shows that it waits for the record, then ends the grant and outlives the lift. |
| `test_an_interrupt_while_the_store_is_asked_still_keeps_the_failure` | Interrupts the Python wait. Rust waits in compiled code and asks the store on another thread. | `test_an_interrupted_commit_still_keeps_the_failure` (new) | **Different rule.** The named test (`an_unknown_outcome_blocks_the_next_use_of_that_assignment_only`) has no interrupt. The new test interrupts the commit: the caller gets the interrupt, the failure is recorded once, nothing stays committing and one write is late. |
| `test_pools_refuse_while_an_unbudgeted_assignment_is_live` | The test harness shows Rust assignments to the Python setter, which then fails on them. | `test_a_policy_rust_refuses_changes_neither` (extended) | **Less direct check named.** The list named the random comparison. The direct test now also sets the pool after the open-ended assignment has ended. |
| `test_outage_after_admission_and_stale_retry` (broken client) | Makes the Python `authorize` fail. Rust never calls it. | `test_a_release_without_its_record_is_withheld_from_the_broken_sdk` (new); `test_verifier_unavailable_at_release_withholds_result` | **Different dependency.** The named case fails the verifier, not the authority. In this engine the authority is out after admission when it cannot record the release. The new test shows the canary withheld from the broken client in that state. |
| `test_a_log_that_approves_during_a_restriction_leaves_none_of_it_undone`, `test_a_log_that_calls_back_into_the_host_records_an_ending_once` | The log calls the host back. Rust refuses the call, and the Python cases expect it to work. | `test_a_log_or_clock_that_calls_the_host_back_is_refused` (extended) | **Partly covered.** The test had only `authorize` as the outer decision. It now also runs an ending and a restriction under a log that tries every call: all are refused, each record is written once and the restriction stays. |
| `test_a_write_started_while_an_ending_waits_is_waited_for_or_quarantined` | Replaces the Python `_drain`. | `host/src/gate_tests.rs: a_write_started_while_an_ending_waits_is_waited_for_too`; `host/src/gate_tests.rs: a_commit_that_outlasts_the_ending_gives_no_receipt` | **Half was named.** The first test covers the wait. The second, now named, covers the write that outlasts it. No single Rust test runs both in one order. |
| `test_outage_recovery_and_restart` | Makes the Python `authorize` fail. | `test_an_outage_denies_and_a_restart_forgets_every_handle`; `host/src/gate_tests.rs: a_decision_cut_short_leaves_a_host_that_allows_nothing` | **Half was named.** The first covers the verifier outage and the restart. The second, now named, is the Rust form of an authority that cannot decide. Such a host cannot record its own outage either. |
| `test_an_interrupt_anywhere_in_an_approval_leaves_no_live_assignment_without_its_record` | Traces the lines of the Python `approve`. | `test_an_interrupt_reaches_the_caller_after_the_decision`; `host/src/tests.rs: an_interrupted_log_leaves_no_usable_approval_and_no_lost_ending` | Same rule. Second check added to the list. |
| `test_a_changed_registry_entry_denies_the_pinned_assignment` | Changes the Python registry behind its setter. | `host/src/tests.rs: a_version_never_changes_meaning_and_a_removed_one_is_refused` | Same rule, by another means. Rust does not compare digests at use. It refuses to redefine a version, so the changed state cannot exist. |
| `test_an_ending_asks_again_when_an_older_question_fails` | Calls the Python `_ask` under its lock. | `host/src/gate_tests.rs: an_ending_asks_again_when_an_older_question_fails` | Same rule. |

## The twenty-three refused cases

`ReferenceCoverageTests.test_a_refused_case_fails_only_at_a_call_that_rust_lacks` now runs each of them on Rust in every suite run. A marker ends the case, or one subtest of it, at each call that Rust refuses. Everything that runs must pass, and a case that meets no refusal fails the list.

**One entry hid another failure.** `test_a_change_that_restores_access_needs_its_record_first` failed before its refused call: it read `_assignments[handle].unreviewed`, which the binding does not give. The case now checks the kept failure by the denial a worker gets (`review_required`), as every other shared case does. It then runs on Rust up to `escalate`.

Twelve cases stop at `preapproved =`, nine of them before any Rust decision. Nine stop at `escalate` and two at `request`. Setting `preapproved` does not refuse: it crashes. See the [defects](#defects-found).

Rules that Rust has and that a refusal hides:

| Case | Stops at | Hidden after the stop | Covered on Rust by |
| --- | --- | --- | --- |
| `test_a_required_narrower_operation_blocks_broader_access_without_a_provider_call` | `preapproved =`, after three approvals | A settled requirement denies the read (`narrower_required`), refuses a new approval and a retry, and leaves another owner alone. The read returns when policy goes back to `recommend`. A surrender still works. A restart forgets the settled context. | `host/src/tests.rs: a_settled_commission_uses_the_narrower_operation` and three shared cases about requirements. **Not covered by any named Rust check: the read that returns under `recommend`, and the restart.** |
| `test_naming_a_requester_changes_the_record_not_the_decision` | `preapproved =`, before any decision | While a failure is unreviewed, an owner's approval passes with no requester, with the owner named and with another agent named. | Only the random comparison `test_the_compiled_host_alone_decides_like_python`. **No dedicated Rust check.** |
| `test_malformed_or_unverified_requests_are_denied` | `preapproved =`, first line | A malformed worker request is denied with a `malformed_request` record. | **Not covered for `request`.** The same path was seen to work for `take` in a real call. |
| `test_an_explanation_alone_never_makes_an_exception` | `escalate`, after one `settle` | A direct approval is refused for a resource with a settled requirement. | `host/src/tests.rs: a_settled_commission_uses_the_narrower_operation` |
| `test_an_owner_decision_reads_the_clock_once_and_any_fault_changes_nothing` | `escalate`, in each of 11 rounds | Nothing of Rust. The approval and closure under each clock fault ran and passed (22 approvals, 33 closures). | The case itself, up to the stop. |
| `test_a_change_that_restores_access_needs_its_record_first` | `escalate` | Nothing of Rust. The lift, the resumption and the review without a record ran and passed. | The case itself, up to the stop. |

The other seventeen cases call `request`, `escalate` or `preapproved` before anything else that matters, or need the reference of a case for all that follows. They hide no rule that Rust has.

## Rules that Rust still lacks

### Refused by the Rust engine until #131

| Entry point | What a developer sees | What a worker sees | Proof |
| --- | --- | --- | --- |
| `Authority(..., engine="rust", preapproved={...})` | `PermissionError("The Rust engine does not decide this yet")`. No authority is built. | Nothing. | `test_what_rust_does_not_decide_yet_is_refused` |
| `auth.preapproved = policy`, also `{}`, and reading `auth.preapproved` | **`AttributeError`**, not the refusal. | Nothing. | `test_a_preapproval_set_later_is_refused_like_one_given_at_the_start` (expected failure) |
| `auth.request`, `auth.escalate`, `auth.escalations`, `auth.offer`, `auth.decline`, `auth.take` | The same `PermissionError`. No record. | Nothing. | `test_what_rust_does_not_decide_yet_is_refused`, which now checks the exact message for all six. |
| `MetadataTool.request`, `.escalate`, `.take`: the worker's own calls | The tool raises the same `PermissionError` with the internal text. **No record is written.** A malformed message or a failed proof still gets `Access denied` and its record. | Through the worker host of this repository: `Access denied`. Through a host that passes the error text on, as the broken-client harness does for reads: the internal text. | `test_a_worker_call_that_rust_lacks_is_a_plain_denial_with_its_record` (expected failure); the 23 refused cases |

No rule is ignored: each of these calls ends without a grant. Two of them end the wrong way.

### No engine choice on this branch

Python decides these whatever engine the authority has. Other branches move messages and disclosure to Rust (#131, #132). This record does not.

| Surface | What a developer sees | What a worker sees | Proof |
| --- | --- | --- | --- |
| `Conversations`: `permit`, `revoke`, `retire`, `handoff`, `disclose`, `invite`, `accept`, `leave`, `ask`, `reply`, `receive`, `preapproved` | A Python host with no authority behind it. `engine="rust"` is a `TypeError`. | Python's replies. | `test_what_rust_does_not_decide_yet_is_refused` |
| `Declassifier`: `record`, `forget`, `propose`, `collect`, `recall` and its policies | The same. | Python's replies. | The same test. |
| `workers.Host` without `bindings=` | Python decides which worker a channel proves. Rust does so only when the developer passes the compiled `Workers`. The agent identity map is always Python's. | No difference. | `test_agent_identities_are_validated` is uncovered. `test_two_clients_work_with_every_python_decision_disabled` shows the compiled table. |
| `_SQLiteApprovals`, the persistent authority | `ValueError("This authority has no Rust engine")` (#139). | Nothing. | `test_the_engine_is_chosen_once_and_never_falls_back` |
| Any other subclass of `Authority`, such as the example application's `LabAuthority` | The same `ValueError`. | Nothing. | The same test. |

### Python checks that remain on the Rust path

The count found these. None is refused, and Rust repeats the first one.

- The shape of an approval request (`Request`) and the requester's name. Python checks first. Rust checks again.
- The shape of every policy: stewards, recovery, narrower, discoverable, capabilities, adapters, pools and projection. Python validates, Rust applies. Rust can still refuse a pool or a redefinition.
- The shape of a worker's `discover`, `request`, `escalate`, `take`, `surrender` and `status` message (`MetadataTool._admit`). Rust records the denial. For `invoke` and `write` Rust checks the message itself.
- Which ended reasons a worker may see (`disclosed`). Rust returns the state and Python filters the reply in `RustAuthority.status`.
- `Authority.reading` and `bind_read`. Python orders the two proofs and the two phases. Rust decides each phase through `authorize` (14 decisions in the table, in the two `test_host_read_*` cases). `MetadataTool.invoke` and `.write` are different: Rust runs the whole call.

## Defects found

Neither is fixed here, because #131 replaces this refusal. Each has a test in `RustHostTests` marked as an expected failure. Without the marker, each fails as described.

1. **A worker's request, case or take on Rust is denied with internal text and no record.** `MetadataTool.request`, `.escalate` and `.take` raise `PermissionError("The Rust engine does not decide this yet")` where every other denial says `Access denied`, and the log gets no record of the call. A worker behind this repository's worker host sees only `Access denied`. A host that relays the error text shows the worker which engine runs and what it lacks. The operator cannot see that the worker tried ([P14](architecture-principles.md)). Test: `test_a_worker_call_that_rust_lacks_is_a_plain_denial_with_its_record`.
2. **Setting or reading `preapproved` after construction crashes.** `auth.preapproved = policy` raises `AttributeError: 'RustAuthority' object has no attribute '_issued'`, even for `{}`. Reading it raises the same for `_preapproved`. The constructor refuses the same policy correctly. Test: `test_a_preapproval_set_later_is_refused_like_one_given_at_the_start`.

## The generated table

Python 3.12.3 on macOS-26.6.2-arm64-arm-64bit. `Authority(..., engine="rust")` is `_rust_authority.RustAuthority`. Its host is `builtins.Host` from `<extension directory>/_ephemeral_authorization.so`.

| Case | Compiled decisions | Other compiled calls | Status | Note |
| --- | --- | --- | --- | --- |
| `RustAuthorizationTests.test_a_cancellation_holds_and_is_recorded_once_the_log_recovers` | approve 1, close 4, read 1 | bind 2, project 1, state 1, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_a_cancelled_provider_keeps_the_channel_in_step` | approve 1, read 2 | bind 2, project 1, state 1, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_a_case_for_more_authority_grants_nothing_until_an_offer_is_freshly_approved` | none | bind 2, project 1, state 1, unbind 4, verify 1 | refused until #131 | stops at `escalate` |
| `RustAuthorizationTests.test_a_change_that_restores_access_needs_its_record_first` | approve 1, lift 2, read 2, resume 2, review 2, suspend 1 | bind 2, govern 1, project 1, require_review 1, state 3, unbind 4, verify 3 | refused until #131 | stops at `escalate` |
| `RustAuthorizationTests.test_a_changed_registry_entry_denies_the_pinned_assignment` | none | none | not shared | Rust checks: `host/src/tests.rs: a_version_never_changes_meaning_and_a_removed_one_is_refused` |
| `RustAuthorizationTests.test_a_clock_fault_after_a_grant_commits_keeps_the_handle` | none | bind 2, project 1, state 1, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_a_clock_fault_and_a_refused_record_together_expose_nothing` | approve 1, read 8 | bind 2, project 1, state 1, unbind 4, verify 14 | decided by Rust |  |
| `RustAuthorizationTests.test_a_clock_that_steps_back_cannot_revive_an_expired_assignment` | approve 1, read 2, status 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_commit_that_returns_past_its_deadline_or_without_a_clock_is_quarantined` | approve 4, write 4 | bind 2, project 1, state 1, unbind 4, verify 8 | decided by Rust |  |
| `RustAuthorizationTests.test_a_commit_that_returns_to_a_committed_expiry_is_quarantined_though_the_clock_steps_back` | approve 1, status 1, write 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_commit_whose_order_against_an_ending_is_unknown_is_quarantined` | approve 4, close 1, lift 1, restrict 1, resume 1, surrender 1, suspend 1, write 4 | bind 2, govern 1, project 1, state 2, unbind 4, verify 8 | decided by Rust |  |
| `RustAuthorizationTests.test_a_failed_commit_is_settled_without_waiting_for_an_ending` | approve 1, write 1 | answered 1, bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_failed_commit_keeps_its_ending_unconfirmed_until_the_store_answers` | approve 1, close 2, write 1 | answered 3, bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_failed_prepare_or_commit_is_kept_for_review` | approve 2, review 2, write 6 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 9 | decided by Rust |  |
| `RustAuthorizationTests.test_a_failure_is_kept_even_if_the_worker_does_not_verify_at_that_moment` | approve 1, read 2 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_grant_cannot_be_recorded_without_a_usable_time` | none | none | not shared | Rust checks: `host/src/tests.rs: an_unusable_time_leaves_no_approval`; `test_the_compiled_host_alone_decides_approvals_like_python` |
| `RustAuthorizationTests.test_a_lift_does_not_refuse_a_write_in_flight` | approve 1, lift 1, write 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_log_that_approves_during_a_restriction_leaves_none_of_it_undone` | none | none | not shared | Rust checks: `test_a_log_or_clock_that_calls_the_host_back_is_refused` |
| `RustAuthorizationTests.test_a_log_that_calls_back_into_the_host_records_an_ending_once` | none | none | not shared | Rust checks: `test_a_log_or_clock_that_calls_the_host_back_is_refused` |
| `RustAuthorizationTests.test_a_lost_refusal_does_not_show_the_worker_the_stores_error` | approve 1, close 1, write 1 | answered 2, bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_mandatory_review_blocks_the_retry_without_a_provider_call` | approve 2, read 5, review 1 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 7 | decided by Rust |  |
| `RustAuthorizationTests.test_a_new_definition_never_widens_a_pinned_assignment` | approve 2, read 3 | adapt 2, bind 2, define 2, project 1, state 5, unbind 4, verify 6 | decided by Rust |  |
| `RustAuthorizationTests.test_a_quarantined_commit_that_then_fails_is_kept_once` | approve 1, close 1, write 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_question_that_exits_does_not_block_the_next_one` | approve 1, write 1 | answered 1, bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_recommended_narrower_operation_leaves_the_choice_to_the_agent` | approve 1, read 1, settle 1 | bind 2, project 1, require_narrower 1, state 2, unbind 4, verify 2 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_a_recommended_review_still_permits_a_retry_within_budget` | approve 1, read 3 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_refusal_that_answers_after_the_commit_fails_leaves_nothing_to_review` | approve 1, suspend 1, write 1 | answered 1, bind 2, govern 1, project 1, require_review 1, state 3, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_refused_decision_record_denies_without_its_detail` | approve 1, read 4 | bind 2, project 1, state 1, unbind 4, verify 7 | decided by Rust |  |
| `RustAuthorizationTests.test_a_refused_denial_record_keeps_the_original_denial` | approve 2, close 1, read 2, write 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_refused_write_needs_no_review_even_without_an_ending` | approve 1, write 5 | answered 2, bind 2, project 1, require_review 3, state 4, unbind 4, verify 8 | decided by Rust |  |
| `RustAuthorizationTests.test_a_removed_version_can_never_be_redefined` | approve 1, read 1 | adapt 1, bind 2, define 3, project 1, state 6, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_required_narrower_operation_blocks_broader_access_without_a_provider_call` | approve 3 | bind 2, project 1, require_narrower 1, state 2, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_a_requirement_applies_to_writes_at_approval_invoke_and_commit` | approve 2, settle 1, write 2 | bind 2, project 1, require_narrower 1, state 2, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_a_requirement_that_settles_during_a_read_withholds_the_release` | approve 2, read 2, settle 1 | bind 2, project 1, require_narrower 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_restriction_change_refuses_any_clock_fault_and_records_it` | approve 1, lift 9, restrict 9, resume 9, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_restriction_ends_every_assignment_while_the_log_is_down` | approve 2, restrict 2 | bind 2, govern 1, project 1, state 2, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_restriction_made_while_a_grant_is_logged_still_applies` | none | none | not shared | Rust checks: `test_a_restriction_from_another_thread_waits_for_a_record_and_still_applies` |
| `RustAuthorizationTests.test_a_review_hold_charges_nothing` | approve 1, read 6, review 1 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 7 | decided by Rust |  |
| `RustAuthorizationTests.test_a_review_under_a_broken_clock_is_denied_and_can_be_repeated` | approve 1, read 2, review 2 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_a_review_under_a_faulty_clock_waits_and_reads_the_clock_once` | approve 1, read 2, review 10 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_a_second_suspension_changes_nothing` | approve 1, lift 2, read 1, resume 1, suspend 2 | bind 2, govern 1, project 1, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_shared_limit_admits_one_of_two_concurrent_reservations` | approve 4 | bind 2, pool 1, project 1, state 2, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_surrender_the_log_refuses_holds_and_is_recorded_later` | approve 1, surrender 2 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_suspension_outranks_an_adapter_withdrawn_after_resumption` | approve 1, lift 1, read 2, resume 1, suspend 1 | adapt 3, bind 2, define 1, govern 1, project 1, state 6, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_suspension_outranks_an_undecided_write_at_the_commit_check` | approve 1, lift 1, resume 1, suspend 1, write 2 | answered 2, bind 2, govern 1, project 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_suspension_still_outranks_a_requirement_at_release` | approve 1, lift 1, read 2, resume 1, settle 1, suspend 1 | bind 2, govern 1, project 1, require_narrower 2, state 4, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_taken_offer_cannot_step_around_a_mandatory_review` | approve 1, read 1 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 2 | refused until #131 | stops at `escalate` |
| `RustAuthorizationTests.test_a_withdrawn_or_overtaken_offer_restores_nothing` | none | bind 2, project 1, state 1, unbind 4, verify 1 | refused until #131 | stops at `escalate` |
| `RustAuthorizationTests.test_a_worker_call_about_its_own_assignment_records_any_clock_fault` | approve 1, status 10, surrender 9 | bind 2, project 1, state 1, unbind 4, verify 19 | decided by Rust |  |
| `RustAuthorizationTests.test_a_worker_cannot_flood_the_owner_queue` | none | bind 2, project 1, state 1, unbind 4, verify 1 | refused until #131 | stops at `escalate` |
| `RustAuthorizationTests.test_a_worker_cannot_pile_up_questions_to_a_hung_store` | approve 1, close 1, surrender 4, write 1 | answered 1, bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_a_write_already_staged_does_not_commit_past_an_undecided_one` | approve 1, write 2 | answered 2, bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_write_started_while_an_ending_waits_is_waited_for_or_quarantined` | none | none | not shared | Rust checks: `host/src/gate_tests.rs: a_write_started_while_an_ending_waits_is_waited_for_too`; `host/src/gate_tests.rs: a_commit_that_outlasts_the_ending_gives_no_receipt` |
| `RustAuthorizationTests.test_a_write_that_starts_during_an_ending_is_asked_about_at_once` | approve 2, restrict 1, write 2 | answered 2, bind 2, govern 1, project 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_a_write_the_store_refused_leaves_nothing_to_review` | approve 1, close 1, lift 1, resume 1, suspend 1, write 3 | answered 1, bind 2, govern 1, project 1, require_review 1, state 3, unbind 4, verify 6 | decided by Rust |  |
| `RustAuthorizationTests.test_a_write_whose_commit_check_is_unrecorded_leaves_no_commit_to_wait_for` | approve 1, close 1, write 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_adapter_approval_covers_its_configuration` | approve 2, read 15, write 2 | adapt 1, bind 2, define 1, project 1, state 4, unbind 4, verify 21 | decided by Rust |  |
| `RustAuthorizationTests.test_agent_identities_are_validated` | none | bind 2, project 1, state 1, unbind 4 | uncovered |  |
| `RustAuthorizationTests.test_an_agent_outlives_its_executions_but_only_an_execution_holds_authority` | approve 3, read 4 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_an_approval_the_log_refuses_grants_nothing_and_its_retry_grants_one` | approve 3 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_an_approval_whose_deadline_a_float_cannot_hold_is_refused` | approve 2 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_an_ended_write_never_shows_the_worker_the_stores_error` | approve 2, close 1, write 2 | bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_an_ending_applies_when_the_store_cannot_be_asked` | approve 1, close 2, write 1 | answered 1, bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_an_ending_asks_again_when_an_older_question_fails` | none | none | not shared | Rust checks: `host/src/gate_tests.rs: an_ending_asks_again_when_an_older_question_fails` |
| `RustAuthorizationTests.test_an_ending_is_acknowledged_only_once_the_store_has_decided_its_writes` | approve 12, close 22, lift 8, restrict 4, suspend 4, write 18 | answered 18, bind 2, govern 1, project 1, state 2, unbind 4, verify 30 | decided by Rust |  |
| `RustAuthorizationTests.test_an_ending_waits_for_a_commit_already_decided` | approve 4, close 1, restrict 1, surrender 1, suspend 1, write 8 | bind 2, govern 1, project 1, state 2, unbind 4, verify 12 | decided by Rust |  |
| `RustAuthorizationTests.test_an_ending_waits_only_for_its_own_commits` | approve 3, close 1, restrict 1, surrender 1, write 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_an_expiry_the_log_refuses_is_final_and_recorded_later` | approve 1, read 2 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_an_explanation_alone_never_makes_an_exception` | settle 1 | bind 2, project 1, require_narrower 1, state 2, unbind 4, verify 1 | refused until #131 | stops at `escalate` |
| `RustAuthorizationTests.test_an_interrupt_anywhere_in_an_approval_leaves_no_live_assignment_without_its_record` | none | none | not shared | Rust checks: `test_an_interrupt_reaches_the_caller_after_the_decision`; `host/src/tests.rs: an_interrupted_log_leaves_no_usable_approval_and_no_lost_ending` |
| `RustAuthorizationTests.test_an_interrupt_while_the_store_is_asked_still_keeps_the_failure` | none | none | not shared | Rust checks: `test_an_interrupted_commit_still_keeps_the_failure` |
| `RustAuthorizationTests.test_an_interrupted_log_cannot_stop_a_restriction_halfway` | approve 4, restrict 1, settle 2, suspend 1 | bind 6, govern 2, project 3, state 5, unbind 12 | decided by Rust |  |
| `RustAuthorizationTests.test_an_interrupted_log_still_owes_the_record` | approve 1, close 2 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_an_owner_decision_reads_the_clock_once_and_any_fault_changes_nothing` | approve 22, close 33 | bind 2, project 1, state 1, unbind 4, verify 11 | refused until #131 | stops at `escalate` |
| `RustAuthorizationTests.test_an_unapproved_adapter_makes_no_provider_call` | approve 1, read 3 | adapt 1, bind 2, define 1, project 1, state 3, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_an_undecided_write_blocks_the_next_one_until_the_store_answers` | approve 1, write 8 | answered 7, bind 2, project 1, state 1, unbind 4, verify 10 | decided by Rust |  |
| `RustAuthorizationTests.test_any_clock_fault_only_loses_the_discovery_timestamp` | discover 1 | adapt 1, bind 2, define 1, disclose 1, project 1, state 4, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_any_provider_failure_or_malformed_result_is_kept` | approve 4, read 8 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 8 | decided by Rust |  |
| `RustAuthorizationTests.test_approval_requires_owner_scope` | approve 4 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_bounded_request` | none | bind 2, project 1, state 1, unbind 4 | uncovered |  |
| `RustAuthorizationTests.test_cancel_only_one_assignment` | approve 3, close 3, read 4 | bind 2, project 1, state 1, unbind 4, verify 9 | decided by Rust |  |
| `RustAuthorizationTests.test_cancellation_before_commit_aborts_the_write` | approve 1, close 1, write 2 | bind 2, project 1, state 1, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_cancellation_during_read_withholds_result` | approve 1, close 1, read 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_capabilities_must_be_registered_and_well_formed` | approve 3, read 1 | adapt 1, bind 2, define 1, project 1, state 10, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_channel_identity_is_independent_of_handle` | approve 2, read 5 | bind 2, project 1, state 1, unbind 4, verify 5 | decided by Rust |  |
| `RustAuthorizationTests.test_clock_failure_denies_without_resampling` | approve 2, read 54 | bind 2, project 1, state 1, unbind 4, verify 99 | decided by Rust |  |
| `RustAuthorizationTests.test_closing_a_lapsed_assignment_records_its_expiry` | approve 1, close 1 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_completion_and_expiry_are_terminal` | approve 4, close 3, read 3 | bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_current_policy_decides_each_retry` | approve 1, read 5, review 1 | bind 2, project 1, require_review 4, state 5, unbind 4, verify 7 | decided by Rust |  |
| `RustAuthorizationTests.test_deadline_reached_during_read` | approve 1, read 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_definitions_are_immutable_and_a_removed_one_denies` | approve 1, read 2 | adapt 1, bind 2, define 2, project 1, state 5, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_digests_cover_name_version_and_fields` | none | bind 2, project 1, state 1, unbind 4 | uncovered |  |
| `RustAuthorizationTests.test_discovery_follows_the_live_registry_and_policy` | discover 3 | adapt 1, bind 2, define 3, disclose 2, project 1, state 7, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_discovery_grants_nothing_and_reads_nothing` | discover 1 | adapt 1, bind 2, define 1, disclose 1, project 1, state 4, unbind 4, verify 2 | refused until #131 | stops at `request` |
| `RustAuthorizationTests.test_discovery_keeps_its_policy_and_issues_nothing` | discover 4 | adapt 1, bind 2, define 1, disclose 1, project 1, state 4, unbind 4, verify 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_discovery_lists_only_what_policy_allows` | discover 4 | adapt 1, bind 2, define 1, disclose 1, project 1, state 4, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_discovery_policy_is_validated` | refuse 3 | bind 2, project 1, state 10, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_discovery_refuses_an_unverified_caller` | refuse 1 | adapt 1, bind 2, define 1, disclose 1, project 1, state 4, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_each_assignment_records_who_requested_it_apart_from_who_approved_it` | approve 4, read 2 | bind 2, project 1, state 1, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_eligibility_is_not_a_grant` | none | bind 2, project 1, state 1, unbind 4, verify 1 | refused until #131 | stops at `request` |
| `RustAuthorizationTests.test_every_outcome_short_of_a_grant_looks_the_same` | none | bind 2, project 1, state 1, unbind 4, verify 1 | refused until #131 | stops at `escalate` |
| `RustAuthorizationTests.test_expiry_before_commit_aborts_the_write` | approve 1, write 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_expiry_returns_reads_and_a_clock_step_back_cannot_reuse_them` | approve 3, read 3 | bind 2, pool 1, project 1, state 2, unbind 4, verify 5 | decided by Rust |  |
| `RustAuthorizationTests.test_frozen_permissions_admit_the_stale_read` | approve 3, close 3 | bind 2, project 1, state 1, unbind 4, verify 10 | decided by Rust |  |
| `RustAuthorizationTests.test_host_read_checks_both_boundaries_and_recovers` | approve 1, authorize 10, fail 1, read 1, refuse 4 | bind 2, fields 5, project 1, require_review 2, state 3, unbind 4, verify 5 | decided by Rust |  |
| `RustAuthorizationTests.test_host_read_refuses_clock_fault_and_pinned_or_write_grants` | approve 3, authorize 4 | adapt 1, bind 2, define 1, fields 1, project 1, state 3, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_invalid_clock_denies_restriction_without_change` | approve 2, lift 2, read 2, restrict 2 | bind 2, govern 1, project 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_invalid_clock_denies_surrender_without_change` | approve 1, read 1, surrender 2 | bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_invalid_clock_refuses_a_reservation` | approve 3, read 1 | bind 2, pool 1, project 1, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_lapsed_assignment_expires_instead_of_suspending` | approve 1, read 1, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_lifting_one_restriction_leaves_the_others_and_revives_nothing` | approve 3, close 1, lift 4, read 2, restrict 2 | bind 2, govern 1, project 1, state 2, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_malformed_or_unverified_requests_are_denied` | none | bind 2, project 1, state 1, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_malformed_request_still_records_denial_with_invalid_time` | approve 1, read 1 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_naming_a_requester_changes_the_record_not_the_decision` | none | bind 2, project 1, require_review 1, state 2, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_narrowing_policy_and_context_are_validated` | settle 2 | bind 2, project 1, state 5, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_new_approval_changes_scope_with_inventory_fixed` | approve 2, read 4 | bind 2, project 1, state 1, unbind 4, verify 6 | decided by Rust |  |
| `RustAuthorizationTests.test_no_write_starts_while_the_store_is_still_being_asked` | approve 4, write 12 | answered 4, bind 2, project 1, require_review 4, state 5, unbind 4, verify 19 | decided by Rust |  |
| `RustAuthorizationTests.test_nonfinite_clock_blocks_each_phase` | approve 1, read 6 | bind 2, project 1, state 1, unbind 4, verify 9 | decided by Rust |  |
| `RustAuthorizationTests.test_one_preapproval_issues_one_assignment` | none | bind 2, project 1, state 1, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_only_a_change_that_stands_is_owed_a_record` | restrict 3 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_only_a_steward_can_restrict` | approve 1, read 1, restrict 5 | bind 2, govern 1, project 1, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_only_an_owner_who_governs_a_case_sees_or_answers_it` | none | bind 2, project 1, state 1, unbind 4, verify 1 | refused until #131 | stops at `escalate` |
| `RustAuthorizationTests.test_only_host_selects_status_projection` | approve 1, read 2 | bind 2, project 2, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_only_one_request_gets_the_last_read` | approve 1, read 2 | bind 2, project 1, state 1, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_only_the_assigned_worker_can_surrender` | approve 1, read 1, refuse 4, surrender 5 | bind 2, project 1, state 1, unbind 4, verify 7 | decided by Rust |  |
| `RustAuthorizationTests.test_only_the_owner_resumes_once_every_restriction_clears` | approve 1, lift 1, read 3, resume 5, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_only_the_owner_reviews_an_actual_failure` | approve 1, read 1, review 5 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_outage_recovery_and_restart` | none | none | not shared | Rust checks: `test_an_outage_denies_and_a_restart_forgets_every_handle`; `host/src/gate_tests.rs: a_decision_cut_short_leaves_a_host_that_allows_nothing` |
| `RustAuthorizationTests.test_owner_and_worker_can_end_a_suspended_assignment` | approve 2, close 1, lift 1, resume 2, surrender 1, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_owner_pool_limits_only_that_owner` | approve 3, read 1 | bind 2, pool 1, project 1, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_owner_scoped_retries` | approve 5 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_pools_refuse_while_an_unbudgeted_assignment_is_live` | none | none | not shared | Rust checks: `test_a_policy_rust_refuses_changes_neither` |
| `RustAuthorizationTests.test_pools_reserve_at_approval_and_keep_spent_reads_after_the_end` | approve 6, close 1, read 8 | bind 2, pool 1, project 1, state 2, unbind 4, verify 14 | decided by Rust |  |
| `RustAuthorizationTests.test_preapproved_request_obeys_restrictions_and_budgets` | none | bind 2, project 1, state 1, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_preapproved_worker_requests_a_bounded_assignment` | none | bind 2, project 1, state 1, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_provider_itself_allows_both_buckets` | none | bind 2, project 1, state 1, unbind 4 | uncovered |  |
| `RustAuthorizationTests.test_read_and_write_approvals_do_not_cross` | approve 2, read 3, write 8 | bind 2, project 1, state 1, unbind 4, verify 9 | decided by Rust |  |
| `RustAuthorizationTests.test_read_budget_must_be_a_small_positive_integer` | approve 2 | bind 2, pool 2, project 1, state 5, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_read_budget_stops_at_its_limit_without_a_provider_call` | approve 2, read 5 | bind 2, project 1, state 1, unbind 4, verify 8 | decided by Rust |  |
| `RustAuthorizationTests.test_recipient_is_reverified` | approve 1, read 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_recovery_policy_is_validated` | none | bind 2, project 1, state 5, unbind 4 | uncovered |  |
| `RustAuthorizationTests.test_recovery_policy_names_known_resources` | none | bind 2, project 1, state 4, unbind 4 | uncovered |  |
| `RustAuthorizationTests.test_redacted_trace` | approve 1, close 1, read 3 | bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_request_survives_a_clock_fault_after_approval` | none | bind 2, project 1, state 1, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_restriction_ends_every_assignment_on_the_resource` | approve 4, read 4, restrict 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 5 | decided by Rust |  |
| `RustAuthorizationTests.test_restriction_survives_a_clock_that_steps_back` | approve 2, read 1, restrict 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_restriction_withholds_a_pending_release_and_blocks_new_work` | approve 4, read 4, restrict 2 | bind 2, govern 1, project 1, state 2, unbind 4, verify 7 | decided by Rust |  |
| `RustAuthorizationTests.test_resuming_after_the_deadline_expires_instead` | approve 1, lift 1, read 1, resume 1, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_resuming_past_the_deadline_expires_even_under_restriction` | approve 1, resume 1, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_resumption_never_releases_a_result_read_before_suspension` | approve 1, lift 1, read 2, resume 1, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_retry_deadline_and_denial_order` | approve 2, read 4 | bind 2, project 1, state 1, unbind 4, verify 5 | decided by Rust |  |
| `RustAuthorizationTests.test_review_cannot_revive_or_extend_an_assignment` | approve 2, close 1, read 4, review 2 | bind 2, project 1, require_review 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_revocation_during_suspension_is_final` | approve 1, lift 2, read 1, restrict 1, resume 1, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_same_level_escalation_revokes_a_suspended_assignment` | approve 2, read 2, restrict 1, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_scope_and_filter` | approve 1, read 7 | bind 2, project 1, state 1, unbind 4, verify 7 | decided by Rust |  |
| `RustAuthorizationTests.test_shared_read_contract` | approve 2, close 1, read 3 | bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_simultaneous_retries_issue_one_handle` | approve 8 | bind 2, project 1, state 1, unbind 4 | decided by Rust |  |
| `RustAuthorizationTests.test_status_after_cancelled_read_reports_the_end` | approve 2, close 1, read 1, status 1 | bind 2, project 1, state 1, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_status_reveals_nothing_to_other_callers` | approve 3, close 1, refuse 1, status 4 | bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_steward_policy_names_real_actors_and_resources` | none | bind 2, project 1, state 7, unbind 4 | uncovered |  |
| `RustAuthorizationTests.test_surrender_and_owner_close_end_in_one_state` | approve 1, close 2, read 1, surrender 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_surrender_at_the_deadline_records_expiry` | approve 1, close 1, surrender 2 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_surrender_during_read_withholds_result` | approve 2, read 2, surrender 1 | bind 2, project 1, state 1, unbind 4, verify 5 | decided by Rust |  |
| `RustAuthorizationTests.test_suspended_assignment_under_an_invalid_clock_reports_invalid_time` | approve 1, read 1, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 1 | decided by Rust |  |
| `RustAuthorizationTests.test_suspension_before_commit_aborts_the_write_even_once_resumed` | approve 1, lift 1, resume 1, suspend 1, write 2 | bind 2, govern 1, project 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_suspension_keeps_the_remaining_budget` | approve 2, lift 1, read 3, resume 1, suspend 1 | bind 2, govern 1, pool 1, project 1, state 3, unbind 4, verify 5 | decided by Rust |  |
| `RustAuthorizationTests.test_suspension_withholds_a_pending_release_and_blocks_reads` | approve 2, read 2, status 1, suspend 1 | bind 2, govern 1, project 1, state 2, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_unpaired_surrogates_are_malformed_before_authorization` | approve 1, read 6 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_unpinned_projection_follows_approval_across_rewiring` | approve 4, read 7 | bind 2, project 3, state 3, unbind 4, verify 14 | decided by Rust |  |
| `RustAuthorizationTests.test_unreadable_clock_refuses_restriction_without_fencing` | approve 1, lift 2, read 1, restrict 2 | bind 2, govern 1, project 1, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_unverifiable_status_never_claims_the_assignment_ended` | approve 1, refuse 2, status 2 | bind 2, project 1, state 1, unbind 4, verify 3 | decided by Rust |  |
| `RustAuthorizationTests.test_withdrawal_waits_for_a_request_in_progress` | none | bind 2, project 1, state 1, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_withdrawing_an_adapter_withholds_a_pending_result` | approve 1, read 2 | adapt 3, bind 2, define 1, project 1, state 5, unbind 4, verify 4 | decided by Rust |  |
| `RustAuthorizationTests.test_withheld_release_still_spends_the_read` | approve 3, close 1, read 1 | bind 2, pool 1, project 1, state 2, unbind 4, verify 2 | decided by Rust |  |
| `RustAuthorizationTests.test_worker_learns_its_assignment_ended_without_the_reason` | approve 3, close 1, status 6 | bind 2, project 1, state 1, unbind 4, verify 6 | decided by Rust |  |
| `RustAuthorizationTests.test_worker_request_keys_never_reach_the_owner_keys` | none | bind 2, project 1, state 1, unbind 4 | refused until #131 | stops at `preapproved =` (AttributeError, not the refusal) |
| `RustAuthorizationTests.test_worker_surrender_ends_only_its_assignment` | approve 3, close 2, read 5, surrender 2 | bind 2, project 1, state 1, unbind 4, verify 10 | decided by Rust |  |
| `RustAuthorizationTests.test_write_commits_once_after_two_checks` | approve 1, fail 1, write 1 | bind 2, project 1, state 1, unbind 4, verify 2 | decided by Rust |  |
| `RustBrokenSDKTests.test_cancelled_read_withholds_canary_from_broken_sdk` | approve 2, close 1, read 2 | bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustBrokenSDKTests.test_client_cannot_bypass_invocation` | approve 2, close 1, read 5 | bind 2, project 1, state 1, unbind 4, verify 5 | decided by Rust |  |
| `RustBrokenSDKTests.test_client_has_no_direct_provider_route` | approve 2, read 2 | bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustBrokenSDKTests.test_control_trusting_cached_allow_discloses_canary` | none | none | not shared | Rust checks: `src/tests.rs: cancellation_between_checks_withholds_release` |
| `RustBrokenSDKTests.test_outage_after_admission_and_stale_retry` | none | none | not shared | Rust checks: `test_a_release_without_its_record_is_withheld_from_the_broken_sdk`; `test_verifier_unavailable_at_release_withholds_result` |
| `RustBrokenSDKTests.test_unbound_client_cannot_receive_in_flight_data` | approve 2, read 2 | bind 2, project 1, state 1, unbind 4, verify 4 | decided by Rust |  |
| `RustBrokenSDKTests.test_verifier_unavailable_at_release_withholds_result` | approve 2, read 2 | bind 2, project 1, state 1, unbind 4, verify 3 | decided by Rust |  |
