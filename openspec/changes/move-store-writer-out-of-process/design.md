## Context

A save waits in the store queue. The store thread serves one turn at a time, so a save waits behind derivation, view and anchor turns before its own commit. The store thread also shares the serving process's GIL with request threads and background work.

`move-store-hot-paths-to-rust` found that a Rust store could run only as a separate process, never as a module in the serving process (its D1). That change ships no native stage, because its spike 1 stopped (its D2). It moved the store's spike and production store here (its D6). This design holds what that change's design work found, so spike 2 and the production store start from it.

**The store boundary today.** `StoreServer.call(work, …)` in `collection_store/runtime.py` runs a Python closure on the store thread, in a copy of the caller's context: principal, policy snapshot and request budget. `writer_lease.call_server`, `call_store_unit`, `call_record_request` and `read_write_terminal` reach it. `vault_store.write.commit` writes pages, binary records, the projection manifest, the audit trail, the projection queue and the derivation intents in one `BEGIN IMMEDIATE`. It then advances `store_mode.revision` by one. Reads beside the store (`read_beside`, `read_served`, `read_slice`) run on the caller's thread with their own connections.

The store code is large. `collection_store/` and `vault_store/` hold about 81,000 lines and `writer_lease.py` about 12,000 at this change's base commit. Of the 120 test modules named `test_collection_store*`, `test_vault_store*` and `test_store_*`, 105 use `monkeypatch` or mocks. They test Python internals and cannot drive another engine unchanged.

## Goals / Non-Goals

**Goals**
- Measure whether a Python store process with a worker cuts the save acknowledgement's p95 against today's store thread.
- Measure whether a Rust writer adds enough over the same shape in Python.
- Specify the production store only after spike 2's final verdict, and cover every item below.

**Non-Goals**
- No native module in the serving process opens a SQLite file (`move-store-hot-paths-to-rust` D1).
- No change to keep-saves' S2 decision, which `keep-saves-off-the-store-thread` owns.
- No change to the store schema before the production store needs drop records (production item 16).
- No fix for disk waits. `move-store-hot-paths-to-rust` names their sources and the levers outside both changes.

## Decisions

### D1. Arms A and B run after the in-process levers, and Arm C after S2

**Arms A and B.** They run once two pieces of delivered work have shipped on main. Neither has an OpenSpec change of its own:
- **The bounded derivation slices:** the records inventory cost fix (#4043), with bounded derivation slices and inventory memoisation.
- **The disk code levers:** two levers that `move-store-hot-paths-to-rust` names. A WAL journal size limit keeps the WAL's blocks across resets, and due state stops rewriting its whole file per change.

Those levers are cheaper, act inside the serving process and cut the same waits. Arm A's baseline must include them. Otherwise spike 2 would credit the store process with their gain. Before S2 ships, every save runs whole, so this early run judges on the whole mix alone (spike item 12).

**Arm C.** It waits until `keep-saves-off-the-store-thread` ships S2. Before then, only the whole mix can run, because the stamp ships with S2. In the whole mix, every save runs today's Python save code, under a lent lock or on Arm A's store thread. So the whole mix can never give Arm C a win, and an earlier run cannot answer the Rust question. When S2 ships, all three arms run, and the stamped mix gives the verdict.

**The final verdict.** The early run's verdict is provisional, and an early Arm B result guides preparation only. The final verdict comes from the last run that the triggers allow. That is task 3.4 once S2 ships. If keep-saves closes S2, task 3.1 records it. The early run's verdict then becomes final only when its measured build still matches main's store code and shipped levers. Otherwise tasks 2.2 and 2.3 run again first. No production task starts and no archive happens before the final verdict.

**When keep-saves closes S2.** Every save then runs whole, so the whole mix is the only mix. This change then runs Arms A and B only. Arm C cannot win then. Its saves run the same Python save code under a lend, with the same disk syncs, as Arm B's. A Rust writer would change only the applies and checkpoints that a save waits behind. That is mostly SQLite and disk work, which the writer's language does not move.

Alternatives considered:
- **One trigger for all three arms at S2.** Rejected: the whole mix answers Arm B's question for today's saves, so waiting delays the preparation that it guides.
- **Run Arms A and B before the bounded slices and the disk code levers ship.** Rejected: Arm A's baseline would lack them, and Arm B would win on their gain.

## Spike 2's shape

Three arms run the same turn mix on a synthetic vault from the store load drill. Each arm runs two parallel uploads at the save rate of the store load target.
- Arm A is today's store thread in the serving process.
- Arm B is today's store code in a Python store process.
- Arm C is a Rust store process with one tokio writer task and one rusqlite write connection.

In Arms B and C, one Python worker process runs derivation and view ticks. Each ratio compares acknowledgement p95 over the median of five repeats, and spike item 12 holds the verdict. The spike's code stays on a branch that never merges, and its runs use scratch vaults with no other reader.

Alternatives considered:
- **Derivation inside Arm B's writer.** Rejected: Arm C would then win on topology, not on the writer's language.
- **Derivation in Rust.** Rejected: derivation parsing stays in Python with the vocabulary registries.

## What spike 2 must settle

1. **Arms B and C differ only in the writer's language.** A table places, for each arm, the vault mutation boundary, the writer lease, the commit generation and each tick kind.
   - The boundary is the file lock of `VaultMutationCoordinator`, which `require_write_authority` checks.
   - The commit generation is the value that `read_commit_generation` reads.
   - The store thread's tick kinds are create, import, backfill, views, derived, registry, anchors and scopes.
   Both process arms take the boundary and bump the generation for each command, or both run under one listed seam. Otherwise Arm C skips locks, generation bumps and ticks that Arm B pays for. A stamp reused across a Rust commit could then also be wrong.
2. **A lend hands the boundary over.** A view tick reads its own writes on the write connection. `history.queue_pages` marks pages in `projection_state`, and `PublicationBatch.previous` reads that table again. So the worker borrows the write lock and runs `Writer._mutation` and `reconcile_views` unchanged in its own transaction. The store process owns the writer except while it lends it.
   - **The mutation boundary crosses too.** `lend_boundary` and `mutation.lend` serve threads of the owner's process only. The owner keeps the OS lock, and the turn is a thread condition. A lend across processes therefore needs the owner to release the OS lock, or a new protocol. The design says which.
   - **Whole saves borrow the same way.** A stampless save, and every save in the whole mix, runs today's save code in the serving process under a lent lock. While it holds the lend, the serving process sends that store no other command.
   - **No wait forms a cycle.** While it lends, the store waits only for the lock's return or the holder's exit, and asks the serving process nothing. The holder sends no command and waits only for notices that the store has already sent. The store never waits for a process to read a notice. Lends queue in arrival order.
   - **Rejected shapes.** Reading beside the store and sending a write set needs a rewrite of `reconcile_views`. A statement session puts every statement's round trip into the hold.
3. **One lend per transaction, with a waiting signal.** Arm A's views tick calls `reconcile_views(limit=1)` up to 16 times, with a window of one path per call. Each call is one `_mutation` transaction, and the tick stops its window when a store request waits (`_aside`). Each process arm lends once per `_mutation` transaction. The lend reply, or a flag that the store process keeps, tells the holder whether commands wait. The worker's `_aside` and `_window_stop` read it.
4. **The lend deadline.** The deadline reaches `reconcile_views` through its `stop` callable, so an overrun commits partial progress as Arm A's windows do. Rollback stays the last resort. The deadline is no tighter than Arm A's longest single view-tick transaction in the same build.
5. **A long-lived release cache with the rule of `finish`.** A tick resumes its history sweep from the writer's release cache, and a cold cache restarts the sweep at page 1. Each `reconcile_views` call queues at most `min(limit, 64)` history pages. Arm A's views tick therefore queues one page per call and at most 16 per tick. A sweep advances only while its cache stays warm across calls and ticks. Each Python process keeps one cache for the run. Commit notices keep it current, instead of the `data_version` clear.
   - A notice carries the touched identities apart from the view-only collections, and the history reselections with their new-row flags.
   - The cache applies them as `ReleaseCache.finish` applies its own commit. It skips the notices of the holder's own commits.
   - The report counts collection-state rebuilds per arm.
6. **The stamped mix needs S2.** Its validity stamp and the off-thread decision ship with S2 (keep-saves task 3.6). The stamped mix therefore runs only with S2 in every arm's build. The spike builds no stand-in for them.
7. **Two triggers.** Arms A and B run once the bounded derivation slices and the disk code levers have shipped. Arm C runs only after keep-saves ships S2. The final verdict waits for the last run that the triggers allow (D1).
8. **View freshness.** Each arm reports view lag, pending views and history-sweep progress. A seeded collection whose history spans more than 64 pages completes its sweep under the upload load. The run states its repeat length. It invalidates that history during the run, by a save to the collection or a change of release inputs. A process arm whose views fall behind Arm A's cannot win.
9. **Couplings in the spike.** The store process sends a notice for each commit, and the serving process runs `find.on_store_commit` from it. Each reply carries its commit revision, and an own-write read waits for it. A derivation apply carries each page's revision in `store_derivation_queue`. The store refuses the apply as retryable when a revision has moved.
10. **The same disk and durability settings.** Every arm runs on one build after the disk code levers ship. Every arm opens the store with `journal_mode=WAL`, `synchronous=FULL`, `foreign_keys=ON`, `wal_autocheckpoint=0` and one `journal_size_limit`. A check reads them from each arm's connection. Arm C uses rusqlite on the existing schema. With redb, every store file would need a migration, and a rollback a reverse one.
11. **Transport and crashes.** Commands travel as length-prefixed frames over a Unix domain socket on Linux and a named pipe on Windows. The design rejects gRPC, which would add a code generator and an HTTP/2 stack for one local client. A panic or an abort stops only the store process.
12. **Mixes, verdict and metrics.**
   - **The whole mix.** Every save runs whole under a lent lock. Every save runs this way before S2 ships, and would if keep-saves closes S2.
   - **Arm A's whole saves.** In Arm A, a whole or stampless save runs on the store thread, as it does today.
   - **The stamped mix.** One save in five is stampless: a restricted caller, unmatched status dependencies or a stale definitions witness. The other saves carry keep-saves' validity stamp, which the store checks.
   - **The stampless share.** One in five is a stress choice with no measured source, which makes lends frequent enough to price. When keep-saves reports the live share of saves that ran whole, the stamped mix uses it.
   - **Dominates.** Queue wait dominates when it takes more than half of the acknowledgement p95.
   - **Verdict.** Each run judges on the mix that matches S2 at that time. Before S2 ships, the whole mix judges, and its verdict stays provisional (D1). Once S2 ships, the stamped mix judges. The verdict takes the first outcome in this list that holds:
     1. Arm C wins at 0.7 times both other arms, with no more refusals than Arm B, and its queue wait does not dominate.
     2. Arm B wins at 0.7 times Arm A, and its queue wait does not dominate.
     3. Arm A wins in every other case, and the store stays in the serving process.
   - **Metrics.** Each arm reports acknowledgement p50 and p95, queue wait, derivation lag, checkpoint time and the command round trip. It reports every refusal by code, and stale refusals with their retries.
   - **Lend metrics.** Each arm reports how long each lend holds the lock, with view ticks apart from whole saves. It reports the queue wait of the applies and checkpoints behind lends. Arms B and C also report stale applies, lend overruns and the largest notice backlog. In Arm A, the same holds are the store thread's view-tick and whole-save turns.
   - **Arm A's build.** Arm A runs after the bounded derivation slices ship, on the same build as the other arms.

## What the production store must settle

1. **Commands.** Every call site of `StoreServer.call`, `call_store_unit`, `call_record_request` and `read_write_terminal` moves to a typed command. One schema file defines them, and a test fails when a binding drifts from it.
2. **Saves.** Commands take the validity stamp of keep-saves task 3.6. The serving process decides a stale save again once, within keep-saves' bar of 1% stale refusals. When S2 ships, stampless saves still run whole, as keep-saves task 3.7 sets out. They are saves of restricted callers, with unmatched status dependencies or with a stale definitions witness. If keep-saves closes S2, every save runs whole, and only a Python store process can follow (D1).
3. **Derivation.** Either a derivation apply carries its queue revisions and the store refuses it as retryable when one moves, or derivation runs inside the writer. This change says which.
4. **Kept view decisions across processes.** A commit of another connection drops every kept decision, so each commit of a store process would void them all. The candidate design writes a drop record in each commit's own transaction. A reader checks the records in its snapshot before it reuses a decision. The records keep the drop rule of `make-vault-store-canonical` D14:
   - a collection-free commit drops nothing;
   - a commit that names its collections drops them and every unowned decision;
   - an unaccounted commit, or one that names nothing, drops everything.
   Announce-and-acknowledge does not fit. It puts the serving process's GIL on the writer's critical path and guards one process only.
5. **Detecting an unaccounted commit.** Each statement counts as the change in the connection's total changes around it, trigger changes included. A Rust writer cannot use the return of rusqlite's `execute`, which leaves trigger changes out. Each transaction starts by comparing `data_version` and the schema cookie with the last check. A foreign raw write that moves no `txns` head stays shareable until the writer next checks, which is old debt.
6. **Retention of drop records.** A kept decision pins the oldest record that it read for its whole life, which can be the writer's whole tenure. A clean check rebinds the decision to the newest record, and a cap bounds retention. A pruned record then costs a fresh decision, never a stale one.
7. **Carried rows and a schema map.** A runtime check of carried rows against declared collections needs one constant in `collection_store/schema.py`. It maps each collection table to its collection column, or to its `row_id` path through `item_rows`. The check resolves `row_id` rows at runtime, including rows that the same command inserts.
8. **Restore and tenure.** Each kept decision binds to its store's history, so a restored store that reuses sequences never matches an older decision. The kept map closes whenever the writer's tenure ends.
9. **View ticks.** This change chooses the production write mechanism: a lent write lock, a statement session or a rewrite of `reconcile_views` into a write set. The worker's cache needs an invalidation that does not trust a lossless notice stream. It keeps the new-row rule of `_history_reselection`. A lent-lock commit must not drop every decision as another connection's commit.
10. **Reads under a reservation.** A production unit may decide from reads beside the store under a reservation. Its reads then begin after the store grants the reservation, so its snapshot shows the reserved revision. A Python connection can keep a read transaction open across that point.
11. **The reader's cost.** The reuse check of an owned decision takes three index seeks: the binding, the collection and the drop-all mark.
12. **Tests.** The release-cache tests pass unchanged with the in-process clocks and the in-flight count both off, before either goes. A reader that starts between a drop record's write and its `COMMIT` returns what a fresh decision returns.
13. **Archive.** Every store requirement has a merged production task, not only a spike-branch task.
14. **Per-statement attribution.** The standard library's `sqlite3` exposes no pre-update hook, so per-statement attribution in Python cannot rely on one. The runtime check of item 7 needs the table map either way.
15. **Notices and own-write reads.** The notice buffer gets a bound. A full buffer merges notices, and an overflow or a restart counts as a gap. After a gap, each cache catches up from the store's recorded commits. An own-write read waits for its command's commit revision.
16. **The schema change.** Drop records need one store table and its migration. Store migrations have no downgrade, and an older release refuses a migrated store through its compatibility id.
17. **Engine parity.** Every engine opens the store with the same durability settings, and a test reads them from each engine's connection. Before a real vault switches engine, every store scenario has a black-box test on both engines. So does every canonical scenario that names the collection store or store mode.
18. **The Rust engine, if Arm C wins.** The free-threading check of `move-store-hot-paths-to-rust` D4 runs again first. The bundled SQLite of rusqlite pins one version, and a check holds the schema to the oldest supported SQLite. The serving process supervises and restarts the store process. After repeated exits, it first proves that no old store process holds the writer, then serves the vault on Python. Status names the engine in use and the reason for a fallback. An operator chooses the engine per vault, and a rollback needs no data conversion. If Arm C wins, this change builds the companion distribution itself, in the shape that `move-store-hot-paths-to-rust` D5 records, and ships the store binary in it. File projection stays in Python. The owner decides when the Python store engine retires.

## Risks / Trade-offs

- **The store queue keeps its wait until a verdict.** The bounded derivation slices cut that wait first.
- **A Python store process may be enough.** Arm B reuses today's store code and needs no second engine. The spike exists to show whether Rust adds enough on top of it.
- **The test suite tests Python internals.** Engine parity (production item 17) needs black-box tests before any real vault switches engine.

## Open Questions

None before the spike runs. Tasks 1.1 and 1.2 cover each item above, and spike 2's final verdict decides which production items apply.
