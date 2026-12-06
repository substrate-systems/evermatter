## 1. Repair job

- [x] 1.1 Add `markdown_original_repair.py` and register the `markdown-originals` job mode beside `capture-metadata`: dry run by default with a `plan_id`, a write that needs the `plan_id` and a reason. Verify: an end-to-end test in store mode captures a UTF-16 `.md` original under the old `.md.bin` rule; the preview reports it to repair; the write adds exactly the two fields, queues a job and records the page's earlier extraction state; after the worker drains, the page has `extracted_by: text:utf-16`, search finds a word from the file, and a new preview reports it as extracted. On the old code the page stays unsearchable after the worker drains.
- [x] 1.2 Verify the predicate: a user file named `x.md.bin`, a page that already has text, and a page whose original is missing are not repaired; a read-only page is counted as skipped with its reason; a page that declares `text`, pending, with no job is repaired again; a page whose job failed has that job reset and extracted on the rerun; a crash after a chunk's commit leaves record lines that the next run marks committed.

## 2. Delivery

- [x] 2.1 Add one sentence to the shipped skill's `vault-care.md` and a `user-notes/` entry. Run the scoped suites and the guard modules in `tests/pr_guard_modules.txt`.
- [x] 2.2 After release, run the job on the owner's vault outside an install window: preview, then ask the owner's go with the exact count, sample pages and the kept `.md.bin` name, then write, then preview again and report the counts of extracted, pending and failed pages. Evidence: a private run record.
- [x] 2.3 Synchronise the delta into the canonical spec and archive this change.
