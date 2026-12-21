# Tasks

## 1. Design

- [ ] 1.1 Settle the open points in `design.md`, then pass a blind critic over the proposal, design and spec delta.
- [ ] 1.2 Replace the join placeholder with a full design and requirement, and pass its own blind critic before the build.

## 2. Reference integrity

- [ ] 2.1 Red: `unique` (normalised value, unresolved value, hidden row, warming index, revise over duplicates) and `on_retract` (authority, retract and natural-key update refused, unreadable referrers unnamed).
- [ ] 2.2 Implement in `structured_collections.py`, `collection_store/writer.py` and `record_governance.py`.

## 3. A typed path as one SQL join

- [ ] 3.1 Red, then implement: a typed filter, select or order through a declared reference runs as one SQL join under the caller's view (Kleene NULLs for an unresolved hop, `combined` from one aggregate, keyset continuation), analytics row pages on the join path, and a QUERY_TIMEOUT or analytics-select refusal that names the route that works; measure a synthetic vault of invented collections before and after.

## 4. Delivery

- [ ] 4.1 Run the scoped suites, the strict OpenSpec gate and the privacy gate; open the PR; independent review; merge.
- [ ] 4.2 Release through the ordinary path, then archive this change.
