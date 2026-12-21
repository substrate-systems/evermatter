# Tasks

## 1. Design

- [ ] 1.1 Pass a blind critic over the proposal, design and spec delta, with the join design as built and the rulings on the open points.

## 2. Reference integrity

- [ ] 2.1 Red, at the tool boundary: `unique` (canonical-form match across URI schemes and NFC, empty values exempt, a withheld or missing parent tells nothing, refusal names the row, every covered write including `bulk_upsert`, import and revival, many-valued, member, composite and projection-less refusals, revise over duplicates, writes refused while the index builds) and `on_retract` (write authority, retract refused, re-key refused only while a key-form referrer exists, retract and re-key refused as retryable during warm-up naming no protector, inverse-read hiding with "others" and its repair).
- [ ] 2.1a From the critic's SOUND verdict, build notes for 2.1: a failed index build refuses writes as not retryable, naming a revise (as `QUERY_PROJECTION_FAILED` does), not "retry"; the partial-index condition tests the MISSING/NULL operand tags and empty text, not `IS NOT NULL`; the unique index must not carry the `item_key` suffix that `declaration()` appends; a duplicate inside one `bulk_upsert` or import is refused naming the row, not as `sqlite3.IntegrityError`; measure the revise's repeat count and the build pause on a typical collection beside the red tests.
- [ ] 2.2 Implement in `structured_collections.py`, `collection_store/writer.py` (including `retract_record`), `collection_store/bulk_inputs.py`, `collection_store/reference_index.py` and the native projection index.

## 3. A typed path as one SQL join

- [x] 3.1 A row page's filter, select or order through an indexed single-valued reference runs as one SQL join with the scan's answers (commits 7948819ffc, 145a6d83d6; tests/test_collection_row_reference_joins.py).
- [ ] 3.2 Charge the page's followed values once, not again when the page resolves.
- [ ] 3.3 Push the filter's base-only conjuncts into the join's WHERE, then let the timeout repair name a narrower base filter.
- [ ] 3.4 Measure page time before and after on a synthetic vault of invented collections; keep the numbers as private evidence. The release waits on a gain.

## 4. Who refers to a row

- [ ] 4.1 Red, then implement `referred_by` on a single-row read: inverse-read conditions, readable counts, `at_least` past the bound, `counting` while warming, a bounded list.

## 5. Carried from make-collections-relational's review

- [ ] 5.1 Decide saved-view withholding on the resolved manifest path, not the caller's spelling.
- [ ] 5.2 Assert in the five-long-views ledger test, at the room where views-first loses, that the newest rows stay and `views_left` is 5.
- [ ] 5.3 Route every egress of collection manifest text through one release point, so a new egress cannot skip saved-view withholding.

## 6. Delivery

- [ ] 6.1 Add a user note. Run the scoped suites, the strict OpenSpec gate and the privacy gate; open the PR; independent review; merge.
- [ ] 6.2 Release through the ordinary path, then archive this change.
