## 1. Refuse a certain failure before it queues

- [x] 1.1 Refuse an unknown collection title, a missing target page, an unresolved cited source, an unavailable kind or relation and an unpreviewed profile observation with the commit's code. Proof: the queue tests in `tests/test_write_intake.py`.
- [x] 1.2 Keep each refusal to the case that no open, newly accepted or in-flight save can undo. Compare a bare name with the title and the file names that a queued save can give its page. Proof: the tests that queue an observation behind the note that creates its page, and `test_a_queued_save_counts_for_every_file_name_its_title_can_get`.
- [x] 1.3 Let a refusal that the declaration alone decides stand behind an unrelated open save. Proof: the store row edit tests in `tests/test_collection_store_service.py`.

## 2. Answer busy sooner

- [x] 2.1 Bound the store wait of a client write that cannot queue by the intake wait, until one of its request's writes commits. Proof: `tests/test_collection_store_service.py`.

## 3. Delivery

- [x] 3.1 Update the restated requirements in `keep-every-write-attempt` and `land-every-valid-save`.
- [x] 3.2 Archive this change in the pull request that ships it. Proof: the strict gate passes before and after.
