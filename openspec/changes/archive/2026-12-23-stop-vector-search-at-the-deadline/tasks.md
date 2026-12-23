# Tasks

## 1. Statement vector lane

- [x] 1.1 The matrix load runs once on a background thread with its own connection, catches up before it ends, and a search waits for it until its deadline
- [x] 1.2 The lane asks between release decisions, after scoring, while it reads its hits' metadata and in the member reads that serve only this lane; a cell without a matrix asks between blocks
- [x] 1.3 A cut or skipped lane reports `unavailable` with reason `request_budget`; the exact-candidate check neither replaces this reason nor records a failure
- [x] 1.4 No wider rerun starts after a cut

## 2. After a cut metadata read

- [x] 2.1 Only after `SearchDeadlineReached`, the page fallback keeps to the caller's limit in rank order; a mixed search passes the caller's limit only as the page cap of this fallback

## 3. Reply

- [x] 3.1 `_search_notice` puts the time notice before the warming notice, and after the notices for unreadable pages and recent saves

## 4. Proof

- [x] 4.1 A slow load, a wait for another load and a slow release decision each end in time and name `vector`: hybrid and vector mode, managed and unmanaged reader
- [x] 4.2 A page that the caller may not read never appears when its decision was cut
- [x] 4.3 A category search that is cut reports `request_budget`, not `incomplete_exact_candidates`
- [x] 4.4 A reply whose `budget` names no stage is byte-identical to the reply before the change: compared once with the unchanged code, and kept by a test that compares it with the reply without a budget
- [x] 4.5 A load ends by itself, catches up with every save made meanwhile without a second full load, and the next search uses it
- [x] 4.6 A mixed search after a cut reads no more pages than the caller's limit
