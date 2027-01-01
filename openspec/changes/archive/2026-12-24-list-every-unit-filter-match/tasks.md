# Tasks

Merge after 1 January, when the `search_memory` reply freeze for Rust parity ends.

## 1. Complete list

- [x] 1.1 Add `unit_listing.py`: the cursor, the `more` value, its bounded decode and the reply fields.
- [x] 1.2 Add a keyset seek and a candidate count to the store's unit query, on the same snapshot.
- [x] 1.3 Serve the listing's page from the bounded exact read and from the whole-plan read, keyword and filter-only orders only.
- [x] 1.4 Ask for the list only from `search_memory`, for an unrestricted caller without a projection runtime; refuse a `more` value the search cannot continue.
- [x] 1.5 Make the first line an outcome, and put the call for the next page in `next_action`.

## 2. Proof

- [x] 2.1 Tests: the total and the first page of a cut list; paging past 100, each unit once, in order; a keyword query's exact total; hybrid and vector searches give no total; a page after a save continues after the last unit shown and says so; a value from another search, a nested, an oversized and a garbage value are refused; a guest and the `find` tool keep their reply; the value passes the credential scrubber.
- [x] 2.2 Measure page 1 and page 2 against the plain search on synthetic vaults of two sizes; keep the numbers out of the repository.
- [x] 2.3 After merge, sync this change into the canonical specs and archive it.
