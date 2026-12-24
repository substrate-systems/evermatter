## Context

Checked against main at a6d88d6c2. A statement marked "(inferred)" comes from reading the code and has not been run. The staged tasks verify each one.

On 2026-11-28 the store-mode migration undid `shorten-mutation-critical-section`. `route` in `collection_store/runtime.py` sends every store-mode write to the store thread. The decorator `_collection_store_thread` wraps the whole of `invoke_command` in `writer_lease.py`, and `_attempt_store_write` runs that wrapped body through `server.call`. So the leaf, the terminal egress filter, the disclosure receipt, the read of a stored replay result and every advice block all run on the store thread. It became a wider mutation boundary than the file-mode boundary that `shorten-mutation-critical-section` narrowed.

The diagnosis of 2026-11-30 shows three per-save phases that grow with the vault. All three run on the store thread:

- the corpus context in the preflight, which falls back to a reconcile of every page row when its advance misses;
- the records routing after the commit, which rereads every Records collection;
- the vocabulary advice, which waits for the boundary.

Terms used in this change, each with one meaning:

- **Request worker:** the thread that serves one request.
- **Preflight:** all work of a save before its commit.
- **Commit unit:** the short piece of a save that runs alone on the store thread. It exists only in stage S2.
- **Advice:** the optional guidance that a save computes after its commit. It cannot change a committed outcome.
- **Audit point:** the `seq` of the last `store_audit` row that one snapshot reads. A commit that changes a page's bytes writes rows, and a migration and a rollback write a row without a path. Derivation writes none (D1).
- **Context point C:** the audit point that a corpus context stands at.
- **The S1 switch:** `EXOMEM_STORE_WRITE_WORKER`. It is on by default, and off is the rollback. One process reads it once and runs one arm for its whole life (task 2.13).
- **Due-state projection:** `.due-state.json`, the derived state that due-state reads, observation coverage and the claims projection read. It holds the observation family `unreflected_observations`.
- **Projection queue:** the per-vault queue of due-state deltas on the S1 arm (D8).
- **The drainer:** the one background thread per vault that applies the projection queue in commit order (D8).
- **The projection saver:** the background thread that writes the drainer's newest payload to the projection file (D8).
- **Point pair:** a commit's audit point and Records transaction point. One pair is before another when neither of its points is greater and at least one is smaller (D8).
- **Covered points:** the store identity and the point pair that the due-state projection covers (D8).
- **Lost update:** a delta that the due-state projection should hold and does not (D8).
- **The due-state rebuild:** the full recompute of the due-state projection (`due_state.reconcile`). "The background builder" names only the corpus builder of D2.
- **Revision R:** the store revision that one preflight pins.
- **Answer budget W:** the time a save has to answer, measured from its entry. `keep-every-write-attempt` sets W to 1000 ms behind `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`. While that switch is off, W is the save's request budget less its delivery reserve. This change adds no budget constant.

## Goals / Non-Goals

**Goals:**

- A save answers within about a second at the load target: 20,000 pages and a hub that 10,000 pages link to (the store load drill).
- Every check of a save costs in proportion to what changed, not to the vault.
- A save holds the store thread for 128 ms on average, ticks that it owes included, uses at most 80 ms of worker CPU, and spends at most 250 ms at p95 on the worker after its leaf. D6 derives these figures from the one-second answer.
- Nothing is lost: advice that an answer cannot carry stays durable.

**Non-Goals:**

- A faster cold corpus build. The build stays O(N) and moves off the store thread.
- A change to any validity verdict, refusal code or the commit transaction.
- The records-routing fix. It lives on branch `perf/cheaper-saves-on-store-thread`.
- The answer budget, its switch or the kept rows. `keep-every-write-attempt` owns them.

**Load and latency target.** The load target is the drill's 20,000 pages and 10,000-link hub. The budgets are `ordinary-write-warm` at p95 under 1000 ms (`request_latency_contract.json`), and the bars of D6. On the store thread the advance costs O(delta) in the pages changed since the context's point and the pages that link to them, and so does the preflight after a change within the fixed limit. Two O(N) steps run off that thread: a build, which reads every page, and the widest advance, which derives every page from the states in memory (D2). The first preflight after a wider change is the exception: it enriches every changed page on the store thread (Known gaps).

## Decisions

### D1. The corpus context keys on the store audit log

`store_mode.revision` moves on every `write.commit` and on every derivation batch (`vault_store/derivation.py`) and rederivation (`vault_store/rederive.py`). A key on it goes stale whenever derivation runs, so it cannot tell "a page changed" from "a derived row changed".

On the S1 arm the corpus context keys on the store audit log, `store_audit`, which already exists. Its key `seq` is `AUTOINCREMENT`, and triggers refuse an update or a delete of a row. So a point never moves back within one store, and a rollback, which keeps the table, never reuses one. The rows that the log holds:

- `write.commit` writes a row for each page put that changes the page's bytes, each page delete and each binary change. A move writes a row for each side, and the destination's row names the source in `from_path` (`_Trail` in `vault_store/write.py`).
- A migration (`vault_store/migrate.py`) and a rollback (`vault_store/rollback.py`) write one row without a path.
- Derivation and rederivation write none.

Three kinds of change write no row. None of them changes what the corpus context reads, which is the bytes of the stored pages (the census entry of a stored page is its hash and size) and the files on disk:

- A relationship-only commit keeps the page's bytes. `_put_page` returns before it writes when the hash is unchanged. The preflight reads stored relationship facts in its own snapshot, and the resident context holds none (`unit_edges.with_stored_facts` sets them on a copy).
- A refresh names files that the store does not own, and the store keeps no row for them (`StoreChange.refresh`). The disk walk proves those files (D2).
- The projector and one schema upgrade set `mtime_ns` only.

The context point C is the audit point read in the snapshot that built or advanced the context. The pages changed after C are the Markdown paths of the rows after C, read in key order by the primary key, at most 1024 rows per read, or the wide limit of D2 where that applies and is higher (`StoreSnapshot.pages_changed_since`, `AUDIT_ROWS_PER_READ`). The log cannot name the pages when the read meets a row without a path, more rows than the bound, or a C past its last row (another store's point). The builder then rebuilds the context. The census entry of the store also holds the store's `store_id` and `instance_id`, so a takeover, which writes a new instance, never compares equal to the old context.

The key needs no schema change and adds no write to a commit. Every release that writes a store-mode vault writes these rows, because the table and the write contract came in one change (inferred from the history of `write.commit`). So a commit by another lease holder or by an older release moves the key as a commit by this process does. The embedding drain already follows this log with the same two rules (`_followed_seq` in `vault_store/vectors.py`).

An earlier draft keyed on a new commit counter and a commit path record in `store_meta`. The audit log replaces both, for two reasons:

- A rollback keeps `store_meta`, and a new migration refills `store_pages` without moving that counter. A process that held a corpus at the old point could then serve pages from before the rollback. The registry-pass revisions in the census moved in the test of this case, so the counter alone did not serve a stale page there. The audit log's migration row closes the case by itself.
- A commit by another lease holder or by an older release did not move the counter.

S2's validity stamp (task 3.6) may still need a key that a relationship-only commit moves, because the contract verdict reads stored relationship facts. That is S2's decision. S1's stamp keeps the store revision (D4, "The stamp").

**The soundness gate (task 2.1).** The key is sound for the corpus context only if each input of the context is one of three things: canonical and named by the log; covered by its own entry in the census; or not an input of the resident context. The inputs to check:

- page puts, deletes and moves, imports, held corrections and binary changes, which write rows;
- relationship-only and refresh-only commits, which write no row;
- derived unit links (`graph_unit_links`);
- stored relationship facts (`unit_edges.with_stored_facts`);
- media bindings, which keep their own revision (`media_bindings.py`);
- the registries, the overlay and the access-policy fingerprint;
- Markdown that the store does not own, which a disk proof covers and the log cannot;
- every path that writes a store page's bytes, which must write a row.

The inputs of the contract verdict are a separate check. The S1 stamp keeps the store revision, so S1 does not depend on it, and S2's stamp (task 3.6) does.

### D2. Corpus context: advance by delta, build in the background, refuse on the store thread

- **Advance cost.** A save reads the context's point C, then the Markdown paths that the audit rows after C name, then applies the existing page delta (`advance_corpus_to_audit_point`). Two limits hold:
  - *The fixed limit*, 64 changed pages (`_PAGE_DELTA_LIMIT`), on the store thread, because every save waits behind that advance. It declines when a patch does not apply, so its cost follows the changed pages and the pages that link to them.
  - *The wide limit*, half of the corpus and never less than the fixed limit (`_page_delta_limit`), on any other thread. Three callers use it: the background builder before it builds, a reader that finds the context behind, and the request of a save that the store thread refused, which derives inside the save's wait and then runs the save again. That save must be safe to run again and wait out contention: a keyed save, or an unkeyed save of an in-process caller. One such advance runs at a time, and the others find the context current. When a patch does not apply, for example because the change reaches more pages than the wide limit, this advance derives the whole corpus from the page states in memory. That is O(N), but it reads only the changed pages.

  Half is a chosen bound. A measurement at one corpus size showed that a delta far wider than the fixed limit costs less than a build. It does not single out half, and it does not show that the derivation ends inside a save's wait. When the wait ends first, the request drops its derivation, the save gets `MUTATION_WARMING` or is queued, and the builder that the refusal woke derives the change on its own thread. Above the wide limit the builder rebuilds, and saves are refused or queued until it publishes. A rename of the load target's hub names about half of the corpus, so it can still need that rebuild.

  Only Markdown paths count toward either limit, because the advance applies only pages. A move counts both of its paths. Binaries, folders and held or seen bookkeeping do not count. So on the store thread an import of many attachments advances, and so does a folder trash of up to 32 pages. The read bound still counts audit rows of every kind: when more rows follow C than 1024, or than the wide limit where that applies and is higher, the log cannot name the pages and the builder runs. When only derivation moved the revision, the log has no new row and the context is current. Before this change that case was a miss that fell back to a reconcile of every page row (the mechanism is verified, the attribution is inferred).
- **Non-owned Markdown keeps its disk proof.** The store does not own every Markdown file. A walk proves those files, as it does today (an advance drops the event caption so that the next reader proves them). A changed non-owned file is patched by the page delta, not by a rebuild. These files count toward the limit of the thread that advances. A refresh commit changes only such files, so the walk finds them. The link snapshot lends the corpus without a walk, so a commit's advance also patches each Markdown path that its commit names, as the switch-off advance does. The drill adds an edit of a non-owned file and a refresh commit.
- **Order.** Read C, pin R at or after C, then advance forward to R. Never advance backward. A context that another thread advanced past R is left alone, and the save advances its own held copy. A thread publishes an advanced context only forward.
- **The advance on the store thread stays.** `on_store_commit` in `find.py` advances the resident context across one commit on the store thread today. It applies a page delta within the fixed limit. That is not a build or a reconcile, and S1 keeps it. On the S1 arm it advances to the last audit point by the log, and wakes the builder when it cannot. With the switch off it advances by the commit's own paths across one store revision, as before the change (`advance_corpus_for_store_commit`).
- **Who builds.** A background builder owns every corpus build and reconcile on the S1 arm. It starts at the store's start and wakes when a save is refused or a commit's advance fails. It first tries the wide advance, and builds only when that declines or fails. After a build it tries the wide advance once more, for what committed meanwhile. A request that comes while a pass runs makes the builder look again before it ends, because that pass can have read before the change. Two failed passes in a row end it, and the next request wakes it. A build reads the pages in bounded snapshots of 64 pages, so that no one snapshot pins the write log for the whole build. Before its first batch it reads the audit point. After its last batch it works in rounds. Each round reads the Markdown pages that the log names after the last point that the builder read. A round whose delta is within the fixed limit re-reads those pages in one snapshot and publishes at that snapshot's point. A larger delta is re-read in windows of 64 pages, each in its own snapshot, and the next round starts from the point that this round reached. A page that changed after a round's point is in the next round's delta, so the last round leaves every page as it stood at the published point. The builder walks the files that the store does not own before it reads any of them, so its census of those files is never newer than the bytes that it read. A file that changes or goes after the walk does not stop the build: the published entry fails the next reader's disk proof, and that reader patches the file by the page delta, as for any outside edit. The existing background warm (`read_served`) is the closest mechanism. The gap is that it reads under one snapshot.
- **When the builder does not converge.** The builder gives up after 8 rounds (`_CORPUS_BUILD_ROUNDS`). It also gives up at once in these cases, and publishes nothing:
  - the log cannot name the pages;
  - the configuration, a registry, the access policy, the note-type dependency or the store's lineage changed during the build;
  - the vault left store mode;
  - the walk of the files that the store does not own cannot be trusted, or such a file cannot be read safely.

  A change to a file that the store does not own is not among them. A save that needs the context on the store thread keeps getting retryable `MUTATION_WARMING`, and each refusal and each failed advance wakes the builder again. The 1% bar on `MUTATION_WARMING` answers in task 1.6 counts these refusals outside the overlay change window. Inside that window, the bar on the window's length covers them. At the designed rate of 2.4 saves per second, a round that re-reads 64 pages ends long before 64 more pages change (inferred). The bound on rounds is therefore a bound on wasted work, not the expected path.
- **Refusal on the store thread.** S1 will make `_build_corpus_context_with_census` and the census-walk reconcile raise `MUTATION_WARMING` (retryable, `committed: false`) when `on_store_thread(root)` is true, and wake the builder. `hosted-mutation-safety` already gives a write on the store thread the immediate warm-up refusal, because that thread never parks. A refusal ships in S1, not a counter, because a counter lets the O(N) step run. With the corpus cache off (`EXOMEM_DISABLE_CORPUS_CACHE`) no context is resident and no builder runs, so the refusal does not apply and the store thread builds as before. Otherwise every save would be refused.
- **The first save does not own a build.** A save asks the builder and never runs a cold build on its own thread. After S2 a keyed save joins the builder's build for at most W, then answers `MUTATION_WARMING` with its input kept. An unkeyed save answers at once, as `hosted-mutation-safety` already requires. The canonical requirement "Keyed Writes Wait Out Warm-Up Within Their Request" stays as it is. A change of it would add a requirement body over 500 characters.
- **Existing bounds still apply.** The join also obeys the parked-worker cap of a busy boundary. The 2.0 s join bound of `bound-corpus-context-flight-join` is on main (`_CORPUS_CONTEXT_JOIN_TIMEOUT_SECONDS`). The smallest bound wins.
- **Misses on registry, overlay and policy inputs.** Partly open: why the misses that the diagnosis saw fire (`config_changed` and `registry_not_live`). A change of such an input is a rebuild by design. The labels were wrong for a store-mode vault, and S1 names its misses by the proof that failed. Whether each observed miss follows such a change is not shown (task 2.12, "Evidence: the corpus cache misses"). With the refusal in place each miss is a retry that an agent sees, so the cause matters.

### D3. The reply is built on the worker, and advice runs outside the store-thread call

**Move the call inward (S1).** For a store-mode write, `invoke_command` runs on the request worker, and only the leaf goes to the store thread. The leaf is the `get_manager().invoke(...)` call with its idempotency record. `_attempt_store_write` carries it. Three things then leave the store thread, because they sit in `invoke_command` around the leaf:

- the terminal egress filter (`postfilter`, and `postfilter_error` for a raised payload);
- the disclosure receipt (`emit_boundary_receipt`);
- the advice blocks.

Reading a stored replay result stays inside the leaf, on the store thread (`LeaseManager.invoke` in `writer_lease.py` does it). Only the filter of a replayed result moves to the worker.

**The read context on the worker.** The egress code branches on `bound_writer`, so a worker without a bound writer would decide differently:

- `restricted_release_filter` applies the release walk filter to every caller under a bound store, the owner included. Without a bound writer the owner keeps the unfiltered file-mode answer.
- The release identity and the decision context differ under a bound writer (`release_decision_context`, `_bound_operation_decides_as`). The bound operation must be this caller's principal, purpose and policy.
- `routing_visibility` reads the bound writer's operation.

So the worker runs the filter, the receipt and the advice inside one served snapshot, bound as the writer for this caller. That is `StoreServer.read_beside` (or `read_served`) over a `SnapshotHandle`, bound through `preview_store`. It refuses store writes, pins the policy and reads the last commit, which is at or after this save's. Every release decision then matches the store-thread path, for the owner and for a restricted caller (inferred: tasks 2.8 and 2.10 prove it). The projection deltas run before that snapshot opens (D8). So the advice, the due-state counts, the presentation of the reply and the filter all read the same snapshot, and the worker opens no second one.

**Where the snapshot cannot open.** `_read_beside` opens no snapshot in four cases. Each is a fallback or a refusal, never a silent skip:

1. Store handoff. `_collection_store_checkout` refuses with retryable `COLLECTION_STORE_BUSY` while a handoff runs or the store closes. It does so whatever `queue` says, because the caller is not a store borrower.
2. Publication. The same refusal answers a read that cannot wait for a coalesced publication.
3. Bootstrap. A runtime that has not reported ready after its takeover opens no snapshot. The read goes to the store thread, whose checkout resolves the takeover. With `queue=False` it is refused as busy.
4. Idle release. After the lease was released when idle, no writer is admitted: no fencing token, a closed or replaced handle, or a fenced writer token. The read queues on the store thread, whose checkout takes the lease again. With `queue=False` it is refused as busy.

**The fallback is the store thread, for the filter and for the advice.**

- Cases 3 and 4 queue the work on the store thread, as `read_beside` does with its default `queue=True`.
- In cases 1 and 2 `read_beside` raises before it runs the work. The worker catches that `COLLECTION_STORE_BUSY` and queues the same work. It catches the `ReadBudgetExhausted` of an open that spent its allowance in the same way, and queues the work. The queued work waits out a handoff as any request does (`await_store_admission`). Task 2.8 confirms that the refusal comes before the work runs (inferred).
- A fallback costs store-thread time. The occupancy record shows it by call site, and the share of saves that used it is reported by reason (task 1.6).
- Only the snapshot open gets its own short allowance, independent of W: a `ReadCheckpoint` with `bound_store_reads=True` (`request_budget.py`, `store_read_checkpoint`; `read_beside` reads it at its checkout). The allowance, 100 ms, bounds the waits of the open (a lock or an admission), not the open's own work: the deadline that the checkpoint reports stays 100 ms ahead of now (`_RollingAllowance`), and the open's work may run until the reply's acceptance deadline. When the reply's acceptance deadline has passed, or falls within the allowance, as it does after a leaf that returns inside the delivery reserve, the reply can no longer queue, so the open's work runs to the request's own deadline rather than be cut, and may spend the delivery reserve to do so. That costs the reserve's purpose: an open that fails at that deadline leaves no time for the fallback, so the reply is cut at the request deadline, and an open that succeeds late runs the filter and the advice past it without a bound. The margin left is the one between the request budget and the client's own timeout (`request_budget.py`, `MCP_REQUEST_BUDGET_SECONDS`). That deadline is the bound request budget's. Only the MCP request context binds a budget; a call without one (the REST and CLI doors, and reconcile-class tools) takes the mutation-timeout branch, which its acceptance deadline, a mutation timeout away, does not reach with the default settings; it still gets at least 100 ms, and each of its waits at most 100 ms. Two waits are sized once at `read_beside`'s entry and still get at most 100 ms: the wait for the store's first open (`await_open`) and the retire-drain wait, which answers `COLLECTION_STORE_BUSY` and queues the work as `snapshot_busy`. A wait that outlasts its allowance, or an open that reaches the acceptance deadline, raises `ReadBudgetExhausted`, and the worker queues the work as in cases 3 and 4; the queued read then has its own acceptance window, except after a leaf that returned inside the delivery reserve, whose window has already passed, so the queued read is refused at once (`terminal_read_not_taken`); the worst case before a cut reply is the open's window plus the fallback's. The 100 ms is an allowance, not a measurement. `read_beside` runs the open and `work()` in one call, so the checkpoint is still in force when `work()` starts. The work resets it first with `request_budget.checking(None)`, as `ordinary()` does. The filter then runs without a bound, as it does on the store thread today, because a bound that expired mid-filter would cut a reply that the store could have filtered.
- Every store-mode deployment has a writer-lease coordinator (`collection_store/admission.py`, `coordination_required`). The open's admission trusts a fresh local grant (`writer_lease.progress_check`) and asks the coordinator for its status only when the grant is not fresh: the leaf has just committed under the same token on the store thread, after a fence check that asked the coordinator outside `progress_check` (`vault_store/batch.py`, `validate_active_write_fence`), and the reply's snapshot refuses every store write, so the trusted admission precedes no collection-store transaction, which is the case `progress_check` allows. The reply re-checks no lease authority after the admission: its disclosure receipt takes only a local file lock, and the ownership proofs that its work may run read the collection-store head and fence from the coordinator's status, not whether this replica holds the lease. Before the snapshot opens, a status read that outlasts the allowance or finds the coordinator slot busy answers `WRITER_COORDINATOR_UNAVAILABLE`, and the worker queues the work as `coordinator_unavailable`, counted as its own fallback reason. Any other admission error before the open (for example `WRITER_COORDINATOR_CONTRACT_ABSENT`) is not queued: it cuts the reply with reason `terminal_filter_failed`. After the snapshot opens, no allowance bounds a status read, and an error it raises cuts the reply in the same way.
- Why the change (inferred): a store-thread unit that keeps the interpreter lock busy stretches every statement of the open, which runs beside it, so a fixed 100 ms wall-clock allowance sent the reply to the fallback, which queues behind that same unit. `test_a_committed_save_releases_its_reply_beside_a_store_unit_that_keeps_the_interpreter_busy` reproduces that with a unit that runs until the reply returns; under CI load the same miss made the reply filter run on the store thread (`test_a_served_save_filters_only_once_after_the_store_leaf`). Whether stretched work or a single long wait causes most fallbacks on a live service is not measured: after this change the `snapshot_open_timeout` fallback reason counts only waits that outlast the allowance and opens that reach the deadline, so its share after deploy (task 1.6) answers it. The share of replies cut as `terminal_filter_failed` does not: that reason gathers filter faults, rollbacks after the open and admission errors, which only the withheld log line tells apart, by error code.
- With that checkpoint in force, `_store_refused` does not wait for a coalesced publication, because `wait_for_publication` is false when a checkpoint bounds store reads. Without one it waits up to the mutation timeout, 5 s by default. A publication, and an open that spent its allowance, therefore go to the fallback. The fallback share counts each as its own reason (inferred: task 2.8 confirms it).
- The queued fallback read runs under no checkpoint of its own, so `StoreServer._call` gives it the request's acknowledgement deadline (`acknowledgement_budget_deadline`: the earlier of the lease's own bound and the request budget less the delivery reserve). Its wait to be taken is capped at the mutation timeout, 5 s by default. A miss is one of the cut cases below: `terminal_read_not_taken` when the read was never taken, and `terminal_read_not_finished` when it was taken but did not finish.
- A reply that cannot be filtered is never sent unfiltered.

**A committed save whose filter cannot run.** Four cases leave the reply unfiltered: a rollback has disabled the store before the snapshot opened or during the fallback (`store_disabled`), the store is closed (`store_closed`), the queued read missed its deadline, and every other failure (`terminal_filter_failed`): a filter that raises in the snapshot or on the fallback, a rollback after the snapshot opened, and an admission error that does not queue. The save has committed, so the reply is its committed outcome cut down to fields that disclose nothing:

- `committed: true`.
- The request id or the idempotency key, so the caller can look the save up.
- The result reference, only where fast acknowledgement issued one (`EXOMEM_FAST_DURABLE_ACK`, off by default). It is absent otherwise.
- A withheld mark with a reason, in the reply and in the stored outcome. The mark takes the shape of the `sync: unavailable` mark below.
- When the fallback was what failed, the live reply's `diagnostics` part names the fallback reason (`terminal_fallback`). The mark, the stored outcome and a replay keep the reason alone. The stored outcome lives in the `IdempotencyStore` under the state directory (`writer_lease.py`), not in the collection store, so the mark is recorded there in every cut case.
- Never a page path.

It never answers busy with `committed: false`, because an unkeyed retry would then duplicate the save. A save that states it committed nothing (a refusal whose details hold `committed: false`, or a leaf result that holds `mutated: false` or `committed: false`), and whose reply the store cannot release (a rollback disabled the store, the store is closed, or the queued read missed its deadline), answers the store's retryable `COLLECTION_STORE_BUSY` ("Retry shortly.") with the request id and the withheld mark, never the reply's own text. A retry of it is safe. An outcome that states neither still answers `MUTATION_ACKNOWLEDGEMENT_PENDING`. When the filter or its snapshot fails after the open on a leaf result that wrote nothing, the save answers the content-free `MUTATION_ACKNOWLEDGEMENT_PENDING` with the withheld mark, because a raised fault may carry page text. When the filter itself fails on such a refusal, the save answers what the store-thread path answers: the filter's own failure. A retry would fail the same way, so it is not marked retryable. A replay after a cut reply re-runs the filter on the stored result. It returns the filtered result when the filter now runs, and the cut reply with its mark again when it still cannot. Its advice is `sync: unavailable` with the withheld reason, unless advice was attached to the stored outcome since. The worker reads the withheld record to mark a replay whose stored outcome lacks the advice (task 2.10). It never returns the omission as the whole reply. These cut cases, the busy answer of a save that committed nothing, and the three due-state cases of D8 are the only exceptions to "the reply's content does not change". A cut reply is a defect at the designed load, so task 1.6 gives its share a bar. Task 2.8 tests each case.

**Advice that still cannot run is marked, never dropped.** If the queued advice is refused too (the store closes, or the handoff outlasts the deadline), the reply carries `sync: unavailable` with a reason, in the shape of `vocabulary_delivery._sync`, which marks an unreadable projection the same way. The stored outcome carries the same mark. A replay then never presents the omission as the whole advice. Empty advice means "nothing to say", never "could not run".

**Advice that runs out of time is marked `advice_skipped`.** The page advice and the routing advice run under a CPU allowance for optional advice (`write_advice.ADVICE_SECONDS`, one second of the thread's CPU time) and under the call's deadline. When either runs out, the advice stops at its next step, or between two collections of the records routing. The blocks it finished stay in the reply, the rest are left out, and the reply carries `sync: unavailable` with the reason `advice_skipped`. An Evidence save whose only advice is its route is marked `records_routing_unverified` when the time runs out inside that route. The save's outcome is unchanged, and each entry's first step, which writes review state, still runs. The recurrence advisory of a Records write is not under this allowance, so a reply marked `advice_skipped` can still carry it. A reply carries one reason. `write_advice` picks it in this order: `advice_failed`, `advice_skipped`, the reason that the reply could not be released, then the projection reasons of D8, then `records_routing_unverified`. So any earlier reason hides a `projection_behind` in the same reply, and a count of `projection_behind` marks understates how often the 100 ms wait runs out. When time runs out, the vocabulary block is left out without a mark (Known gaps).

**Steps that need no snapshot.** `promotions.record_page_write`, `take_advisory` and the capture-sweep ledger record need no bound writer. They run on the worker beside the review-state writes, outside the served snapshot, and are never skipped (`semantic_writes.py` names them as fail-open steps that cannot break a commit). The due-state deltas (the page delta, the observation delta and the Records deltas) never wait for the reply's snapshot. On the S1 arm the store thread appends them to the projection queue regardless. They apply when the drainer's own snapshot opens, and until then the save's due block is left out and marked `projection_behind` (D8). `due_state.block_for_write` splits to match. Its delta goes to the queue. `_affected_block`, which counts the affected pages, is an egress decision, so it runs inside the bound snapshot, inside its own `due_state_advisory` disclosure boundary, with the other advice. The due-state and recurrence blocks of a Records write move into the snapshot in the same way.

If one of these steps cannot run, its state heals itself:

- A due-state delta that fails, arrives out of order or dies with its process is a lost update. D8 finds it and runs the due-state rebuild.
- The capture-sweep ledger is in memory and records writes, not deliveries. A missed record costs at most one early advisory, and the next write records itself. A restart re-arms each caller once (`capture_sweep.py`).

The filter and the advice add CPU on the worker, which shares the GIL with the store thread (inferred). D6 budgets the CPU of both threads together and gives worker-side time its own bar.

S1 changes no reply content, except in the cut cases above, the busy answer of a save that committed nothing, and three cases of D8. A restricted caller does not see its own pending observation when the owner's best collection for it is hidden from that caller. A due block whose items missed their allowance is left out and marked. A due block served while a lost update waits for its rebuild carries the incomplete mark. Each advice block passes the same filter as the rest of the reply. A replay keeps its advice: the worker attaches the advice blocks to the stored outcome before it replies, and a replay returns what was stored, through the filter. A crash between the commit and the attach loses only advice, which cannot change a committed outcome. The outcome record lives in the state directory, not in the store, so the attach needs no store-thread unit (task 2.10).

**Must finish before the reply:**

- The commit transaction. Its durable follow-ups (audit, projection, derivation) are already atomic with it.
- The outcome record that an idempotent replay reads, with its advice.
- On the S1 arm, the drainer's apply of this save's due-state items, within the allowance of D8. The reply's due-state counts read them.
- Read-your-writes already holds without more work: a read waits up to 1 s for the derivation of saves acknowledged before it began (`_caught_up` in `vault_store/read.py`).

**On the worker, after the leaf returns:** the wait for the save's due-state items, structure suggestion, records routing, due state, capture sweep, entity candidate, undeclared referents and the vocabulary advice. The relation disposition is no advice: it is part of the leaf's contract result, which the preflight computes. All of it is advisory, and the code states that it cannot change a committed outcome (`vocabulary_delivery.py`).

**Steps that write.** `take_advisory` reserves a notice, and `promotions.record_page_write` records an entity creation. Both write review state, not the store. They run on the worker under their own review-state lock, as they do today. They are never skipped when the store is busy, because a skipped reservation or record is lost advice. This change adds no unit for them.

**Vocabulary advice probes.** The carrier probes the boundary once and never waits for it.

**Records routing: read context and data source.**

- With a writer bound, `due_state.routing_targets` recomputes the claims of every Records collection per save (`_recompute_claims`), and filters through the bound writer. That is the cost the diagnosis found, and it runs on the store thread.
- After this change routing runs on the worker after the commit, in the served snapshot bound as the writer, which is opened after the commit and so sees the saved page. It decides release as the store-thread path does (`routing_visibility`, with the bound operation of this caller).
- The routing advice, the rest of the reply and its filter read the one served snapshot. Release cannot change between the advice and the reply, so nothing rechecks it. A replay returns the stored advice through the terminal filter, as before the change.
- The routing advice is caller-scoped. The route that the observation family stores is owner-level and is computed apart from the advice (D8). So a restricted caller's due-state counts can leave out its own observation, and name no hidden collection (D8, the restricted-caller exception).
- A routing fault costs only the routing advice. On the S1 arm the reply leaves it out and marks `sync: unavailable` with the reason `records_routing_unverified`, and the page's other advice blocks still return. A replay returns the same mark. With the switch off, routing runs inline as before the change, and a fault costs the advice without a mark (Known gaps).
- A page's route decides and normalises the rows of only the collections whose `claims.match` the page holds at least in part (`page_facets`). No other collection can be named, and their rows made each save's cost grow with the vault.
- Its data source is the maintained claims projection (`_load_shared`), which keeps each collection's row. The branch `perf/cheaper-saves-on-store-thread` carries that change. With no projection, routing is quiet.
- Disclosure is the risk of the move. A caller must see no item that an ordinary Records read hides. Tasks 2.9 and 2.10 prove it with the owner and a restricted caller against every advice block.

**Open for the operator:** whether advice past the answer budget may arrive by reference or on the next turn, not in the save reply (stage S3). The recommendation is to do it behind the `keep-every-write-attempt` switch, with a real-model proof, because agents see the change. Stages S1 and S2 keep advice in the reply.

### D4. The preflight split, only if S1 misses the bar (S2)

S2 gives a save a preflight on the request worker and one short commit unit on the store thread. It adds a new concurrency model, and it earns its place only by the rule in D7.

**Why it is not the first stage.**

- The preflight is CPU-bound. A worker thread shares the process's GIL with the store thread, so the move frees the store thread's queue but not the CPU, and the unit may run longer under load (inferred).
- A stamp that keys on a vault-global counter goes stale at every commit of any other save. With 8 concurrent clients, nearly every preflight meets a moved stamp, and retries grow with the clients (inferred).

**Off the store thread, on the request worker:** routing, the guarded read, registries, corpus context, page states, unit references, the relationship proof, the contract evaluation and the validity stamp (`semantic_writes.py`, from the preflight entry to the stamp).

- These run inside `StoreServer.read_beside(..., queue=False)`. It gives a pooled reader, a `SnapshotHandle` that refuses every write, and a pinned policy.
- The snapshot releases the store checkout once it opens, as the Records query path does (`checkout.close()` in `_read_beside`), so that a long preflight holds a snapshot and no checkout.
- A store write that a preflight attempts fails with an error, as the `read_beside` docstring states. The wording is scoped to store writes. Review-state writes of advice are not preflight work.
- Routed Records reads stay on the worker, because `route` returns no server while a writer is bound.

**Pin order.** The preflight reads the context point C, pins R at or after C, then advances the context forward to R. It pins R only when `derivation.holds_back(conn, R)` is false, because `unit_references.require_kept` reads derived `graph_unit_links`. It waits for derivation as `_caught_up` does: a bounded share of W, holding no store connection. If derivation is still behind then, the save answers retryable `COLLECTION_STORE_BUSY`.

**Gap: one revision R for everything the preflight reads.** `read.request_snapshot` and the `SnapshotHandle` open two readers. Page reads must bind to the handle's transaction, as `records_page_snapshot` already does (inferred).

**Gap: the `read_beside` fallback.** When no writer is admitted, `_read_beside` falls back to running the work on the store thread. A write's preflight must never take that path. It sends an empty unit first to open the writer, then prepares (inferred). The terminal filter of D3 does the opposite on purpose, because a filter that does not run is worse than a slow one.

**On the store thread, one short unit:**

- the boundary, the stamp check, source-closure enforcement, the manifest and the creation lock;
- the `write.commit` transaction, which holds page bytes, audit rows, projection intents and derivation intents in one transaction (`vault_store/write.py`);
- the generation bump and the outcome record (inferred: task 3.5 confirms where that record is written).

`call_store_unit` carries the unit. It returns the value, the error and the commit observation across threads (`collection_store/source_dependencies.py`).

**The stamp.** `StoreIdentity` (in `semantic_contract.py`) keys on `store_mode.revision` before this change. S1 keeps that revision in the stamp (`StoreIdentity.revision`) beside its configuration entries, which hold the audit point on the S1 arm. A stamp is current only when both still match, so the S1 stamp is at least as strict as before, and a derivation batch still makes it stale. S2 replaces the revision with a key that derivation does not move, and keeps the registry revisions and the configuration entries, which already include the access-policy fingerprint. The audit point alone cannot be that key: a relationship-only commit writes no row, and the contract verdict reads stored relationship facts. Task 3.6 chooses the key after the verdict half of the soundness check (task 3.0).

**A stale stamp.** The unit never revalidates. It hands `BasisMoved` back to the worker. The worker revalidates (`_revalidate_existing_preflight`) and resubmits until W runs out. Then the save answers `COLLECTION_STORE_BASIS_MOVED` (retryable, `committed: false`) and keeps its input. `unify-durable-write-receipts` defines that code in an open pull request. This change depends on it and defines nothing.

**Revalidation paths.** `commit_existing` has two. One runs before the boundary (`revalidated_early`), and one runs inside it. Both decide staleness by something other than the stamp. For a split save, S2 removes both. The stamp decides alone: current commits, stale hands back. For a whole-leaf save, S2 removes the early path and keeps the in-boundary revalidation once, because that save has no worker to return to.

**A save without a stamp.** The stamp is absent when:

- the caller is restricted (`corpus_validity_token` returns None);
- the status dependencies are unmatched;
- the definitions witness is stale.

Such a save runs its whole leaf on the store thread. It never loops on `BASIS_MOVED`, because no later check can make it current. A caller known to be restricted before the preflight starts takes that path up front, so its preflight is not run twice. The whole-leaf path therefore stays, and the drill reports its share by reason. The alternative is to revalidate inside the unit. It also holds the store thread for the revalidation and keeps a second branch in the unit.

**Stale-write checks stay where they are.** The per-page `PathGuard` that raises `STALE_SEMANTIC_WRITE` inside the transaction stays.

**Resolver prime.** `prime_resolver_from_entries` moves out of the commit path, to the worker after the commit. S1 does this, because it removes time from the store-thread call whichever shape the save has.

### D5. Reuse, the gap and the maintenance cost

**Closest mechanism.** For the advance: `advance_corpus_for_store_commit`, which already applies a page delta across one commit. For the key: the embedding drain's cursor on the audit log (`vault_store/vectors.py`), which follows the same log with the same rules. For the split: record-request execution plus `store_unit` (`collection_store/runtime.py`, `collection_store/source_dependencies.py`). It already keeps request ownership off the store thread while bounded units visit the writer.

**Also reused:** `read_beside` and `read_served`, the validity stamp, the revalidation, the derivation and projection intents, and the claims projection `_load_shared` (`due_state.py`).

**The gap, which is the custom work:**

- Two reads of the audit log on `StoreSnapshot`: the audit point, one seek on the primary key, and the pages changed since a point, one key-range read of at most one row more than its bound (D1). The embedding drain and the media bindings each keep a private copy of the first read (`_audit_head` in `vault_store/vectors.py`, `media_bindings.py`). They are old debt, and this change does not move them.
- The move of the store-thread call inward, so that the terminal filter, the disclosure receipt and the advice leave the store thread and run in a served snapshot bound as the writer, and the attach of advice to the stored outcome.
- A background builder that reads in bounded snapshots, then advances by delta. It is a new job with its own wake rule.
- The refusal on the store thread.
- The projection queue with its drainer and saver, the covered points and the start check (D8). The closest mechanism is the deferred Source half of a page delta (`_defer_source_half`), which already hands projection work to a background worker. It keeps no commit order, and the Records deltas need one. On the S1 arm the drainer takes over its work.
- For S2 only: leaves write their commit as a closure (`commit_existing` and `commit_creation` come first, and the plan function of `one-write-pipeline` later gives every leaf one seam), and the one-reader snapshot.
- For S2 only: `_attempt_store_write` chooses the split or the whole path from a flag that the leaf declares on its `Command`, beside `busy_intake`. It never chooses from a list of command names (registry rule C6). `_NARROW_BOUNDARY_COMMANDS` in `writer_lease.py` is such a list. It is old debt, and the new flag does not copy it.

**Maintenance cost.** S1 adds no write to a commit. It adds two audit-log reads, a builder, a refusal, a changed place for the store-thread call, a projection queue with its drainer, saver and start check, and a switch that keeps the pre-change path alive in the same code until S4 removes it. S2 adds a second execution path, a retry loop with its own tests for a stale stamp and the livelock bound, and the whole-leaf path stays for saves without a stamp.

### D6. Proof

**Instrument, landed first so the "before" uses the same one.** One occupancy record per take and per tick in the store server's `_serve` and `_run`. Each record has a request id, an execution mode, a call site and seconds on the store thread. `store.serve` is timed on the caller's side, and the mutation journal starts timing at the take, so neither gives store-thread time per request or per tick today. Sub-spans inside the preflight cover the time that no span attributes today.

**Harness.** A served write harness drives the saves through `StoreServer` and the governed save path, not through the leaf in process.

- The harness runs both arms in one job on one runner, each in its own service process with its own copy of the generated vault. A process reads the switch once and holds one resident corpus, one builder and one queue, so one process cannot serve both arms.
- Each cell runs four halves over one fixed save script, in the order A1, B1, B2, A2. Arm A has the stage's switch off, and arm B has it on. A1 and B1 run the first half of the script, and B2 and A2 run the second half.
- Each half starts its own service process on its arm's vault copy and warms it before its first measured save, so every half runs in a process of the same age.
- Each case pairs with its counterpart by its index in the script. A runs first in the first half and B runs first in the second half, so a drift that grows steadily over the cell cancels in the mean of the paired differences.
- Each cell holds enough saves per arm for a p95: at least 200.
- The generated vault has 20,000 pages, a 10,000-link hub and seeded Records collections, so that records routing runs.
- An overlay change lands at the start of the second half, in B2 and in A2, after the half's warm-up and before its first measured save. So the refusal and the builder run. On the S1 arm the overlay change window runs from the change's commit to the builder's first publish after it. With the switch off it ends when the registry pass is current, as the harness measures it today.
- On the S1 arm, a window that has not ended when its half ends is recorded as the time from the change to the half's end. In the contended cell a half of at least 100 saves at 2.4 saves per second runs about 42 s, longer than the window's bar, so such a window reads outside the bar.
- The cells are one uncontended cell, one contended cell and one conflict cell.
- The fixed save script includes a refresh commit and an edit of a Markdown file that the store does not own.

**Load derivation.** The load target (`make-vault-store-canonical`, D13) fixes the vault (20,000 pages, a 10,000-link hub) and a one-second answer. This change adds the one rate to that record: a sustained 2.4 saves per second per vault, at half interpreter load. Above it the one-second answer is not promised. This change builds no admission mechanism and claims no busy shedding. The rate is a design decision, not a measurement of any vault. The record holds it once, and this derivation takes it as given, so the bars cannot conflict.

1. A save answers within W = 1000 ms at p95. Its time is queue wait, plus store-thread service, plus worker-side time: the terminal filter, the disclosure receipt, the advice blocks and GIL contention. For these independent, light-tailed times the p95 of the sum is below the sum of the p95s. The harness also measures the sum directly.
2. Give worker-side time its own share: 250 ms at p95. This is an allowance, not a measurement. S0's sub-spans measure the filter and advice time today. The allowance changes only on that evidence, and the derivation is then redone. The store thread keeps the other 750 ms.
3. The interpreter is the shared resource. The store thread and the request workers run in one process under one GIL, so their CPU adds. Let c_s be the mean store-thread CPU per save, c_w the mean CPU per save off the store thread (the request worker and the projection drainer of D8), and U the interpreter's utilisation, in process CPU seconds per wall-clock second. At λ saves per second, U = λ·(c_s + c_w). Half load is U = 0.5.
4. The rate fixes the CPU budget per save across both threads: c_s + c_w = 0.5 / 2.4 = 208 ms.
5. Split it. A worker-side p95 of 250 ms implies a mean near 250 / 3.0 = 83 ms, so budget c_w = 80 ms. That leaves c_s = 128 ms. Treat the store thread as CPU-bound, so its mean service time is m = c_s = 128 ms.
6. Model the store thread as one server. Saves arrive at random, and service times have an exponential spread. The service p95 is m·ln 20, about 3.0 m = 384 ms. The utilisation is ρ = λ·m = 0.31. The wait p95 is m·ln(20ρ)/(1−ρ) = 335 ms.
7. Check the store thread's share: 384 + 335 = 719 ms, at or under 750 ms.
8. The bars follow, rounded up: service p95 at or under 385 ms, wait p95 at or under 340 ms, worker-side p95 at or under 250 ms, and contended latency p95 at or under 1000 ms (385 + 340 + 250 = 975 ms). The CPU budget is c_s at or under 128 ms and c_w at or under 80 ms per save.
9. The drill runs open-loop at 2.4 saves per second over 8 clients. U = 2.4 × 0.208 = 0.50.
10. The projection saver of D8 is the one thread whose CPU does not follow the save rate: its saves coalesce and keep a minimum interval. Give it its own share, 0.05 process CPU seconds per wall-clock second, inside the 0.1 band of the process CPU bar below.

The exponential spread is an assumption. The harness reports the measured mean, spread, store-thread utilisation, and process CPU per wall-clock second. If the measured coefficient of variation is above 1.5, redo steps 6 to 8 with it before judging a queue bar. The wait scales with (1 + c²) / 2.

**Raising the rate later.** The supported rate is λ = 0.5 / (c_s + c_w). Raising it needs one of these, each with a new derivation, a new line in the load target and a drill run at the new rate:

- Cut the CPU per save on either thread, which lowers c_s + c_w.
- Take the worker side out of the store thread's interpreter (a process pool, "what would change this design" below), so that U counts the store thread alone and λ = 0.5 / c_s.
- Accept a higher U and re-derive the wait and latency bars at the larger ρ. The wait bar grows quickly with ρ, so this is the weakest option.

**Bars.** Each is a new row in `request_latency_contract.json`, provisional until S1 passes.

- Mean store-thread seconds per save at or under 128 ms in the uncontended cell. Ticks are attributed as total store-thread seconds of the cell, ticks included, divided by the saves committed in it.
- Store-thread service time per save at or under 385 ms at p95 in the uncontended cell.
- Request queue wait at or under 340 ms at p95 in the contended cell. After S2 it is the unit's queue wait.
- Worker-side time per save (the terminal filter, the disclosure receipt, the advice blocks, GIL contention), measured from the leaf's return to the reply, at or under 250 ms at p95 in the contended cell.
- Contended save latency at or under 1000 ms at p95.
- CPU per save: the store thread's at or under 128 ms, and the CPU off the store thread (the request workers and the drainer) at or under 80 ms, in each cell.
- The projection saver's CPU per wall-clock second at or under 0.05 in the contended cell.
- Process CPU per wall-clock second in the contended cell, within 0.1 of 0.5. A run above 0.6 has a saturated interpreter and counts as a run whose load was not as designed (D7). When the saver is above its bar in that run, the saturation is the saver's (D7).
- Measured store-thread utilisation in the contended cell, reported. The design gives 0.31.
- `ordinary-write-warm` p95 under 1000 ms, read in the uncontended cell.
- `COLLECTION_STORE_BASIS_MOVED`, busy and `MUTATION_WARMING` answers at or under 1% of the saves outside the overlay change window.
- On the S1 arm, the overlay change window at or under 30 s in the contended cell. The row reads this limit from the `store-load-warm-up` bar (`max_from_bar`), but not that bar's sample minimum, because a cell gives one window. The builder does the work of a cold warm-up of the same vault, so a save is refused for no longer after an overlay change than at a service's start. A window that does not end in its half fails the bar.
- WAL frames that open snapshots hold, at or under `CHECKPOINT_WAL_PAGES` at the end of each cell, and no more publication refusals than the other arm.
- Zero corpus builds or reconciles on the store thread.
- The conflict cell (two saves of one title, two edits of one page) gives the same refusals as today.
- The share of saves whose filter or advice used the store-thread fallback, and of saves whose advice was marked unavailable, by reason. The advice runs in the reply's snapshot, so it uses the fallback when the filter does.
- The share of cut replies, by reason: zero in each cell of the drill. At the designed load the queue wait p95 is far below the deadline of the queued read, so a cut reply there is a defect. The induced cases of task 2.8 run outside the drill.
- After S2: the share of saves that ran whole, by reason.

**Comparison.** The per-case difference between paired arms, with a confidence interval from a bootstrap over the pairs. An interval that includes zero is "no change". Dispatches of the drill run on hosted runners that differ, so a comparison across dispatches states both runners and claims no same host.

**Real-model proof.** Stage S3 changes what an agent reads, so it needs a real-model run with realistic and hostile inputs before release.

### D7. Staging

- **S0:** the instrument, the harness and the bars. Measure the "before".
- **S1, the cheap slice, no new concurrency model for the commit:**
  - the records-routing fix (its own branch);
  - the corpus key on the audit log and the delta advance;
  - the background builder, and the refusal of a build or reconcile on the store thread;
  - the store-thread call moved inward, so that the reply is built on the worker;
  - advice computed outside the store-thread call at the commit seam, advice probes instead of waiting, and the resolver prime out of the call;
  - the projection queue with its drainer and saver, the owner-level stored route, and a due-state rebuild that publishes and replays what landed during it (D8).
- **S2, only by the rule below:** the preflight split, the stamp, the unit and the end of both revalidation paths for a split save.
- **S3:** advice past the budget delivered by reference, if the operator agrees, with a real-model proof.
- **S4:** the other leaves through the plan function, if S2 shipped.

**The S1-to-S2 rule.** Bars alone never start S2, and neither does the queueing arithmetic. S2 starts only when both hold:

1. A bar of task 1.6 fails in a cell whose load was as designed. In the contended cell, the process CPU per wall-clock second must be within 0.1 of 0.5. A run above 0.6 has a saturated interpreter, so its load was not as designed, and a bar that fails in it is not evidence for S2. When the projection saver is above its bar in that run, the saturation is the saver's. It is a defect of S1 with its own fix, such as a longer interval between saves. The wait bar counts only when both service bars hold, because the derivation makes it follow from them. A wait bar that fails while store-thread utilisation is above its derived value is the arithmetic of a slow service time, not evidence for S2. The contended-latency bar counts only when the occupancy records place its excess in store-thread wait or service, not in worker-side time.
2. The occupancy records show that more than half of the store-thread seconds per save are preflight work that S2 moves to the worker.

A failure whose seconds sit in the commit transaction, in derivation ticks, in an O(N) step, in worker-side filter or advice time, in the projection saver's CPU above its bar, or in CPU per save above its budget on either thread is a defect of S1 or of the commit, and it gets its own fix. S2 moves CPU between threads under one GIL, so it cannot cure a worker-side miss or a CPU budget miss.

### D8. Due-state deltas and their recovery on the S1 arm

Before this change, each due-state delta ran in its leaf under `_LOCK`, and each delta that changed the projection rewrote the whole file. A delta does nothing when the projection is missing. The due-state rebuild runs only then, and it always publishes. On the S1 arm the deltas leave the store thread for two reasons:

- Each delta rewrites the whole projection file, so its cost on the store thread grows with the vault.
- Background work already holds `_LOCK` across a whole-file write (the deferred Source half and the rebuild's publish). A store thread that takes `_LOCK` waits for that work.

The move needs rules for the stored route, the order of the deltas, the recovery of a lost update and the marks. With the switch off, all four stay as before the change, and the deltas run in the leaf under `_LOCK`.

**The stored route is owner-level.**

- The observation delta stores the route that the vault owner gets. It matches the observation's terms and facets against the maintained claims projection, under an owner-local scope, with no caller snapshot. The due-state rebuild routes the same way (`_check_unreflected_observations` under `_owner_local`), so a delta and a rebuild store the same row.
- A reader re-filters each stored row under its own visible claims (`_survivors_only`), as before the change. It drops a row whose route under its claims is not the stored collection. The re-filter reads its routing targets as before the change, on both arms. No S1 save re-filters, because no S1 save computes a due block (below).
- **The restricted-caller exception.** A restricted caller does not see its own pending observation when the owner's best collection for it is hidden from that caller. Its due-state counts and its coverage leave that observation out and name no hidden collection. Before the change, a delta stored the saving caller's route, so that caller saw the observation until the next rebuild stored the owner's route. Storing the caller's route again would bring back the first shape (Alternatives considered).
- The routing advice in the save's reply stays caller-scoped (D3).

**The projection queue.**

- The store thread appends each delta to the vault's projection queue inside the unit that commits it, after the commit. The item carries the points of that commit, read with one seek on each key, and the inputs of the delta. The append takes one short lock that no apply and no save holds.
- Every in-process writer of the projection hands its work to the queue on the S1 arm. These are the page delta with its Source half, the observation, Records, recurrence, plan, manifest and ownership deltas, and the name-drift refresh. Task 2.18 lists each call site.
- The queue serves a vault only when its store runs in store mode. On any other vault, and in a process where the queue did not start, the deltas run inline, as on the off arm.
- A batch scope does not collect its paths at the append (`_track_batch_path` runs inside the delta, on the drainer). No S1 reply carries a batch's due block (below), so nothing reads them.
- An append that cannot happen inside its commit's unit is a defect. The drainer's order check (below) turns it into a rebuild, not a silent gap. An item appended off the store thread has no points. Until a save holds it, the stamp (below) reads as a lost update, because the start check cannot see such an item in the audit log. A background job's merge-only item (below) is handled the same way.
- On the drainer, a delta's failure reaches the drainer, which records a lost update. The observation delta's own fail-open guard runs only where the delta runs inline. On the off arm every delta still fails open, as before the change.

**The drainer.** One background thread per vault applies the projection queue. Each append wakes it.

- Each round opens one owner-local served snapshot, bound as the writer. A delta's reads, such as the Planning read of the Records delta, then see the store as they did on the store thread. Then the drainer applies pending items in queue order.
- A round applies at most 64 items, and it ends after the item that takes its apply time past 50 ms. The rest wait for the next round, which opens a new snapshot. So a round holds its snapshot, and the WAL frames that it pins, for a bounded time, and a reply waits behind at most one round. Both limits are allowances, not measurements. The drill reports the items and the time per round (task 1.4).
- Each delta splits into an apply step over the payload and the snapshot, and the save. Inside the drainer, the delta's own code runs, and its save hands the payload back to the drainer instead of writing the file. That code still takes `_LOCK`, as before the change. On the S1 arm the drainer is the only thread that applies, and the store thread never takes `_LOCK`, so the store thread never waits for it. The off arm runs the same code inline and saves as before the change.
- Each apply step is idempotent: applying an item twice leaves the payload that one apply leaves.
- After each round the drainer publishes its payload to the in-process readers, then hands it to the projection saver. In-process reads, `due_state.load` included, read that payload, so they never read a file that trails it. A file that another process deleted or replaced while this process runs is a lost update ("Finding a lost update", below), and the rebuild writes the file again.
- The projection saver is a second background thread. It writes the newest payload it holds, one save at a time, so saves coalesce. It also waits at least 10 s after one save ends before it starts the next. So its CPU per wall-clock second has a bound that the save rate does not move, and D6 gives it a bar. The interval is an allowance, not a measurement, and it changes only on the drill's evidence. `save` streams the payload through `json.dump`, so a save shares the CPU and does not hold the interpreter for its whole length.
- A crash inside the interval loses only saves. The covered points and the start check find the lost items and rebuild (below).
- Where no writer is admitted to read beside, as after the store released its lease when idle, the round reads through `runtime.read_served` with `queue`. That read sends one empty admission unit to the store thread, whose checkout opens a writer, and the round then reads beside that writer on the drainer's thread. This read never runs the round on the store thread: if it fails, the round waits up to 1 s and tries again, and its items stay in the queue. Its items are this process's own commits, so they do not wait for the next request.
- The Source half of a page delta keeps its deferred worker on both arms, because its disk-built resolver walk can take seconds on a large vault. On the S1 arm the page delta's apply hands the Source half to that worker. The worker reads the store's point pair before its walk, then appends its Source rows to the queue as one merge-only item that carries that pair. Its apply replaces only the Source rows it computed, as the off arm's merge does. It is not a commit: the order check skips it, and it does not move the covered points. The ownership rotation and the name-drift refresh append merge-only items the same way. Until a save holds a merge-only item, the stamp reads as a lost update, so a crash before that save starts the rebuild at the next start, and the rebuild recomputes every family that a merge refreshes. A crash loses a pending Source walk on both arms, as before the change.
- The store thread takes no due-state lock that the drainer, the saver or the rebuild holds across an apply, a save or a build. The emission ledger, the unpersisted copy and the rebuild's schedule each get their own short lock.
- The emission ledger counts each governed write once. The drainer bumps it the first time an item applies. A replay, and an item that a round applies to two payloads, do not bump it again. An item that finds no projection when the drainer takes it bumps the ledger when the replay first applies it. The bump writes the ledger's sidecar under the ledger's own lock, which a delivery on a request worker also takes. So the bump does not run at the append, on the store thread.

**The reply waits only for its own items, and only when it owes a due-state block.**

- The terminal projection removes a leaf's `due_state` block from every reply (`mutation_terminal._without_advisory_due_state`). So the page's due block, a batch scope's due block and a Source capture's due block never reach a caller. On the S1 arm the leaf computes none of them, and nothing waits for them. The off arm computes them as before the change.
- The one due-state block that reaches a reply is the recurrence advisory of a Records write. On the S1 arm the leaf leaves a slot for it, and the worker computes it in the reply snapshot.
- First the worker's `before` step waits until the drainer has published the items of its save, up to an allowance of 100 ms. A reply that owes no recurrence advisory does not wait. This is an allowance, not a measurement, and the drill reports how often it runs out (task 1.6). The wait holds no lock and no snapshot.
- When the allowance runs out, the reply leaves the advisory out and marks it `sync: unavailable` with the reason `projection_behind`. When the save's own item failed to apply, or no projection is published, the reason is `projection_unavailable`. While a lost update waits for its rebuild, it is `projection_rebuilding`. When the advisory itself fails, it is `advice_failed`. A replay returns the same mark.
- A command that no request worker serves, such as one that another command's leaf runs on the store thread, has no step that waits for its items. Its leaf leaves the advisory out, and its terminal carries the mark with the reason `projection_behind` (`write_advice.mark_unserved`). A Source capture writes no Records, so it owes no advisory. A job on the store thread that answers no caller carries no mark, because no reply exists to carry one.
- A mutation with several Records writes reads the advisory once all its items are published, and carries the last one found, as the off arm does.
- A leaf that finishes after its worker answered still appends its items, and the append wakes the drainer.

**Points and covered points.** A point pair is a commit's audit point and Records transaction point. Both grow with each commit, so the pairs follow commit order. One pair is before another when neither of its points is greater and at least one is smaller.

- The covered points are the store identity and the point pair of the last item that the drainer applied. They live in a stamp file beside the projection (`.due-state-covered.json`), with the lost-update mark. The saver writes the stamp after the projection file lands, so the stamp is never ahead of the file. The projection file keeps its format, so a reader in another process and an off-arm process read it as before.
- The saver decides the stamp's lost-update mark after its file write, under the lock that the drainer holds while it writes a lost stamp. So a clean stamp never replaces a lost stamp that names an item the save does not hold. Each stamp write uses a temporary file of its own and an atomic replace.
- A failed save does not move the stamp. On the S1 arm `save` reports the failure to the saver, which keeps the payload and writes it at its next save. `save` still never raises to a delta's caller.
- After a crash, the file's covered points are those of the last save that landed, so they are before the commits whose items it lost.
- A clean stop drains the queue, for at most 5 s. Then the stop writes the last payload at once, without the interval, stamped with the store's point pair at the stop. When the file already holds every item, the stop writes only the stamp. The store's close runs the stop, and so does the interpreter's exit, so a one-shot process such as the command line keeps its last delta.
- An off-arm process leaves the stamp as it is. Its commits come after the stamp's points, so the next S1 start finds them and rebuilds. A projection without a stamp covers nothing, so the next S1 start rebuilds it. The first S1 start after the switch turns on also rebuilds once.
- A missing projection needs no check. The first due-state read that finds it missing schedules the rebuild (`served_entries`), as before the change.

**Finding a lost update.** An update is lost when its item fails to apply, when it arrives out of commit order, when its process exits before a save holds it, or when another process replaces the projection file.

- When an item fails to apply, or an item is before the covered points, the drainer records a lost update in the payload. It pins the covered points before that item. Every save keeps the mark and the pin until the rebuild publishes, so a crash before the publish still leaves the gap for the next start. Then the drainer starts the due-state rebuild.
- A delta that fails on every apply would keep whole-projection rebuilds running back to back while saves land. So a rebuild that failed applies ask for starts no sooner than 60 s after the last such rebuild ended (`FAILED_APPLY_REBUILD_SECONDS`, an allowance). Counting from the end keeps the bound when a rebuild takes longer than the allowance. The first failure rebuilds at once. The failures that arrive meanwhile share one rebuild, which reads every commit up to P_r, its point pair. The wait loses no update, because the mark stays until that rebuild publishes. Its cost falls on readers while it waits: each save's due-state advice is marked `projection_rebuilding`, and the due counts say they may be incomplete. A failed rebuild leaves its failures unanswered, so the retry does not wait. No drill produces a failing delta, so the allowance changes only on evidence from a real one.
- When the store opens on the S1 arm, before it serves a write, it reads the stamp and the store's point pair and runs one check. It uses the existing bounded read of the audit rows after the covered audit point (at most 1024 rows). Then the drainer loads the file.
- The check starts the rebuild when the file carries the lost-update mark or no covered points, or the store identity differs. It also starts it when a row names a Markdown page or has no path, when the rows exceed the bound, when the covered point is past the log's end, or when the Records transaction point moved. A row without a path is a migration, a rollback or a restore. Rows that name only other files need no rebuild.
- Before the check starts the rebuild, it records the lost-update mark, as the drainer does for a failed apply, and covers the store's own point pair. A stamp ahead of the store, as after a restore of the vault with the service state kept, would otherwise read every later commit as out of order and start a rebuild for each. Every later save keeps the mark until the rebuild publishes. So a second crash before the publish still leaves the gap for the next start.
- Items that this process appends after the open carry later points and wait in the queue.
- Another process can commit and save the projection while this process holds the payload in memory, as a command-line write does after this process releases the lease when idle. This process keeps the identity (inode, modification time and size) of the projection file that it last read or wrote. The saver compares it with the file before each save, and an in-process read that finds the file changed wakes the saver. When they differ, the saver records a lost update, writes the lost stamp, and does not write its own payload. The rebuild then reads the commits of both processes from the store.
- Two cases stay accepted losses. A write by the other process that lands between the saver's comparison and its own replace is the last-replace-wins update that `due_state.save` already accepts between two writers. A process that stops after its commit and before its save loses its delta, as on the off arm, unless this process saved nothing since, in which case the start check finds the commit.

**The due-state rebuild.** It is the existing full recompute (`reconcile`). On the S1 arm it runs as follows:

- When a rebuild is scheduled, the drainer starts to keep every item that it takes. One rebuild runs at a time.
- The rebuild builds off the store thread, in slices. One short owner-local served snapshot (`runtime.read_served`) reads P_r, its point pair, and the claims rows of a pending create, which no sweep of the vault finds before the ownership marker names it. The build then reads each collection in a served snapshot of its own (`runtime.read_slice`) and the pages in short batches (`find_corpus.corpus_sources`). Outside a served snapshot, a build reads every store collection as unserved and leaves it out, as the off arm's cold rebuild does (Known gaps). A caller that the store already binds, such as the store thread, builds in that one snapshot.
- Between two slices the build holds no store checkout and no snapshot of the store. A create, a coalesced publication or a handoff waits for a checkout, so it waits for one slice at most, and a slice does not wait for requests. A slice grows with the largest collection, and its longest time is not measured. A snapshot that stayed open for the whole build would also keep the WAL from being copied back.
- Every row and page that the build reads is at or after P_r. Where it reads later than P_r, the replay below still ends at the newest state: the kept items replay in commit order and the last one for each row wins. A revision can land before the build reads its collection, and then a kept row delta from before the revision meets the newer manifest. That delta changes its own row and keeps the newer manifest and the other rows, so a revision costs no new build.
- The build reads the outcome bindings and the recurrence groups before it audits, so the two indexes are never newer than the findings; a newer index would name only a row's new group, and the old group's finding would stay.
- A page that moves before its batch is read is gone from its old path. So after the last batch the build lists the pages again and reads each new path, until none is new, with four listings at most. A page that moves after its batch keeps its old path until the next rebuild, as in one snapshot.
- A slice that the store refuses waits up to 60 s. After that the build is incomplete, and it ends without a result. An import, an export or a folder move of a collection during the build ends it too. So a refused store is never published as an empty or unreadable collection. A collection whose own read fails twice is published as unreadable, because the store did answer.
- Only the background rebuild tries again. It waits 1 s before the second try and twice as long before each later one, up to 60 s, because each try can cost a whole pass. Any failure waits like this, and one that is not a refusal also writes a warning. A `reconcile` that the store refuses starts the background rebuild and raises.
- It hands the built payload, stamped P_r, to the drainer. Only a refused slice or a changed set of collections discards a build.
- The drainer replays onto the built payload each kept item that is not before P_r, in queue order. A kept Source item is replayed when its pair is not before P_r. The replay runs in the drainer's rounds, inside each round's snapshot, and counts toward each round's bound. Until the replay reaches the end of the queue, a round applies its new items to both payloads. Commit order makes the replayed items the newest ones, so the result holds every commit up to the last item. Then the drainer publishes, clears the lost-update mark unless a new one arrived, and stops keeping items.
- While the rebuild runs and a projection exists, the drainer keeps applying items to it, so reads stay as current as before and carry the mark. When the projection is missing, the drainer only keeps the items, and between two failed attempts it does not keep them either, because the next build reads their commits. Reads find no projection, as before the change.
- The kept items grow with the saves during one build, not with the vault. Another build needs the kept items while it runs, while it waits for its replay and while it is replayed. When a build attempt starts and no other build needs them, the drainer drops the kept items taken before it, because that build reads them all. When a build fails and no other build needs them, the drainer lets the kept items go, so a rebuild that keeps failing keeps items only while an attempt runs.
- The mark stays until a rebuild publishes, however often one fails.
- A rebuild that the store thread or the drainer starts hands its build on and does not wait for the publish. Any other caller of `reconcile` waits for the publish, up to 60 s.

With the switch off, `reconcile` and its scheduling stay as before the change. The projection is rebuilt only when it is missing, and the build always publishes.

**Coverage and marks.**

- Coverage reads `complete: false`, never `complete: true`, when the projection is missing, the collection's claims row is incomplete, the read fails, or a lost update waits for its rebuild.
- While a lost update waits for its rebuild, a due-state read and a save's due block carry the incomplete mark with the reason `projection_rebuilding`. Their shape follows the existing shape of each block (task 2.21).
- On the S1 arm, a save's due block is left out and marked `sync: unavailable` when its items missed the allowance, when its own item failed to apply, or when the projection is missing.

**Cost at the load target.**

- The store thread adds one queue append and one point read per committing unit. It never waits for an apply, a save or a build.
- The drainer opens one snapshot per round. Each apply costs what its delta cost on the store thread before the change, without the save. The owner-level route is an in-memory match over the maintained claims projection. A Records delta reads the rows it read before the change, and no read or delta reads every Records collection.
- The saver writes at most one whole file at a time, saves coalesce, and they keep the minimum interval. A reader in another process reads the file, so its view can lag the commits by the interval and one save. In-process readers read the drainer's payload.
- The start check is one bounded read. The due-state rebuild is the one O(N) step. It runs in the background and publishes once, and its replay costs the items kept during the build.
- Not changed: each save still writes the whole file, and a served read and a Records delta scan the observation family (Known gaps).

On the off arm, the inline routing, `routing_targets`, `reconcile` and `_check_unreflected_observations` keep their form from before the change.

## Alternatives considered

- **Keep the whole leaf on the store thread and speed up its phases.** This is S1. Rejected as the end state only if the bars still fail, because the store thread stays the global critical section and the next O(N) step stalls every save again.
- **Split the preflight first.** Rejected as the first stage. The preflight is CPU-bound and shares the GIL, and a vault-global stamp goes stale under concurrent saves. S1 removes the O(N) work whichever shape the save has, and S2 is judged on a cheaper baseline.
- **A commit counter and a commit path record in `store_meta`.** Rejected after a first implementation. A rollback leaves the counter where it was while a new migration refills the pages, and a commit by another lease holder or an older release does not move it. The audit log has neither gap, and the changes that write no row are no input of the corpus context (D1).
- **A new table or column for the key.** Rejected. The audit log already holds it and needs no migration.
- **Store the route that the saving caller's snapshot decides, and let each reader route what it could not.** Built first and rejected. A rebuild turned most recent rows into signals that only a reader could route. That reader then needed a Records census per read, and its row bound dropped rows in any large collection. Recovering the caller-scoped rows took a registry, an audit checkpoint and a repair of its own. The reader's re-filter already makes an owner-level route enough (D8).
- **Hold `_LOCK` only for an in-memory merge, and write the file outside it.** Rejected. The store thread would still wait for a worker's merge, and two deltas of the same Record could still apply out of commit order.
- **Let each worker apply its own deltas.** Rejected. Workers finish in any order, and a Record delta that applies before an earlier delta of the same Record leaves the older values.
- **Let each worker drain the queue under a drain lock, and merge a rebuild with the drained deltas by key.** Drafted first and rejected. A Records delta updates its row in place, so a merged row from the old projection can lack a lost Record, and the publish then covers the loss. A leaf that finished after its worker left its items for the next save. Every reply waited on one serial section that saved the whole file per item.
- **Let a waiting create recall the rebuild's one read, and start the rebuild again.** Built first and rejected. The publisher's own drain then met the next pass, and a pass that had been recalled too often no longer gave way, so it refused every create. Its snapshot also stayed open for the whole build and kept the WAL from being copied back. Slices need no signal.
- **One drainer thread that also saves.** Rejected. Items that arrive during a save would wait for it, so on a large projection most replies would miss their allowance.
- **Find a lost update on every read, by comparing the covered points with the store.** Rejected. The store's points run ahead of the covered points on every save until the drainer applies its item, and on each commit that queues no delta. A read cannot tell that lag from a loss without tracking each delta in flight. Inside one process the drainer knows a failed apply where it fails, and the next start finds a process exit.
- **Keep the terminal filter and the advice on the store thread.** Rejected. They cost time on the store thread and need none of its authority.
- **Key S2's stamp on the store revision.** Rejected for S2, because every derivation batch moves it and a split save would return to its worker after each one. S1 keeps the revision in its stamp, because an S1 save does not return to a worker.
- **Queue saves.** Rejected. `keep-every-write-attempt` rules it out: a covered save answers with its own outcome, never with a queued receipt.
- **Skip a writing advice step when the store is busy.** Rejected. A skipped reservation or record is lost advice. The steps write review state, not the store, and run under their own lock.

## What would change this design

- **S1 meets every bar.** S2 is not built. The proposal records that, and the S2 requirements leave the delta before archive.
- **The warm preflight cannot get well under W at 20,000 pages.** The store thread is still freed, but W then needs incremental contract indexes.
- **Retries exceed 1% in the contended cell after S2.** Add a bounded recheck on the store thread for small deltas, or a stamp per page set.
- **GIL contention pushes the unit past the bar.** Cap concurrent preflights, or move them to a process pool.
- **The soundness gate (tasks 2.1 and 3.0) fails for an input.** Cover that input with its own revision in the stamp, or read it only at a revision that derivation has reached.
- **Saves without a stamp are a large share of the drill.** Give restricted callers a stamp in a later change.
- **Due blocks marked `projection_behind` exceed 1% of saves in a cell.** Size the allowance from the drill's wait, or give the projection a store that updates one row at a time.
- **The projection saver misses its CPU bar at the 10 s interval.** Lengthen the interval if readers in other processes can bear the lag, or give the projection a store that updates one row at a time.

## Evidence: the soundness check (task 2.1)

**Scope: the corpus context only.** This check covers the inputs of the resident corpus context and shows the audit-log key sound for it. It does not cover the inputs of the contract verdict. The S1 stamp is safe without that half, because `StoreIdentity` still carries the store revision (D4, "The stamp"). The verdict half is owed before S2's stamp drops the revision (tasks 3.0 and 3.6).

**Verdict for the corpus context: the key is sound.** Each input below is in one of the three classes of D1.

- **Store page bytes: canonical, named by the log.** On a live store only `write.commit` changes a page's bytes in `store_pages` (`_put_page`, `_delete_page`, `_move_page`), and each writes a row for each path it changes. A migration fills the pages and writes a row without a path, which makes every older point unable to name the pages. A rollback empties them and writes the same kind of row. The projector and one schema upgrade set `mtime_ns` only, and the census entry of a stored page carries no mtime (`_stored_page_entry`). The `store_pages` table of `media_capacity.py` lives in another database.
- **Binaries: named by the log, and no input.** Binary records and moves write rows, but their paths are not Markdown, so they do not count toward a delta. The corpus context reads no binary.
- **Relationship-only commits: no input.** They keep the page's bytes and write no row. The corpus context holds no relationship fact.
- **Refresh-only commits: proved from disk.** A refresh names only files that the store does not own. The store keeps no row for them, and the disk walk finds their change.
- **Stored unit ids: named by the log where bytes change.** `unit_anchors.land` and `relationships.move_unit` run inside `write.commit`. A landing requires a put of its page in the same change (`StoreChange.__post_init__`), and that put writes a row when it changes the page's bytes. The unit tables that `land` writes are no input of the corpus context. Alias restore runs only in `migrate.py`, whose row makes every older point unable to name the pages. The alias rewrite of a rollback commits through `write.commit`.
- **Derived unit links (`graph_unit_links`): not a corpus input.** The corpus context does not read them. They are an input of the contract verdict (`unit_references.require_kept`), and there they are not always read at a caught-up revision ("Known gaps"). That belongs to the verdict half of this check.
- **Stored relationship facts (`unit_edges.with_stored_facts`): not cached.** The preflight reads them in its own snapshot and sets them on a copy of the context. The resident context does not hold them, so the corpus key needs no cover for them. They are an input of the verdict.
- **Media bindings (`media_bindings.py`): not an input.** Neither `semantic_contract.py`, `capture_inventory.py` nor `find.py` reads them.
- **Registries, overlay and access policy: own entry in the census.** They are configuration entries of the census (`_config_census`): the stored row's hash when the store owns the file, else its stat, plus the policy fingerprint and the rederivation revisions in `store_meta`. The relation and language registry identities are checked beside them. An advance runs only when every one matches. Otherwise it leaves the context to the builder.
- **Markdown that the store does not own: proved from disk.** `_disk_page_census` walks those files. An advance drops the event caption, so the next reader proves them again, and a reader whose proof fails patches the changed files by the page delta.
- **Derivation and rederivation: no key movement.** They move `store_mode.revision` and write no audit row.
- **Another writer of the same store: named by the log.** A commit by another lease holder or by an older release writes the same rows.

Tests. Each compares the corpus that a reader gets after the change with a build from nothing:

- each kind of page commit, on both arms of the switch: `test_the_corpus_a_commit_advances_equals_a_build_from_nothing`;
- a derivation batch, which leaves the context current: `test_a_derivation_batch_leaves_the_resident_corpus_current`;
- a commit whose hook never ran in this process: `test_a_reader_advances_by_the_audit_log_when_no_hook_ran`;
- a commit by another writer of the store, on both arms: `test_a_commit_that_this_process_never_saw_is_not_served_stale`;
- a rollback and a new migration: `test_a_rollback_and_a_new_migration_never_serve_the_pages_from_before_them`;
- an import of attachments and a folder trash within the limit, which advance without a walk: `test_an_import_of_many_attachments_leaves_the_corpus_to_advance` and `test_a_folder_trash_of_pages_within_the_limit_leaves_the_corpus_to_advance`;
- an edit of a file that the store does not own: `test_a_reader_patches_an_outside_edit_to_a_file_the_store_does_not_own`;
- a build during which more pages change than one delta holds: `test_the_builder_publishes_when_a_scan_meets_more_changed_pages_than_one_delta_holds`;
- a build during which a file that the store does not own changes or goes: `test_the_builder_publishes_when_a_file_the_store_does_not_own_changes_during_its_build`;
- a relationship-only commit, a refresh-only commit, an import of an outside edit and a held correction, on the S1 arm: `test_the_corpus_after_each_other_kind_of_commit_equals_a_build_from_nothing`.

## Evidence: the corpus cache misses (task 2.12)

**Status: the labels are fixed on the S1 arm; the cause of the misses that the diagnosis of 2026-11-30 saw is not found.** No data shows which input moved for each of those misses, and this change ran no live service to find out. Task 2.12 stays open for that cause.

- **`registry_not_live`: a wrong label in store mode.** In store mode no watcher seeds the freshness registry, so `_event_miss_reason` returned this label for every store-mode miss before it tested any cause. On the S1 arm a store-mode miss is named by the store-hit proof that failed (`_store_resident_entry`): `cache_cold`, `language_registry_changed`, `relation_registry_changed`, `config_unreadable`, `config_changed`, `store_changed` or `unowned_files_changed`. The test is `test_a_store_vaults_corpus_miss_names_the_store_proof_that_failed`.
- **`config_unreadable`: a new label.** On the S1 arm a store-mode census that cannot be read gets its own label. Before, it fell through to `config_changed`.
- **`config_changed`: narrowed.** It was the label for every miss that no earlier test named. In store mode that included a census that was equal to the recorded one, where the walk of the files that the store does not own had failed. On the S1 arm a store-mode miss gets `config_changed` when the overlay, a registry pass or the access policy moved, and also when the store's lineage changed: a takeover writes a new `instance_id`, which the census entry of the store holds. The builder rebuilds the corpus on such a change by design. A derivation batch no longer causes a miss, because the key holds the audit point (task 2.3, `test_a_derivation_batch_leaves_the_resident_corpus_current`).
- **`unowned_files_changed`: the new catch-all.** On the S1 arm a store-mode miss gets this label when every input above holds. That covers a walk that found a changed file that the store does not own, a walk that could not be read, and a state that another thread changed between the failed proof and the label.
- **With the switch off, and for a file-mode vault on either arm,** the labels are those from before the change.

What a label shows: which proof failed, not why the input moved. A `config_changed` that the drill sees outside its overlay change, or many `unowned_files_changed`, is the next lead.

## Evidence: the scope of the switch (task 2.13)

`EXOMEM_STORE_WRITE_WORKER` is on by default. It is the rollback, not a gate: off returns a save to its path before the change. It is the only switch of S1. A process reads it once and keeps the answer for its life (`runtime.worker_writes_enabled`). In a service that read is at the store's start. One process holds one resident corpus context, one builder and one queue, so it cannot serve both arms. The drill runs each arm in its own process (task 1.4).

Off, a save runs as before the change:

- the whole command runs on the store thread, and the reply is filtered there;
- the corpus context keys on the store revision, and the commit hook advances it by the commit's own paths (`advance_corpus_for_store_commit`, as on main);
- no background builder starts or wakes, and a corpus build or reconcile on the store thread is allowed;
- a reader whose store-hit misses does not advance the context;
- a borrowed corpus reports the store revision from its census, as on main;
- no reply is cut, so no withheld-reply record is written;
- the corpus miss labels are those from before the change;
- records routing runs inline, its fault costs the advice without a mark, and the reply is presented without a routing recheck;
- every projection delta runs in the leaf, and the observation family stores the route that the save's routing returned;
- `reconcile` rebuilds only a missing projection, always publishes, and keeps no unrouted signal.

On, every S1 behaviour runs: the reply built on the worker, the corpus key on the audit log, the commit hook's and the reader's advance by the log, the builder, the refusal on the store thread, the withheld-reply record of a cut reply, the revision of a borrowed corpus from the store's snapshot, the store-mode miss labels, the routing-fault mark, the projection queue with its drainer and saver, the owner-level stored route, the covered points with the start check, the rebuild's replay, and the marks of D8.

Not switched, each because it does not change what the off arm does:

- The idempotency store creates the `terminal_withheld` table and its index when it opens (`CREATE ... IF NOT EXISTS`). The off arm never writes or reads it, and the S1 arm reads it on a replay (task 2.10). One schema for both arms lets a process on either arm open a state directory that the other arm wrote.
- The read-beside `COLLECTION_STORE_BUSY` refusal carries its admission cause in the error's `store_admission` attribute. The terminal read records that cause with the fallback.
- `StoreIdentity` carries the store revision beside its entries. On the off arm the entries already hold the revision, so the added comparison decides nothing new.
- `Routed.store_mode_write`, the `keep_store` parameter of `_attempt_store_write`, the `optional` parameter of `_schedule_resolver_warm`, `StoreServer.read_write_terminal` and the `terminal` execution mode: their defaults keep the off arm's path, and only S1 code passes another value or calls them.
- `is_canonical_terminal` and the renamed census helpers are refactors with the off arm's results unchanged.
- The covered points live in a stamp file beside the projection, which keeps its format. An off-arm process leaves the stamp as it is. A running S1 process finds that process's save by the file's identity, and the next S1 start finds its commits after the stamp's points (D8).

Tests on the off arm: `test_the_corpus_a_commit_advances_equals_a_build_from_nothing[...-switch-off]`, `test_a_commit_that_this_process_never_saw_is_not_served_stale[switch-off]`, `test_a_served_save_marks_where_its_leaf_returned[switch-off]` and `test_a_refusal_whose_filter_fails_answers_as_the_store_thread_path_does`, which compares the two arms.

## Known gaps

**The first save after a wide change prepares it on the store thread.** Its preflight enriches each page that changed, up to half of the corpus, and derives every relation again when more than half of the pages are reached. Other saves wait behind it. The start-up warm fills this memo off the store thread (`warm_writer_enrichment`), and no warm-up refills it after a wide change. The code is older than the wide advance.

**An unmarked vocabulary block.** When the CPU allowance for optional advice or the call's deadline runs out, the reply leaves the vocabulary block out without a `sync: unavailable` mark. So an empty vocabulary block can mean "could not run". Not fixed here.

**A restore of the same store under a running process.** A copy of the store file restored from a backup keeps the store's `store_id` and `instance_id`, and so its lineage. Its audit log ends before the point of a corpus that a running process holds. Until the log passes that point, the advance finds the point past the log's end and the builder rebuilds. But commits that no hook or reader of the process sees, such as those of another writer, can carry the restored log past that point first. The process then reads only the rows after its point, and keeps the pages that the restore took back. This needs a file-level restore under a running service and such commits, so the risk is narrow. A check of the row at C, one seek on the key, would close it. Not fixed here.

The start check of D8 shares this gap for the due-state projection only when the commits after the restore name no Markdown page and move no Records transaction. Not fixed here.

**Cost that grows with the observation family.** The due-state projection is one JSON file that grows with the vault. Each save rewrites the whole file, and a served read and a Records delta scan the observation family. That cost grows with the stored observations, before and after this change. S1 moves it off the store thread, coalesces the saves and adds no read of every Records collection. A bounded cost needs a store for the projection that updates one row at a time, which is a change of its own.

**Readers in other processes see a lagging projection on the S1 arm.** The saver keeps a minimum interval between saves, so the file can lag the commits by the interval and one save. In-process readers read the drainer's payload and do not lag. Before the change, each delta saved the file at once.

**The off arm keeps a lost update of a cold rebuild.** With the switch off, a delta finds no projection during a cold rebuild and does nothing, as before the change. If the build read the page before that commit, the publish misses it, and nothing rebuilds a projection that exists.

**The off arm's cold rebuild leaves the store's collections out.** With the switch off, a background rebuild of a missing projection runs outside a served snapshot, as before the change. It reads every store collection as unserved, so their claims rows are missing and their coverage reads incomplete until a governed reconcile runs on the store thread. The S1 rebuild reads each in a served snapshot of its own (D8). Old debt, not fixed on the off arm, because the rollback must return what it returned before the change.

**A keyed replay returns the routing advice that its reply stored.** The reply's snapshot decides whether the caller may see the collection that the routing advice names. A replay returns the stored outcome through the terminal filter, which does not check that collection again. So a caller that loses read access to it after the save still sees its name on a replay, on both arms, as before the change. A fix checks the named collection's visibility when the replay is filtered, on both arms. Not fixed here.

**The off arm's quiet routing fault.** With the switch off, a routing fault costs the routing advice without a mark, as before the change. A mark there would change what the rollback returns.

**Old debt, not fixed here.** After a derivation slice is cut, the store thread serves its queued requests before the next slice (`_derive_owed` in `collection_store/runtime.py`). A whole-leaf save served then can read `graph_unit_links` that lag the current commit. S1 does not change this. The pin rule of S2 avoids it for a split save.

## Open questions

**For the operator (one):** may advice past the answer budget arrive by reference or on the next turn, not in the save reply (stage S3)? The proposal states the options and the recommendation.

**Open for evidence, not for the operator:**

- Answered for the corpus context: the audit-log key is sound (task 2.1, "Evidence: the soundness check"). Open: the inputs of the contract verdict, which S2's stamp needs (tasks 3.0 and 3.6).
- Where the outcome record lives, and whether the advice attach is one short store-thread unit (task 2.10). The commit unit of S2 also needs it (task 3.5).
- Which callers of a due-state delta read its result on the store thread, and where each reads it once the delta is queued (task 2.18).
- Where the clean stop of the store runs, so that it can drain the queue, flush the saver and stamp the covered points (task 2.19).
- Why the `config_changed` and `registry_not_live` corpus-cache misses that the diagnosis saw fire. The labels are fixed on the S1 arm; the cause is not found (task 2.12).
- Whether S2 runs, by the rule in D7 (task 2.15).
