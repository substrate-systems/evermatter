# Tasks

## 1. Design

- [ ] 1.1 Pass a blind critic over the proposal, design and spec delta, with the join design as built and the rulings on the open points.

## 2. Reference integrity

- [ ] 2.1 Red: `unique` (normalised value, unresolved value, hidden row, warming index, revise over duplicates) and `on_retract` (authority, retract and natural-key update refused, unreadable referrers unnamed).
- [ ] 2.2 Implement in `structured_collections.py`, `collection_store/writer.py` and `record_governance.py`.

## 3. A typed path as one SQL join

- [ ] 3.1 Red, then implement: a typed filter, select or order through a declared reference runs as one SQL join under the caller's view (Kleene NULLs for an unresolved hop, `combined` from one aggregate, keyset continuation), analytics row pages on the join path, and a QUERY_TIMEOUT or analytics-select refusal that names the route that works; measure a synthetic vault of invented collections before and after.

## 4. Who refers to a row

- [ ] 4.1 Red, then implement `referred_by` on a row read: readable referrers with counts, an unreadable referrer adds nothing, `counting` while the index warms, a bounded list.

## 5. Carried from make-collections-relational's review

- [ ] 5.1 Decide saved-view withholding on the resolved manifest path, not the caller's spelling.
- [ ] 5.2 Assert in the five-long-views ledger test, at the room where views-first loses, that the newest rows stay and `views_left` is 5.
- [ ] 5.3 Route every egress of collection manifest text through one release point, so a new egress cannot skip saved-view withholding.

## 6. Delivery

- [ ] 6.1 Run the scoped suites, the strict OpenSpec gate and the privacy gate; open the PR; independent review; merge.
- [ ] 6.2 Release through the ordinary path, then archive this change.
