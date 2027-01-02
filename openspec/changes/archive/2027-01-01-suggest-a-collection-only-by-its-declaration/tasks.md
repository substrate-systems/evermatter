## 1. The rule

- [x] 1.1 Split `route` into `route_page` (a whole declaration, or a part with silence about the rest) and `route_turn` (words, as today). Move each caller to the one that fits. Remove the part step's check on distinctive words. The key values and types of a target and the form check stay, because `route_turn` reads them as a subject signal. Leave step 1 with its matched words as it is. Proof: the scenario table of the specification, recall's routing tests unchanged, and one page with the same `signal_version` before and after.
- [x] 1.2 Carry an action only with `matched_predicates`, and remove the failure-shaped gate. Proof: a failure note with a date tag that holds part of a declaration carries no action at any prominence.

## 2. Old entries and coverage

- [x] 2.1 Mark grouped entries with the rule, ignore unmarked ones in the served list, the counts and the recompute, and remove the pre-filter's word branch. Proof: a projection written by the old rule serves no word entry of either kind before a recompute, and a dismissed group stays dismissed after one.
- [x] 2.2 Report `unknown` with a reason and null counts from one shared function, in inspection and the inventory, for collections kept in files (`record_governance.py`) and in the store (`collection_store/writer.py`), and in the inspection's validator. Proof, in both storage modes: neither kind of unknown reports 0 or complete, and the inspection is not dropped.

## 3. Texts

- [x] 3.1 Rewrite the Records guidance, with the proposal after an automatic create and the limit on unit tags, and the bootstrap line on `records_routing`, within the compact payload's limit. Record the meaning of journey f29.
- [x] 3.2 Move the proof for Japanese words to the turn function, and add a declared Japanese page.
- [x] 3.3 Add the user note and rebuild the generated copies.

## 4. Proof and delivery

- [x] 4.1 Prove that a save, the audit and the served list agree on one table of invented pages.
- [x] 4.2 After `declare-collection-capture-methods` archives and the release is installed, check the installed service with invented pages in a separate vault, then archive this change.
  Done 1 January 2027 on release 0.267.0, with throwaway vaults and invented pages: pass in file and store mode.
