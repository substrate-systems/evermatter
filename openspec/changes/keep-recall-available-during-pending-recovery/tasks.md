# Tasks

## 1. Custody footprint

- [ ] 1.1 Add complete validated path snapshots and the active-row index; verify unsafe lineage still refuses and overflow avoids body reads.
- [ ] 1.2 Check query plans with retired history and active backlogs; record their separate metadata costs.

## 2. Servable pending coverage

- [ ] 2.1 Add degraded overlays and fresh footprint fallback; verify one bad page and sustained writes preserve unaffected recall.
- [ ] 2.2 Move retirement off reader threads; verify recall performs bounded hydration without component-retirement work.
- [ ] 2.3 Apply suppression before ranking and caching across retrieval consumers; verify overflow, tombstones, units, and widening.
- [ ] 2.4 Retain one catalogue during selection; verify concurrent publication preserves membership, eligibility, rows, statistics, and nested request isolation.
- [ ] 2.5 Close selection before provider work; verify cheap cache hits, exact byte hydration, retained pending evidence, widening order, independent strict readiness, and publisher recovery.

## 3. Reference and disclosure boundaries

- [ ] 3.1 Preserve blocked mappings through reference projection; verify stale references cannot return and unresolved identity stays explicit.
- [ ] 3.2 Reuse coverage warnings and current release checks; verify restricted callers reveal no hidden pending paths or counts.
- [ ] 3.3 Separate redaction ownership from current mappings; verify optional citation and pointer omission, honest coverage, hidden twins, moves, budgets, and strict authority.

## 4. Service-owned recovery

- [ ] 4.1 Recover ready live supersession without resetting healthy backoff; verify the moved-path reproduction and fair retry rotation.
- [ ] 4.2 Retire completed custody through targeted worker snapshots; verify restart and overflow recover without foreground requests.
- [ ] 4.3 Repair proven committed stranded work through existing owners; verify bounded retries preserve unproven transactional demand.
- [ ] 4.4 Replay deletions through the removal owner; verify tombstone-only and mixed batches recover after canonical-delete crash cuts.

## 5. Search during a large import

- [x] 5.1 Return the active after hashes with the pending footprint as `PendingVisibilitySnapshot.after_hashes`, a mapping from path to the after hash of its newest active save, or to null when that save deletes the page. The newest save is the one with the highest store sequence. Return them also on overflow and from a path-only snapshot. Verify that the newest of two waiting saves decides when both have the same creation time and the batch ids sort the other way, that a newer deletion gives null, and that the fallback after a lost fence uses the hashes of its own snapshot.
- [x] 5.2 Make the narrowed copy in `find` over the retained view, and give it to the word lanes, hydration, filters and browse in `find.py` and to BM25 in `find_candidates.py`. Four tests in `tests/test_pending_catalogue_current.py` fail until this task is done, and the module text names them; verify that all tests of the module pass and then remove that notice. Verify also that hybrid search finds a released page by an inflected form that only the stemmed lane matches.
- [x] 5.3 Subtract the full footprint from the paths of the page-vector and image lanes, and the released pages from those of the unit-vector lane, before they take the best rows, keep it in `score_listed`, and from the graph's seeds and results. Verify with a released page whose vectors, units and edges hold an older text that they give it no rank, score or excerpt, that the unit lane still returns the units of other pages, and that a waiting page that the overlay holds is still found by the meaning of its unit.
- [x] 5.4 Verify with a restricted caller that a waiting private page changes no hit, count, notice or diagnostic, released or not.
- [x] 5.5 Verify on 21,000 generated waiting pages that the proof opens no page file and looks each path up at most once in a search. Give the caller's published verdicts the narrowed copy; verify that a second search of a restricted caller decides only the pages that are not released. Record the time of the comparison; if the wide rows dominate it, read only the path and the hash.
- [x] 5.6 Call `retry_payload_commits` in the loop of the derived worker before it reads the clock for its pass, with a wait of five seconds at most that ends on the stop signal. Write a row when the file's hash differs from the row's `content_hash`, and pass `record_payload_commit` every page that filing writes again too: a Source that gained a path, a draft note with its Source, and the pages of a kept transcript. Let the row writes and duplicate lookups of one `file` call share one wait of 30 seconds. Verify that a filed page whose filing missed the write barrier has its row after one turn of the loop, with no later save, while a whole build runs; that a held barrier takes nothing from the pass's dispatch window; that a stop during the wait ends the worker within two seconds; that a turn with nothing owed opens no page; and that a `file` call of several batches waits for a busy index once.
- [x] 5.7 Join the parts in one test: the real `file` operation files a folder with text files and a duplicate image while more pages wait than the limit. Each filed text file is found by its own word, the image's word returns only the Source that already held it, and a hit without a `ref` opens by its path. A later `file` call then files another copy of that image: its Source gains the path and stays found, also when the inline write of its row misses the barrier. A hit on a unit of a released page keeps its `unit_ref` in the reply of `search_memory`.
- [x] 5.8 Give a request that takes no waiting page into account the same overlay class as every other request, and leave the waiting pages out of both lists that start the graph search. Verify in a store-mode vault, and for an offline caller whose custody cannot be read, that a relation filter, the relations of a page, a dimension filter and searches by word and meaning answer. Verify with a frame of a waiting page, above and below the hydration limit, that no page is found by an edge of the older text.
- [x] 5.9 Release waiting pages in one place in `find`, and only for a search that reads no graph edge of its hits; a caller asks for it with `released_out`. Mark the reply of an offline caller whose custody cannot be read. Verify with one table over all listed readers of edges, for a kept, a dropped and a new relation: above the limit no answer changes when the word index takes the newest text, below the limit the known gap is as before, and with nothing waiting each reader finds the edges. Verify that a plain search in keyword and hybrid mode finds the page above the limit.

## 6. Delivery and installed acceptance

- [ ] 6.1 Run independent adversarial review and scoped integration checks; verify exact current content, privacy, and full delivery CI.
- [ ] 6.2 Coordinate managed release and rollback; verify real recall and coverage through the shared canary under natural concurrent traffic.
- [ ] 6.3 Synchronize and archive the completed change through OpenSpec; verify strict validation before and after archival.
  `serve-lag-after-warm-proof` archived first and changed the same recall-read-path requirement. This change's `MODIFIED` block now carries that change's scenarios "A warm that proved its catalogue serves a later lag" and "A warm that has not proved its catalogue still refuses"; keep them when this block is next edited.

## 7. Later, each when its condition holds (not in this delivery)

- [ ] 7.1 (later) When the rehearsal's census finds a late row: keep the catch-up going during an import. Write two tests first. In the first, an import rewrites a shared page during the last step of a catch-up, after a complete round without it. In the second, a save makes the proof fail and a watcher batch covers it before the lag is read again. Both must end without a whole build. Verify that the guards in `tests/test_catch_up_during_import.py` still pass.
- [ ] 7.2 (later) When the number of pages without usable vectors does not fall in the rehearsal: complete the next components of a pass's own batches in that pass, and reuse its file guards (task 8.2 did the hand-over). This then ships before the release. Verify one fan-out for each batch and one hash for each file, an edit between proof and completion, a restart, and a new save in the next pass.

## 8. Pace of a large import

- [x] 8.1 Check only the rows of the pending footprint that differ from the last whole read, and take no second snapshot above the hydration limit. Verify after a new save, a second save, a deletion and a new page that the kept view equals the view of an empty process, with the same released pages; that one more save checks its own rows only; that a changed row and another managed root are checked again; and that a save during the read is known to the next request.
- [x] 8.2 Hand the pages of a batch to the vector queue once in a process, and prove only from its first unfinished page. Verify one hand-over and one page proof for each further call; that a lost queue row is put back; that a page which loses its proof again holds the batch back; and that a restart, a newer save of a page and another serving vector file each start as they must.
- [x] 8.3 Let the live queue of a file-mode vault take vectors from the file that a rebuild fills. Verify that a page which the rebuild holds is encoded no second time; that a changed text is encoded; that another or an unknown space gives nothing; that an unreadable file costs an encode only; that both readings share one allowance; and that the rebuild's file is not changed.
