## 1. Contract

- [x] 1.1 Pass the strict gate and an independent critic.
- [x] 1.2 The order that puts new saves before an import lands together with this change.

## 2. Drain

- [x] 2.1 Make a page's opening as D1 says.
- [x] 2.2 The record with its trigger and its entry in the sidecar registry; write an opening only under the conditions of D2; a test with a second drain, a move, a bulk edit and a page that failed.
- [x] 2.3 Order the work as D3 says, in the audit trail and in a census.
- [x] 2.4 Leave the reader's lines before a mail or a note out of the opening, take a caption, and make a new opening for a page that was edited or moved while it waited. Evidence: `test_an_imported_mail_or_note_opens_with_its_text_and_not_with_its_fields`, `test_a_photo_opens_with_the_caption_that_its_owner_wrote`, `test_chats_that_are_filed_into_a_folder_while_they_wait_keep_an_opening`, `test_chats_that_are_edited_while_they_wait_get_an_opening_of_the_new_text`.
- [x] 2.5 Test an earlier release's writes on such a sidecar: the record ends, and the page is encoded in full.

## 3. Search

- [x] 3.1 Serve the openings in the passage search, and keep them withheld in the search by statements.
- [x] 3.2 The better of the two ranks, and the count of waiting pages.
- [x] 3.3 The same in the Rust engine, also where the sidecar has no such table; one table of cases for both engines.
- [x] 3.4 Leave pages with a record out of the audit that looks for contradictions.

## 4. Proof

- [ ] 4.1 The outcome check of the design on a test server.
