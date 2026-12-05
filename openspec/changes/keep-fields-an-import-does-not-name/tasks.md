# Tasks

## 1. Keep the fields an import does not name, and import adopted files

- [ ] 1.1 In `collection_store/bulk_inputs.py`, merge each import row with the stored row after `_current`: keep declared fields the mapping does not name, clear named fields the file row lacks, take the union of `sources`, skip retracted rows, then validate as an update. Leave direct `bulk_upsert` and derived batches unchanged.
      Verify: one workflow test in a vault with the real store imports a file, sets a person's field, imports a newer file through the saved mapping and reads both values back; a second test does the same for two mappings that share a key.
- [ ] 1.2 Check a required field that the mapping does not name on the merged row, in the job and in preview. A file row that matches no current row must supply it.
      Verify: the two-mappings test declares `name` required, and its second mapping does not name it; that file also holds a key that no row holds. The test fails before the change, and again when either the job or preview leaves out the check.
- [ ] 1.3 Prove the cases that differ: a named field the newer file lacks is cleared, a retracted row revives from the file alone, a restatement writes nothing, and a derived collection still replaces.
      Verify: one test per case; each fails with the merge removed.
- [ ] 1.4 In `collection_store/importer.py`, read the fenced original behind a preserved Markdown Source page for every format. Bind the original's SHA-256 and size, re-read the page and check the original at each batch, and read every other file and every older job as before.
      Verify: an adoption-filed JSON page with its own code fences, no final line break and non-ASCII text imports through preview and start; a page whose front matter changes between preview and start and between batches completes; an edited original pauses the job. Each test fails without the change.
- [ ] 1.5 Prove every release check of a fenced job on the page as it is now, at start, status, continue, cancel and each batch.
      Verify: under a policy with scopes, a connector login that may read the page starts, sees, continues and cancels its job; when the page stops being shared with it between two batches, the job pauses and that login is refused.
- [ ] 1.6 State both behaviours in the served `records.import` contract where it describes saved mappings, restated rows and `source_ref`.
      Verify: the `record_memory` describe and importer suites. The contract is served at run time and has no generated copy, so no stamp or descriptor changes.
- [ ] 1.7 Add a user note.
      Verify: the `User note decision` check passes.
- [ ] 1.8 Run the records import, bulk, derived, store importer and adoption suites, then deliver in one pull request with an independent review.
