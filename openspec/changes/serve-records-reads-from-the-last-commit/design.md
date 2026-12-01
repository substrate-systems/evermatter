## Context

Checked against main at b0d1f05ff. A statement marked "(inferred)" comes from reading the code and has not been run. The tasks verify each one.

How a store read runs today:

1. `_collection_store_thread` in `writer_lease.py` classifies the invocation. A write goes to the store thread. A read takes the snapshot route (`StoreServer.read_beside`) in two cases only. One is import status. The other is `record_memory` with `action="query"` that names no view, typed query, item key, aggregate or timeline, asks for no agent history, finds competing work on the store thread (`has_competing_work`), and comes from a principal that `records_snapshot_principal` admits. Every other read calls `StoreServer.call(read_only=True)`.
2. `StoreServer.call` appends the read to one FIFO queue. The store thread takes one request at a time and runs it to the end. A read that the thread has not taken within the mutation timeout (5 s by default) is refused `COLLECTION_STORE_BUSY`.
3. `StoreServer._read_beside`, in its Records mode, falls back to that queue at each of these exits:
   - Access rules that exclude paths, or a release policy that is not empty;
   - a principal that `permits_records_snapshot` rejects (a delegated authorization session, lifecycle markers, or source access that is not unrestricted);
   - no admitted writer (bootstrap, a lease released while idle, a fenced writer);
   - a collection that the routing proof does not select;
   - no free query reader (`QUERY_BUSY` from `query_snapshot`);
   - a collection that `records_snapshot_eligible` rejects (not a summary, derived, typed-v1, or with held candidates);
   - `RecordsSnapshotIneligible` raised inside the query: projected or inferred links, system fields, an unproved uniform release, a whole-collection adapter read, or a borrow of the link index.

The store thread holds nothing that a read needs. The rows are in SQLite under WAL, and a reader sees the last commit while the writer works. `SnapshotHandle` stands in for the writer: bound through `preview_store`, it lets the governance code take its `bound_writer` branches, and it refuses every write. Import status, title resolution, the page decisions of `collection_store/preview.py` and the Records snapshot route already read this way.

**The real problem.** Reads route to the writer by default. The snapshot route is an exception with many exits, and each exit leads to a queue that a busy writer turns into a refusal. The FIFO, the timeout and the single thread are right for writes: they serialize commits and bound an acknowledgement. They are wrong for reads.

Terms used in this change, each with one meaning:

- **Store thread:** the one thread per vault that runs store writes (`StoreServer`).
- **Queue route:** a read run on the store thread through `StoreServer.call`.
- **Snapshot route:** a read run on the request's own thread over one snapshot of the store's last commit, with a snapshot writer bound.
- **Snapshot writer:** a `SnapshotHandle` bound as the writer. It reads the pinned commit and refuses every write.
- **Exit:** a condition under which the snapshot route hands a read to the queue route today.
- **Exit class:** a group of exits that move to the snapshot route together (D5).

## Goals / Non-Goals

**Goals:**

- No read is refused, and no read waits, because a write, a maintenance job or a tick occupies the store thread.
- Every read releases exactly what the Access rules and release policy permit at the commit that it read.
- The Records load target holds while the store thread is held.

**Non-Goals:**

- Shorter store-thread work for writes. `keep-saves-off-the-store-thread` and the maintenance-job unit fix own it.
- A faster restricted read over a large collection.
- A read of a derived collection while its rows rebuild.
- Page reads. `read_page` does not route to the store thread, and the page decisions of `collection_store/preview.py` already read beside it. Only the filter rechecks of D5 queue today.

**Load target and latency budget.**

- Records: a collection of up to 100,000 rows. A filtered page with a limit of 100 or less at p95 within 300 ms at 5,000 rows and within 1 s at 100,000 rows. Import status at p95 within 250 ms while an import runs. These come from "Records records its load target" in `openspec/specs/records/spec.md`. The paired MCP read profile in `request_latency_contract.json` (`mcp-read-paired`) sets a sandbox p95 target of 100 ms for `records-query`.
- Vault: 20,000 pages and a sustained 2.4 saves per second (`make-vault-store-canonical`, D13).
- This change adds one condition: the Records bounds hold in a contended cell in which one request holds the store thread for the whole cell.
- Cost per read: the page (at most 100 rows), the release proofs of the page's contributors, and a held-candidate census charged to the Records row-visit allowance (100,000 visits, `PROFILES["records"]`). No step visits every row of a collection to route or admit a read.
- **Old debt, reported, not added.** A restricted read whose release differs by row decides it over every released subject of the collection (`OperationAuthorization.authorized_rows`), bounded only by the row-visit allowance. This change moves that work off the store thread and adds none. An indexed release predicate would fix it, in a later change.

## Directions weighed

1. **Widen the snapshot gate one exit at a time** (amend `read-records-during-store-contention`). Cost: one bespoke proof per exit. Risk: low per step. It keeps the queue as the fallback, the competing-work check (which races with the take) and the command-name predicate. Every shape and principal outside the gate stays refused while the store is held, so it never reaches "never".
2. **Make the store thread short and fair.** Cut every long write into units, give reads a priority lane, and let a queued read wait as long as its budget. Cost: spread over every long write path, open-ended. Risk: each new long unit regresses it. A read behind a unit longer than its wait is still refused. Each waiting read also holds a request worker, so a long hold can exhaust the worker pool. Writes need the units anyway, but this direction cannot make a read never refused.
3. **Reads never route to the writer** (chosen). Cost: the largest single piece of work, but on a mechanism that exists. Risk: a release that differs under the snapshot writer. The differential test (D3) and the release recheck (D4) control it. Leaves refused: only causes that do not depend on store-thread occupancy (D8).

Direction 3 is the only one in which "never refused because the store is held" holds by construction: no read waits on the store thread, so no occupancy, however long, can refuse it. Directions 1 and 2 make refusals rarer. Also rejected: a published read replica. It is staler than the WAL snapshot, adds a copy to keep current, and needs the same release equivalence.

## Decisions

### D1. A read never queues on the store thread

- `_collection_store_thread` sends every read-only invocation (`_invocation_reads_only`) that routing sends to a store to `StoreServer.read_beside`. It never calls `StoreServer.call` for one.
- The route does not depend on `has_competing_work()`. An idle store takes the same route, so every read exercises one route, and no race between the check and the take remains.
- The `records_query` predicate (one command name, one action and a list of argument keys) is removed. The decisions that it made by shape move into the read body, which knows the query plan. The change adds no command-name list. The command names in `_STORE_COMMANDS` and the `find_title` and `describe` cases of `route_with_proof` are old debt (registry rule C6), reported here and not changed.
- At the end (S4), `StoreServer.call(read_only=True)` raises a programming error. That check makes the rule hold for every later caller.
- Writes, record requests and units keep the store thread.

### D2. One snapshot route for every store read

The Records mode of `_read_beside` becomes the route for every store read:

1. Wait out a store handoff up to the read's acceptance deadline (`_await_admission`), as today.
2. Open a query snapshot: one reader, one pinned commit, bounded temporary storage. A read that does not use the query engine opens a pooled reader in one transaction instead.
3. Bind the snapshot writer for the whole read through `preview_store`, with the policy snapshot and the ownership read scope.
4. Release the writer checkout, so that a sourced append can take the writer while the read runs.
5. Run the body that the store thread runs today.
6. Release under D4.

Inventory, `describe`, `inspect`, title lookup and Planning reads take this route too, and release the checkout before the body. They do not use the generic mode of `_read_beside`, which keeps the checkout for the whole body, because a held checkout makes `source_metadata_writer` refuse a sourced append (inferred: task 2.3 confirms that this is the only conflict). The generic mode stays for its present short callers: import status, title resolution, page decisions and background reads.

### D3. The snapshot writer decides as the live writer

**Invariant.** For a commit C and a principal P, a read over the snapshot releases the rows, fields, counts and withheld marks that the queue route releases at C for P.

- The snapshot writer stays bound for the body and the release. A read never runs unbound, so `restricted_release_filter`, `owner_only_aggregate`, `release_decision_context` and `routing_visibility` take their `bound_writer` branches as on the store thread.
- The snapshot writer refuses every write. A read path that writes to the store is a defect of that path. The write moves out of the read, into an owed tick or a short unit for the write alone. The read never moves back onto the store thread.
- **Proof: the differential test.** It runs one case through both routes at one pinned commit and compares the normalised result and the disclosure receipt outcomes. It has one case per behaviour that differs, not the full cross product: each principal class (owner; owner with a release policy; caller restricted by Access rules; delegated authorization session; vault with lifecycle markers) on each shape where the code branches (D5). An exit class moves only when its cases pass. The test is a migration aid. It leaves with the queue route in S4, and the behaviour tests stay.

### D4. Release rechecks what the read decided on

The read decides at C. Before it returns a page, as `admit_disclosure` in `invoke_command` does today for the owner, it:

1. verifies writer authority (`verify_release_writer`, `pin_release`, `admit_release`);
2. rechecks the release policy, the Access fingerprint of its own decision and the lifecycle markers;
3. rechecks the selected contributors;
4. commits the disclosure receipt (`emit_boundary_receipt`) while the pin holds.

A restricted read rechecks the fingerprint that its decision used, not the owner's empty-policy proof. A change withholds the page. One fresh snapshot shares the original budget, and a second change answers the existing retryable refusal.

### D5. Each exit class and how it moves

| Exit class | Why it needs the queue today | On the snapshot route |
|---|---|---|
| Held candidates | The release must decide the held rows too, by a census that the owner's uniform release proof does not cover. | Run the census charged to the row-visit allowance, as `_queued_held_subjects` does for a queued read. No schema change. |
| Inventory, `describe`, `inspect`, title lookup, Planning reads | Routing never tries the snapshot route. | D2. |
| Owner shapes inside the query: an unproved uniform release, a whole-collection adapter read, system fields | The owner fast path cannot name the release. | Take the ordinary release path on the snapshot, under the Records allowance. |
| Projected or inferred links, a borrow of the link index | Link evidence can come from a later publication or a walk of the disk. | Read that evidence live, as the queue route does. The store thread does not serialise it either. Release each target by the same per-target check. |
| A release policy that is not empty, Access exclusions, source access that is not unrestricted | The release proof exists only for a uniform owner release. | Run the per-row release on the snapshot under the Records allowance. Recheck under D4. |
| Delegated authorization session | Field resolution after the session expires can need import history. | Read the import history from the snapshot, which holds it. |
| Lifecycle markers | The check can need receipt history. | Read the receipt store as the queue route does. It is outside the collection store on both routes (inferred). |
| Typed-v1 storage, typed queries, saved views, aggregates, timelines, named rows, agent history | The gate excludes them. | Run the same body on the snapshot. |
| Derived collections | Their rows live in the derived file. | Read it with its progress record (`SnapshotHandle.derived_progress`). A member that lags reports its progress and is never shown as current. |
| Filter rechecks (`filter_withheld_entries` in `governance/egress.py`) | They call `StoreServer.call`. | Use `read_beside`, as `preview._request` does. |
| No admitted writer | The store thread's checkout takes the lease again. | Wait for admission within the acceptance deadline. When the store thread is idle and the lease was released, ask it for an empty admission unit, which it takes at once. The read body never queues. |
| No free query reader | The queue serialises the read. | D6. |

Each exit records its reason as a fixed label in the read's span. The labels are a closed set that the code defines next to each exit. They describe this protocol, not vault data.

### D6. Reader capacity

- `query_snapshot` caps the query readers per store (two today). The cap stays a bound: each reader holds a WAL snapshot and up to the Records temporary allowance in memory.
- The cap comes from the runtime resource policy (`runtime_resources.resolve_policy()`), as the number of sync workers does, within the cell memory bound. The default stays two until the drill shows reader waits past the budget.
- A read waits for a reader in FIFO order within its acceptance deadline, and holds nothing else while it waits.
- One client holds at most half of the readers, and at least one, as `call_record_request` limits acquisition workers per client.
- A read with no reader at its deadline answers `QUERY_BUSY` with a retry hint. The store thread is never the fallback.

### D7. WAL bound

An open snapshot keeps the WAL from resetting. A read on the store thread never overlapped the checkpoint, which runs on that thread between requests. Snapshot reads can overlap without a gap and hold the WAL past `CHECKPOINT_WAL_PAGES`. So while frames past the limit wait on reader snapshots, the reader gate opens no new snapshot until the current readers end and the checkpoint resets the WAL. The Records budget bounds that pause. A read waits through it and is never refused for it.

### D8. What a read can still answer instead of rows

Each answer is retryable or a stated status. None depends on how long the store thread is occupied.

- `QUERY_BUSY` with a retry hint: no query reader frees within the deadline (D6).
- The store's unavailable refusal with its reason, such as `COLLECTION_STORE_UNAVAILABLE`: the store is not open, or a takeover is still pending at the deadline.
- `COLLECTION_STORE_BUSY` that names a store handoff: a lease handoff outlasts the deadline. A handoff moves the lease between processes. It is not a write or a job.
- The existing retryable release refusal: authority or contributors changed twice during one read (D4).
- The existing cost refusals of the Records allowance.
- `QUERY_REBUILDING` with progress: a derived collection's rows rebuild from its import log, so no complete committed rows exist to serve.

### D9. A read says when accepted saves are not in its answer

A snapshot read includes every acknowledged save, because a save is acknowledged after its commit. It cannot include a save that the write intake accepted and has not applied. When such saves exist, an owner's read adds one line to its outcome: that saves are still being applied and may be missing, with their count, capped at 100. Its diagnostics name the commit that it read. The count is one bounded query over the intake's open states, which the index `intake_state` covers. Only a principal with unrestricted access sees the line, because the count describes the owner's activity. The intake accepts saves only from the owner without a delegated session. This decision waits for the operator's answer (proposal).

### D10. Reuse and maintenance cost

- **Reused:** the Records snapshot route of `read-records-during-store-contention`, `SnapshotHandle`, `preview_store`, `read_served`, the release pins, `_queued_held_subjects`, `preview._request` and the existing exit refusals. SQLite WAL snapshots do the isolation. No library or service does this governed release, so no external option applies.
- **Custom work:** the routing rule, the move of each exit class, the reader gate with its client share, the WAL pause, the outcome line and the differential test.
- **Maintenance:** during S1 to S3 two routes exist. After S4 the store thread has no read path, and every read has one route. The cost that stays is the release recheck on every read.

## Migration

The stages ship in order. Each stage changes release decisions, so each stage gets two independent reviews.

- **S0, instrument and proof.** Record the route and the exit reason of every store read. Write the acceptance test, failing on main. Build the differential test. Add the contended and idle Records cells to the drill, and record the "before".
- **S1, the owner.** Route every read by its read classification. Move held candidates, inventory, `describe`, `inspect`, title lookup, Planning reads and the owner's exits inside the query. Handle a lease released while idle. An exit class that has not moved still queues and records its reason.
- **S2, restricted principals.** Move the release policy, Access exclusions, source access that is not unrestricted, delegated sessions and lifecycle markers.
- **S3, the other shapes.** Move typed storage and queries, saved views, aggregates, timelines, named rows, history, derived collections and the filter rechecks.
- **S4, close the queue to reads.** `StoreServer.call` refuses a read-only body. Delete the fallback to the queue, `has_competing_work` where nothing else uses it, and the differential test.

**Failure modes and their control:**

- A release differs under the snapshot writer: the differential test gates each class, D4 rechecks at release, and each stage gets two independent reviews.
- A read path writes to the store: the snapshot writer refuses with `COLLECTION_STORE_SNAPSHOT_READ_ONLY` in the differential test. That class stays on the queue until its write moves out of the read.
- The WAL grows under continuous reads: D7, and a drill bar.
- One client takes every reader: the client share of D6.
- Reads on request workers take interpreter time from the store thread, because both share one GIL: the drill measures contended save latency with the read mix against the bars of `keep-saves-off-the-store-thread`.
- The snapshot route costs more on an idle store, for example a coordinator sample at release where coordination is on: the idle cell compares p95 before and after. The fix is a cheaper route, not idle reads on the queue.
- Rollback: the change touches code only. A release rollback restores the queue route. No stored data changes.

## Proof

- **Acceptance, the highest-level check.** One service test on a disposable store-mode vault. A request holds the store thread, as a long job does, until the test releases it. The mutation timeout is short, so that the queue route would refuse within the test. While the store thread is held:
  1. the owner's `query_records` on a collection with a held candidate returns the rows it returns on an idle store;
  2. a caller whose Access rules withhold some rows gets the rows, counts and withheld marks that it gets on an idle store, and its disclosure receipt commits;
  3. neither read is refused, and the holding request is still running when both return.
  It replaces `test_a_contended_records_query_leaves_held_candidates_on_the_store_route`, which asserts today's refusal.
- **Differential test**, per exit class (D3).
- **Drill.** A contended Records cell in `.github/workflows/store-load-drill.yml`: one request holds the store thread for the whole cell, saves arrive at 2.4 per second, and 8 clients read. Bars:
  - zero reads refused `COLLECTION_STORE_BUSY`;
  - zero reads on the queue route after S4, and the count by exit reason before;
  - filtered pages within the Records bounds at 5,000 and 100,000 rows;
  - the reader wait, reported at p95;
  - WAL frames held by open snapshots at or under `CHECKPOINT_WAL_PAGES` at the end of the cell;
  - contended save latency within the bar of `keep-saves-off-the-store-thread`.
  An idle cell reports the same Records bars before and after. Paired arms are compared by the per-case difference with a bootstrap interval, as `keep-saves-off-the-store-thread` (D6) does. An interval that includes zero is "no change".

## What would change this design

- **A class whose release needs a store write.** Its write moves into a short unit. If no such split exists, that class keeps a bounded queue wait, and the change states that it can still be refused.
- **Reads push contended save latency past the bars of `keep-saves-off-the-store-thread`.** Lower the reader cap, or run reads in a process pool.
- **The idle snapshot route misses the Records bounds after it is made cheaper.** Idle reads then go to the store thread with a wait bounded by the read budget.
- **The WAL pause makes reads miss the Records bounds in the drill.** Shorten the read allowance, or checkpoint more often.

## Open questions

**For the operator (one):** whether an owner's read says that accepted saves are not yet in its answer (D9). The proposal states the options and the recommendation.
