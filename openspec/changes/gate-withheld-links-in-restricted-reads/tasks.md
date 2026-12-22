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

## 2. Verify the released package

- [ ] 2.1 With the released wheel and a disposable vault that withholds one page from a scoped audience, read and search a page that links it as that audience. Check that both answers carry `[unavailable]`, that a link to an absent page reads the same, that writing the read back is refused, and that the owner's read carries the link.
- [ ] 2.2 On the same vault, time a restricted `read_memory` and `find` before and after the upgrade, and keep the numbers as private evidence.
