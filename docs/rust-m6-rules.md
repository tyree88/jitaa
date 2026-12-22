# Rust M6 · Rules and guard removal

[Issue #130](https://github.com/tyree88/ephemeral-agents/issues/130). **Partial: the Rust unit tests have judged every guard of the evaluator and the host. The binding suite has not judged the rest yet, and the rule inventory is not written.**

Each guard was removed or weakened alone in a disposable copy by [the runner](../rust/guards.py), at `f60526e` plus this branch. The evaluator's tests and the host's tests ran on each change. 177 of 248 changes failed a Rust unit test. The other 71, and the 25 guards of the binding, wait for the binding suite.

| Guard removed | Where | First check that failed |
| --- | --- | --- |
| evaluator: unknown assignment allowed | `src/lib.rs:102` | evaluator: tests.rs identity_precedes_expiry_and_recipient_is_checked_first_on_release |
| evaluator: release to another recipient | `src/lib.rs:104` | evaluator: tests.rs identity_precedes_expiry_and_recipient_is_checked_first_on_release |
| evaluator: another worker uses the handle | `src/lib.rs:107` | evaluator: tests.rs identity_precedes_expiry_and_recipient_is_checked_first_on_release |
| evaluator: recipient other than the worker | `src/lib.rs:110` | evaluator: tests.rs malformed_approved_facts_cannot_grant_access_even_on_an_exact_match |
| evaluator: malformed worker alias | `src/lib.rs:110` | evaluator: tests.rs malformed_approved_facts_cannot_grant_access_even_on_an_exact_match |
| evaluator: malformed resource alias | `src/lib.rs:110` | evaluator: tests.rs malformed_approved_facts_cannot_grant_access_even_on_an_exact_match |
| evaluator: cancelled still decides | `src/lib.rs:116` | evaluator: tests.rs cancellation_between_checks_withholds_release (+1) |
| evaluator: completed still decides | `src/lib.rs:117` | evaluator: tests.rs terminal_states_survive_later_deadlines |
| evaluator: expired still decides | `src/lib.rs:118` | evaluator: tests.rs exact_deadline_expires_once_before_scope_check (+1) |
| evaluator: revoked still decides | `src/lib.rs:119` | evaluator: tests.rs terminal_states_survive_later_deadlines |
| evaluator: surrendered still decides | `src/lib.rs:120` | evaluator: tests.rs surrender_denies_both_phases_before_the_deadline (+1) |
| evaluator: non-finite reading | `src/lib.rs:123` | evaluator: tests.rs nonfinite_time_cannot_authorize_or_change_state |
| evaluator: non-finite deadline | `src/lib.rs:123` | evaluator: tests.rs nonfinite_time_cannot_authorize_or_change_state |
| evaluator: no expiry | `src/lib.rs:126` | evaluator: tests.rs exact_deadline_expires_once_before_scope_check (+1) |
| evaluator: exact deadline still live | `src/lib.rs:126` | evaluator: tests.rs exact_deadline_expires_once_before_scope_check (+1) |
| evaluator: expiry not final | `src/lib.rs:129` | evaluator: tests.rs exact_deadline_expires_once_before_scope_check (+1) |
| evaluator: suspended still decides | `src/lib.rs:132` | evaluator: tests.rs suspension_denies_until_the_deadline_then_expires |
| evaluator: any operation | `src/lib.rs:135` | evaluator: tests.rs only_the_approved_read_can_pass |
| evaluator: any resource | `src/lib.rs:135` | evaluator: tests.rs exact_deadline_expires_once_before_scope_check (+1) |
| alias: 65 characters | `src/lib.rs:94` | evaluator: tests.rs malformed_approved_facts_cannot_grant_access_even_on_an_exact_match |
| alias: any first character | `src/lib.rs:94` | evaluator: tests.rs malformed_approved_facts_cannot_grant_access_even_on_an_exact_match |
| alias: any later character | `src/lib.rs:96` | evaluator: tests.rs malformed_approved_facts_cannot_grant_access_even_on_an_exact_match |
| alias: upper case | `src/lib.rs:93` | evaluator: tests.rs malformed_approved_facts_cannot_grant_access_even_on_an_exact_match |
| discover: any worker's policy | `host/src/lib.rs:300` | not judged yet |
| discover: any resource's policy | `host/src/lib.rs:300` | not judged yet |
| discover: lists an unregistered definition | `host/src/lib.rs:301` | not judged yet |
| discover: empty answer names the resource | `host/src/lib.rs:311` | not judged yet |
| discover: listed without its record | `host/src/lib.rs:315` | not judged yet |
| project: a later choice changes earlier approvals | `host/src/lib.rs:277` | not judged yet |
| pool: negative size | `host/src/lib.rs:362` | host: tests.rs a_pool_holds_the_whole_limit_and_gets_back_only_unspent_reads |
| pool: set beside an unbudgeted open assignment | `host/src/lib.rs:362` | host: tests.rs a_pool_holds_the_whole_limit_and_gets_back_only_unspent_reads |
| settle: no owner | `host/src/lib.rs:375` | not judged yet |
| settle: unknown resource | `host/src/lib.rs:375` | not judged yet |
| settle: claims its record | `host/src/lib.rs:383` | not judged yet |
| define: malformed reference | `host/src/lib.rs:395` | host: tests.rs a_version_never_changes_meaning_and_a_removed_one_is_refused |
| define: no fields | `host/src/lib.rs:395` | not judged yet |
| define: a version changes meaning | `host/src/lib.rs:399` | host: tests.rs a_version_never_changes_meaning_and_a_removed_one_is_refused |
| approve: malformed request | `host/src/lib.rs:419` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| approve: malformed requester | `host/src/lib.rs:419` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| approve: recipient other than the worker | `host/src/lib.rs:429` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| approve: restricted resource | `host/src/lib.rs:432` | host: tests.rs a_restriction_stops_its_resource_until_every_level_is_lifted |
| approve: narrower operation required | `host/src/lib.rs:432` | host: tests.rs a_settled_commission_uses_the_narrower_operation |
| approve: preapproved around a review | `host/src/lib.rs:436` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it |
| approve: key reused with another request | `host/src/lib.rs:449` | host: tests.rs a_retry_reads_no_clock_and_a_changed_input_conflicts |
| approve: key reused by another requester | `host/src/lib.rs:449` | host: tests.rs a_retry_reads_no_clock_and_a_changed_input_conflicts |
| approve: a retry issues another assignment | `host/src/lib.rs:452` | host: tests.rs a_retry_reads_no_clock_and_a_changed_input_conflicts (+1) |
| approve: removed capability | `host/src/lib.rs:457` | host: tests.rs a_version_never_changes_meaning_and_a_removed_one_is_refused |
| approve: unreadable clock | `host/src/lib.rs:460` | host: tests.rs an_unusable_time_leaves_no_approval |
| approve: non-finite deadline | `host/src/lib.rs:463` | host: tests.rs an_unusable_time_leaves_no_approval |
| approve: deadline not after now | `host/src/lib.rs:463` | host: tests.rs an_unusable_time_leaves_no_approval |
| approve: pools ignored | `host/src/lib.rs:466` | host: tests.rs a_clock_that_steps_back_cannot_free_pool_reads_twice (+2) |
| approve: handle fits an alias | `host/src/lib.rs:469` | host: tests.rs a_handle_can_never_pass_as_an_alias |
| approve: kept without its record | `host/src/lib.rs:485` | host: tests.rs an_ending_holds_while_the_log_fails_and_is_recorded_once_before_anything_later (+1) |
| approve: not recorded | `host/src/lib.rs:485` | host: tests.rs a_record_carries_aliases_and_no_secret (+4) |
| request: malformed alias | `host/src/lib.rs:1058` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| request: unknown operation | `host/src/lib.rs:1058` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| request: duration of 0 | `host/src/lib.rs:1060` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| request: duration of 301 | `host/src/lib.rs:1060` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| request: read limit of 0 | `host/src/lib.rs:1063` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| request: read limit of 1001 | `host/src/lib.rs:1063` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| request: malformed capability | `host/src/lib.rs:1063` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| capability: malformed name | `host/src/lib.rs:1070` | host: tests.rs a_version_never_changes_meaning_and_a_removed_one_is_refused |
| capability: version of any length | `host/src/lib.rs:1071` | host: tests.rs a_version_never_changes_meaning_and_a_removed_one_is_refused |
| capability: version not digits | `host/src/lib.rs:1071` | host: tests.rs a_version_never_changes_meaning_and_a_removed_one_is_refused |
| capability: version with a leading zero | `host/src/lib.rs:1072` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval (+1) |
| use: release keeps its invoke | `host/src/lib.rs:515` | not judged yet |
| use: decided without a clock | `host/src/lib.rs:521` | host: tests.rs a_record_carries_aliases_and_no_secret |
| use record: copies an unknown resource name | `host/src/lib.rs:525` | host: tests.rs a_record_carries_aliases_and_no_secret |
| use record: leaves out the adapter | `host/src/lib.rs:526` | host: tests.rs a_record_carries_aliases_and_no_secret |
| use: expiry not owed | `host/src/lib.rs:536` | host: tests.rs an_ending_holds_while_the_log_fails_and_is_recorded_once_before_anything_later |
| use: allowed without its record | `host/src/lib.rs:541` | host: tests.rs nothing_is_granted_without_its_record |
| use: unrecorded invoke kept | `host/src/lib.rs:540` | host: tests.rs nothing_is_granted_without_its_record |
| use: unrecorded commit check kept | `host/src/lib.rs:540` | not judged yet |
| use: another operation | `host/src/lib.rs:564` | host: tests.rs an_approval_allows_only_its_own_operation |
| use: expiry not kept | `host/src/lib.rs:581` | host: tests.rs an_ending_holds_while_the_log_fails_and_is_recorded_once_before_anything_later (+1) |
| use: launch and bind are charged | `host/src/lib.rs:585` | not judged yet |
| use: suspension since the invoke ignored | `host/src/lib.rs:589` | host: tests.rs resuming_does_not_release_a_read_that_was_suspended |
| use: removed capability still reads | `host/src/lib.rs:593` | host: tests.rs a_pinned_read_needs_its_version_and_an_adapter_approved_for_it |
| use: any adapter | `host/src/lib.rs:600` | host: tests.rs a_pinned_read_needs_its_version_and_an_adapter_approved_for_it |
| use: adapter approved for another definition | `host/src/lib.rs:598` | host: tests.rs a_pinned_read_needs_its_version_and_an_adapter_approved_for_it |
| use: narrower operation ignored | `host/src/lib.rs:603` | host: tests.rs a_settled_commission_uses_the_narrower_operation |
| use: unknown write outcome ignored | `host/src/lib.rs:606` | host: gate_tests.rs an_unknown_outcome_blocks_the_next_use_of_that_assignment_only |
| commit check: failure after it not kept | `host/src/lib.rs:613` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt |
| commit check: ending does not wait | `host/src/lib.rs:615` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt (+5) |
| commit check: a read counts as a write | `host/src/lib.rs:611` | host: gate_tests.rs a_read_releases_only_the_approved_fields_and_only_while_it_is_live |
| use: review ignored | `host/src/lib.rs:619` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it |
| use: budget ignored | `host/src/lib.rs:623` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it (+1) |
| use: budget off by one | `host/src/lib.rs:623` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it (+1) |
| use: read not charged | `host/src/lib.rs:628` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it (+3) |
| use: invoke not kept for its release | `host/src/lib.rs:630` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt (+9) |
| narrower: required without the policy | `host/src/lib.rs:994` | not judged yet |
| narrower: required without a settled commission | `host/src/lib.rs:994` | host: tests.rs a_settled_commission_uses_the_narrower_operation |
| narrower: any owner's commission | `host/src/lib.rs:994` | host: tests.rs a_settled_commission_uses_the_narrower_operation |
| restricted: never | `host/src/lib.rs:998` | host: tests.rs a_restriction_stops_its_resource_until_every_level_is_lifted (+1) |
| fail: fenced write forgotten | `host/src/lib.rs:639` | host: gate_tests.rs an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write (+1) |
| fail: kept without an invoke | `host/src/lib.rs:644` | host: gate_tests.rs an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write (+1) |
| fail: kept for another assignment | `host/src/lib.rs:647` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it |
| fail: not kept for review | `host/src/lib.rs:653` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it (+1) |
| fail: not recorded | `host/src/lib.rs:660` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt (+1) |
| review: by anyone | `host/src/lib.rs:670` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it |
| review: of nothing | `host/src/lib.rs:670` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it |
| review: after the end | `host/src/lib.rs:672` | not judged yet |
| review: after the deadline | `host/src/lib.rs:673` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it |
| review: under a broken clock | `host/src/lib.rs:672` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it |
| review: without its record | `host/src/lib.rs:679` | host: tests.rs nothing_is_granted_without_its_record |
| review: denial not recorded | `host/src/lib.rs:676` | not judged yet |
| close: by anyone | `host/src/lib.rs:698` | host: tests.rs only_open_assignments_move_and_time_wins |
| close: under a broken clock | `host/src/lib.rs:701` | host: tests.rs only_open_assignments_move_and_time_wins |
| close: past the deadline cancels | `host/src/lib.rs:703` | host: tests.rs an_ending_holds_while_the_log_fails_and_is_recorded_once_before_anything_later (+1) |
| close: an ended assignment ends again | `host/src/lib.rs:700` | host: gate_tests.rs an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write (+3) |
| close: not recorded | `host/src/lib.rs:708` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt (+3) |
| ending: acknowledged while a write may land | `host/src/lib.rs:924` | host: gate_tests.rs an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write |
| ending: acknowledged while its record is owed | `host/src/lib.rs:929` | host: tests.rs a_restriction_ends_every_assignment_while_the_log_fails (+1) |
| own: a peer surrenders or asks | `host/src/lib.rs:749` | host: tests.rs a_record_carries_aliases_and_no_secret (+1) |
| own: answered without a clock | `host/src/lib.rs:752` | host: tests.rs only_open_assignments_move_and_time_wins |
| own: an ended assignment ends again | `host/src/lib.rs:753` | host: tests.rs only_open_assignments_move_and_time_wins |
| own: non-finite reading | `host/src/lib.rs:754` | host: tests.rs only_open_assignments_move_and_time_wins |
| own: no expiry | `host/src/lib.rs:756` | host: tests.rs an_ending_holds_while_the_log_fails_and_is_recorded_once_before_anything_later |
| own: ending not owed | `host/src/lib.rs:773` | host: tests.rs an_ending_holds_while_the_log_fails_and_is_recorded_once_before_anything_later |
| own: active status without its record | `host/src/lib.rs:776` | host: tests.rs nothing_is_granted_without_its_record |
| resume: by anyone | `host/src/lib.rs:791` | not judged yet |
| resume: of an assignment that is not suspended | `host/src/lib.rs:791` | host: tests.rs only_open_assignments_move_and_time_wins |
| resume: denial not recorded | `host/src/lib.rs:792` | not judged yet |
| resume: under a broken clock | `host/src/lib.rs:796` | not judged yet |
| resume: past the deadline | `host/src/lib.rs:800` | not judged yet |
| resume: under a restriction | `host/src/lib.rs:802` | host: tests.rs a_restriction_stops_its_resource_until_every_level_is_lifted |
| resume: without its record | `host/src/lib.rs:809` | host: tests.rs nothing_is_granted_without_its_record |
| resume: expiry not owed | `host/src/lib.rs:816` | not judged yet |
| resume: refusal not recorded | `host/src/lib.rs:819` | not judged yet |
| resume record: handle as its request ID | `host/src/lib.rs:807` | not judged yet |
| resume record: handle as the expiry's request ID | `host/src/lib.rs:815` | not judged yet |
| steward: anyone restricts or lifts | `host/src/lib.rs:891` | host: tests.rs a_record_carries_aliases_and_no_secret (+1) |
| steward: any level | `host/src/lib.rs:940` | not judged yet |
| steward: under a broken clock | `host/src/lib.rs:895` | host: tests.rs a_restriction_stops_its_resource_until_every_level_is_lifted |
| steward: refusal not recorded | `host/src/lib.rs:892` | host: tests.rs a_record_carries_aliases_and_no_secret |
| steward: clock refusal not recorded | `host/src/lib.rs:896` | not judged yet |
| denial record: copies an unknown resource name | `host/src/lib.rs:911` | host: tests.rs a_record_carries_aliases_and_no_secret |
| denial record: not written | `host/src/lib.rs:910` | host: tests.rs a_record_carries_aliases_and_no_secret |
| restrict: restriction not kept | `host/src/lib.rs:839` | host: tests.rs a_restriction_stops_its_resource_until_every_level_is_lifted (+1) |
| restrict: not recorded | `host/src/lib.rs:840` | host: tests.rs a_restriction_ends_every_assignment_while_the_log_fails |
| record: copies an unknown resource name | `host/src/lib.rs:953` | host: tests.rs a_record_carries_aliases_and_no_secret |
| restrict: ends an ended assignment again | `host/src/lib.rs:846` | host: tests.rs a_restriction_ends_every_assignment_while_the_log_fails (+2) |
| suspend: suspends a suspended assignment again | `host/src/lib.rs:847` | host: tests.rs a_restriction_ends_every_assignment_while_the_log_fails (+1) |
| restrict: stops every resource | `host/src/lib.rs:849` | host: tests.rs narrowing_moves_only_what_it_may |
| restrict: a lapsed assignment does not expire | `host/src/lib.rs:850` | host: tests.rs narrowing_moves_only_what_it_may |
| suspend: not counted | `host/src/lib.rs:856` | host: tests.rs resuming_does_not_release_a_read_that_was_suspended |
| restrict: endings not recorded | `host/src/lib.rs:859` | host: tests.rs a_restriction_ends_every_assignment_while_the_log_fails (+1) |
| restrict record: handle as the ending's request ID | `host/src/lib.rs:858` | not judged yet |
| restrict: acknowledged while a write may land | `host/src/lib.rs:862` | not judged yet |
| lift: without its record | `host/src/lib.rs:876` | host: tests.rs nothing_is_granted_without_its_record |
| lift: every level at once | `host/src/lib.rs:878` | host: tests.rs a_restriction_stops_its_resource_until_every_level_is_lifted |
| record first: never refused | `host/src/lib.rs:919` | host: tests.rs an_ending_holds_while_the_log_fails_and_is_recorded_once_before_anything_later (+1) |
| pool: request without a limit joins | `host/src/lib.rs:963` | host: tests.rs a_pool_holds_the_whole_limit_and_gets_back_only_unspent_reads |
| pool: due expiry not kept | `host/src/lib.rs:969` | host: tests.rs a_clock_that_steps_back_cannot_free_pool_reads_twice |
| pool: due expiry not recorded | `host/src/lib.rs:972` | not judged yet |
| pool record: handle as the expiry's request ID | `host/src/lib.rs:971` | not judged yet |
| pool: live assignment holds only what it spent | `host/src/lib.rs:975` | host: tests.rs a_clock_that_steps_back_cannot_free_pool_reads_twice (+2) |
| pool: ended assignment holds its whole limit | `host/src/lib.rs:975` | host: tests.rs a_clock_that_steps_back_cannot_free_pool_reads_twice (+1) |
| pool: owner pool counts every owner | `host/src/lib.rs:981` | host: tests.rs a_pool_holds_the_whole_limit_and_gets_back_only_unspent_reads |
| pool: organization pool ignored | `host/src/lib.rs:986` | host: tests.rs a_clock_that_steps_back_cannot_free_pool_reads_twice (+2) |
| pool: owner pool ignored | `host/src/lib.rs:986` | host: tests.rs a_pool_holds_the_whole_limit_and_gets_back_only_unspent_reads |
| pool: one read over | `host/src/lib.rs:985` | host: tests.rs a_pool_holds_the_whole_limit_and_gets_back_only_unspent_reads (+1) |
| record: empty generated request ID | `host/src/lib.rs:1010` | not judged yet |
| record: untimed record gets a time | `host/src/lib.rs:1025` | host: tests.rs a_record_carries_aliases_and_no_secret |
| record: non-finite time | `host/src/lib.rs:1025` | not judged yet |
| record: empty principal | `host/src/lib.rs:1028` | not judged yet |
| record: leaves out the definition | `host/src/lib.rs:1035` | host: tests.rs a_record_carries_aliases_and_no_secret |
| record: leaves out the requester | `host/src/lib.rs:1037` | host: tests.rs a_record_carries_aliases_and_no_secret |
| record: names the handle | `host/src/lib.rs:1027` | host: tests.rs a_record_carries_aliases_and_no_secret |
| audit: record written before older ones | `host/src/audit.rs:71` | host: tests.rs an_ending_holds_while_the_log_fails_and_is_recorded_once_before_anything_later |
| audit: refused owed record dropped | `host/src/audit.rs:57` | host: tests.rs a_restriction_ends_every_assignment_while_the_log_fails (+1) |
| audit: owed record written again | `host/src/audit.rs:60` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt (+6) |
| writes: another assignment's write counts | `host/src/writes.rs:42` | not judged yet |
| writes: unknown outcome without a fence | `host/src/writes.rs:42` | not judged yet |
| writes: commit in progress blocks the next use | `host/src/writes.rs:55` | not judged yet |
| writes: late write does not block the next use | `host/src/writes.rs:59` | host: gate_tests.rs an_unknown_outcome_blocks_the_next_use_of_that_assignment_only |
| writes: failing commit does not block the next use | `host/src/writes.rs:59` | not judged yet |
| writes: store not asked again at the next use | `host/src/writes.rs:56` | host: gate_tests.rs an_unknown_outcome_blocks_the_next_use_of_that_assignment_only |
| writes: questions pile up | `host/src/writes.rs:71` | not judged yet |
| writes: a question that cannot start stays open | `host/src/writes.rs:72` | not judged yet |
| drain: asks more than once per ending | `host/src/writes.rs:79` | not judged yet |
| drain: commit not marked as ended | `host/src/writes.rs:82` | not judged yet |
| drain: asks over an open question | `host/src/writes.rs:86` | host: gate_tests.rs an_ending_asks_again_when_an_older_question_fails |
| drain: does not wait for a commit | `host/src/writes.rs:92` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt (+2) |
| drain: does not wait for an unknown outcome | `host/src/writes.rs:92` | host: gate_tests.rs an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write |
| abandon: other assignments' writes | `host/src/writes.rs:99` | not judged yet |
| abandon: write not kept as a failure | `host/src/writes.rs:105` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt |
| answer: unknown taken as refused | `host/src/writes.rs:121` | host: gate_tests.rs an_ending_asks_again_when_an_older_question_fails (+2) |
| answer: after the write reported | `host/src/writes.rs:124` | not judged yet |
| answer: committed taken as refused | `host/src/writes.rs:129` | not judged yet |
| answer: refused write still kept for review | `host/src/writes.rs:134` | not judged yet |
| answer: refusal not recorded | `host/src/writes.rs:136` | host: gate_tests.rs an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write |
| commit: receipt after the end | `host/src/writes.rs:151` | not judged yet |
| commit: receipt when no longer waited for | `host/src/writes.rs:151` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt |
| commit: quarantined write not kept for review | `host/src/writes.rs:157` | not judged yet |
| commit: quarantine not recorded | `host/src/writes.rs:158` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt |
| failed commit: one an ending gave up on is not denied | `host/src/writes.rs:179` | not judged yet |
| failed commit: one an ending asked about is not denied | `host/src/writes.rs:179` | not judged yet |
| failed commit: ended assignment is not denied | `host/src/writes.rs:179` | not judged yet |
| failed commit: not kept for review | `host/src/writes.rs:177` | host: gate_tests.rs an_unknown_outcome_blocks_the_next_use_of_that_assignment_only |
| refuse: refused release keeps its invoke | `host/src/writes.rs:192` | not judged yet |
| refuse record: copies an unknown resource name | `host/src/writes.rs:203` | not judged yet |
| refuse: not recorded | `host/src/writes.rs:204` | host: gate_tests.rs a_write_whose_assignment_ends_before_the_commit_check_is_aborted (+1) |
| receivable: any state | `host/src/writes.rs:241` | not judged yet |
| receivable: past the deadline | `host/src/writes.rs:242` | not judged yet |
| receivable: without a clock | `host/src/writes.rs:242` | not judged yet |
| workers: alias used again after its worker left | `host/src/workers.rs:48` | host: gate_tests.rs a_channel_proves_one_live_instance_or_nobody |
| workers: alias rebound over a live worker | `host/src/workers.rs:48` | host: gate_tests.rs a_channel_proves_one_live_instance_or_nobody |
| workers: unbound worker still proves | `host/src/workers.rs:57` | host: gate_tests.rs a_channel_proves_one_live_instance_or_nobody (+1) |
| workers: replaced instance still proves | `host/src/workers.rs:74` | host: gate_tests.rs a_channel_proves_one_live_instance_or_nobody |
| workers: any live worker proves any channel | `host/src/workers.rs:74` | host: gate_tests.rs a_channel_proves_one_live_instance_or_nobody |
| workers: two proofs name the first | `host/src/workers.rs:75` | host: gate_tests.rs a_channel_proves_one_live_instance_or_nobody |
| workers: unbound while asked still proves | `host/src/workers.rs:84` | not judged yet |
| gate: log or clock calls the host back | `host/src/gate.rs:62` | host: hang: gate_tests.rs a_clock_or_log_that_calls_the_host_back_is_refused |
| gate: decides after a decision was cut short | `host/src/gate.rs:65` | host: gate_tests.rs a_decision_cut_short_leaves_a_host_that_allows_nothing |
| gate close: does not wait for a commit | `host/src/gate.rs:113` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt (+3) |
| gate close: another owner's close waits | `host/src/gate.rs:114` | not judged yet |
| gate surrender: does not wait for a commit | `host/src/gate.rs:131` | not judged yet |
| gate surrender: a peer's surrender waits | `host/src/gate.rs:132` | not judged yet |
| gate narrow: does not wait for a commit | `host/src/gate.rs:148` | host: gate_tests.rs a_write_started_while_an_ending_waits_is_waited_for_too |
| gate narrow: anyone's restriction waits | `host/src/gate.rs:149` | not judged yet |
| gate: receipt when the host cannot decide | `host/src/gate.rs:162` | not judged yet |
| gate: store error shown when the host cannot decide | `host/src/gate.rs:168` | not judged yet |
| gate: failed commit does not ask its store | `host/src/gate.rs:174` | not judged yet |
| gate: verifier outage decided as no proof | `host/src/gate.rs:214` | host: gate_tests.rs unbinding_the_worker_during_the_read_gives_one_read_and_no_result |
| gate read: a write assignment reads | `host/src/gate.rs:248` | not judged yet |
| gate read: provider failure not kept | `host/src/gate.rs:264` | host: gate_tests.rs every_provider_failure_is_kept_for_review |
| gate read: no fields approved | `host/src/gate.rs:266` | not judged yet |
| gate read: result lacks a field | `host/src/gate.rs:266` | host: gate_tests.rs every_provider_failure_is_kept_for_review |
| gate read: no check before release | `host/src/gate.rs:270` | host: gate_tests.rs a_read_releases_only_the_approved_fields_and_only_while_it_is_live (+1) |
| gate read: every field leaves | `host/src/gate.rs:272` | host: gate_tests.rs a_read_releases_only_the_approved_fields_and_only_while_it_is_live |
| gate write: malformed value | `host/src/gate.rs:291` | not judged yet |
| gate write: no check before prepare | `host/src/gate.rs:300` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt (+5) |
| gate write: failed prepare not kept | `host/src/gate.rs:301` | not judged yet |
| gate write: store never asked | `host/src/gate.rs:306` | host: gate_tests.rs an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write (+1) |
| gate write: commits after a denied check | `host/src/gate.rs:307` | host: gate_tests.rs a_write_whose_assignment_ends_before_the_commit_check_is_aborted |
| gate write: denied write stays fenced | `host/src/gate.rs:308` | not judged yet |
| gate write: denied write not aborted | `host/src/gate.rs:309` | host: gate_tests.rs a_write_whose_assignment_ends_before_the_commit_check_is_aborted |
| gate write: failed abort not recorded | `host/src/gate.rs:311` | host: gate_tests.rs a_write_whose_assignment_ends_before_the_commit_check_is_aborted |
| gate write: store error reaches an ended worker | `host/src/gate.rs:317` | host: gate_tests.rs an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write |
| gate write: receipt for any commit | `host/src/gate.rs:323` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt |
| gate wait: never gives up | `host/src/gate.rs:344` | host: hang: gate_tests.rs an_ending_is_unconfirmed_until_the_store_says_what_became_of_the_write |
| gate drain: abandoned write not kept | `host/src/gate.rs:366` | host: gate_tests.rs a_commit_that_outlasts_the_ending_gives_no_receipt |
| approve: no permission | `host/src/lib.rs:429` | host: tests.rs a_malformed_or_unauthorized_request_leaves_no_approval |
| order: narrower operation before the adapter | `host/src/lib.rs:592` | not judged yet |
| order: budget before the review | `host/src/lib.rs:619` | host: tests.rs a_kept_failure_blocks_the_next_read_until_its_owner_reviews_it |
| use: a review hold charges a read | `host/src/lib.rs:619` | not judged yet |
| order: unknown outcome before the narrower operation | `host/src/lib.rs:603` | not judged yet |
