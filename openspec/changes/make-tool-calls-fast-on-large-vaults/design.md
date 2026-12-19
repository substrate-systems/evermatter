## Context

One worker process serves MCP requests for a vault and runs its background work. The background work covers:
- the store thread's maintenance ticks and derivation;
- the periodic sweep;
- the derived drain;
- embedding inference;
- replica publication;
- the matrix catch-up;
- the review pass;
- fixity and media scans.

The store keeps one writer. The writer lease and the vault boundary enforce it, and `docs/agent-guidance/live-cell.md` treats an out-of-process writer as a hazard.

The full matrix load and the working-set and query-resolver warm-ups use `foreground_priority.bulk`. Matrix catch-up runs before the full load's bulk scope. The store thread uses `yield_to_foreground` and `_tick_may_start`. Task 3.4 separates work outside yield points, waits that reach their limit, and passes that resume because a request waits for bulk work. Background media eviction yields between candidates and rechecks disk pressure before removing a copy. Four costs motivated this change.

1. **A read's own work.** The call ledger records each span's CPU on its own thread. Lexical scoring, the semantic masks and session-start context each spend more than a sub-second answer allows.
2. **Lock waits inside store-thread units.** Derivation already slices each turn by time and sizes its batches from the measured cost per page. But a commit hook, `find.on_store_commit`, takes `_RESOLVER_LOCK` on the store thread. While another thread holds that lock, a one-page unit waits. Every save queued behind it waits too, and the wait is counted into the cost per page, which shrinks later batches.
3. **Whole-vault work.**
   - If the resident maps are unavailable, the query resolver rebuilds `WikilinkResolver` under `_RESOLVER_LOCK`. Readers can wait on that lock.
   - In store mode, `_kb_delta_bridges` returns False, so every catalogue advance becomes `_fold_all`, which diffs the whole vault against the stored rows.

4. **Background CPU beside a request.** Background work whose yields do not hold, and media eviction, compete with a request for the interpreter lock and the cores. A read then spends most of its wall time off its own CPU.

The ledger's `thread_waits` field shows short waits on reads and longer waits on saves. These waits suggest where to look. Neither the wait counts nor a thread dump identifies which thread blocked a particular request.

## Goals / Non-Goals

**Goals:**
- A read tool answers within the observed read bar of the request latency contract while background work runs.
- A save waits at most one bounded store-thread unit.
- Background passes stop redoing work that nothing changed.

This change reaches these goals in slices. The first slice ships the sweep (D4, D5), the contract data (D1's budgets), the store thread off the resolver lock (D2) and the catalogue fold (D3). It does not by itself reach the read bar or the save bound. The read spans (tasks 2.2 to 2.6), background work whose yields do not hold (task 3.4), the other hot activation spans (task 2.7) and the process split (D6) remain open in this change.

**Non-Goals:**
- A second writer, or serving requests from a second process.
- Changing what a derivation, sweep or fold decides. This change only alters how much it does at once and how it gets there.

## Decisions

### D1. The read tools' hot spans come within a per-span CPU budget

The read bar already exists. `watch-ordinary` in `request_latency_contract.json` holds the ordinary read tools to their p90 on the `observed-service` reference, and `watch-deep` holds the deep reads. This change sets the threshold of `activation-observed`, which is still pending. It also adds per-span CPU budgets as contract data beside the bars, one for each hot span below. A budget holds the total CPU of all spans of that name within one call, because the ledger sums same-named spans per call.

The spans come within budget in this order. A profile of the released build sets the order, and each fix is measured against its own span in the ledger.
1. **Lexical scoring.** Score candidates with array operations over integer ids, not per-candidate `split()` and Python BM25. Keep the admitted statistics across writes that do not touch them.
2. **The semantic masks.** Build the eligibility masks with array operations over integer page ids. A catch-up that only appends rows keeps the memo.
3. **Session-start context.** Profile it, then apply the same rules.

Native code is used only for a loop that a profile shows cannot be expressed with arrays.

Rust is not the first lever. Native code can release the interpreter lock. But the work that holds the lock is spread over many Python subsystems, and the hot native-able work, hashing and inference, already releases it.

### D2. The store thread does not wait for a resolver build

The store thread's commit hooks wait for `_RESOLVER_LOCK` no longer than `_STORE_HOOK_RESOLVER_WAIT_SECONDS`, a bound longer than a reader's short hold and far shorter than a whole-vault build. Skipping on a short hold would leave the next reader a whole-vault rebuild, because in store mode nothing else patches a skipped resolver. These are `find.on_store_commit`, which is called from `_advance` and from `_derive` after their transactions. When another thread holds the lock, the hook leaves the recall resolver to its next reader, as the docstring of `on_store_commit` already allows. That reader rebuilds or patches it.

The corpus advance has its own span. A commit's hook takes no corpus lock. With the write worker on, nor does any other advance on the store thread. An advance derives from an immutable entry and replaces it only while that entry is still the cached one. A thread that loses the entry derives again from the newer one, up to a fixed number of attempts, then declines as for any other change that no page delta covers. Readers off the store thread still take the lock, so that they do not derive one delta twice. A build or a reconcile never replaces an entry at a newer store point than its own, such as one that a commit moved past the request's pinned snapshot. After a build publishes, it advances the corpus by what committed meanwhile, because a hook that found no corpus has already returned. With the write worker off, the next reader's reconcile does that. A reader that reconciles never answers from an entry that another thread put in its place, unless it proves that entry first. With the write worker off, a census reconcile and a whole build on the store thread still take the lock.

The hook does not skip a busy corpus. The audit log does not name a refreshed file that the store does not own, so a skipped hook would leave it out of the corpus that the link snapshot lends. A consumer that only borrows the corpus would also go without it until the next build. The resolver differs: its patch is not a compare-and-swap, so its hook waits for a short bound.

The derivation's cost-per-page estimate counts all of a batch's time, the bounded resolver wait included.

A save changes the writer's shared resolver key. On a store-mode miss without a required checkpoint, `find._get_query_resolver` calls `semantic_contract.current_store_writer_resolver`. It takes a detached copy when the corpus matches the inputs in the resolver requirement. The proof takes the corpus lock, so the reader requests the copy outside `_RESOLVER_LOCK`. Under `_RESOLVER_LOCK`, the reader checks the cache again before publishing the copy or rebuilding. Callers that require a checkpoint still check it.

### D3. The catalogue folds only what changed

Without a required checkpoint, the query resolver's warm-up can reuse those maps. Its fallback build holds `_RESOLVER_LOCK`. At the load target in `make-vault-store-canonical`, task 4.1 measures map copying during concurrent misses and reader waits on the fallback. If fallback waits matter, a follow-up will build outside the lock and catch up through `read.StoreSnapshot.pages_changed_since` or `freshness.delta_since` in file mode. It will publish at the revision it reached without replaying the hooks' path lists.

**The catalogue.** In store mode, a managed request serves the current rows and reports lag while the vault's background job advances the catalogue. The job alone publishes rows and advances the audit point, so an older request cannot overwrite a newer fold. It reads the changed pages from `read.StoreSnapshot.pages_changed_since`, including deletes and moves. It checks the graph token even when no page changed, because a relationship can change membership on its own. The job falls back to `_fold_all` and logs the trigger in these cases.
- more pages changed than its limit;
- the log cannot name the pages;
- the registry, the overlay, the policy or the store lineage changed;
- the tags are not filled.

### D4. The sweep compares the walk's stat with the version it last hashed

The walk already `lstat`s each owned entry (`OwnedFile.stat`). The sweep keeps an in-memory record of the version that it hashed for each path whose hash matched the store's record. The version is identity, size, modification time and change time. The decision runs in this order:
1. **The versions match.** The sweep skips the file's open and observation. It still checks the path against the store's known hashes and held deletes, so a stored change and a pending delete are still found.
2. **The versions differ, or the path has no recorded version.** The sweep observes and hashes the file as today.

The sweep keeps a held version only when both timestamps predate the hash by more than `vault.GENERATION_RACY_WINDOW_NS`. If the walk lacks reliable change time, as on Windows, the sweep opens every file. For binaries, the open handle supplies a native change time. A matching held version lets the sweep reuse the hash without streaming the binary again.

The record lives in memory, so the first pass after each start hashes everything. The importer still hashes on every file event. A full-hash pass runs once a day and yields to requests between files.

Per-path ownership classification reads the vault layout once per pass, not once per path.

### D5. A busy boundary in the sweep's media step is not fatal

The sweep ends by recovering media through `media.recover`, which enqueues offloads under the consistency guard. When the boundary is busy, that step raises, and the pass then skips:
- its import follow-up;
- the comparison's finish;
- the census;
- binding recovery.

The media step now treats a busy boundary as `BOUNDARY_BUSY`. It leaves the offloads for its next run, and the pass completes its follow-up.

### D6. A second process only for a measured, Python-bound job

Use the ledger and repeated thread dumps to identify candidate work. Verify interpreter-lock time per thread before deciding whether to move a job. A job moves to a separate compute-only process only when two things hold:
- it holds the lock for a measured share of a read's wall time;
- it can compute without the store.

Such a process starts as the media child starts. It takes `--parent-pid` and lowers its own priority with `os.nice`. A unit's CPU weight would not separate it, because a child shares its parent's cgroup. It returns results that carry their input version and producer, and it never opens the store. The serving process commits a result only while its input version still matches. When the child is unavailable, the parent queues the job and does not run it in the serving process.

The first slice builds no such process, because the attribution that names the job does not exist yet. Tasks 4.1 and 4.2 measure and then build the split for each job that the measurement names. This is a deferral, not a rejection of the split. A job that reads the store is not decided here: `move-store-hot-paths-to-rust` D3 and its task 3.3 decide a child for the sweep's detection walk only; another pass that reads the store gets its treatment revisited there, and a child for it needs a change of its own.

## Risks / Trade-offs

- **The sweep version test trusts a file system's timestamps.** The racy-clean rule keeps a coarse clock from hiding a write made in the same tick as the hash. A change that keeps every field waits for the daily pass. The importer still hashes on file events.
- **A commit hook that skips the busy resolver lock leaves the recall resolver stale until its next reader.** That reader rebuilds or patches it, which the docstring of `on_store_commit` already allows.
- **A commit hook that loses the corpus on each of its attempts leaves a refreshed file out of the lent link snapshot.** The builder that the hook wakes, or the next reader that builds, walks those files and adds it.
- **The read bar is a target, not a guarantee.** On a host that is short of memory, page faults can outweigh CPU, and the observed reference does not exclude such samples. The release report names memory pressure beside the bar.

## Migration Plan

1. Release D4 and D5, the sweep slice. It needs no data migration.
2. Release D1, the read spans, D2, the store thread off the resolver lock, and D3, the catalogue fold, as each passes its scoped proof. Each comes with a before-and-after measurement on the owner's service.
3. Build D6 for each job that the attribution names after steps 1 and 2, or close it with the measurement.

Rollback for any slice: an earlier release does the work as before.
