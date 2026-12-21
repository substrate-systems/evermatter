## 1. Gate the answers and the writes

- [x] 1.1 Gate a restricted caller's whole `read_memory`, `get`, `find` and `ask_memory` answer at the dispatcher, leave withheld names out of `links.outbound`, take an embed's `!` with its link, and drop a raw `content` that the gate changed.
      Verify: `test_a_released_page_and_its_search_excerpt_name_no_withheld_page` passes for a wikilink, an aliased wikilink, an embed and a vault path. `test_a_visible_page_that_shares_a_withheld_pages_filename_keeps_its_own_path` passes.
- [x] 1.2 Refuse a page write that drops or rewrites a reference withheld from its writer, for every caller that reads such a reference as the marker, and keep an edit of other text.
      Verify: `test_a_confined_writer_reads_a_hidden_link_as_withheld_and_cannot_write_over_it` and `test_a_guest_on_an_ungoverned_vault_cannot_write_its_gated_view_back` pass.
- [x] 1.3 Apply the same check to a manifest revise and its validation, a record update and a bulk upsert.
      Verify: the `hidden_link` tests in `tests/test_collection_store_governance.py` pass.
- [x] 1.4 Add a user note.
      Verify: the `User note decision` check passes.

## 2. Verify the released package

- [ ] 2.1 With the released wheel and a disposable vault that withholds one page from a scoped audience, read and search a page that links it as that audience. Check that both answers carry `[withheld]`, that writing the read back is refused, and that the owner's read carries the link.
- [ ] 2.2 On the same vault, time a restricted `read_memory` and `find` before and after the upgrade, and keep the numbers as private evidence.
