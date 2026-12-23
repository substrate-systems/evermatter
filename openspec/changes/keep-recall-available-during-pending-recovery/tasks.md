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

- [ ] 5.1 Return the active after hashes with the pending footprint, also on overflow; verify that two different waiting hashes of one path give no hash.
- [ ] 5.2 Release waiting pages to the word lanes inside the retained view. Two tests in `tests/test_pending_catalogue_current.py` fail until this task is done, and the module text names them; verify that all tests of the module pass and then remove that notice.
- [ ] 5.3 Keep the full footprint for vector, image, graph, unit-vector, reference and redaction consumers; verify with a released page whose vectors and edges hold an older text.
- [ ] 5.4 Verify with a restricted caller that a waiting private page changes no hit, count, notice or diagnostic, released or not.
- [ ] 5.5 Verify on 21,000 generated waiting pages that the proof opens no page file and runs one statement per search.
- [ ] 5.6 Measure, in the `large-import` rehearsal, the longest time that a filed page waits for its word-index row. If a whole-catalogue pass during filing makes that longer than the rehearsal allows, change the rule in `live-index-freshness` that lets a frozen scope start that pass; do not weaken the proof of 5.2.

## 6. One check for each batch

- [ ] 6.1 Complete the next components of a pass's own batches in that pass; verify with more batches than the fan-out memory holds that each fan-out runs once, and that a new save is still claimed in the next pass.
- [ ] 6.2 Reuse the pass's file guards for later claim rounds and completions; verify one hash per file and pass, and an edit between proof and completion.
- [ ] 6.3 Hand pages to the semantic queue with the fan-out and ask the durable queue before a proof is rebuilt; verify the restart case and a batch larger than the proof cache.

## 7. Delivery and installed acceptance

- [ ] 7.1 Run independent adversarial review and scoped integration checks; verify exact current content, privacy, and full delivery CI.
- [ ] 7.2 Coordinate managed release and rollback; verify real recall and coverage through the shared canary under natural concurrent traffic.
- [ ] 7.3 Synchronize and archive the completed change through OpenSpec; verify strict validation before and after archival.
  `serve-lag-after-warm-proof` archived first and changed the same recall-read-path requirement. This change's `MODIFIED` block now carries that change's scenarios "A warm that proved its catalogue serves a later lag" and "A warm that has not proved its catalogue still refuses"; keep them when this block is next edited.
