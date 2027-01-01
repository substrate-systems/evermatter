## 1. Policy without effect on a Cloud cell

- [x] 1.1 Refuse a new or changed rule or grant for an audience other than `owner`, and a newly set `default_deny`, before anything is written.
      Verify: `test_a_cloud_cell_refuses_policy_for_one_app_before_it_writes`, `test_a_cloud_cell_refuses_to_commit_what_an_older_release_proposed` and `test_the_first_policy_of_a_cloud_cell_may_not_name_one_app` pass.
- [x] 1.2 Keep every way to withdraw such policy open, and keep the rest of the policy editable.
      Verify: `test_a_cloud_cell_lets_an_owner_withdraw_an_old_rule_in_every_way`, `test_a_cloud_cell_still_takes_rules_for_the_owner_beside_an_old_app_rule` and `test_a_cell_with_a_published_policy_refuses_and_withdraws_the_same_way` pass.
- [x] 1.3 Name the stored entries in `list`, refuse a named app in `explain` and `simulate`, and count the entries in doctor.
      Verify: `test_list_marks_the_entries_without_effect_only_on_cloud`, `test_a_cloud_cell_does_not_judge_what_one_app_reads` and `test_doctor_counts_the_entries_without_effect_only_on_cloud` pass.
- [x] 1.4 Expire a leftover suspend, resume or undo that ran out or that a Cloud cell refuses, and run what the owner asks for.
      Verify: `test_a_leftover_that_ran_out_does_not_block_what_the_owner_asks_next`, `test_a_leftover_resume_of_an_app_rule_does_not_block_a_cloud_cell`, `test_a_named_undo_is_not_held_up_by_a_resume_that_a_cloud_cell_refuses` and `test_a_leftover_that_may_still_run_is_finished_first` pass.

## 2. A standing grant is reviewed first

- [x] 2.1 Return a proposal for a standing grant without an id, and activate it with `commit`.
      Verify: `test_the_public_tool_proposes_a_standing_grant_and_a_commit_activates_it`, `test_an_app_cannot_choose_the_id_of_a_standing_grant`, `test_the_same_active_grant_is_named_and_not_proposed_again` and `test_a_whole_original_is_released_only_after_the_owner_commits` pass.
- [x] 2.2 Report a proposal and a companion preview as not in force, and say what a level opens.
      Verify: `test_a_proposed_change_is_never_reported_as_saved`, `test_a_previewed_companion_is_never_reported_as_saved` and `test_a_standing_grant_says_what_its_level_opens` pass.
- [x] 2.3 Refuse a standing grant and its revocation on published policy in words that name what works there.
      Verify: `test_a_standing_grant_goes_through_a_proposal_and_the_refusals_name_the_way`, `test_a_released_page_is_withdrawn_with_the_document_that_the_refusal_gives` and `test_a_cloud_cell_names_only_the_ways_that_its_published_policy_takes` pass.

## 3. Imports

- [x] 3.1 Rest a Cloud job on its stored login between requests, and let another app continue or cancel it.
      Verify: `test_a_cloud_import_finishes_after_the_request_that_started_it`, `test_a_cloud_import_continues_only_from_a_live_login`, `test_a_cloud_import_with_a_login_gains_nothing_in_another_cell` and `test_another_app_stops_a_cloud_import_whose_app_is_gone` pass.
- [x] 3.2 Hold each batch to the deadline at its commit.
      Verify: `test_a_batch_that_waits_past_the_hour_does_not_commit` and `test_a_derived_batch_that_waits_past_the_hour_does_not_commit` pass.
- [x] 3.3 Commit no batch while the vault serves read-only, say so in the status, and count the running imports in `store.held`.
      Verify: `test_a_running_import_writes_nothing_while_the_vault_serves_read_only`, `test_a_running_import_says_that_it_waits_while_the_vault_is_read_only` and `test_a_count_is_unknown_while_its_counter_cannot_be_read` pass.

## 4. Verify the released package

- [ ] 4.1 On a disposable Cloud cell with the released wheel, propose a rule for one app and see the refusal. Then start an import, end the request, and see the import complete.

## 5. Archive

- [ ] 5.1 At archive, correct the Purpose of `openspec/specs/import-job-login-grant/spec.md`, which a delta cannot change. It says that logout, revocation, a generation change or a disallowed identity pauses every job at the next batch. Say that this holds outside Cloud mode, and that a Cloud job rests on its stored login and ends one hour after its start or its last continuation.
      Verify: the strict OpenSpec gate passes before and after the archive.
