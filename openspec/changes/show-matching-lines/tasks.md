# Tasks

Test names without a file are in `tests/test_matching_lines.py`.

## 1. The block

- [x] 1.1 Compile `matching_lines` from the pages that the turn reached, the profile pages among them, with the unit search that the other unit blocks use. Verify: a line of another kind answers, a misspelled name does not decide, a long first block does not win, and a message without a match adds nothing. Evidence: `test_a_recall_shows_the_line_that_answers_whatever_its_kind`, `test_a_misheard_name_does_not_decide_which_line_is_shown`, `test_a_long_block_does_not_win_by_its_size`, `test_a_message_that_matches_no_line_adds_nothing`.
- [x] 1.2 Show no line that a position, a standing rule, a stance or a profile already shows, at most three lines of a page and six in a reply. Evidence: `test_a_line_of_a_reached_profile_page_is_shown_once`, `test_one_page_gives_three_lines_and_one_reply_six`, `test_a_line_too_long_for_the_block_is_named_and_costs_no_other_line`.
- [x] 1.3 Show current lines only. Evidence: `test_a_replaced_or_ended_line_is_not_shown_as_current`, `test_a_line_that_another_page_replaced_is_not_shown`.
- [x] 1.4 State a failure and keep the rest of the recall. Evidence: `test_a_page_that_cannot_be_read_costs_no_line_of_another`, `test_a_recall_out_of_time_says_that_nobody_looked`, `test_a_store_that_cannot_be_searched_leaves_the_recall`.

## 2. Release

- [x] 2.1 Guard the block where the reply leaves, as the positions are guarded. Evidence: `test_a_withheld_page_gives_no_line`, `test_a_policy_that_tightens_before_the_reply_leaves_takes_the_block_back`, `test_a_count_does_not_tell_of_a_line_hidden_since`.
- [x] 2.2 Keep a caller that is served excerpts inside its bound for a page, with what other blocks show of that page counted. Evidence: `test_a_guest_served_excerpts_gets_no_more_of_a_page_than_one_excerpt`, `test_what_another_block_shows_of_the_page_counts_in_the_same_excerpt`.
- [x] 2.3 In a vault that a store holds, rank over the released pages alone. Evidence: `test_withheld_lines_do_not_move_the_matching_lines_of_a_recall` in `tests/test_vault_store_lexical_cut.py`.

## 3. The reply

- [x] 3.1 Cut the block only after the general lists, the records and the positions. Evidence: `test_the_lines_outlive_the_general_lists_at_the_default_size`.
- [x] 3.2 Let the summary name the pages that the message names before other leads, without a change to the order of the leads, and never say that nothing matches beside a line. Evidence: `test_the_summary_names_the_page_that_the_message_names`, `test_the_summary_does_not_deny_a_match_beside_a_line`.
- [x] 3.3 Render the block in the hook, and keep the references of its lines, without their text, in the record of what was served. Evidence: `test_the_hook_renders_the_lines_after_the_positions_and_before_the_leads`, `test_the_hook_says_when_the_lines_could_not_be_read`, `test_the_served_record_names_the_lines_and_keeps_no_text`.
- [x] 3.4 Describe the block in the shipped skill and rebuild the plugin copies.

## 4. The native engine

- [x] 4.1 Serve the same block and the same summary from the native engine, and compare both engines on one vault over several messages and sizes. Evidence: `test_the_lines_that_match_the_message_are_python_s` in `native/test_recall_units_parity.py`.
- [ ] 4.2 Pass the native lint, the Cargo tests and every comparison with Python on the complete engine in CI.

## 5. Delivery

- [ ] 5.1 Blind review, with the category rule (C4) and the release rules named in the verdict.
- [ ] 5.2 Merge with green pull request checks, and read the first shards on `main`.
- [ ] 5.3 After the release, see one recall on a real client show a matching line, and record the date and the outcome.
- [ ] 5.4 Sync the two deltas into the specs and archive this change.
