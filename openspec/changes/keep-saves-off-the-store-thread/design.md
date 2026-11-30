## Context

Checked against main at a6d88d6c2. A statement marked "(inferred)" comes from reading the code and has not been run. The staged tasks verify each one.

On 2026-11-28 the store-mode migration undid `shorten-mutation-critical-section`. `route` in `collection_store/runtime.py` sends every store-mode write to the store thread. `_attempt_store_write` in `writer_lease.py` then runs the whole leaf there, through `server.call`. The store thread became a wider mutation boundary than the file-mode boundary that `shorten-mutation-critical-section` narrowed. The fix puts the narrow critical section back, with the store thread as the boundary.

The diagnosis of 2026-11-30 shows two per-save phases that grow with the vault: the corpus context in the preflight, and the records routing after the commit. A third, the vocabulary advice, waits for the boundary. All three run on the store thread.

Terms used in this change, each with one meaning:

- **Request worker:** the thread that serves one request.
- **Preflight:** all work of a save before its commit unit.
- **Commit unit:** the short piece of a save that runs on the store thread.
- **Advice:** the optional guidance that a save computes after its commit. It cannot change a committed outcome.
- **Revision R:** the store state that one preflight reads.
- **Answer budget W:** the time a save has to answer, measured from its entry. `keep-every-write-attempt` sets W to 1000 ms behind `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`. While that switch is off, W is the save's existing request budget less its delivery reserve. This change adds no budget constant.

## Goals / Non-Goals

**Goals:**

- A store-mode save holds the store thread for its commit unit only, about 1 s or less at p95.
- A save answers within about a second at the load target: 20,000 pages and a hub that 10,000 pages link to (the store load drill).
- Every check in the preflight costs in proportion to what changed, not to the vault.
- Nothing is lost: advice that an answer cannot carry stays durable.

**Non-Goals:**

- A faster cold corpus build. The build stays O(N) and moves off the store thread.
- A change to any validity verdict, refusal code or the commit transaction.
- The records-routing fix. It lives on branch `perf/cheaper-saves-on-store-thread`.
- The answer budget, its switch or the kept rows. `keep-every-write-attempt` owns them.

**Load and latency target.** The load target is the drill's 20,000 pages and 10,000-link hub. The budgets are `ordinary-write-warm` at p95 under 1000 ms (`request_latency_contract.json`) and store-thread time per save at about 1 s or less at p95. The preflight and the corpus advance cost O(delta) in the pages changed since the context's audit sequence. A cold build is the one O(N) step, and it runs on a reader.

## Decisions

### D1. Only the commit unit runs on the store thread

**Off the store thread, on the request worker:** routing, the guarded read, registries, corpus context, page states, unit references, the relationship proof, the contract evaluation and the validity stamp (`semantic_writes.py`, from the preflight entry to the stamp).

- These run inside `StoreServer.read_beside(..., queue=False)`. It gives a pooled reader at the last commit, a `SnapshotHandle` that refuses every write, and a pinned policy.
- Routed Records reads stay on the worker, because `route` returns no server while a writer is bound.
- The single-writer invariant holds: a write that a preflight attempts fails loudly, as the `read_beside` docstring states.

**On the store thread, one short unit:**

- the boundary, the stamp check, source-closure enforcement, the manifest and the creation lock;
- the `write.commit` transaction, which holds page bytes, audit rows, projection intents and derivation intents in one transaction (`vault_store/write.py`);
- the generation bump and the outcome record (inferred: S1 confirms where that record is written).

`call_store_unit` carries the unit. It returns the value, the error and the commit observation across threads (`collection_store/source_dependencies.py`).

**Gap: one revision R for everything the preflight reads.** `read.request_snapshot` and the `SnapshotHandle` open two readers. Page reads must bind to the handle's transaction, as `records_page_snapshot` already does (inferred).

**Gap: the `read_beside` fallback.** When no writer is admitted, `_read_beside` falls back to running the work on the store thread. A write's preflight must never take that path. It sends an empty unit first to open the writer, then prepares (inferred).

**Stale-write checks stay where they are.** The O(1) stamp check at R (`validity_stamp_current`) and the per-page `PathGuard` that raises `STALE_SEMANTIC_WRITE` inside the transaction both stay.

**A moved revision.** Today the commit re-runs the whole preflight inside the boundary. Instead the unit never revalidates. It hands `BasisMoved` back to the worker, which re-runs `_revalidate_existing_preflight` at the new revision R' and resubmits until W runs out. Then the save answers `COLLECTION_STORE_BASIS_MOVED` (retryable, `committed: false`) and keeps its input (inferred).

**A stamp change is required before the split can work.**

- `StoreIdentity` keys on `store_mode.revision`, and every derivation batch bumps it (`vault_store/derivation.py`).
- Today nothing interleaves inside one store-thread request, so a stamp rarely goes stale. Once units interleave with derivation drains, almost every stamp would be stale (inferred).
- Fix: key on the last `store_audit.seq`, which is append-only. Keep the registry revisions and the configuration entries. They already include the access-policy fingerprint.
- **Open, not yet verified:** this is sound only if the verdict reads no derived state outside canonical page bytes, registries and the parser version. `unit_edges.with_stored_facts` reads the stored relationships, and the media bindings keep their own revision (`media_bindings.py`). Task 2.1 checks both, and S1 does not ship until it passes.

**Resolver prime.** `prime_resolver_from_entries` moves out of the unit and runs on the worker after the commit (S2, inferred).

### D2. Post-commit work

**Must finish before the reply:**

- The commit transaction. Its durable follow-ups (audit, projection, derivation) are already atomic with it.
- The outcome record that an idempotent replay reads (inferred).
- Read-your-writes already holds without more work: a read waits up to 1 s for the derivation of saves acknowledged before it began (`_caught_up` in `vault_store/read.py`).

**Off the store thread, within the rest of W:** structure suggestion, records routing, observation delta, due state, capture sweep, entity candidate, undeclared referents and relation context, and the vocabulary advice. All of it is advisory, and the code states that it cannot change a committed outcome (`vocabulary_delivery.py`).

**Nothing is lost.**

- Advice that misses the budget becomes a durable advice intent, written in the commit transaction like the derivation intents. A drain delivers it off the store thread through the result reference of `accelerate-durable-write-acknowledgement` (inferred).
- Steps that write become their own probe-only units that never wait: `take_advisory`, which reserves a notice, and `promotions.record_page_write` (inferred).

**Open for the operator:** whether advice past the budget may arrive by reference or on the next turn, not in the save reply (stage S3). The recommendation is to do it behind the `keep-every-write-attempt` switch, with a real-model proof, because agents see the change. Stage S1 keeps advice in the reply.

### D3. Corpus context

- **Who builds it.** Cold builds run only in the background warm (`read_served`, which never queues). The preflight advances a resident context off the store thread.
- **Advance cost is O(delta).** The preflight reads the paths changed since the context's audit sequence from `store_audit`, then applies the existing page delta (`advance_corpus_for_store_commit`, limit `_PAGE_DELTA_LIMIT` pages). Today a missed advance falls back to a reconcile of every page row, which is the O(N) cost on a cache hit (the mechanism is verified, the attribution is inferred).
- **Guard.** `_build_corpus_context_with_census` raises `MUTATION_WARMING` when `on_store_thread(root)` is true. S1 ships the guard as a counter. S4 makes it a refusal, once no leaf prepares on the store thread.
- **Cold cost.** A full build runs on a reader, off the store thread. While the context is cold, a keyed save that needs it joins the build for at most W, then answers `MUTATION_WARMING` with its input kept. An unkeyed save answers at once, as `hosted-mutation-safety` already requires. Other saves and the store thread do not wait.
- **The store-thread rule applies to whole leaves only.** `hosted-mutation-safety` says that a write attempted on the store thread keeps the immediate refusal, because that thread never parks. A split save's preflight is not attempted on the store thread, so the keyed wait of that requirement governs it.
- **Existing bounds still apply.** The join also obeys the parked-worker cap that a busy boundary uses, and the 2.0 s bound of `bound-corpus-context-flight-join` once it lands. The smallest bound wins.
- **A registry, overlay or policy change is a cold rebuild by design.** Open: why the `config_changed` and `registry_not_live` misses fire as often as they do. S2 investigates.

### D4. Reuse, the gap and the maintenance cost

**Closest mechanism.** Record-request execution plus `store_unit` (`collection_store/runtime.py`, `collection_store/source_dependencies.py`). It already keeps request ownership off the store thread while bounded units visit the writer.

**Also reused:** `read_beside` and `read_served`, the validity stamp, the revalidation, the corpus advance, the derivation and projection intents, and the claims projection `_load_shared` (`due_state.py`).

**The gap, which is the custom work:**

- Leaves write their commit as a closure. `commit_existing` and `commit_creation` come first. The plan function of `one-write-pipeline` later gives every leaf one seam.
- The canonical stamp.
- The audit-delta advance.
- The one-reader snapshot.
- `_attempt_store_write` chooses the split or the whole path from a flag that the leaf declares on its `Command`, beside `busy_intake`. It never chooses from a list of command names (registry rule C6). `_NARROW_BOUNDARY_COMMANDS` in `writer_lease.py` is such a list. It is old debt, and the new flag does not copy it.

**Maintenance cost.** Two execution paths until every leaf moves. A retry loop with its own tests for a stale basis and for the livelock bound. S4 deletes the whole-leaf path.

### D5. Proof

**Instrument, landed first so the "before" uses the same one.** One occupancy record per take and per tick in the store server's `_serve` and `_run`. Each record has a request id, an execution mode, a call site and seconds on the store thread. `store.serve` is timed on the caller's side, and the mutation journal starts timing at the take, so neither gives store-thread time per request or per tick today.

**Drill.** Add a write cell to the store load drill, which is read-only today. Run `observe`, `remember` and `edit` uncontended, then with 8 concurrent clients at half writer load. The generated vault has 20,000 pages and a 10,000-link hub.

**Bars.**

- Store-thread seconds per save at or under about 1 s at p95.
- `ordinary-write-warm` p95 under 1000 ms, read in the uncontended cell.
- `COLLECTION_STORE_BASIS_MOVED` plus busy answers at or under 1% of saves.
- Zero corpus builds on the store thread.
- A conflict cell (two saves of one title, two edits of one page) gives the same refusals as today.

**Comparison.** Before and after on the same generated vault and host, reported as the per-case difference with a confidence interval. An interval that includes zero is "no change".

**GIL risk (inferred).** Preflights are CPU-bound and share the GIL with the store thread. The 8-client cell measures the unit's wall time under that contention.

### D6. Staging

- **S0:** the instrument and the drill's write cell. Measure the "before".
- **S1, the largest win:** split `observe`, `remember` and `edit` behind a switch, with the canonical stamp, the guard as a counter, and advice still in the reply but computed off the store thread. No change to reply content. A save whose revision keeps moving can now answer the retryable `COLLECTION_STORE_BASIS_MOVED`, which the 1% bar limits. The records-routing fix on its own branch matters here, because `preserve_evidence` holds the boundary through routing today.
- **S2:** fast checks. The audit-delta advance, the carrier probe, the resolver prime out of the unit, and sub-spans for the unattributed preflight time.
- **S3:** advice past the budget delivered by reference, if the operator agrees, with a real-model proof.
- **S4:** the other leaves through the plan function. The guard becomes a refusal. The whole-leaf path goes.

## Alternatives considered

- **Keep the whole leaf on the store thread and speed up its phases.** Rejected. The store thread stays the global critical section, so the next O(N) check or cold build stalls every save again.
- **Queue saves.** Rejected. `keep-every-write-attempt` rules it out: a covered save answers with its own outcome, never with a queued receipt.

## What would change this design

- **The warm preflight cannot get well under W at 20,000 pages.** The store thread is still freed, but W then needs incremental contract indexes.
- **Retries exceed 1% in the 8-client cell.** Add a bounded recheck on the store thread for small deltas.
- **The canonical stamp turns out unsound.** Give derivation its own counter instead.
- **GIL contention pushes the unit past the bar.** Cap concurrent preflights, or move them to a process pool.

## Open questions

**For the operator (one):** may advice past the answer budget arrive by reference or on the next turn, not in the save reply (stage S3)? The proposal states the options and the recommendation.

**Open for evidence, not for the operator:**

- Whether the canonical stamp is sound (task 2.1). It blocks S1.
- Where the outcome record lives, and whether one transaction can carry it (task 2.5).
- Why the `config_changed` and `registry_not_live` corpus-cache misses fire (task 3.5).
- Which sub-phase of the preflight costs time that no span attributes today (task 3.4).
