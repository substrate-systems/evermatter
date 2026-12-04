# Tasks

## 1. Release N: dark machinery

- [ ] 1.1 Add the frozen `title_fold_v1` and register `exomem_title_fold_v1`, with the native cell-decoding arguments, wherever the native operand function is registered.
- [ ] 1.2 Accept, persist and build `fold` keys with their Unicode version in native plans, outside the declared-index budget.
- [ ] 1.3 Compile the internal `folded_eq` filter against folded keys only, and fold the literal.
- [ ] 1.4 Accept a `title_lookup` declaration without a declared title index, counted as not set up by the exact lookup.
- [ ] 1.5 Add the add-only targeted build trigger, which skips building or failed plans, and record build failure causes in `store_meta`, outside the store head hash and the published-replica evidence.
- [ ] 1.6 Prove that a store with folded plans opens, writes and passes `integrity_check`, and that collections without `title_lookup` keep their plans on a store from an earlier release.

## 2. Release N+1: switch-over

- [ ] 2.1 Derive the folded key from `title_lookup` wherever a native plan forms, including native conversion at create.
- [ ] 2.2 Switch title lookup to `folded_eq`, compare folded forms on recheck, bind the folded title, and refuse a title that folds to empty, and report preparing and failed title indexes with their retry or cause.
- [ ] 2.3 Update the tool, declaration and refusal texts, and run the tool-selection check.
- [ ] 2.4 Exercise case and whitespace variants, a non-folded distinction, residual and escaped titles, a build after upgrade and a failed build through the public tool.
- [ ] 2.5 Measure lookup latency, title-collection write cost, ordinary filtered queries and build duration against the Records load target.

## 3. Delivery

- [ ] 3.1 Update the Records docs and add the user notes.
- [ ] 3.2 Complete independent review and required CI for each release, then publish both through the ordinary release.
- [ ] 3.3 Verify the published wheels and sync and archive the completed change.
