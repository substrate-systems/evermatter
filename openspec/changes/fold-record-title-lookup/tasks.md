# Tasks

## 1. Implementation

- [ ] 1.1 Add `title_fold_v1` and register `exomem_title_fold_v1` wherever the native operand function is registered.
- [ ] 1.2 Derive the folded key for `title_lookup` in the projection plan, carry `fold` in the plan descriptor, and drop the declared-index requirement.
- [ ] 1.3 Compile the internal `folded_eq` filter against the folded key only, and fold the literal.
- [ ] 1.4 Start rebuilds for collections whose derived plan differs from the ready plan, through `backfill_due`.
- [ ] 1.5 Make title lookup require the folded key, compare folded forms on recheck, and bind the folded title in the cursor.

## 2. Proof

- [ ] 2.1 Exercise case and whitespace variants, a non-folded distinction, a rebuild after upgrade, an untouched collection without `title_lookup`, and byte-exact ordinary equality through the public tool.
- [ ] 2.2 Measure lookup latency, title-collection write cost and rebuild duration against the Records load target.

## 3. Delivery

- [ ] 3.1 Update the Records docs and add the user note.
- [ ] 3.2 Complete independent review and required CI, then publish through the ordinary release.
- [ ] 3.3 Verify the published wheel and sync and archive the completed change.
