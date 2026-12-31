## 1. Policy without effect on a Cloud cell

- [x] 1.1 Refuse a new or changed rule or grant for an audience other than `owner`, and a newly set `default_deny`, before anything is written.
      Verify: `test_a_cloud_cell_refuses_policy_for_one_app_before_it_writes`, `test_a_cloud_cell_refuses_to_commit_what_an_older_release_proposed` and `test_the_first_policy_of_a_cloud_cell_may_not_name_one_app` pass.
- [x] 1.2 Keep every way to withdraw such policy open, and keep the rest of the policy editable.
      Verify: `test_a_cloud_cell_lets_an_owner_withdraw_an_old_rule_in_every_way`, `test_a_cloud_cell_still_takes_rules_for_the_owner_beside_an_old_app_rule` and `test_a_cell_with_a_published_policy_refuses_and_withdraws_the_same_way` pass.
- [x] 1.3 Name the stored entries in `list`, refuse a named app in `explain` and `simulate`, and count the entries in doctor.
      Verify: `test_list_marks_the_entries_without_effect_only_on_cloud`, `test_a_cloud_cell_does_not_judge_what_one_app_reads` and `test_doctor_counts_the_entries_without_effect_only_on_cloud` pass.

## 2. A standing grant is reviewed first

- [x] 2.1 Return a proposal for a standing grant without an id, and activate it with `commit`.
      Verify: `test_the_public_tool_proposes_a_standing_grant_and_a_commit_activates_it`, `test_the_same_active_grant_is_named_and_not_proposed_again` and `test_a_whole_original_is_released_only_after_the_owner_commits` pass.

## 3. Verify the released package

- [ ] 3.1 On a disposable Cloud cell with the released wheel, propose a rule for one app and see the refusal. Then start an import, end the request, and see the import complete.
