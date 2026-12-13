## Why

On 2026-11-28 the store-mode migration moved the whole body of every save onto the collection store thread. Routing sends each store-mode write to that thread, and the write's leaf then runs there from its first read to its last piece of advice. The store thread became a wide mutation boundary again. This undid `shorten-mutation-critical-section`, which kept validation and model loading outside the boundary so that only the commit held it.

Three phases of each save now scale with the vault and run on the store thread: the corpus context, the records routing and the vocabulary advice. Saves queue behind each other, so one slow save delays every other save and every read that needs the store thread. The diagnosis of 2026-11-30 found that the time of a slow save goes to work before and after its commit transaction, not to the transaction.

The goal is a save that answers within about a second, and checks that stay fast as the vault grows to the load target of the store load drill (20,000 pages and a hub that 10,000 pages link to).

## What Changes

The first stage is the cheap one. It makes each phase cost in proportion to what changed. It keeps each commit whole on the store thread, so it adds no new concurrency model for the commit. It adds background jobs: a corpus builder, and a drainer that applies the due-state deltas in commit order. The split of a save into a worker preflight and a short store-thread unit is a later stage. It is built only if the measurement still misses the bar after the first stage.

- **Measure first (S0).** The store thread's occupancy is recorded per request and per tick, with sub-spans in the preflight. A served write harness runs both arms of a stage in one job, in halves ordered A1, B1, B2, A2, each in its own warmed process, from one fixed save script, so that the "before" and the "after" use the same instrument. The bars become new rows in the latency contract.
- **Key the corpus context on the store audit log (S1).** Every commit that changes a page's bytes already writes audit rows, and a migration and a rollback write a row without a path. Derivation writes none. The commits that write no row change nothing that the corpus context reads. The key needs no migration and adds no write to a commit. A soundness check gates this step (task 2.1).
- **Advance the corpus context by what changed (S1).** A save reads the pages that the audit log names since the context's point and applies the existing page delta. A disk proof keeps covering Markdown that the store does not own. Today a missed advance falls back to a reconcile of every page row.
- **Build the corpus context in the background (S1).** A background builder reads in bounded snapshots, then re-reads the pages changed during its build, in rounds. A corpus build or reconcile on the store thread is refused with the retryable `MUTATION_WARMING`. The first save never owns a cold build.
- **Build the reply on the worker (S1).** Today the store-thread call wraps the whole of `invoke_command`. S1 moves it inward, so that only the leaf runs on the store thread. The terminal egress filter, the disclosure receipt and the advice blocks run on the request worker, in a served snapshot bound as the writer, so that they decide as the store-thread path does for the owner and for a restricted caller. Reading a stored replay result stays in the leaf, on the store thread; only the filter of the replayed result moves. Reply content does not change, except that a committed save whose filter cannot run (the store is disabled by a rollback, the store is closed, the queued read missed its deadline, or any other failure of the filter or its snapshot) answers `committed: true`, its request id or idempotency key and a withheld mark, never busy. A save that states it committed nothing, and whose reply the store cannot release, answers the retryable busy refusal.
- **Run advice outside the store-thread call (S1).** Every post-commit advisory step runs on the worker after the leaf returns. Steps that write advice state keep their own review-state lock and are never skipped. The vocabulary advice probes instead of waiting. The resolver prime leaves the call. Records routing runs after the commit, in that same served snapshot, so that it decides release as the store-thread path does. The advice still arrives in the save reply. Where the snapshot is busy, or its admission cannot reach the coordinator in time, the filter and the advice run on the store thread instead, and advice that cannot run at all is marked `sync: unavailable` in the reply and the stored outcome, never dropped.
- **Apply the due-state deltas off the store thread (S1).** The store thread appends each due-state delta to a per-vault queue inside the unit that commits it. One background drainer per vault applies the queue in commit order, and a saver writes the projection file, so saves coalesce. The observation family stores the route that the vault owner gets, and each reader filters it under its own claims. The projection records the commits it covers. A delta that fails or dies with its process starts the existing due-state rebuild, which always publishes and then replays the deltas that landed during it. With the switch off, the deltas run in the leaf as before.
- **Split the save only if needed (S2).** The preflight runs on the request worker over one read snapshot that refuses store writes. One short unit runs on the store thread. A stale validity stamp hands the save back to its worker, which revalidates and resubmits until the answer budget runs out. The save then answers the retryable `COLLECTION_STORE_BASIS_MOVED` and keeps its input. A save without a stamp runs whole and never loops on that answer. The leaf declares the split with a flag, never from a list of command names. S2 is later for two reasons. The preflight is CPU-bound and shares the process's GIL, and a vault-global stamp goes stale at every other save's commit, so retries grow with the number of clients.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `hosted-mutation-safety`: a store-mode write's reply is built on the worker, advice runs outside the store-thread call, passes the terminal filter and is marked unavailable when it cannot run, records routing reads the committed revision in a served snapshot bound as the writer, the due-state deltas apply off the store thread in commit order and a lost one is rebuilt, and the store thread's occupancy is recorded per take. For S2 only: a save occupies the store thread for its commit unit, its preflight reads one revision that derivation has reached, a stale stamp returns the save to its worker, a save without a stamp runs whole, and a leaf declares the split.
- `write-path-resilience`: the corpus context keys on the store audit log and advances in proportion to what changed, no corpus build or reconcile runs on the store thread, and (for S2) the store-mode validity stamp keys on a key that derivation does not move.

## Relation to other changes

- `keep-every-write-attempt` (branch `feat/keep-every-write-attempt`) answers every covered save within a budget of 1000 ms behind `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`. Today a store-mode save cannot meet that budget, because its preflight holds the store thread. This change makes the budget achievable and is a prerequisite for turning that switch on by default. It does not change that switch, its wire shape or its kept rows.
- `unify-durable-write-receipts` defines `COLLECTION_STORE_BASIS_MOVED` in an open pull request. Stage S2 depends on it and does not define the code.
- `shorten-mutation-critical-section` states the narrow boundary for file mode. This change restores the same shape in store mode, with the store thread as the boundary.
- `accelerate-durable-write-acknowledgement` owns the result reference. Stage S3 delivers late advice through it.
- `one-write-pipeline` gives every leaf one plan function. Stage S4 uses it to move the remaining leaves.
- `bound-corpus-context-flight-join` bounds a join of a corpus build at 2.0 s, and that bound is on main. A join in this change obeys the smaller of that bound and the answer budget.
- The records-routing fix is a separate pull request on branch `perf/cheaper-saves-on-store-thread`, in progress. Stage S1 lists it and does not duplicate it.

## Impact

- **Code.**
  - `semantic_contract.py`: the context point and the corpus advance, and in S2 the store identity of the validity stamp.
  - `vault_store/read.py`: the audit point and the pages changed since a point, read from the existing audit log.
  - A background corpus builder beside the existing warm-up, and the refusal in `_build_corpus_context_with_census`.
  - `writer_lease.py`: `_collection_store_thread` and `invoke_command` move the store-thread call inward, so that only the leaf runs there. The worker runs the advice closure after the leaf returns. In S2, `_attempt_store_write` chooses the split or the whole path.
  - `collection_store/runtime.py`: the store server's serve and run loops, and in S2 `route`, `call_store_unit` and `read_beside`.
  - `due_state.py`, `vocabulary_delivery.py`, `find.py`: records routing, the advice probe and the resolver prime.
  - `due_state.py`: the projection queue, the drainer and the saver, the owner-level stored route, the covered points and the start check, and the rebuild's replay.
  - In S2: `semantic_writes.py` (`commit_existing`, `commit_creation`) and `command_surface.py` (one boolean on `Command`, beside `busy_intake`).
- **Proof.** `.github/workflows/store-load-drill.yml` gains the write cells and the served write harness. `request_latency_contract.json` gains the bars of task 1.6.
- **Load target.** `openspec/changes/make-vault-store-canonical/design.md` (D13) records the one save rate, 2.4 saves per second sustained per vault at half interpreter load. Above it the one-second answer is not promised, and this change builds no admission mechanism.
- **Users.** Stage S1 shortens the time that each save holds the store thread, so queue waits shrink, but saves still queue behind each other. A save waits for no other save's preflight only after S2. Stage S1 changes no reply content apart from the cut replies, the busy answer of a save that committed nothing, and the three due-state cases below, and a replay returns its advice. That save, such as the same evidence kept again, now says to retry instead of reporting an unknown outcome. In the rare case that advice cannot run, the reply says so instead of omitting it. A committed save whose reply cannot be filtered (a rollback disabled the store, the store is closed, the queued read missed its deadline, or any other failure of the filter or its snapshot) answers `committed: true`, its request id or idempotency key and a withheld mark, never busy and never with a page path. A save made right after a registry, overlay or policy change can answer the retryable `MUTATION_WARMING` while the builder catches up, and the 1% bar limits it. In S2 a save whose stamp keeps going stale can answer the retryable `COLLECTION_STORE_BASIS_MOVED`. Stage S3 would change reply content. The three due-state cases of S1:
  - A restricted caller does not see its own pending observation when the owner's best collection for it is hidden from that caller. The reply names no hidden collection.
  - A due block whose deltas did not apply in time is left out and marked unavailable.
  - While a lost delta waits for its rebuild, due-state reads and coverage say that they are incomplete.
- **Not in this change.** The records-routing fix, the answer budget and its switch (`keep-every-write-attempt`), and the speed of a cold corpus build.

## Open question for the operator

May advice that misses the answer budget arrive by reference or on the caller's next reply, not in the save reply? Agents would see this change, so it needs a real-model proof first.

- (a) Recommended: yes, behind `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`, with a real-model proof. The advice becomes a durable advice intent and is delivered through the result reference of `accelerate-durable-write-acknowledgement`.
- (b) No: the save reply keeps waiting for its advice, and the save answers later when advice is slow.

Stages S0, S1, S2 and S4 do not depend on the answer. Stage S3 waits for it.
