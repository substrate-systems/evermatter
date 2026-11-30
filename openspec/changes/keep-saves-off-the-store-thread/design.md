## Context

Checked against main at a6d88d6c2. A statement marked "(inferred)" comes from reading the code and has not been run. The staged tasks verify each one.

On 2026-11-28 the store-mode migration undid `shorten-mutation-critical-section`. `route` in `collection_store/runtime.py` sends every store-mode write to the store thread. `_attempt_store_write` in `writer_lease.py` then runs the whole leaf there, through `server.call`. The store thread became a wider mutation boundary than the file-mode boundary that `shorten-mutation-critical-section` narrowed.

The diagnosis of 2026-11-30 shows three per-save phases that grow with the vault. All three run on the store thread:

- the corpus context in the preflight, which falls back to a reconcile of every page row when its advance misses;
- the records routing after the commit, which rereads every Records collection;
- the vocabulary advice, which waits for the boundary.

Terms used in this change, each with one meaning:

- **Request worker:** the thread that serves one request.
- **Preflight:** all work of a save before its commit.
- **Commit unit:** the short piece of a save that runs alone on the store thread. It exists only in stage S2.
- **Advice:** the optional guidance that a save computes after its commit. It cannot change a committed outcome.
- **Commit counter:** a counter that `write.commit` advances in its own transaction on every commit and that derivation never advances (D1).
- **Context point C:** the pair of commit counter and last audit sequence that a corpus context stands at.
- **Revision R:** the store revision that one preflight pins.
- **Answer budget W:** the time a save has to answer, measured from its entry. `keep-every-write-attempt` sets W to 1000 ms behind `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`. While that switch is off, W is the save's request budget less its delivery reserve. This change adds no budget constant.

## Goals / Non-Goals

**Goals:**

- A save answers within about a second at the load target: 20,000 pages and a hub that 10,000 pages link to (the store load drill).
- Every check of a save costs in proportion to what changed, not to the vault.
- A save holds the store thread for about 1 s or less at p95, ticks that it owes included.
- Nothing is lost: advice that an answer cannot carry stays durable.

**Non-Goals:**

- A faster cold corpus build. The build stays O(N) and moves off the store thread.
- A change to any validity verdict, refusal code or the commit transaction.
- The records-routing fix. It lives on branch `perf/cheaper-saves-on-store-thread`.
- The answer budget, its switch or the kept rows. `keep-every-write-attempt` owns them.

**Load and latency target.** The load target is the drill's 20,000 pages and 10,000-link hub. The budgets are `ordinary-write-warm` at p95 under 1000 ms (`request_latency_contract.json`), and the bars of D6. The advance and the preflight cost O(delta) in the pages changed since the context's point. A cold build is the one O(N) step, and it runs on the background builder.

## Decisions

### D1. A commit counter that only canonical commits advance

`store_mode.revision` moves on every `write.commit` and on every derivation batch (`vault_store/derivation.py`) and rederivation (`vault_store/rederive.py`). A key on it goes stale whenever derivation runs, so it cannot tell "a page changed" from "a derived row changed". `store_audit.seq` is append-only, but it cannot serve as the key either. A relationship-only commit, a refresh-only commit and the import, held-correction and binary-move paths write no audit row, although each goes through `write.commit`.

The key is a new commit counter:

- `write.commit` advances it inside its own transaction, on every commit whatever it changes.
- Derivation and rederivation never touch it.
- It is a column on `store_mode` and needs a store-schema migration (task 2.2). The task checks the read-schema rule in `collection_store/schema.py` and the upgrade-barrier rule in `CONTRIBUTING.md`.

The context point C of a corpus context is the pair (commit counter, last audit sequence), read in one snapshot. The counter says whether any canonical commit happened. The audit log names the pages that changed.

**The soundness gate (task 2.1) must pass before S1 ships.** The counter is sound for a key only if each input of the verdict and of the context is one of three things: canonical and moved by a commit; covered by its own revision in the stamp; or read only at a revision where derivation has caught up. The inputs to check:

- relationship-only commits, which move the counter and write no audit row;
- derived unit links (`graph_unit_links`), which `unit_references.require_kept` reads and which raise `VAULT_STORE_DERIVED_BEHIND` when they are not current;
- stored relationship facts (`unit_edges.with_stored_facts`);
- media bindings, which keep their own revision (`media_bindings.py`);
- the registries, the overlay and the access-policy fingerprint.

If the corpus context itself reads a stored relationship fact, a counter move with no audit row is a miss for the advance, and the builder handles it.

### D2. Corpus context: advance by delta, build in the background, refuse on the store thread

- **Advance cost is O(delta).** A save reads the context's point C, then the audit rows after C's audit sequence, then applies the existing page delta (`advance_corpus_for_store_commit`, limit `_PAGE_DELTA_LIMIT` pages). When only derivation moved the revision, the counter has not moved and the context is current. Today that case is a miss that falls back to a reconcile of every page row (the mechanism is verified, the attribution is inferred).
- **Order.** Read C, pin R at or after C, then advance forward to R. Never advance backward. A context that another thread advanced past R is left alone, and the save advances its own held copy. A thread publishes an advanced context only forward.
- **The advance on the store thread stays.** `on_store_commit` in `find.py` advances the resident context across one commit on the store thread today. It applies a page delta within the limit. That is not a build or a reconcile, and S1 keeps it.
- **Who builds.** A background builder, which S1 will add, owns every corpus build and reconcile. It starts at service start and wakes when a save is refused. It reads the pages in bounded snapshots, so that no one snapshot pins the write log for the whole build. Before its first batch it records the audit sequence. After its last batch it re-reads every path that the audit names after that sequence, in rounds, until the delta is within the limit. It publishes at the point of its last snapshot. The existing background warm (`read_served`) is the closest mechanism. The gap is that it reads under one snapshot.
- **Refusal on the store thread.** S1 will make `_build_corpus_context_with_census` and the census-walk reconcile raise `MUTATION_WARMING` (retryable, `committed: false`) when `on_store_thread(root)` is true, and wake the builder. `hosted-mutation-safety` already gives a write on the store thread the immediate warm-up refusal, because that thread never parks. A refusal ships in S1, not a counter, because a counter lets the O(N) step run.
- **The first save does not own a build.** A save asks the builder and never runs a cold build on its own thread. After S2 a keyed save joins the builder's build for at most W, then answers `MUTATION_WARMING` with its input kept. An unkeyed save answers at once, as `hosted-mutation-safety` already requires. The canonical requirement "Keyed Writes Wait Out Warm-Up Within Their Request" stays as it is. A change of it would add a requirement body over 500 characters.
- **Existing bounds still apply.** The join also obeys the parked-worker cap of a busy boundary. The 2.0 s join bound of `bound-corpus-context-flight-join` is on main (`_CORPUS_CONTEXT_JOIN_TIMEOUT_SECONDS`). The smallest bound wins.
- **A registry, overlay or policy change is a cold rebuild by design.** Open: why these misses fire (`config_changed` and `registry_not_live`), and why as often as they do. Task 2.11 investigates. With the refusal in place each miss is a retry that an agent sees, so the cause matters.

### D3. Advice runs outside the store-thread call

**Must finish before the reply:**

- The commit transaction. Its durable follow-ups (audit, projection, derivation) are already atomic with it.
- The outcome record that an idempotent replay reads (inferred).
- Read-your-writes already holds without more work: a read waits up to 1 s for the derivation of saves acknowledged before it began (`_caught_up` in `vault_store/read.py`).

**Outside the store-thread call, at the commit seam:** structure suggestion, records routing, observation delta, due state, capture sweep, entity candidate, undeclared referents, relation context and the vocabulary advice. The leaf returns its committed state and a closure that holds the advice. `_attempt_store_write` runs the closure on the request worker after `server.call` returns. All of it is advisory, and the code states that it cannot change a committed outcome (`vocabulary_delivery.py`).

**Steps that write.** `take_advisory` reserves a notice, and `promotions.record_page_write` records an entity creation. Both write review state, not the store. They run on the worker under their own review-state lock, as they do today. They are never skipped when the store is busy, because a skipped reservation or record is lost advice. This change adds no unit for them.

**Vocabulary advice probes.** The carrier probes the boundary once and never waits for it.

**Records routing: read context and data source.**

- With a writer bound, `due_state.routing_targets` recomputes the claims of every Records collection per save (`_recompute_claims`), and filters through the bound writer. That is the cost the diagnosis found, and it runs on the store thread.
- After this change routing runs on the worker after the commit. Its read context is opened after the commit, so it sees the saved page. It applies the caller's own release filter (`routing_visibility`, with the principal and purpose), not the commit's writer.
- Its data source is the maintained claims projection (`_load_shared`), which keeps each collection's row. The branch `perf/cheaper-saves-on-store-thread` carries that change. With no projection, routing is quiet.
- Disclosure is the risk of the move. A caller must see no item that an ordinary Records read hides. Task 2.8 proves it with a restricted caller.

**Open for the operator:** whether advice past the answer budget may arrive by reference or on the next turn, not in the save reply (stage S3). The recommendation is to do it behind the `keep-every-write-attempt` switch, with a real-model proof, because agents see the change. Stages S1 and S2 keep advice in the reply.

### D4. The preflight split, only if S1 misses the bar (S2)

S2 gives a save a preflight on the request worker and one short commit unit on the store thread. It adds a new concurrency model, and it earns its place only if the S0 measurement still misses a bar after S1.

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

**Gap: the `read_beside` fallback.** When no writer is admitted, `_read_beside` falls back to running the work on the store thread. A write's preflight must never take that path. It sends an empty unit first to open the writer, then prepares (inferred).

**On the store thread, one short unit:**

- the boundary, the stamp check, source-closure enforcement, the manifest and the creation lock;
- the `write.commit` transaction, which holds page bytes, audit rows, projection intents and derivation intents in one transaction (`vault_store/write.py`);
- the generation bump and the outcome record (inferred: task 3.5 confirms where that record is written).

`call_store_unit` carries the unit. It returns the value, the error and the commit observation across threads (`collection_store/source_dependencies.py`).

**The stamp.** `StoreIdentity` (in `semantic_contract.py`) keys on `store_mode.revision` today. S2 changes that key to the commit counter of D1, and keeps the registry revisions and the configuration entries. They already include the access-policy fingerprint.

**A stale stamp.** The unit never revalidates. It hands `BasisMoved` back to the worker. The worker revalidates (`_revalidate_existing_preflight`) and resubmits until W runs out. Then the save answers `COLLECTION_STORE_BASIS_MOVED` (retryable, `committed: false`) and keeps its input. `unify-durable-write-receipts` defines that code in an open pull request. This change depends on it and defines nothing.

**Revalidation paths.** `commit_existing` has two. One runs before the boundary (`revalidated_early`), and one runs inside it. Both decide staleness by something other than the stamp. For a split save, S2 removes both. The stamp decides alone: current commits, stale hands back. For a whole-leaf save, S2 removes the early path and keeps the in-boundary revalidation once, because that save has no worker to return to.

**A save without a stamp.** The stamp is absent when:

- the caller is restricted (`corpus_validity_token` returns None);
- the status dependencies are unmatched;
- the definitions witness is stale.

Such a save runs its whole leaf on the store thread. It never loops on `BASIS_MOVED`, because no later check can make it current. The whole-leaf path therefore stays, and the drill reports its share by reason. The alternative is to revalidate inside the unit. It also holds the store thread for the revalidation and keeps a second branch in the unit.

**Stale-write checks stay where they are.** The per-page `PathGuard` that raises `STALE_SEMANTIC_WRITE` inside the transaction stays.

**Resolver prime.** `prime_resolver_from_entries` moves out of the commit path, to the worker after the commit. S1 does this, because it removes time from the store-thread call whichever shape the save has.

### D5. Reuse, the gap and the maintenance cost

**Closest mechanism.** For the advance: `advance_corpus_for_store_commit`, which already applies a page delta across one commit. For the split: record-request execution plus `store_unit` (`collection_store/runtime.py`, `collection_store/source_dependencies.py`). It already keeps request ownership off the store thread while bounded units visit the writer.

**Also reused:** `read_beside` and `read_served`, the validity stamp, the revalidation, the derivation and projection intents, and the claims projection `_load_shared` (`due_state.py`).

**The gap, which is the custom work:**

- The commit counter and the audit delta that a context point reads.
- A background builder that reads in bounded snapshots, then advances by delta. It is a new job with its own wake rule.
- The refusal on the store thread.
- For S2 only: leaves write their commit as a closure (`commit_existing` and `commit_creation` come first, and the plan function of `one-write-pipeline` later gives every leaf one seam), and the one-reader snapshot.
- For S2 only: `_attempt_store_write` chooses the split or the whole path from a flag that the leaf declares on its `Command`, beside `busy_intake`. It never chooses from a list of command names (registry rule C6). `_NARROW_BOUNDARY_COMMANDS` in `writer_lease.py` is such a list. It is old debt, and the new flag does not copy it.

**Maintenance cost.** S1 adds a counter column, a builder and a refusal. S2 adds a second execution path, a retry loop with its own tests for a stale stamp and the livelock bound, and the whole-leaf path stays for saves without a stamp.

### D6. Proof

**Instrument, landed first so the "before" uses the same one.** One occupancy record per take and per tick in the store server's `_serve` and `_run`. Each record has a request id, an execution mode, a call site and seconds on the store thread. `store.serve` is timed on the caller's side, and the mutation journal starts timing at the take, so neither gives store-thread time per request or per tick today. Sub-spans inside the preflight cover the time that no span attributes today.

**Harness.** A served write harness drives the saves through `StoreServer` and the governed save path, not through the leaf in process.

- The harness runs both arms in one job. A switch read per save selects the arm, so that the two arms interleave over one fixed save script. Each case pairs with its counterpart by index.
- Each cell holds enough saves per arm for a p95: at least 200.
- The generated vault has 20,000 pages, a 10,000-link hub and seeded Records collections, so that records routing runs.
- An overlay change lands mid-run, so that the refusal and the builder run.
- The cells are one uncontended cell, one cell with 8 concurrent clients at half writer load, and one conflict cell.

**Bars.** Each is a new row in `request_latency_contract.json`, provisional until S1 passes.

- Store-thread seconds per save, ticks that it owes included, at or under 1000 ms at p95 in the uncontended cell.
- Request queue wait at or under 250 ms at p95 in the 8-client cell. After S2 it is the unit's queue wait.
- Contended save latency at or under 1500 ms at p95 in the 8-client cell.
- `ordinary-write-warm` p95 under 1000 ms, read in the uncontended cell.
- `COLLECTION_STORE_BASIS_MOVED`, busy and `MUTATION_WARMING` answers at or under 1% of the saves outside the overlay change window.
- WAL frames that open snapshots hold, at or under `CHECKPOINT_WAL_PAGES` at the end of each cell, and no more publication refusals than the other arm.
- Zero corpus builds or reconciles on the store thread.
- The conflict cell (two saves of one title, two edits of one page) gives the same refusals as today.
- After S2: the share of saves that ran whole, by reason.

**Comparison.** The per-case difference between paired arms, with a confidence interval from a bootstrap over the pairs. An interval that includes zero is "no change". Dispatches of the drill run on hosted runners that differ, so a comparison across dispatches states both runners and claims no same host.

**Real-model proof.** Stage S3 changes what an agent reads, so it needs a real-model run with realistic and hostile inputs before release.

### D7. Staging

- **S0:** the instrument, the harness and the bars. Measure the "before".
- **S1, the cheap slice, no new concurrency model:**
  - the records-routing fix (its own branch);
  - the commit counter and the audit-delta advance;
  - the background builder, and the refusal of a build or reconcile on the store thread;
  - advice probes instead of waiting, and the resolver prime out of the call;
  - advice computed outside the store-thread call at the commit seam.
- **S2, only if S0's measurement still misses a bar after S1:** the preflight split, the stamp, the unit and the end of both revalidation paths for a split save.
- **S3:** advice past the budget delivered by reference, if the operator agrees, with a real-model proof.
- **S4:** the other leaves through the plan function, if S2 shipped.

## Alternatives considered

- **Keep the whole leaf on the store thread and speed up its phases.** This is S1. Rejected as the end state only if the bars still fail, because the store thread stays the global critical section and the next O(N) step stalls every save again.
- **Split the preflight first.** Rejected as the first stage. The preflight is CPU-bound and shares the GIL, and a vault-global stamp goes stale under concurrent saves. S1 removes the O(N) work whichever shape the save has, and S2 is judged on a cheaper baseline.
- **Key the stamp on the audit sequence.** Rejected. Relationship-only and refresh-only commits write no audit row.
- **Key the stamp on the store revision.** Rejected. Every derivation batch moves it.
- **Queue saves.** Rejected. `keep-every-write-attempt` rules it out: a covered save answers with its own outcome, never with a queued receipt.
- **Skip a writing advice step when the store is busy.** Rejected. A skipped reservation or record is lost advice. The steps write review state, not the store, and run under their own lock.

## What would change this design

- **S1 meets every bar.** S2 is not built. The proposal records that, and the S2 requirements leave the delta before archive.
- **The warm preflight cannot get well under W at 20,000 pages.** The store thread is still freed, but W then needs incremental contract indexes.
- **Retries exceed 1% in the 8-client cell after S2.** Add a bounded recheck on the store thread for small deltas, or a stamp per page set.
- **GIL contention pushes the unit past the bar.** Cap concurrent preflights, or move them to a process pool.
- **The soundness gate (task 2.1) fails for an input.** Cover that input with its own revision in the stamp, or read it only at a revision that derivation has reached.
- **Saves without a stamp are a large share of the drill.** Give restricted callers a stamp in a later change.

## Open questions

**For the operator (one):** may advice past the answer budget arrive by reference or on the next turn, not in the save reply (stage S3)? The proposal states the options and the recommendation.

**Open for evidence, not for the operator:**

- Whether the commit counter and the context point are sound (task 2.1). It blocks S1.
- Where the outcome record lives, and whether one transaction can carry it (task 3.5).
- Why the `config_changed` and `registry_not_live` corpus-cache misses fire (task 2.11).
- Whether the S1 "after" meets every bar (task 2.14). It decides whether S2 runs.
