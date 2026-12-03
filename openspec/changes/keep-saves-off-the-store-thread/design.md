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
- **Commit counter:** a counter that `write.commit` advances in its own transaction on every commit and that derivation never advances (D1).
- **Commit path record:** the paths that each `write.commit` changed, recorded under its counter value in the same transaction (D1).
- **Context point C:** the commit counter value that a corpus context stands at.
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

**Load and latency target.** The load target is the drill's 20,000 pages and 10,000-link hub. The budgets are `ordinary-write-warm` at p95 under 1000 ms (`request_latency_contract.json`), and the bars of D6. The advance and the preflight cost O(delta) in the pages changed since the context's point. A cold build is the one O(N) step, and it runs on the background builder.

## Decisions

### D1. A commit counter and a commit path record that only commits write

`store_mode.revision` moves on every `write.commit` and on every derivation batch (`vault_store/derivation.py`) and rederivation (`vault_store/rederive.py`). A key on it goes stale whenever derivation runs, so it cannot tell "a page changed" from "a derived row changed". `store_audit.seq` is append-only, but it cannot serve as the key. A relationship-only commit and a refresh-only commit write no audit row, although each goes through `write.commit`. Binary moves and imports that carry pages do write rows. So the audit log can name neither every commit nor every changed path.

Two new facts fix that. Both are written by `write.commit` in its own transaction, on every commit whatever it changes:

- **The commit counter.** Derivation and rederivation never touch it.
- **The commit path record.** It names every path that the commit changed, refreshed and relationship-affected paths included, under the commit's counter value. It keeps a bounded number of recent commits. A commit over the page-delta limit is marked too large to name, because no advance could apply it.

Both live in `store_meta`, the key and value table that `vault_store/unit_anchors.py` already uses for its counters. A new table or column would need a store-schema migration. This shape needs none, so it needs no read-schema change and no upgrade-barrier entry. An absent counter reads as zero. A context point and a stamp live in the memory of one service process, and every commit in that process runs through `write.commit`. A release that never advanced the counter cannot have written between a point and its check.

The context point C of a corpus context is the commit counter value it was read at. The counter says whether any commit happened. The record names the paths.

**The soundness gate (task 2.1) must pass before S1 ships.** The counter and the record are sound for a key only if each input of the verdict and of the context is one of three things: canonical and moved by a commit; covered by its own revision in the stamp; or read only at a revision where derivation has caught up. The inputs to check:

- relationship-only and refresh-only commits, which move the counter and write no audit row;
- derived unit links (`graph_unit_links`), which `unit_references.require_kept` reads and which raise `VAULT_STORE_DERIVED_BEHIND` when they are not current;
- stored relationship facts (`unit_edges.with_stored_facts`);
- media bindings, which keep their own revision (`media_bindings.py`);
- the registries, the overlay and the access-policy fingerprint;
- Markdown that the store does not own, which a disk proof covers and the commit record cannot;
- every path that writes a store page, which must go through `write.commit`.

If the corpus context itself reads a stored relationship fact, the record's relationship-affected paths cover it. If they cannot, a commit that changes such a fact is a miss for the advance, and the builder handles it.

### D2. Corpus context: advance by delta, build in the background, refuse on the store thread

- **Advance cost is O(delta).** A save reads the context's point C, then the paths that the commit path record names after C, then applies the existing page delta (`advance_corpus_for_store_commit`, limit `_PAGE_DELTA_LIMIT` pages). When only derivation moved the revision, the counter has not moved and the context is current. Today that case is a miss that falls back to a reconcile of every page row (the mechanism is verified, the attribution is inferred).
- **Non-owned Markdown keeps its disk proof.** The store does not own every Markdown file. A walk proves those files, as it does today (`advance_corpus_for_store_commit` drops the event caption so that the next reader proves them). A changed non-owned file is patched by the page delta, not by a rebuild. A walk that finds more changed files than the limit is left to the builder. The drill adds an edit of a non-owned file and a refresh commit.
- **Order.** Read C, pin R at or after C, then advance forward to R. Never advance backward. A context that another thread advanced past R is left alone, and the save advances its own held copy. A thread publishes an advanced context only forward.
- **The advance on the store thread stays.** `on_store_commit` in `find.py` advances the resident context across one commit on the store thread today. It applies a page delta within the limit. That is not a build or a reconcile, and S1 keeps it.
- **Who builds.** A background builder, which S1 will add, owns every corpus build and reconcile. It starts at service start and wakes when a save is refused. It reads the pages in bounded snapshots, so that no one snapshot pins the write log for the whole build. Before its first batch it reads the commit counter. After its last batch it re-reads every path that the commit path record names after that value, in rounds, until the delta is within the limit. It publishes at the point of its last snapshot. The existing background warm (`read_served`) is the closest mechanism. The gap is that it reads under one snapshot.
- **Refusal on the store thread.** S1 will make `_build_corpus_context_with_census` and the census-walk reconcile raise `MUTATION_WARMING` (retryable, `committed: false`) when `on_store_thread(root)` is true, and wake the builder. `hosted-mutation-safety` already gives a write on the store thread the immediate warm-up refusal, because that thread never parks. A refusal ships in S1, not a counter, because a counter lets the O(N) step run.
- **The first save does not own a build.** A save asks the builder and never runs a cold build on its own thread. After S2 a keyed save joins the builder's build for at most W, then answers `MUTATION_WARMING` with its input kept. An unkeyed save answers at once, as `hosted-mutation-safety` already requires. The canonical requirement "Keyed Writes Wait Out Warm-Up Within Their Request" stays as it is. A change of it would add a requirement body over 500 characters.
- **Existing bounds still apply.** The join also obeys the parked-worker cap of a busy boundary. The 2.0 s join bound of `bound-corpus-context-flight-join` is on main (`_CORPUS_CONTEXT_JOIN_TIMEOUT_SECONDS`). The smallest bound wins.
- **Misses on registry, overlay and policy inputs.** Open: why these misses fire (`config_changed` and `registry_not_live`). A change of such an input is a rebuild by design. Whether each observed miss follows such a change is not shown. Task 2.12 investigates. With the refusal in place each miss is a retry that an agent sees, so the cause matters.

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

So the worker runs the filter, the receipt and the advice inside one served snapshot, bound as the writer for this caller. That is `StoreServer.read_beside` (or `read_served`) over a `SnapshotHandle`, bound through `preview_store`. It refuses store writes, pins the policy and reads the last commit, which is at or after this save's. Every release decision then matches the store-thread path, for the owner and for a restricted caller (inferred: tasks 2.8 and 2.10 prove it).

**Where the snapshot cannot open.** `_read_beside` opens no snapshot in four cases. Each is a fallback or a refusal, never a silent skip:

1. Store handoff. `_collection_store_checkout` refuses with retryable `COLLECTION_STORE_BUSY` while a handoff runs or the store closes. It does so whatever `queue` says, because the caller is not a store borrower.
2. Publication. The same refusal answers a read that cannot wait for a coalesced publication.
3. Bootstrap. A runtime that has not reported ready after its takeover opens no snapshot. The read goes to the store thread, whose checkout resolves the takeover. With `queue=False` it is refused as busy.
4. Idle release. After the lease was released when idle, no writer is admitted: no fencing token, a closed or replaced handle, or a fenced writer token. The read queues on the store thread, whose checkout takes the lease again. With `queue=False` it is refused as busy.

**The fallback is the store thread, for the filter and for the advice.**

- Cases 3 and 4 queue the work on the store thread, as `read_beside` does with its default `queue=True`.
- In cases 1 and 2 `read_beside` raises before it runs the work. The worker catches that `COLLECTION_STORE_BUSY` and queues the same work. It catches the `ReadBudgetExhausted` of an open that spent its allowance in the same way, and queues the work. The queued work waits out a handoff as any request does (`await_store_admission`). Task 2.8 confirms that the refusal comes before the work runs (inferred).
- A fallback costs store-thread time. The occupancy record shows it by call site, and the share of saves that used it is reported by reason (task 1.6).
- Only the snapshot open gets its own short allowance, independent of W: a `ReadCheckpoint` with `bound_store_reads=True` (`request_budget.py`, `store_read_checkpoint`; `read_beside` reads it at its checkout), set to 100 ms. This is an allowance, not a measurement. The open takes local locks and admission calls and no I/O of consequence, so a longer wait only delays the fallback. `read_beside` runs the open and `work()` in one call, so the checkpoint is still in force when `work()` starts. The work resets it first with `request_budget.checking(None)`, as `ordinary()` does. The filter then runs without a bound, as it does on the store thread today, because a bound that expired mid-filter would cut a reply that the store could have filtered.
- With that checkpoint in force, `_store_refused` does not wait for a coalesced publication, because `wait_for_publication` is false when a checkpoint bounds store reads. Without one it waits up to the mutation timeout, 5 s by default. A publication, and an open that spent its allowance, therefore go to the fallback. The fallback share counts each as its own reason (inferred: task 2.8 confirms it).
- The queued fallback read runs under no checkpoint of its own, so `StoreServer._call` gives it the request's acknowledgement deadline (`acknowledgement_budget_deadline`: the earlier of the lease's own bound and the request budget less the delivery reserve). Its wait to be taken is capped at the mutation timeout, 5 s by default. A miss is the third cut case below.
- A reply that cannot be filtered is never sent unfiltered.

**A committed save whose filter cannot run.** Three cases leave even the store-thread fallback unable to filter: a rollback has disabled the store, the store is closed, and the queued read missed its deadline. The save has committed, so the reply is its committed outcome cut down to fields that disclose nothing:

- `committed: true`.
- The request id or the idempotency key, so the caller can look the save up.
- The result reference, only where fast acknowledgement issued one (`EXOMEM_FAST_DURABLE_ACK`, off by default). It is absent otherwise.
- A withheld mark with a reason, in the reply and in the stored outcome. The mark takes the shape of the `sync: unavailable` mark below. The stored outcome lives in the `IdempotencyStore` under the state directory (`writer_lease.py`), not in the collection store, so the mark is recorded there in all three cut cases.
- Never a page path.

It never answers busy with `committed: false`, because an unkeyed retry would then duplicate the save. A replay after a cut reply re-runs the filter on the stored result. It returns the filtered result when the filter now runs, and the cut reply with its mark again when it still cannot. Its advice is `sync: unavailable` with the withheld reason, unless advice was attached to the stored outcome since. It never returns the omission as the whole reply. These three cases are the only exception to "the reply's content does not change". A cut reply is a defect at the designed load, so task 1.6 gives its share a bar. Task 2.8 tests each case.

**Advice that still cannot run is marked, never dropped.** If the queued advice is refused too (the store closes, or the handoff outlasts the deadline), the reply carries `sync: unavailable` with a reason, in the shape of `vocabulary_delivery._sync`, which marks an unreadable projection the same way. The stored outcome carries the same mark. A replay then never presents the omission as the whole advice. Empty advice means "nothing to say", never "could not run".

**Steps that need no snapshot.** `promotions.record_page_write`, `take_advisory`, the due-state delta, the observation delta and the capture-sweep ledger record need no bound writer. They run on the worker beside the review-state writes, outside the served snapshot, and are never skipped (`semantic_writes.py` names them as fail-open steps that cannot break a commit). `due_state.block_for_write` splits to match. `apply_write_delta` runs on the worker outside the snapshot and is never skipped. `_affected_block`, which counts the affected pages, is an egress decision, so it runs inside the bound snapshot, inside its own `due_state_advisory` disclosure boundary, with the other advice.

If one of these cannot run, its state heals itself:

- The due-state projection and its observation family: when a delta finds no projection to apply to, the write stays silent and the next read surface recomputes it outside any lock (`_due_state_block`). Task 2.10 confirms that the observation family is rebuilt the same way (inferred).
- The capture-sweep ledger is in memory and records writes, not deliveries. A missed record costs at most one early advisory, and the next write records itself. A restart re-arms each caller once (`capture_sweep.py`).

The filter and the advice add CPU on the worker, which shares the GIL with the store thread (inferred). D6 budgets the CPU of both threads together and gives worker-side time its own bar.

S1 changes no reply content, except in the three cut cases above, and each advice block passes the same filter as the rest of the reply. A replay keeps its advice: the worker attaches the advice blocks to the stored outcome before it replies, and a replay returns what was stored, through the filter. A crash between the commit and the attach loses only advice, which cannot change a committed outcome. Where the outcome record is written, and whether the attach is one short store-thread unit, is open for evidence (task 2.10).

**Must finish before the reply:**

- The commit transaction. Its durable follow-ups (audit, projection, derivation) are already atomic with it.
- The outcome record that an idempotent replay reads, with its advice.
- Read-your-writes already holds without more work: a read waits up to 1 s for the derivation of saves acknowledged before it began (`_caught_up` in `vault_store/read.py`).

**On the worker, after the leaf returns:** structure suggestion, records routing, observation delta, due state, capture sweep, entity candidate, undeclared referents, relation context and the vocabulary advice. All of it is advisory, and the code states that it cannot change a committed outcome (`vocabulary_delivery.py`).

**Steps that write.** `take_advisory` reserves a notice, and `promotions.record_page_write` records an entity creation. Both write review state, not the store. They run on the worker under their own review-state lock, as they do today. They are never skipped when the store is busy, because a skipped reservation or record is lost advice. This change adds no unit for them.

**Vocabulary advice probes.** The carrier probes the boundary once and never waits for it.

**Records routing: read context and data source.**

- With a writer bound, `due_state.routing_targets` recomputes the claims of every Records collection per save (`_recompute_claims`), and filters through the bound writer. That is the cost the diagnosis found, and it runs on the store thread.
- After this change routing runs on the worker after the commit, in the served snapshot bound as the writer, which is opened after the commit and so sees the saved page. It decides release as the store-thread path does (`routing_visibility`, with the bound operation of this caller).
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

**The stamp.** `StoreIdentity` (in `semantic_contract.py`) keys on `store_mode.revision` today. S2 changes that key to the commit counter of D1, and keeps the registry revisions and the configuration entries. They already include the access-policy fingerprint.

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

**Closest mechanism.** For the advance: `advance_corpus_for_store_commit`, which already applies a page delta across one commit. For the split: record-request execution plus `store_unit` (`collection_store/runtime.py`, `collection_store/source_dependencies.py`). It already keeps request ownership off the store thread while bounded units visit the writer.

**Also reused:** `read_beside` and `read_served`, the validity stamp, the revalidation, the derivation and projection intents, and the claims projection `_load_shared` (`due_state.py`).

**The gap, which is the custom work:**

- The commit counter and the commit path record that a context point reads. Both are `store_meta` keys.
- The move of the store-thread call inward, so that the terminal filter, the disclosure receipt and the advice leave the store thread and run in a served snapshot bound as the writer, and the attach of advice to the stored outcome.
- A background builder that reads in bounded snapshots, then advances by delta. It is a new job with its own wake rule.
- The refusal on the store thread.
- For S2 only: leaves write their commit as a closure (`commit_existing` and `commit_creation` come first, and the plan function of `one-write-pipeline` later gives every leaf one seam), and the one-reader snapshot.
- For S2 only: `_attempt_store_write` chooses the split or the whole path from a flag that the leaf declares on its `Command`, beside `busy_intake`. It never chooses from a list of command names (registry rule C6). `_NARROW_BOUNDARY_COMMANDS` in `writer_lease.py` is such a list. It is old debt, and the new flag does not copy it.

**Maintenance cost.** S1 adds two `store_meta` writes to every commit, a builder, a refusal and a changed place for the store-thread call. S2 adds a second execution path, a retry loop with its own tests for a stale stamp and the livelock bound, and the whole-leaf path stays for saves without a stamp.

### D6. Proof

**Instrument, landed first so the "before" uses the same one.** One occupancy record per take and per tick in the store server's `_serve` and `_run`. Each record has a request id, an execution mode, a call site and seconds on the store thread. `store.serve` is timed on the caller's side, and the mutation journal starts timing at the take, so neither gives store-thread time per request or per tick today. Sub-spans inside the preflight cover the time that no span attributes today.

**Harness.** A served write harness drives the saves through `StoreServer` and the governed save path, not through the leaf in process.

- The harness runs both arms in one job. A switch read per save selects the arm, so that the two arms interleave over one fixed save script. Each case pairs with its counterpart by index.
- Each cell holds enough saves per arm for a p95: at least 200.
- The generated vault has 20,000 pages, a 10,000-link hub and seeded Records collections, so that records routing runs.
- An overlay change lands mid-run, so that the refusal and the builder run.
- The cells are one uncontended cell, one contended cell and one conflict cell.
- The fixed save script includes a refresh commit and an edit of a Markdown file that the store does not own.

**Load derivation.** The load target (`make-vault-store-canonical`, D13) fixes the vault (20,000 pages, a 10,000-link hub) and a one-second answer. This change adds the one rate to that record: a sustained 2.4 saves per second per vault, at half interpreter load. Above it the one-second answer is not promised. This change builds no admission mechanism and claims no busy shedding. The rate is a design decision, not a measurement of any vault. The record holds it once, and this derivation takes it as given, so the bars cannot conflict.

1. A save answers within W = 1000 ms at p95. Its time is queue wait, plus store-thread service, plus worker-side time: the terminal filter, the disclosure receipt, the advice blocks and GIL contention. For these independent, light-tailed times the p95 of the sum is below the sum of the p95s. The harness also measures the sum directly.
2. Give worker-side time its own share: 250 ms at p95. This is an allowance, not a measurement. S0's sub-spans measure the filter and advice time today. The allowance changes only on that evidence, and the derivation is then redone. The store thread keeps the other 750 ms.
3. The interpreter is the shared resource. The store thread and the request workers run in one process under one GIL, so their CPU adds. Let c_s be the mean store-thread CPU per save, c_w the mean worker CPU per save, and U the interpreter's utilisation, in process CPU seconds per wall-clock second. At λ saves per second, U = λ·(c_s + c_w). Half load is U = 0.5.
4. The rate fixes the CPU budget per save across both threads: c_s + c_w = 0.5 / 2.4 = 208 ms.
5. Split it. A worker-side p95 of 250 ms implies a mean near 250 / 3.0 = 83 ms, so budget c_w = 80 ms. That leaves c_s = 128 ms. Treat the store thread as CPU-bound, so its mean service time is m = c_s = 128 ms.
6. Model the store thread as one server. Saves arrive at random, and service times have an exponential spread. The service p95 is m·ln 20, about 3.0 m = 384 ms. The utilisation is ρ = λ·m = 0.31. The wait p95 is m·ln(20ρ)/(1−ρ) = 335 ms.
7. Check the store thread's share: 384 + 335 = 719 ms, at or under 750 ms.
8. The bars follow, rounded up: service p95 at or under 385 ms, wait p95 at or under 340 ms, worker-side p95 at or under 250 ms, and contended latency p95 at or under 1000 ms (385 + 340 + 250 = 975 ms). The CPU budget is c_s at or under 128 ms and c_w at or under 80 ms per save.
9. The drill runs open-loop at 2.4 saves per second over 8 clients. U = 2.4 × 0.208 = 0.50.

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
- CPU per save: the store thread's at or under 128 ms and the workers' at or under 80 ms, in each cell.
- Process CPU per wall-clock second in the contended cell, within 0.1 of 0.5. A run above 0.6 has a saturated interpreter and counts as a run whose load was not as designed (D7).
- Measured store-thread utilisation in the contended cell, reported. The design gives 0.31.
- `ordinary-write-warm` p95 under 1000 ms, read in the uncontended cell.
- `COLLECTION_STORE_BASIS_MOVED`, busy and `MUTATION_WARMING` answers at or under 1% of the saves outside the overlay change window.
- WAL frames that open snapshots hold, at or under `CHECKPOINT_WAL_PAGES` at the end of each cell, and no more publication refusals than the other arm.
- Zero corpus builds or reconciles on the store thread.
- The conflict cell (two saves of one title, two edits of one page) gives the same refusals as today.
- The share of saves whose filter or advice used the store-thread fallback, and of saves whose advice was marked unavailable, by reason.
- The share of cut replies, by reason: zero in each cell of the drill. At the designed load the queue wait p95 is far below the deadline of the queued read, so a cut reply there is a defect. The induced cases of task 2.8 run outside the drill.
- After S2: the share of saves that ran whole, by reason.

**Comparison.** The per-case difference between paired arms, with a confidence interval from a bootstrap over the pairs. An interval that includes zero is "no change". Dispatches of the drill run on hosted runners that differ, so a comparison across dispatches states both runners and claims no same host.

**Real-model proof.** Stage S3 changes what an agent reads, so it needs a real-model run with realistic and hostile inputs before release.

### D7. Staging

- **S0:** the instrument, the harness and the bars. Measure the "before".
- **S1, the cheap slice, no new concurrency model:**
  - the records-routing fix (its own branch);
  - the commit counter, the commit path record and the delta advance;
  - the background builder, and the refusal of a build or reconcile on the store thread;
  - the store-thread call moved inward, so that the reply is built on the worker;
  - advice computed outside the store-thread call at the commit seam, advice probes instead of waiting, and the resolver prime out of the call.
- **S2, only by the rule below:** the preflight split, the stamp, the unit and the end of both revalidation paths for a split save.
- **S3:** advice past the budget delivered by reference, if the operator agrees, with a real-model proof.
- **S4:** the other leaves through the plan function, if S2 shipped.

**The S1-to-S2 rule.** Bars alone never start S2, and neither does the queueing arithmetic. S2 starts only when both hold:

1. A bar of task 1.6 fails in a cell whose load was as designed. In the contended cell, the process CPU per wall-clock second must be within 0.1 of 0.5. A run above 0.6 has a saturated interpreter, so its load was not as designed, and a bar that fails in it is not evidence for S2. The wait bar counts only when both service bars hold, because the derivation makes it follow from them. A wait bar that fails while store-thread utilisation is above its derived value is the arithmetic of a slow service time, not evidence for S2. The contended-latency bar counts only when the occupancy records place its excess in store-thread wait or service, not in worker-side time.
2. The occupancy records show that more than half of the store-thread seconds per save are preflight work that S2 moves to the worker.

A failure whose seconds sit in the commit transaction, in derivation ticks, in an O(N) step, in worker-side filter or advice time, or in CPU per save above its budget on either thread is a defect of S1 or of the commit, and it gets its own fix. S2 moves CPU between threads under one GIL, so it cannot cure a worker-side miss or a CPU budget miss.

## Alternatives considered

- **Keep the whole leaf on the store thread and speed up its phases.** This is S1. Rejected as the end state only if the bars still fail, because the store thread stays the global critical section and the next O(N) step stalls every save again.
- **Split the preflight first.** Rejected as the first stage. The preflight is CPU-bound and shares the GIL, and a vault-global stamp goes stale under concurrent saves. S1 removes the O(N) work whichever shape the save has, and S2 is judged on a cheaper baseline.
- **Key the stamp or the delta on the audit log.** Rejected. Relationship-only and refresh-only commits write no audit row, so the log names neither every commit nor every changed path.
- **A new table or column for the counter.** Rejected. A `store_meta` key does the job and needs no migration.
- **Keep the terminal filter and the advice on the store thread.** Rejected. They cost time on the store thread and need none of its authority.
- **Key the stamp on the store revision.** Rejected. Every derivation batch moves it.
- **Queue saves.** Rejected. `keep-every-write-attempt` rules it out: a covered save answers with its own outcome, never with a queued receipt.
- **Skip a writing advice step when the store is busy.** Rejected. A skipped reservation or record is lost advice. The steps write review state, not the store, and run under their own lock.

## What would change this design

- **S1 meets every bar.** S2 is not built. The proposal records that, and the S2 requirements leave the delta before archive.
- **The warm preflight cannot get well under W at 20,000 pages.** The store thread is still freed, but W then needs incremental contract indexes.
- **Retries exceed 1% in the contended cell after S2.** Add a bounded recheck on the store thread for small deltas, or a stamp per page set.
- **GIL contention pushes the unit past the bar.** Cap concurrent preflights, or move them to a process pool.
- **The soundness gate (task 2.1) fails for an input.** Cover that input with its own revision in the stamp, or read it only at a revision that derivation has reached.
- **Saves without a stamp are a large share of the drill.** Give restricted callers a stamp in a later change.

## Evidence: the soundness check (task 2.1)

**Verdict: the gate passes.** The commit counter and the commit path record are sound keys for the corpus context. Each input below is in one of the three classes of D1.

- **Store pages and binaries: canonical, moved by a commit.** On a live store only `write.commit` writes `store_pages` and `store_binaries` (`_put_page`, `_delete_page`, `_move_page` and the binary helpers). The other writers are outside the key. `vault_store/migrate.py` fills the store before activation, when the counter is absent and reads as zero. The projector and one schema upgrade set `mtime_ns` only, and the census entry of a stored page carries no mtime (`_stored_page_entry`). The `store_pages` table of `media_capacity.py` lives in another database.
- **Relationship-only commits: moved by a commit.** `relationships.apply` runs inside `write.commit`, and the record names each source page and target page whose relationships changed.
- **Refresh-only commits: moved by a commit.** The record names every path in `StoreChange.refresh`.
- **Stored unit ids: moved by a commit.** `unit_anchors.land` and `relationships.move_unit` run inside `write.commit`. Alias restore runs only in `migrate.py`, before activation. The alias rewrite of a rollback commits through `write.commit`.
- **Derived unit links (`graph_unit_links`): read only at a caught-up revision.** The corpus context does not read them. `unit_references.require_kept` reads them in the save's own snapshot and refuses with `VAULT_STORE_DERIVED_BEHIND` when derivation is behind.
- **Stored relationship facts (`unit_edges.with_stored_facts`): not cached.** The preflight reads them in its own snapshot. The corpus context does not hold them, so no key needs to cover them.
- **Media bindings (`media_bindings.py`): not an input.** Neither `semantic_contract.py`, `capture_inventory.py` nor `find.py` reads them.
- **Registries, overlay and access policy: own revision in the stamp.** They are configuration entries of the census (`_config_census`): the stored row's hash when the store owns the file, else its stat, plus the policy fingerprint and the rederivation revisions in `store_meta`. The relation and language registry identities are checked beside them. `advance_corpus_for_store_commit` advances only when every one matches. Otherwise it leaves the context to the builder.
- **Markdown that the store does not own: proved from disk.** `_disk_page_census` walks those files. An advance drops the event caption, so the next reader proves them again. An import or a refresh of such a file is a commit, and the record names it.
- **Derivation and rederivation: no key movement.** They move `store_mode.revision` and never write the counter or the record.

Tests, one per commit kind. Each asserts that the counter advances by one and that the record names exactly the changed paths:

- page: `test_a_batch_commits_its_pages_at_one_revision` (a refused commit leaves both unchanged: `test_a_stale_expected_hash_raises_the_file_mode_error_and_commits_nothing`);
- relationship-only: `test_relationship_only_commit_queues_both_pages_without_changing_their_bytes`;
- refresh-only: `test_a_sweep_refreshes_a_new_markdown_file_that_no_event_named`;
- import: `test_an_outside_body_edit_with_an_intact_relations_block_is_imported` and `test_an_import_that_settles_a_held_binary_ends_the_hold_in_the_same_commit`;
- held correction: `test_keep_mine_on_an_edit_makes_the_persons_bytes_the_page_without_projecting_again` and `test_keep_store_saves_the_persons_exact_bytes_outside_the_vault_and_queues_the_stores_page`;
- binary move: `test_a_renamed_binary_moves_its_record_by_hash`;
- derivation batch, which leaves both as they were: `test_a_commit_whose_drain_never_ran_is_derived_at_the_next_start`;
- a commit over the limit and a lag past the record, which both return no delta: `test_commit_path_history_requires_a_full_rebuild_after_a_gap`.

## Evidence: the corpus cache misses (task 2.12)

- **`registry_not_live`: a wrong label, fixed.** In store mode no watcher seeds the freshness registry, so `_event_miss_reason` returned this label for every store-mode miss before it tested any cause. A store-mode miss is now named by the store-hit proof that failed (`_store_resident_entry`): `cache_cold`, `language_registry_changed`, `relation_registry_changed`, `config_unreadable`, `config_changed`, `store_changed` or `unowned_files_changed`. The test is `test_a_store_vaults_corpus_miss_names_the_store_proof_that_failed`.
- **`config_changed`: a fallthrough, narrowed.** It was the label for every miss that no earlier test named. In store mode that included a census that was equal to the recorded one, where the walk of the files that the store does not own had failed. A store-mode miss now gets `config_changed` only when the overlay, a registry pass or the access policy moved. The builder rebuilds the corpus on such a change by design. A derivation batch no longer causes a miss, because the key holds the commit point (task 2.3, `test_a_derivation_batch_leaves_the_resident_corpus_current`). The labels of a file-mode vault are unchanged.

## Evidence: the scope of the switch (task 2.13)

`EXOMEM_STORE_WRITE_WORKER` is read on every save and is off by default. Off, a save runs as before: the whole command on the store thread, a corpus build or reconcile allowed there, no builder wake and no reader advance. The commit counter, its path record, the corpus key on the commit point and the advance of `on_store_commit` by the record are not switched. The process holds one resident corpus context, so the key cannot differ between two saves. The 2.1 check shows the key sound. As a result, the paired arms of the drill do not measure the gain of the key. The comparison with the "before" of 1.7, taken on main, includes it.

## Evidence: advice after the commit (tasks 2.9 to 2.11)

**Mechanism.** Behind the switch, the request worker opens a collector (`write_advice.py`) before it sends the leaf to the store thread. The store thread runs the leaf in a copy of the worker's context, so a commit there finds the collector. The commit (`semantic_writes.commit_existing`, the creation commit and `op_preserve`) registers its advice and leaves a slot in its result. The terminal's vocabulary advice and the resolver warm register the same way. After the leaf returns, the worker runs the advice in four steps:

1. Writes of review state that need no snapshot, on the worker.
2. The reads and release decisions, in a served snapshot bound as the writer, with the store-thread fallback of the filter.
3. The writes that need the answer of step 2, on the worker.
4. The due-state count, inside the snapshot that releases the reply.

A batch scope and a Source capture keep their advice in the leaf, because their terminals depend on it.

**Where the outcome record lives (2.10).** The idempotent outcome lives in the `IdempotencyStore` under the state directory, not in the collection store. The leaf stores the outcome with a mark that its advice is not attached. Before the reply leaves, the worker replaces that row with the outcome and its advice in one update by key (`_advance_completed_terminal`). No store-thread unit is needed. A crash between the two keeps the mark, so a replay answers `sync: unavailable` with the reason `advice_not_attached`.

**Records routing (2.9).** Routing runs in the served snapshot, after the commit. It reads the saved page and decides release through the bound writer, as the store-thread path does. It reads the maintained claims projection (`routing_targets(projected=True)`), as the leaf did.

**Advice that cannot run (2.10).** When neither a snapshot nor the store-thread fallback runs step 2, the reply and the stored outcome carry `sync: unavailable` with the reason, and a replay returns it. Step 1 still runs: `promotions.record_page_write`, the capture-sweep ledger record, and the vocabulary notice with its `take_advisory`. The due-state delta still runs in step 3.

**Degraded path, accepted: two writes need the answer of step 2.** The observation delta takes the routing answer as input. Without it, a delta would either remove the page's observation or record a guess. The worker therefore skips it only when step 2 did not run. The entry heals at the page's next save or at `due_state.reconcile`. The carrier notice is reserved only when the carrier read ran. Without that read there is no notice to reserve.

**Due-state count (2.10).** The delta runs on the worker, outside the snapshot. The count (`affected_block_for_write`) runs in the snapshot that releases the reply, inside its `due_state_advisory` boundary, under the caller's principal. It counts only the saved page's items (`affected_paths`), so a page hidden from the caller cannot enter it.

**Relation context (2.10).** The leaf keeps `_relation_advisory_context`, the vault and the relation registry hash of the committed state, on both paths. The terminal builds the `relation_advisory` block from it when the worker projects the reply, inside the reply's snapshot.

**The vocabulary carrier (2.11).** The carrier probes each hold once with no wait, and never waits. The tag notice keeps the shared optional deadline of `after_commit`.

**The resolver warm (2.11).** The warm runs on the worker after the commit. Only an edit of an existing page warms. In store mode no watcher seeds the freshness registry, so the preflight records no freshness and the warm does not run, before or after this change. The test holds the freshness steady to prove where the warm runs when it does.

**A cut reply with a result reference (2.8): not testable in store mode.** A store-mode page save commits through `vault_store.batch.commit_batch`. It returns before the fast-acknowledgement seam (`prepare_active_derived_batch` in `vault.py`), so no store-mode save issues a result reference. A cut store-mode reply therefore never carries one.

**Cost of the new path, per save that defers advice.**

- One more served snapshot open, or one store-thread turn when none opens.
- One walk of the leaf result to fill the slots, bounded by the size of the result.
- One update by key of the outcome row.
- The reads are the queries that the leaf ran before, moved off the store thread. No per-item query is added.

**Tests** (`tests/test_vault_store_served.py`):

- `test_a_worker_save_gives_its_caller_the_advice_the_store_thread_gives`, for the owner and a restricted caller;
- `test_a_worker_save_whose_advice_cannot_run_says_so_and_keeps_its_review_state`;
- `test_a_worker_save_reserves_its_carrier_notice_while_the_store_thread_is_busy`;
- `test_a_worker_edit_warms_the_resolver_off_the_store_thread`;
- `test_a_served_save_queues_its_filter_when_the_writer_cannot_lend_a_snapshot`, for the reply and the advice in each of the four cases.

## Known gaps

**Old debt, not fixed here.** After a derivation slice is cut, the store thread serves its queued requests before the next slice (`_derive_owed` in `collection_store/runtime.py`). A whole-leaf save served then can read `graph_unit_links` that lag the current commit. S1 does not change this. The pin rule of S2 avoids it for a split save.

**Found while proving 2.10, not fixed here.** A restricted writer's save on a store vault fails with `COLLECTION_NOT_FOUND` once a summary collection hidden from that writer exists. It fails with the switch off as well. The connector boundary's membership check (`_membership_sets`) asks `projection_subjects` about the summary page. `summary_release` then refuses instead of answering "not admitted", and the refusal is not one that the check absorbs. The tests of 2.10 hide an items collection instead.

## Open questions

**For the operator (one):** may advice past the answer budget arrive by reference or on the next turn, not in the save reply (stage S3)? The proposal states the options and the recommendation.

**Open for evidence, not for the operator:**

- Answered: the commit counter and the commit path record are sound (task 2.1, "Evidence: the soundness check").
- Answered: where the outcome record lives, and that the advice attach needs no store-thread unit (task 2.10, "Evidence: advice after the commit"). The commit unit of S2 also needs it (task 3.5).
- Why the `config_changed` and `registry_not_live` corpus-cache misses fire (task 2.12).
- Whether S2 runs, by the rule in D7 (task 2.15).
