## 1. The rule

- [ ] 1.1 Split `route` into `route_page` (a whole declaration, or a part with silence about the rest) and `route_turn` (words, as today). Move each caller to the one that fits. Remove what no caller needs: the key values and types of a target, the form check, the row words for a saved page. Proof: the scenario table of the specification, and recall's routing tests unchanged.
- [ ] 1.2 Read unit tags into the `tags` facet, at save and in the audit. Proof: both give the same facets for one page.
- [ ] 1.3 Carry an action only with `matched_predicates`, and remove the failure-shaped gate. Proof: a failure note with a date tag that holds part of a declaration carries no action at any prominence.

## 2. Old entries and coverage

- [ ] 2.1 Mark grouped entries with the rule, ignore unmarked ones in the served list, the counts and the recompute, and restrict the pre-filter to declarations. Proof: a projection written by the old rule serves no word entry of either kind before a recompute, and a dismissed group stays dismissed after one.
- [ ] 2.2 Report `unknown` with a reason and null counts, in inspection, in its validator and in the inventory. Proof: neither kind of unknown reports 0 or complete, and the inspection is not dropped.

## 3. Texts

- [ ] 3.1 Rewrite the Records guidance, the text for creating a collection and the bootstrap line on `records_routing`, within the compact payload's limit. Record the meaning of journey f29.
- [ ] 3.2 Move the proof for Japanese words to the turn function, and add a declared Japanese page.
- [ ] 3.3 Add the user note and rebuild the generated copies.

## 4. Proof and delivery

- [ ] 4.1 Prove that a save, the audit and the served list agree on one table of invented pages.
- [ ] 4.2 After `declare-collection-capture-methods` archives and the release is installed, check the installed service with invented pages in a separate vault, then archive this change.
