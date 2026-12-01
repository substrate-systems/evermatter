# Tasks

## 1. Implementation

- [x] 1.1 Add `records_digest` with rows for the four strong routes, header-only reach otherwise, non-link schema-order fields, last-write order with write times, a wall-clock deadline, and a shared snapshot that leaves a reader slot free.
- [x] 1.2 Attach the block after `subject_records` and the reserved `next_action`, inside `max_chars`, and render it in the hook renderer.
- [x] 1.3 Add the block budgets and scan bound to the activation conventions registry and register the `working_set.records` span.
- [x] 1.4 Report the block and entry states, totals, truncation and the lead sentence, with the surface's call spelling and matching order.

## 2. Proof

- [x] 2.1 Exercise strong and weak reach, string-only and dateless collections, withheld or link keys under hashed and ordered schemes, store-held reads, withheld rows and fields, hook rendering, slot contention, and busy, deadline and spent-budget states.
- [x] 2.2 Add the statement-count test.
- [ ] 2.4 Measure the block and recall latency before and after against the load targets.
- [ ] 2.3 On a real subscription model, check that the agent states the served status and queries a header-only collection before answering.

## 3. Delivery

- [x] 3.1 Update the tool description, the shipped skill and the docs, and add the user note.
- [ ] 3.2 Complete two independent review passes and required CI, then publish through the ordinary release.
- [ ] 3.3 Verify the published wheel and sync and archive the completed change.
