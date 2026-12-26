## 1. Gate the answers and the writes

- [x] 1.1 Gate a restricted caller's whole `read_memory`, `get`, `find` and `ask_memory` answer at the dispatcher, leave names that no visible page answers out of `links.outbound`, take an embed's `!` with its link, and drop a raw `content` that the gate changed.
      Verify: `test_a_released_page_and_its_search_excerpt_name_no_withheld_page` passes for a wikilink, an aliased wikilink, an embed and a vault path. `test_a_visible_page_that_shares_a_withheld_pages_filename_keeps_its_own_path` passes.
- [x] 1.2 Refuse a page write that puts the marker over a reference, for every caller that reads such a reference as the marker, and keep an edit of other text.
      Verify: `test_a_confined_writer_reads_a_hidden_link_as_withheld_and_cannot_write_over_it` and `test_a_guest_on_an_ungoverned_vault_cannot_write_its_gated_view_back` pass.
- [x] 1.3 Apply the same check to a manifest revise and its validation, a record update and a bulk upsert.
      Verify: the `hidden_link` tests in `tests/test_collection_store_governance.py` pass.
- [x] 1.4 Judge each reference by the pages that the caller may see, so that a withheld page and an absent one read the same, and allow a plain deletion of such a reference.
      Verify: `test_a_guessed_name_reads_the_same_whether_the_page_is_withheld_or_absent`, `test_every_form_that_names_a_visible_page_stays_as_written`, `test_text_that_names_no_page_stays_as_written` and `test_a_restricted_writer_learns_nothing_from_a_guess_it_writes_reads_and_removes` pass on both stores.
- [x] 1.5 Decide the references of each page that an answer prints a part of over its whole stored text, and gate every command's answer and error by the caller's view.
      Verify: `tests/test_references_by_view.py` passes: every reference form through every read, cut excerpts, unquoted YAML links, previews, errors, bare file names in an error, and one test over the command registry.
- [x] 1.6 Keep the product's own examples and folders, listed folders and the caller's own path arguments as written.
      Verify: `test_the_products_own_examples_and_suggestions_stay_as_written`, `test_a_guessed_path_argument_answers_the_same_whether_the_page_is_withheld_or_absent` and `test_each_registered_read_uses_the_store` pass.
- [x] 1.7 Refuse in a preview what the commit refuses, and count no stored marker against a dropped reference.
      Verify: `test_a_preview_refuses_the_overwrite_that_its_commit_refuses` passes.
- [x] 1.8 Add a user note.
      Verify: the `User note decision` check passes.
- [x] 1.9 Name every exit of stored text and the place that decides it, and gate the titles that an MCP reply gets after the dispatcher.
      Verify: `tests/test_release_exits.py` and `test_a_title_that_is_added_after_the_dispatcher_reads_as_the_marker` pass.
- [x] 1.10 Refuse a restricted download, and the mint of its link, for a text that holds a reference that no visible page answers, and say why.
      Verify: `test_a_file_that_names_an_unavailable_page_is_refused_for_its_link` and `test_a_link_to_an_original_is_minted_and_served_by_the_references_of_its_text` pass.
- [x] 1.11 Mark the string cells of a restricted caller's SQL copy before a statement runs, and do not reuse that copy.
      Verify: `test_an_expression_reads_the_marker_of_a_hidden_reference_and_never_its_name` passes.
- [x] 1.12 Mark a reference that a cut ends.
      Verify: `test_a_reference_that_a_cut_ends_shows_no_part_of_its_name` and `test_the_answer_and_the_error_of_every_command_pass_the_gate` pass.
- [x] 1.13 Answer a guessed path the same whether a withheld file has it or none does.
      Verify: `test_a_path_that_one_vault_holds_answers_the_same_in_the_vault_that_does_not` passes.
- [x] 1.14 Decide the text of a long source, and each text that a caller cuts, before the cut.
      Verify: `test_no_offset_and_no_passage_of_a_long_source_shows_a_part_of_a_name` passes.
- [x] 1.15 Run a restricted caller's filters, sorts, groups, timelines and exact titles on the marked values.
      Verify: `tests/test_record_queries_by_view.py` and `test_no_filter_confirms_a_letter_of_a_hidden_name` pass.
- [x] 1.16 Match the text, the heading, the row and the list item that a restricted writer names on the marked text.
      Verify: `test_no_edit_target_confirms_a_letter_of_a_hidden_name` passes.
- [x] 1.17 Let the search index only propose pages for a restricted caller's filter, a negated one included.
      Verify: `test_no_filter_of_a_served_index_confirms_a_letter_of_a_hidden_name` passes.
- [x] 1.18 Offer no title that holds a hidden reference when a page or a collection is not found.
      Verify: `test_no_near_title_confirms_a_letter_of_a_hidden_name` and `test_a_refused_statement_suggests_no_title_that_holds_a_hidden_name` pass.
- [x] 1.19 Mark an `item_key` whose text names a page that the caller may not open, and give no `item_key` of a collection whose natural key has a link field.
      Verify: `test_an_item_key_spells_no_hidden_name`, `test_no_answer_gives_the_item_key_of_a_link` and `test_a_key_that_was_cut_to_its_limit_tells_that_its_text_is_not_whole` pass.
- [x] 1.20 Leave a link field out of the label of a row.
      Verify: `test_the_label_of_a_row_gives_no_link_to_a_hidden_page` passes.
- [x] 1.21 Mark a hidden entry of every frontmatter reference field, whoever wrote it, and refuse a write that puts the marker over it.
      Verify: `test_every_reference_field_shows_the_marker_for_an_entry_that_no_visible_page_answers`, `test_a_filter_on_a_reference_field_compares_what_a_read_shows`, `test_no_answer_repeats_a_hidden_entry_of_a_reference_field` and `test_no_hidden_entry_of_a_reference_field_is_erased_unseen` pass.
- [x] 1.22 Mark a path up to its file ending, its enclosing mark or the cut of its excerpt, keep the start that a visible page or folder answers, and decode a text once.
      Verify: `test_a_path_in_prose_goes_whole_up_to_its_file_ending`, `test_an_excerpt_takes_its_pages_decision_and_a_cut_alone_ends_a_path`, `test_every_form_reads_as_the_marker_through_every_read` and `test_an_encoded_path_of_a_visible_page_stays` pass.
- [x] 1.23 Count a graph's links to a withheld page as links to an absent one.
      Verify: `test_a_graph_answer_counts_a_withheld_target_as_an_absent_one` passes.
- [x] 1.24 Make no file name from a stored text that the caller does not read in full, when a rename, an import, a created page or a collection row is planned, applied, resumed, retried or finished.
      Verify: `tests/test_names_from_hidden_text.py` passes, with `test_a_restricted_caller_renames_no_page_whose_title_hides_something_from_them`, `test_a_restricted_caller_imports_no_file_whose_title_hides_something_from_them`, `test_a_restricted_caller_applies_no_plan_that_creates_a_page_with_a_title_they_do_not_read_whole` and `test_a_restricted_caller_still_applies_a_rename_whose_title_they_read_whole`.
- [x] 1.25 Judge an excluded page like a withheld one in the inner governed view and in the content floors, name the access file in the key of a kept verdict and of a kept page cut, and list each function that decides about a page.
      Verify: `test_no_governed_view_gives_a_restricted_caller_a_row_of_an_excluded_page`, `test_a_kept_page_cut_answers_only_under_the_access_file_that_it_was_read_under`, `test_every_decision_withholds_a_hidden_page_from_a_restricted_caller`, `test_an_excluded_page_or_original_downloads_like_a_missing_one`, `test_an_exclusion_counts_from_its_first_request_to_its_last` and `tests/test_page_deciders.py` pass, and the modules that use `tests/_hidden_by.py` pass for both ways to hide a page.
- [x] 1.26 Count a parent that the caller may not see as absent in every search mode and filter, and list each function that asks the policy about a path.
      Verify: `tests/test_hidden_parents.py` and `tests/test_page_deciders.py` pass.
- [x] 1.27 Take no scopes from an excluded parent when a restricted caller's request is decided, in the kernel and in the inner governed view, and keep the stored scope sets free of the access file. A deletion, a restore and the source of a bridge refuse such a parent whoever asks.
      Verify: `tests/test_excluded_scope_parent.py`, `tests/test_page_deciders.py` and `tests/test_governance_bridges.py` pass.
- [x] 1.28 Show the record of a deletion to a restricted caller only with what was deleted.
      Verify: `test_the_record_of_a_deletion_shows_with_what_was_deleted` passes.
- [x] 1.29 Keep a recall item whose text names an excluded page, also in a vault with rules.
      Verify: `test_a_recall_keeps_an_item_whose_text_names_an_excluded_page` passes.
- [x] 1.30 Decide a kept revision that links an excluded page as if that page were absent.
      Verify: `test_a_kept_revision_shows_beside_an_excluded_page_of_the_name_it_links` passes.
- [x] 1.31 Give an import only the files that its caller may see, when it scans, plans and copies.
      Verify: `test_an_import_copies_no_file_that_its_caller_may_not_see`, `test_a_scan_of_a_folder_counts_and_quotes_no_hidden_page` and `tests/test_import_by_view.py` pass.
- [x] 1.32 Record what an import derives from every file, and give each caller the part that they may see.
      Verify: `tests/test_import_view_twins.py` passes: an import with hidden files against the same import without them, by a rule and by the access file, with the number of calls, and an owner and a restricted caller in turns.
- [x] 1.33 Never tell a caller whose view can leave files out that the source of an import is no longer needed.
      Verify: `test_nobody_is_told_to_let_go_of_a_source_that_can_be_the_only_copy` and `test_the_owner_reads_of_an_excluded_file_that_a_finished_run_leaves` and `test_an_import_by_a_restricted_caller_offers_no_discard` pass.
- [x] 1.34 Leave the pages of a closed folder out of the shared page reads, the stored rows and the lookup of link names, for the owner too and from the first request after the closing, and name each reader that needs them.
      Verify: `tests/test_every_reading_mode_and_a_closed_folder.py` and `tests/test_closed_folders_in_replies.py` pass on a vault of files and on a vault with a store; `test_a_report_loses_each_entry_that_names_a_closed_file_and_nothing_else` and `test_a_stored_row_that_names_a_closed_file_is_left_out` pass.
- [x] 1.35 Take closed pages along in the relayout, and leave a closed original as it is in the conversions.
      Verify: `test_a_link_to_a_page_in_a_closed_folder_follows_the_page`, `test_a_conversion_leaves_and_counts_no_original_of_a_closed_folder` and `test_the_repair_selects_only_a_page_that_a_markdown_original_left_unextracted` pass.
- [x] 1.36 Judge a file by the place that its path leads to, and a stored plan's step on a hidden page as one on a page that is gone.
      Verify: `test_a_hidden_file_answers_as_none_under_each_path_that_leads_to_it` and `test_a_proposed_plan_reads_a_hidden_page_as_one_that_is_gone` pass.
- [x] 1.37 Tell the owner that an entry of the access file misses its folder by its capital letters.
      Verify: `test_an_entry_in_another_letter_case_is_reported` passes.
- [x] 1.38 Show the earlier versions of a page that moved, unless the place that it came from is hidden from the caller.
      Verify: `test_a_page_that_moved_shows_its_earlier_versions_unless_it_came_from_a_hidden_folder` passes.

## 2. Verify the released package

- [x] 2.1 With the released wheel and a disposable vault that withholds one page from a scoped audience, read and search a page that links it as that audience. Check that both answers carry `[unavailable]`, that a link to an absent page reads the same, that writing the read back is refused, and that the owner's read carries the link.
- [x] 2.2 On the same vault, time a restricted `read_memory`, `find`, SQL query, record filter, download of a text file and window of a long source before and after the upgrade, and keep the numbers as private evidence.
