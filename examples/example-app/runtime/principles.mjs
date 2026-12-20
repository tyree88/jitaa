import { execFile } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const app = fileURLToPath(new URL('..', import.meta.url))
const root = fileURLToPath(new URL('../../..', import.meta.url))

const py = (...ids) => ({ label: ids.join(' '), cwd: root, env: { PYTHONPATH: 'tests' }, argv: ['python3', '-B', '-m', 'unittest', '-v', ...ids] })
const relay = (...ids) => ({ label: ids.join(' '), cwd: app, env: { PYTHONPATH: '../..:runtime' }, argv: ['python3', '-B', 'test/relay.py', '-v', ...ids] })
const order = (...ids) => ({ label: ids.join(' '), cwd: app, env: { PYTHONPATH: '../..:runtime' }, argv: ['python3', '-B', 'test/minimize.py', '-v', ...ids] })
// Run the file directly. Under `node --test` a filter that matches nothing still reports the file as one passing test.
export const js = (file, pattern) => ({ label: file + ' · ' + pattern, cwd: app, argv: [process.execPath, '--test-name-pattern=' + pattern, 'test/' + file] })
const core = (...names) => py(...names.map(name => 'test_authorization.AuthorizationTests.' + name))
const sqlite = (...names) => py(...names.map(name => 'test_sqlite_authorization.SQLiteAuthorizationTests.' + name))

// Each entry names the existing tests the register cites as local evidence.
// A passing check shows that evidence still holds. It does not promote the principle's status.
const checks = {
  P01: [js('run.test.mjs', 'denial starts no worker'), py('test_planner.DiscoveryTests.test_proposal_cannot_launch_or_extend_itself')],
  P02: [js('agent.test.mjs', 'status checks respond to changed data'), relay('RelayTests.test_bad_assessment_never_publishes')],
  P03: [js('binding.test.mjs', 'retirement reserves the alias'), py('test_binding.BindingTests.test_replacement_of_same_workload_needs_its_own_approval')],
  P04: [core('test_bounded_request', 'test_owner_scoped_retries', 'test_scope_and_filter', 'test_channel_identity_is_independent_of_handle',
    'test_cancel_only_one_assignment', 'test_completion_and_expiry_are_terminal')],
  P05: [core('test_approval_requires_owner_scope'), py('test_delegation.ApprovalTests.test_independent_owner'),
    js('api.test.mjs', 'local owner commands stay within one run')],
  P06: [core('test_cancellation_during_read_withholds_result', 'test_frozen_permissions_admit_the_stale_read', 'test_recipient_is_reverified'),
    py('test_broken_sdk.PythonBrokenSDKTests.test_control_trusting_cached_allow_discloses_canary',
      'test_broken_sdk.PythonBrokenSDKTests.test_cancelled_read_withholds_canary_from_broken_sdk')],
  P07: [core('test_cancel_only_one_assignment')],
  P08: [sqlite('test_durable_intent_precedes_provider_and_distinguishes_failure'), py('test_model.EvaluationTests.test_denied_delivery_does_not_hide_read')],
  P10: [js('binding.test.mjs', 'each specialist has its own scope'), js('binding.test.mjs', 'order rejects swapped resources')],
  P11: [py('test_model.EvidenceTests.test_stale_answer_never_published')],
  P12: [core('test_scope_and_filter', 'test_only_host_selects_status_projection')],
  P13: [js('binding.test.mjs', 'order rejects swapped resources'), py('test_delegation.LaunchTests.test_recipient', 'test_delegation.LaunchTests.test_late_result')],
  P14: [core('test_redacted_trace'), relay('RecoveryTests.test_replacement_receives_only_generic_denial')],
  P15: [js('run.test.mjs', 'one approval, independent revocation'), js('binding.test.mjs', 'retirement reserves the alias')],
  P16: [core('test_provider_itself_allows_both_buckets'), py('test_broken_sdk.PythonBrokenSDKTests.test_client_has_no_direct_provider_route')],
  P17: [core('test_shared_read_contract'), sqlite('test_shared_read_contract')],
  P18: [core('test_outage_recovery_and_restart')],
  P20: [core('test_deadline_reached_during_read', 'test_nonfinite_clock_blocks_each_phase'), sqlite('test_expiry_and_audit_share_one_time_sample')],
  P21: [core('test_redacted_trace'), sqlite('test_missing_invocation_record_prevents_provider_call', 'test_silently_skipped_release_record_withholds_result')],
  P22: [sqlite('test_failed_cancellation_fences_pending_release_and_survives_restart', 'test_terminal_journal_failure_rolls_back_and_blocks_retry')],
  P23: [py('test_delegation.ApprovalTests.test_independent_owner', 'test_delegation.LaunchTests.test_independent_reviews')],
  P24: [core('test_read_budget_stops_at_its_limit_without_a_provider_call', 'test_only_one_request_gets_the_last_read',
      'test_pools_reserve_at_approval_and_keep_spent_reads_after_the_end', 'test_withheld_release_still_spends_the_read',
      'test_owner_pool_limits_only_that_owner', 'test_read_budget_must_be_a_small_positive_integer',
      'test_expiry_returns_reads_and_a_clock_step_back_cannot_reuse_them', 'test_pools_refuse_while_an_unbudgeted_assignment_is_live',
      'test_invalid_clock_refuses_a_reservation'),
    sqlite('test_read_budget_survives_restart', 'test_edited_read_budget_is_disputed',
      'test_journal_with_more_reads_than_its_limit_is_disputed', 'test_exhaustion_below_its_limit_is_disputed',
      'test_store_from_before_read_budgets_opens')],
  P25: [core('test_owner_scoped_retries'), py('test_authorization.ExistingAgentTests.test_receipt_alone_cannot_reissue_a_handle',
    'test_sqlite_approval.SQLiteApprovalTests.test_restart_cannot_rebind_prior_receipt')],
  P26: [py(...['every_record_is_signed_in_one_chain', 'a_consistent_rewrite_is_disputed',
    'deleting_a_record_this_host_wrote_is_disputed_while_it_runs', 'dropping_the_latest_restriction_is_disputed',
    'a_chain_from_another_store_is_disputed', 'a_deleted_middle_record_is_disputed',
    'rotation_keeps_history_verifiable_and_signs_new_records_with_the_new_key', 'a_superseded_key_cannot_sign_again',
    'an_unknown_key_is_reported_unverifiable', 'a_signed_store_opened_without_keys_is_unverifiable',
    'a_stripped_signature_is_disputed', 'an_edited_restriction_record_is_disputed',
    'a_negative_zero_clock_does_not_fence_the_host', 'keyrings_are_validated']
    .map(name => 'test_sqlite_authorization.SignedSQLiteAuthorizationTests.test_' + name))],
  P27: [sqlite('test_repair_requires_independent_attestation_then_restart', 'test_disagreement_at_release_blocks_pending_result_even_after_repair'),
    py('test_sqlite_approval.SQLiteApprovalTests.test_disputed_record_blocks_new_work_on_startup')],
  P28: [py('test_authorization.ExistingAgentTests.test_receipt_alone_cannot_reissue_a_handle'), sqlite('test_consistent_prefix_is_history_only'),
    relay('RecoveryTests.test_replacement_receives_only_generic_denial'),
    core('test_worker_learns_its_assignment_ended_without_the_reason', 'test_status_reveals_nothing_to_other_callers',
      'test_unverifiable_status_never_claims_the_assignment_ended'),
    sqlite('test_status_reads_without_writing')],
  P33: [core('test_a_shared_limit_admits_one_of_two_concurrent_reservations'),
    sqlite('test_a_shared_limit_admits_one_of_two_concurrent_reservations'),
    py(...['a_recipient_never_learns_a_protected_exact_value', 'a_pending_decision_counts_and_concurrent_proposals_admit_one',
      'only_what_the_recipient_could_learn_counts'].map(name => 'test_declassification.DeclassificationTests.test_' + name))],
  P34: [py(...['a_relay_to_the_same_recipient_shares_its_limit', 'a_relay_limit_applies_only_to_its_protected_fact',
    'policy_and_evidence_are_validated'].map(name => 'test_declassification.DeclassificationTests.test_' + name))],
  P47: [core('test_an_agent_outlives_its_executions_but_only_an_execution_holds_authority',
    'test_agent_identities_are_validated'),
    sqlite('test_an_agent_outlives_its_executions_but_only_an_execution_holds_authority')],
  P42: [py(...['a_handoff_withholds_the_waiting_reply_until_the_owner_discloses_it',
    'only_the_owner_hands_off_a_live_conversation_to_a_permitted_worker',
    'revoking_after_a_handoff_withholds_the_reply_for_good'].map(name => 'test_conversations.HandoffTests.test_' + name))],
  P44: [py(...['executions_of_one_agent_cannot_see_or_use_each_others_commission',
    'only_a_permitted_finding_crosses_and_revocation_withholds_the_reply'].map(name => 'test_conversations.ActivationTests.test_' + name))],
  P43: [py(...['a_fresh_execution_resumes_the_obligation_once',
    'revocation_withholds_the_reply_and_keeps_the_obligation_for_review',
    'a_refused_handoff_neither_succeeds_nor_discards_the_obligation',
    'revoking_without_a_handoff_also_records_what_was_withheld'].map(name => 'test_conversations.ObligationTests.test_' + name))],
  P41: [py(...['sales_gets_the_approved_option_without_credit_access',
    'finance_withholds_the_score_even_when_sales_asks_through_another_agent',
    'discussing_an_option_commits_nothing'].map(name => 'test_declassification.CollaborationTests.test_' + name))],
  P45: [py(...['retirement_waits_until_another_execution_accepts_the_obligation',
    'retirement_is_refused_when_confirmation_is_unavailable',
    'an_execution_with_nothing_outstanding_retires'].map(name => 'test_conversations.RetirementTests.test_' + name))],
  P39: [core('test_a_case_for_more_authority_grants_nothing_until_an_offer_is_freshly_approved',
    'test_a_withdrawn_or_overtaken_offer_restores_nothing', 'test_every_outcome_short_of_a_grant_looks_the_same',
    'test_only_an_owner_who_governs_a_case_sees_or_answers_it', 'test_a_taken_offer_cannot_step_around_a_mandatory_review',
    'test_a_worker_cannot_flood_the_owner_queue'),
    sqlite('test_a_case_for_more_authority_grants_nothing_until_an_offer_is_freshly_approved')],
  P09: [py(...['a_retained_finding_answers_later_after_its_worker_exits',
    'reuse_is_withheld_after_a_purpose_change_or_withdrawal_or_when_stale',
    'reuse_counts_toward_a_protected_limit_and_reveals_no_count'].map(name => 'test_declassification.DeclassificationTests.test_' + name))],
  P29: [core('test_a_required_narrower_operation_blocks_broader_access_without_a_provider_call',
    'test_a_recommended_narrower_operation_leaves_the_choice_to_the_agent',
    'test_a_requirement_that_settles_during_a_read_withholds_the_release',
    'test_an_explanation_alone_never_makes_an_exception', 'test_a_suspension_still_outranks_a_requirement_at_release',
    'test_narrowing_policy_and_context_are_validated'),
    sqlite('test_a_required_narrower_operation_blocks_broader_access_without_a_provider_call',
      'test_a_suspension_still_outranks_a_requirement_at_release'),
    order(...['commission_table_holds_for_either_strategy_under_a_requirement',
      'the_broad_path_stays_available_under_a_recommendation', 'a_verified_pickup_blocker_settles_the_stock_check',
      'eligible_pickup_is_never_granted_unless_the_agent_asks_and_policy_allows',
      'an_unused_pickup_grant_is_surrendered_before_expiry', 'surrender_during_a_paused_pickup_read_discloses_nothing',
      'the_report_tells_voluntary_surrender_from_host_enforcement_cancellation_and_expiry'].map(name => 'SQLiteOrderTests.test_' + name)),
    js('order.test.mjs', '(ship|report) ')],
  P30: [core('test_a_recommended_review_still_permits_a_retry_within_budget',
    'test_a_mandatory_review_blocks_the_retry_without_a_provider_call', 'test_current_policy_decides_each_retry',
    'test_review_cannot_revive_or_extend_an_assignment', 'test_only_the_owner_reviews_an_actual_failure',
    'test_a_review_under_a_broken_clock_is_denied_and_can_be_repeated', 'test_recovery_policy_is_validated',
    'test_a_failure_is_kept_even_if_the_worker_does_not_verify_at_that_moment',
    'test_any_provider_failure_or_malformed_result_is_kept', 'test_a_review_hold_charges_nothing',
    'test_recovery_policy_names_known_resources', 'test_a_cancelled_provider_keeps_the_channel_in_step'),
    sqlite('test_failures_and_reviews_replay_after_restart', 'test_clearing_or_inventing_a_failure_is_disputed',
      'test_store_from_before_recovery_opens', 'test_a_failure_under_a_broken_clock_fences_the_host',
      'test_an_unreviewed_failure_blocks_a_preapproved_request_after_restart',
      'test_a_forged_review_or_failed_approval_is_disputed')],
  P31: [core('test_restriction_withholds_a_pending_release_and_blocks_new_work',
      'test_lifting_one_restriction_leaves_the_others_and_revives_nothing', 'test_only_a_steward_can_restrict',
      'test_invalid_clock_denies_restriction_without_change', 'test_restriction_ends_every_assignment_on_the_resource',
      'test_restriction_survives_a_clock_that_steps_back', 'test_steward_policy_names_real_actors_and_resources'),
    sqlite('test_restriction_survives_restart_and_tampering_is_disputed', 'test_failed_restriction_fences_and_withholds',
      'test_deleted_restriction_journal_is_disputed')],
  P32: [core('test_completion_and_expiry_are_terminal'), sqlite('test_competing_terminal_reasons'),
    core('test_suspension_withholds_a_pending_release_and_blocks_reads', 'test_only_the_owner_resumes_once_every_restriction_clears',
      'test_resuming_after_the_deadline_expires_instead', 'test_suspension_keeps_the_remaining_budget',
      'test_revocation_during_suspension_is_final', 'test_owner_and_worker_can_end_a_suspended_assignment',
      'test_resumption_never_releases_a_result_read_before_suspension', 'test_same_level_escalation_revokes_a_suspended_assignment',
      'test_lapsed_assignment_expires_instead_of_suspending', 'test_a_second_suspension_changes_nothing'),
    sqlite('test_suspension_and_resumption_replay', 'test_resumed_row_without_a_record_is_disputed',
      'test_same_level_escalation_replays', 'test_release_after_suspension_and_resumption_is_disputed')],
  P35: [py(...['nothing_is_delivered_without_permission', 'one_question_and_one_bounded_reply',
    'permission_to_ask_is_not_permission_to_reply', 'direction_and_participants_are_fixed',
    'revocation_withholds_a_pending_reply_and_leaves_assignments_alone', 'deadline_ends_the_conversation_at_send_and_delivery',
    'audit_records_decisions_but_never_message_text', 'replies_never_outnumber_delivered_questions',
    'a_clock_fault_during_receive_keeps_the_inbox', 'messages_fit_one_transport_frame',
    'expiry_and_revocation_are_final_and_audited', 'only_listed_methods_route_and_a_wrong_one_exchanges_nothing'].map(name => 'test_conversations.ConversationTests.test_' + name))],
  P36: [py(...['only_the_approved_boolean_reaches_the_authorized_recipient', 'the_output_must_be_exactly_what_the_host_computes',
    'a_self_declared_label_or_other_use_is_refused', 'unknown_or_withdrawn_evidence_releases_nothing',
    'withdrawing_permission_after_verification_withholds_the_answer', 'a_clock_fault_withholds_and_audit_never_holds_the_output_or_count',
    'unverified_or_malformed_calls_are_refused', 'policy_and_evidence_are_validated',
    'policy_binds_the_source_and_the_reader', 'provenance_cannot_be_used_as_evidence',
    'one_live_decision_per_question_and_a_bounded_output', 'decisions_expire_and_evidence_has_a_maximum_age',
    'release_rechecks_the_hosts_restrictions', 'another_worker_cannot_spoil_a_decision',
    'a_changed_threshold_withholds_the_answer', 'any_clock_fault_refuses_proposals_and_withholds_releases']
    .map(name => 'test_declassification.DeclassificationTests.test_' + name))],
  P37: [py('test_planner.DiscoveryTests.test_proposal_cannot_launch_or_extend_itself'),
    core('test_worker_surrender_ends_only_its_assignment', 'test_only_the_assigned_worker_can_surrender',
      'test_surrender_during_read_withholds_result', 'test_surrender_and_owner_close_end_in_one_state',
      'test_preapproved_worker_requests_a_bounded_assignment', 'test_eligibility_is_not_a_grant',
      'test_preapproved_request_obeys_restrictions_and_budgets', 'test_worker_request_keys_never_reach_the_owner_keys',
      'test_malformed_or_unverified_requests_are_denied', 'test_one_preapproval_issues_one_assignment',
      'test_withdrawal_waits_for_a_request_in_progress', 'test_request_survives_a_clock_fault_after_approval'),
    sqlite('test_journal_records_who_requested'),
    sqlite('test_surrender_survives_restart_and_replays')],
  P38: [core('test_discovery_lists_only_what_policy_allows', 'test_discovery_grants_nothing_and_reads_nothing',
    'test_discovery_follows_the_live_registry_and_policy', 'test_discovery_policy_is_validated',
    'test_discovery_refuses_an_unverified_caller', 'test_discovery_keeps_its_policy_and_issues_nothing',
    'test_any_clock_fault_only_loses_the_discovery_timestamp'),
  sqlite('test_discovery_lists_only_what_policy_allows', 'test_a_fenced_or_stopped_host_lists_nothing')],
  P40: [py(...['an_invitation_opens_only_after_acceptance', 'only_preapproved_invitations_are_sent',
    'only_the_invited_worker_accepts', 'either_participant_may_decline_or_end', 'a_replayed_invitation_cannot_reopen_a_relationship',
    'one_open_relationship_per_preapproval', 'an_invitation_lapses_at_its_deadline', 'ending_one_relationship_leaves_others_usable',
    'relationships_are_audited_without_message_text', 'ending_never_depends_on_the_clock', 'preapprovals_are_validated',
    'withdrawn_policy_or_preapproval_stops_everything_after_invite', 'the_invited_worker_learns_of_the_invitation_through_the_host',
    'leaving_purges_only_its_own_queue', 'a_participant_cannot_end_an_owner_permitted_conversation',
    'any_clock_fault_refuses_invites_and_acceptances', 'denied_invites_record_no_requested_terms', 'ended_relationships_do_not_accumulate']
    .map(name => 'test_conversations.RelationshipTests.test_' + name))],
  P46: [core('test_a_new_definition_never_widens_a_pinned_assignment', 'test_an_unapproved_adapter_makes_no_provider_call',
    'test_withdrawing_an_adapter_withholds_a_pending_result', 'test_definitions_are_immutable_and_a_removed_one_denies',
    'test_capabilities_must_be_registered_and_well_formed', 'test_a_removed_version_can_never_be_redefined',
    'test_a_suspension_outranks_an_adapter_withdrawn_after_resumption'),
    sqlite('test_pinned_definition_survives_restart_and_edits_are_disputed', 'test_unpinned_assignment_cannot_record_an_adapter_denial',
      'test_decision_must_name_its_assignments_definition', 'test_store_from_before_capabilities_opens')],
}

const plain = text => text.trim().replace(/\n/g, ' ').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\*\*|^> /g, '').trim()

// The register document is the only source for id, title, status and the proposed test.
export function register() {
  const list = []
  let group, current
  for (const line of readFileSync(root + 'docs/architecture-principles.md', 'utf8').split('\n')) {
    const head = /^### (P\d\d) · (.+) — (Implemented|Partial|Proposed)$/.exec(line)
    if (head) list.push(current = { id: head[1], title: head[2], status: head[3], group, lines: [] })
    else if (line.startsWith('## ')) [group, current] = [line.slice(3)]
    else if (current && !/^(<a id|#)/.test(line)) current.lines.push(line)
  }
  return list.map(({ lines, ...p }) => {
    const paragraphs = lines.join('\n').split(/\n\s*\n/).map(plain).filter(Boolean)
    const labelled = name => paragraphs.find(text => text.startsWith(name))?.slice(name.length).trim() ?? ''
    return {
      ...p, runnable: Object.hasOwn(checks, p.id),
      // Some entries open with their evidence and have no separate statement.
      claim: /^(Local evidence|Still to prove)\./.test(paragraphs[0]) ? '' : paragraphs[0],
      unproven: labelled('Still to prove.'),
      // The proposed test can start mid-paragraph.
      proposed: paragraphs.map(text => /(?:^|(?<=[.?!] ))Test .*/.exec(text)?.[0]).filter(Boolean).join(' '),
    }
  })
}

export class CheckRequired extends Error {}

function run({ label, cwd, env, argv }) {
  // A nested test runner must report as a parent, not as a child of the calling suite.
  const { NODE_TEST_CONTEXT, ...inherited } = process.env
  return new Promise(resolve => {
    execFile(argv[0], argv.slice(1), { cwd, env: { ...inherited, ...env }, timeout: 120_000 }, (error, stdout, stderr) => {
      const output = stdout + stderr
      const ran = Number(/^(?:Ran|ℹ tests) (\d+)/m.exec(output)?.[1] ?? 0)
      // A filter that matches nothing and a skipped test both exit cleanly. Neither is a pass.
      const skipped = /skipped=\d|^ℹ skipped [1-9]/m.test(output)
      resolve({ label, ok: !error && ran > 0 && !skipped, ran, tail: output.slice(-1500) })
    })
  })
}

export async function check(id, table = checks) {
  // PRINCIPLE CHECK REQUIRED: implement the principle, then list its tests under this id in `checks`.
  if (!Object.hasOwn(table, id)) throw new CheckRequired(id)
  const started = Date.now()
  const commands = []
  for (const command of table[id]) commands.push(await run(command))
  return {
    ok: commands.every(c => c.ok), ran: commands.reduce((sum, c) => sum + c.ran, 0),
    seconds: (Date.now() - started) / 1000, commands,
  }
}
