# Tasks

## 1. Keep the fields an import does not name, and import adopted files

- [x] 1.1 In `collection_store/bulk_inputs.py`, merge each import row with the stored row after `_current`: keep declared fields the mapping does not name, clear named fields the file row lacks, add the file to `sources` when the row changes, skip retracted rows, then validate as an update. Leave direct `bulk_upsert` and derived batches unchanged.
      Verify: one workflow test in a vault with the real store imports a file, sets a person's field, imports a newer file through the saved mapping and reads both values back; a second test does the same for two mappings that share a key.
      Evidence: `tests/test_collection_store_import_keeps_fields.py`, `test_a_persons_own_field_survives_a_refresh_through_the_saved_mapping` and `test_two_mappings_that_share_a_key_fill_one_row_and_a_refresh_of_either_keeps_the_other`; both fail on the code before the merge.
- [x] 1.2 Check a required field that the mapping does not name on the merged row, in the job and in preview. A file row that matches no current row must supply it.
      Verify: the two-mappings test declares `name` required, and its second mapping does not name it; that file also holds a key that no row holds. The test fails before the change, and again when either the job or preview leaves out the check.
      Evidence: the same test; on the earlier code the second mapping's rows are all refused, without the job's check the row without `name` is stored, and without preview's check preview counts it as an insert.
- [x] 1.3 Prove the cases that differ: a named field the newer file lacks is cleared, a retracted row revives from the file alone, a restatement writes nothing, and a derived collection still replaces.
      Verify: one test per case; each fails with the merge removed.
      Evidence: the same module. The restatement test fails before the merge; the cleared-field, retraction, direct bulk upsert and derived tests each fail under a mutation that keeps named fields, merges a retracted row, merges a direct bulk upsert or merges a derived row.
- [x] 1.4 Keep the heading note of a log entry, and do not keep the offset of an instant that the import changes.
      Verify: one test each on the real store; each fails without its line.
      Evidence: `test_a_log_rows_heading_note_survives_a_refresh_unless_the_file_states_it` and `test_a_new_start_time_does_not_keep_the_offset_of_another_file`.
- [x] 1.5 In `collection_store/importer.py`, read the fenced original behind a preserved Markdown Source page for every format. Bind the original's SHA-256 and size, re-read the page and check the original at each batch, and read every other file and every older job as before.
      Verify: an adoption-filed JSON page with its own code fences, no final line break and non-ASCII text imports through preview and start; a page whose front matter changes between preview and start and between batches completes; an edited original pauses the job. Each test fails without the change.
      Evidence: `tests/test_collection_store_import_fenced_source.py`; every test fails before the change, and the restart test also fails when the job binds the page's digest or the release check proves the original's digest.
- [x] 1.6 Prove every release check of a fenced job on the page as it is now, at start, status, continue, cancel and each batch.
      Verify: under a policy with scopes, a connector login that may read the page starts, sees, continues and cancels its job; when the page stops being shared with it between two batches, the job pauses and that login is refused.
      Evidence: `test_a_login_that_may_read_the_page_runs_the_job_and_loses_it_when_the_page_stops_being_shared`; it fails at start when the checks offer the original's digest, and fails when only the batch, the job lookup or the start check does.
- [x] 1.7 State both behaviours in the served `records.import` contract where it describes saved mappings, restated rows and `source_ref`.
      Verify: the `record_memory` describe and importer suites. The contract is served at run time and has no generated copy, so no stamp or descriptor changes.
      Evidence: `importer.contract()`; `tests/test_record_memory_command.py` and `tests/test_collection_store_importer.py` pass.
- [x] 1.8 Add a user note.
      Verify: the `User note decision` check passes.
      Evidence: `user-notes/refreshed-lists-keep-your-details.md`; `tests/test_user_notes.py` passes.
- [ ] 1.9 Run the records import, bulk, derived, store importer and adoption suites, then deliver in one pull request with an independent review.
