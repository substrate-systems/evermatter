## Context

The serving process runs request threads, the collection store thread and whole-vault background passes in one CPython interpreter. They share one GIL. Slow requests under load fall into three classes.

1. **Python that holds the GIL.** Whole-vault background passes, such as the store corpus warm-up (`find.schedule_store_corpus_warm`) and the freshness reconcile (`file_watcher`, thread `kb-freshness-reconcile`), run as Python loops. Warm and maintenance threads share the process too, and D5's inventory names each one. In a busy window, background threads together can take more of the process's CPU than the request threads do. Some of them have no yield point, so `foreground_priority` cannot make them give way. Some reads run per-entry Python work over a whole collection. Activation's lexical stage runs admission over its candidates (`_request_admitted_paths`) and rebuilds admitted-page statistics when the admitted set or the catalogue changes. Nobody has yet measured which part of that stage holds its time.
2. **C code that releases the GIL and then waits to get it back.** A request thread releases the GIL around each short SQLite, numpy or file call. Beside a thread in class 1 it waits up to the switch interval to get the GIL back, once per call. `foreground_priority` and `runtime_resources` document this mechanism, and the service already shortens the switch interval (`EVERMATTER_GIL_SWITCH_INTERVAL_MS`). A stage that makes thousands of short calls pays the wait thousands of times. One long native call that keeps the GIL released, such as the encoder's forward pass, pays it once.
3. **Disk waits.** The store thread waits on WAL writes, commit syncs and checkpoints. Upload and request threads wait on page reads and appends, and memory pressure turns cached reads into disk reads. A change of language does not move this class. "Where store-mode disk waits come from" traces its sources.

A save also waits in the store queue. The store thread serves one turn at a time, so a save waits behind derivation, view and anchor turns before its own commit.

The store thread is one thread among many in the serving process. Moving the store out of the process therefore removes only part of the contention. The warm and maintenance threads keep competing with requests until each one moves out, yields or waits (D5).

The store boundary today is not a data interface. `StoreServer.call(work, …)` in `collection_store/runtime.py` runs a Python closure on the store thread, in a copy of the caller's context: principal, policy snapshot and request budget. `writer_lease.call_server`, `call_store_unit`, `call_record_request` and `read_write_terminal` reach it. `vault_store.write.commit` writes pages, binary records, the projection manifest, the audit trail, the projection queue and the derivation intents in one `BEGIN IMMEDIATE`. It then advances `store_mode.revision` by one. Admission and deadlines, the derivation drain, the view and anchor work, WAL checkpoints and the replica publisher sit around that commit. Reads beside the store (`read_beside`, `read_served`, `read_slice`) run on the caller's thread with their own connections.

The store code is large. `collection_store/` and `vault_store/` hold about 81,000 lines and `writer_lease.py` about 12,000 at this change's base commit. Of the 120 test modules named `test_collection_store*`, `test_vault_store*` and `test_store_*`, 105 use `monkeypatch` or mocks. They test Python internals and cannot drive another engine unchanged.

## Goals / Non-Goals

**Goals**
- Requests keep priority over warm and maintenance work in the serving process, as the interim's contention drill measures it.
- A read stage keeps its time beside busy Python threads, within its share of the activation bar.
- Queue wait does not dominate a save's acknowledgement under parallel uploads. "Dominates" means more than half of the acknowledgement p95.
- Each step has a before and after measurement on the same workload and build, with repeats. A failed measurement stops the step.
- The simplest shape that meets the bars ships. Rust ships only where it beats the same shape in Python by a stated margin.
- Every change of engine is per vault, behind a switch, and reversible without data conversion.

**Non-Goals**
- No rewrite of model-facing work: embeddings, reranking, OCR, ASR and media stay in Python.
- No port of governance or admission. `_request_admitted_paths` stays in Python.
- No change to the vocabulary registries, derivation parsing, or the MCP and HTTP surface.
- No change to the store schema, its migrations or the tokenizer, with one exception. D10 adds one table of drop records, with its migration and rollback.
- No change to find's `EVERMATTER_LEXICAL_BACKEND` values or to the ranking of unrestricted callers.
- No fix for disk waits or write volume. "Where store-mode disk waits come from" names their sources and the levers outside this change.
- No free-threaded interpreter (D7).

## Decisions

### D1. A store of its own runs as a separate process, not as a PyO3 module

When the store leaves the serving process, it runs as a separate process that the serving process starts and supervises. That process owns the vault's store writer. The serving process sends it typed commands (D4) and keeps reading beside it on its own SQLite connections. SQLite's WAL mode supports this one-writer, many-reader case. Spike 2 (D3) decides whether that process runs Python or Rust.

Reasons:
- **SQLite copies.** CPython reads the store through its built-in `sqlite3` module. A PyO3 module with rusqlite would bring a second SQLite library into the same process, opening the same files. SQLite's "How To Corrupt An SQLite Database File" names multiple copies of SQLite in one application as a cause of lost POSIX locks and corruption.
- **GIL.** The commit, checkpoint and derivation work leave the serving process's GIL entirely. A PyO3 store would take the GIL back for every callback into governance, the registries or derivation.
- **Crashes.** A panic or an abort stops only the store process. The serving process refuses that vault's store requests as retryable and restarts the store.
- **Transport.** Commands travel as length-prefixed frames over a Unix domain socket on Linux and a named pipe on Windows. Spike 2 measures the round trip beside the queue wait.

A pure-compute stage may still be a PyO3 module when it releases the GIL for its whole call and opens no SQLite file. Spike 1's native call (D2) is such a module. A build check fails when a native module for the serving process links SQLite.

**What the process boundary breaks.** Three couplings assume that the writer lives in the serving process. Each needs a replacement before a store process serves a real vault:
- **Commit hooks.** Derivation calls `find.on_store_commit` in the serving process to update its caches (`vault_store/derivation.py`). Replacement: the store process sends a commit notice with the revisions around the commit and its changed paths, and the serving process runs the hook. A notice only speeds up the caches, and a lost one costs latency, not correctness (D10).
- **Own-write reads.** `StoreServer._await_own_writes` scopes a busy read by the in-process queue. Replacement: each command's reply carries its commit revision, and the read waits for that revision.
- **Kept view decisions.** The writer's release cache (`collection_store/governance.py`) drops kept view decisions by the rule of `make-vault-store-canonical` D14. It learns each commit's accounting in process (`ReleaseCache.begin`, `account`, `touch` and `wrote_views`). `KeptProjections` then stops reuse while a commit is in flight and drops decisions after it. That order needs the writer and the kept map in one process. A commit of another connection drops every kept decision, so each commit of a store process would void them all. Replacement: each commit writes a drop record in its own transaction (D10). A reader checks the records in its own snapshot before it reuses a decision. D14 names the risk that this guards: a stale kept decision can release bytes that a fresh decision withholds.

Spike 2's process arms run with these replacements in place, so their costs show in its result.

Alternatives considered:
- **PyO3 module with rusqlite.** Rejected for the two SQLite copies, the GIL on callbacks and the shared crash.
- **PyO3 module that writes through Python's connections.** Rejected: every SQLite call goes back through the GIL, which is class 2 again.
- **gRPC.** Rejected: a code generator and an HTTP/2 stack in both languages for one local client.

### D2. Spike 1 attributes the lexical stage's time, then builds natively only what holds it

**Attribution first.** The harness `scripts/activation_lexical_latency.py` calls `working_set_runtime.lexical_evidence` with no query context on a file-mode vault. That path ranks on the catalogue through the FTS5 rung and never builds admitted statistics. A store-mode vault ranks on admission instead: `request_admission` turns catalogue ranking off when a policy, a collection-store route, a bound writer or a tombstone exists. So the spike first does three things:
1. It adds sub-spans inside `lexical.query` for admission, catalogue rows, the FTS5 match, statistics, postings and scoring.
2. It adds a store-mode arm with a restricted caller to the harness, so that ranking runs on admission.
3. It reads the sub-spans on both harness arms. After the sub-spans ship in a release, it also reads them on the personal service's live spans.

The native call covers only the sub-spans that hold the time. Admission is governance and stays in Python. The FTS5 match is a loop of short SQLite steps, which a native postings store does not remove. When admission or the match holds the time, the spike stops before any native build. It then reports that part as the target of a Python fix outside this change.

**Native scope.** When statistics, postings or scoring hold the time, one PyO3 call takes their work. It takes the query's stems, the term budget, the filters, the candidates' page ids and an admitted-set handle. It returns ranked paths and scores, and it releases the GIL for its whole length. The native engine serves the admitted ranking only. Activation's restricted callers and find's restricted lexical lane share that ranking in `LexicalStore._bm25_query`. Catalogue ranking for unrestricted callers stays on its current rung. Candidate selection by the FTS5 match and the row exclusions stay in Python's SQLite.

**The Python admitted ranking.** This change gives one name to today's ranking for restricted callers: the Python admitted ranking. It serves with `EVERMATTER_LEXICAL_BACKEND=auto` and `EVERMATTER_NATIVE_LEXICAL=off`. It runs the FTS5 candidate match, then Python Okapi over the kept postings. It is not `EVERMATTER_LEXICAL_BACKEND=python`, which turns the lexical store off.

The design keeps these rules:
- **The tokenizer stays in Python.** `bm25.tokenize` stems the query and every page. The native index takes stems, never text, so one tokenizer defines the stems.
- **The filters cross as data.** Python passes the term units, the corroboration tokens and groups, and the minimum matched terms that `score_counts` applies today. Rust never copies `bm25.run_content_stems`.
- **Scores use the caller's admitted pages only.** Document frequency, page count and average length cover the admitted pages. A page that the caller cannot see never moves a score. The `governance-kernel` spec requires this ("A read never uses a page's withheld state to choose its result").
- **Scores equal the Python admitted ranking.** That ranking matches `rank_bm25.BM25Okapi` 0.2.2 exactly, including the idf floor, which averages over the admitted vocabulary in first-seen order. The native scorer reproduces that order. tantivy's built-in BM25 uses another idf formula and whole-index statistics, so the spike uses a custom scorer either way. Find's restricted results therefore stay the same, and `find-recall-efficiency` needs no delta.
- **The fallback ranks the same way.** A missing module, a native error or a query pinned to another generation than the index holds goes to the Python admitted ranking. It computes the same Okapi figures, so a fallback never changes a ranking. The stage's span names the engine that served.
- **Small values cross the boundary.** The admitted set registers once per content digest and returns a handle, as `_admitted_statistics` caches today. Each query then crosses only stems, filters, a limit, the candidates' page ids and the handle.
- **The index follows the catalogue.** The native index applies each page change after the write of that page's lexical rows commits. It records the catalogue generation that it holds.
- **The index builds off the request path.** Python reads stored stems in bounded batches under `foreground_priority`, and a GIL-released native call indexes each batch. The Python admitted ranking serves until the build completes, so no whole-vault pass runs at start.
- **No SQLite in the module.** The index lives in memory or in a tantivy directory, never in a SQLite file.
- **A setting of its own.** `EVERMATTER_NATIVE_LEXICAL` takes `off` or `auto`. Find's `EVERMATTER_LEXICAL_BACKEND` keeps its values.

The spike builds the postings store first as an in-memory index: term to sorted page ids with term frequencies, and per-page lengths. The alternative is tantivy's postings, when memory or build time fails the gate. The spike code lives on a diagnostic branch and is never merged as it is. A passing spike becomes the production tasks of group 2.

**Workload.** The corpora come from the harness only: the Zipf corpus at 4,000 and 20,000 pages, and the unspaced-script variant (`--script japanese`). Each corpus runs in the file-mode unrestricted arm and in the store-mode restricted arm. Each arm runs alone, beside 1, 2 and 4 busy pure-Python threads at the service's switch interval, and beside two upload threads. The upload threads send generated files through the same process's upload door. Each comparison runs as five repeated A/B pairs in the order A1, B1, B2, A2, on a runner with no other declared load. The run builds its vaults in scratch and reads no real vault. The numbers stay in the owner's private evidence, and each task records its verdict per criterion.

**Metrics, before and after.** Each metric reports its spread across the repeats.
- The p50 and p95 of the stage and of each sub-span.
- The stage thread's CPU time and voluntary context switches.
- The share of queries that the native engine served.
- How often the named page ranks first.
- The index update cost per page write, the index build time and resident memory.

**Continue only if all of these hold on the store-mode restricted arm:**
1. Beside two busy threads, the native stage's p95 is at most 0.7 times today's p95 on the same arm, over the median of five repeats. It is also at most a quarter of the `activation-live-warm` threshold in `src/evermatter/request_latency_contract.json`.
2. The native stage's unloaded p50 is no worse than today's on the same arm, within the spread of the repeats.
3. The exact-ranking and withheld-page assertions of `tests/test_admitted_ranking_equivalence.py` pass against the native engine. A native control replaces the two assertions that Python postings ran. The named-page-first rate is no worse than today's, within the spread.
4. The index update per page write is no slower than today's write of the same page's lexical rows.
5. Beside two upload threads, the native engine serves at least 95% of the queries.

**Stop rule.** When attribution stops the spike or any criterion fails, group 2 does not start. The native lexical requirements then leave this change's delta before archive. When criterion 1's ratio is above 0.7, other in-process native stages stop too. Spike 1's verdict does not gate the store work: group 5 depends on spike 2 alone.

Alternatives considered:
- **Write acknowledgement first.** Rejected as the first spike. A save waits mostly in the store queue and then on disk. Neither changes with the language, and bounded derivation slices target the queue wait directly.
- **Native admission.** Rejected: admission is governance, which stays in Python.
- **tantivy's own BM25.** Rejected: whole-index statistics break the admitted-pages rule, and its idf formula changes every score.
- **Rust that reads the FTS5 sidecar.** Rejected: a second SQLite copy in the process (D1).

### D3. Spike 2 compares three store shapes with the same turn mix

The spike runs three arms on one synthetic vault that the store load drill generates (`.github/workflows/store-load-drill.yml`). Each arm runs two parallel uploads at the save rate of the store load target (`make-vault-store-canonical` D13). Every arm runs the same turns: saves, derivation, view and anchor ticks, and checkpoints.
- **Arm A: today's store thread** in the serving process, after bounded derivation slices ship.
- **Arm B: a Python store process.** Today's store code serves the first typed commands (D4) as the vault's writer, in a process of its own.
- **Arm C: a Rust store process.** One tokio writer task owns the vault's one rusqlite write connection and takes commands from a bounded queue.

In Arms B and C, one separate Python worker process runs derivation and view ticks. Derivation sends its rows as applies, and each view tick runs as a reserved unit (D4). The two arms then differ only in the writer's language. Both keep the couplings of D1 through their replacements. All arms run on one build and one scratch filesystem, so each disk lever applies to every arm alike. The spike does not price the worker split on its own. A follow-up change that proposes Arm B can measure a Python writer that runs derivation itself.

**Save mixes.** Each arm runs two save mixes, because the stamp depends on keep-saves' S2 decision (D4).
- **The stamped mix.** One save in five is stampless: a restricted caller, unmatched status dependencies or a stale definitions witness. The other saves carry a stamp of keep-saves' keys, which the store checks. One in five is a stress choice with no measured source: it makes reservations frequent enough to price. When keep-saves reports the live share of saves that ran whole, the stamped mix uses that share instead.
- **The whole mix.** Every save runs whole under a reservation, as every save would if keep-saves closes S2.

In Arm A, a stampless or whole save runs on the store thread, as it does today.

**Metrics.** Each arm reports its acknowledgement p50 and p95, queue wait, derivation lag and checkpoint time. It also reports the command round trip, every refusal by code, and stale refusals with their retries. For each reservation it reports how long the reservation holds the queue, with view ticks apart from whole saves. It also reports the queue wait of the derivation applies and checkpoints behind reservations. Arms B and C also report stale applies, notice gaps and merges, and the cost and table size of drop records. They also report the share of reuses that D10's case 4 decides afresh. The arms run as five repeats in the alternating order of D2.

**Verdict.** The verdict uses the mix that matches keep-saves' S2 decision. Until keep-saves decides S2, it uses both mixes, and an outcome holds only when both mixes give it. When the mixes give different outcomes, the verdict takes the one that comes later in the list below. Each ratio compares acknowledgement p95 over the median of five repeats. The verdict has three outcomes, checked in this order:
1. **Arm C wins** when its p95 is at most 0.7 times Arm B's and at most 0.7 times Arm A's. It must also show no more refusals than Arm B, and queue wait must not dominate. Group 5 proceeds.
2. **Arm B wins** when its p95 is at most 0.7 times Arm A's and queue wait no longer dominates. A follow-up change proposes the Python store process, and group 5 stops.
3. **Arm A wins** in every other case. The store stays in the serving process, typed commands stop at the first slice, and group 5 stops.

Arm B may well be the simpler shape that delivers fast, steady saves sooner. It reuses today's store code and needs no second engine. The spike exists to show whether Rust adds enough on top of it.

Alternatives considered:
- **Two arms: today's thread against Rust.** Rejected: Arm C would win by moving derivation and view turns off the queue, which a Python process does too.
- **Derivation inside Arm B's writer.** Rejected for the verdict: Arm C would then win on topology, not on language.
- **Derivation in Rust.** Rejected: derivation parsing stays in Python with the vocabulary registries.

### D4. Typed store commands come in two slices

A store process cannot run a Python closure, so it takes typed commands. One schema file defines every command and reply. Python and Rust bind to it through generated types, and a test fails when either side drifts from it.

**First slice, for spike 2.** The commands commit, apply derived rows, checkpoint and reserve. Apply derived rows carries derivation writes. A view tick is a reserve command followed by a commit with the reserved revision. The commands serve Arms B and C on the spike branch, and production call sites do not change.

**Work from the worker.** In Arms B and C, the worker runs derivation and view ticks outside the store. Today both run inside the store thread's transaction, so no commit falls between their reads and their writes.
- **Derivation.** The worker derives rows at its own snapshot and sends them as an apply. The apply carries each page's revision in `store_derivation_queue`, which a later save of the page moves. The store refuses the apply as retryable, with nothing changed, when a revision has moved. The worker then derives the newer revision.
- **View ticks.** A view tick is not a row apply. `reconcile_views` runs inside `Writer._mutation`, where it reads view files, stages publications, runs `_precommit` and rechecks every path guard before its commit. Its decisions also read vault pages that collection-free commits change, which no `txns` key sees.

So a view tick runs as a reserved unit. The worker reserves the queue, reads beside the store and reads the view files. It stages its publications and runs `_precommit`. It rechecks every path guard last, then commits with the reserved revision. No other commit falls between, as inside today's transaction. The staged files' intents travel in that commit, so recovery reads them as it does today. A view tick therefore holds the queue for its whole unit, as it holds the store thread today. Its reservation expires after a bound that a setting holds. An expired tick commits nothing, and its views wait for the next tick.

**Second slice, gated.** Production call sites move to commands only after two events. Spike 2 must pick Arm B or Arm C, and `keep-saves-off-the-store-thread` must decide its S2 by its D7 rule. When Arm A wins, typed commands stop at the first slice.

**When keep-saves closes S2.** Then no stamp exists, and every save runs whole under a reservation. Spike 2's whole mix judges that shape. When it still picks Arm B or Arm C, the second slice moves call sites with every save on the whole path. This change does not take over keep-saves tasks 3.0 and 3.6, so a stamp would then need a change of its own.

**The stamp.** A command carries its principal, policy snapshot and request budget. It also carries the validity stamp that `keep-saves-off-the-store-thread` task 3.6 defines: the page revisions read, the registry revisions, the configuration entries and the policy generation. This change takes that definition from keep-saves tasks 3.0 and 3.6 and adds no key of its own. The store applies a command only when its stamp still holds. Otherwise it refuses the command as retryable with nothing changed.

**The whole path.** A save without a stamp runs whole, as keep-saves task 3.7 sets out. Restricted callers, unmatched status dependencies and a stale definitions witness take this path. With a store process, "whole" means a reserve command. The store holds its queue for that one save, for at most the save's remaining budget. The serving process decides under the reservation and commits with the reserved revision, so no other commit falls between. While it holds a reservation, the serving process decides from reads beside the store and sends that store no other command. A decision therefore never waits on work that needs the store queue. A reservation that expires commits nothing and returns a retryable refusal, so the expiry bounds a decision that overruns.

No wait under a reservation forms a cycle:
- While it holds a reservation, the store waits only for the reserved commit or the expiry. It asks the serving process nothing.
- The holder, a whole save's decision or a view tick, reads beside the store. In WAL mode, a reader never waits for the writer's lock.
- The store never waits until the serving process reads a commit notice (D10).
- Reserve commands queue in arrival order, so a second reservation waits at most until the first one expires.

**Bounded retries.** After a stale refusal, the serving process decides the save again once. A second stale refusal sends the save down the whole path. Stale refusals stay at or under 1% of saves in the contended cell, the bar of keep-saves. Above that bar, the design changes before more call sites move.

**Parity coverage.** One adapter serves the command interface over both engines. A black-box suite drives the store only through commands and observes only replies and stored rows. Before any real vault switches, every `store-engine` scenario has a black-box test on both engines. So does every canonical scenario that names the collection store or store mode. The tests of Python internals stay as they are and cover the Python engine only.

Alternatives considered:
- **Port the closures as they are.** Rejected: a closure needs the Python interpreter on the store side.
- **Move every call site before spike 2.** Rejected: spike 2 needs only the first slice, and Arm A may make the rest unnecessary.
- **A staleness key of this change's own.** Rejected: a command decided under a stale registry overlay or configuration would commit.

### D5. Background work gives way to requests now, in Python

`nice`, `ionice` and Windows priority classes act between processes. They do not act between threads under one GIL, because a low-priority thread that holds the GIL still blocks every other thread. `foreground_priority` lets a request run ahead of background work, but only at that work's yield points. A thread without yield points keeps its share whatever requests do. A native thread pool, such as an onnxruntime session's, runs outside the GIL and competes for cores instead.

**Inventory.** The interim starts with an inventory of every thread in the serving process other than request threads and the store thread. It covers whole-vault passes, warm-ups, maintenance threads and threads that replay deferred work. The thread names in the code include `exomem-working-set-warm`, `exomem-matrix-load`, `exomem-standby-warm`, the `exomem-due-state-*` threads, `exomem-store-vectors`, `exomem-write-intake` and `artifact-census`. For each thread, the inventory records four facts:
- what it reads and produces, and where its product lives;
- which locks a request can wait on while it runs;
- whether it has yield points, and how long one unit of its work runs;
- whether it drives a native thread pool.

**Treatments.** Each thread then takes one or more of three treatments, and the inventory records the choice:
- **Move.** A thread that reads much and writes little moves into the low-priority child below.
- **Yield.** A thread that must stay in process runs in `foreground_priority`'s bulk mode, with a yield point between units of work. A unit that runs too long splits.
- **Wait.** A thread whose work can start later starts after requests have been quiet for a gap (`bulk_free_since()`). It starts anyway when its maximum wait passes, and the maximum wait is its progress floor. A native pool for background work gets a bounded thread count, and each background batch waits at a yield point first.

Each treatment has a setting that returns its thread to today's behaviour.

**The child.** The child is a supervised low-priority Python process, on the pattern of `sensor_worker` and `runtime_resources.lower_background_priority`. The serving process starts it and talks to it over an inherited pipe. Only the parent holds the pipe's other end, so the pipe needs no further authentication. The child never writes the store and holds no store writer.
- **Detection moves, import stays.** In store mode the freshness reconcile runs `_sweep_store`, whose walk and manifest comparison are the read-heavy part. The child runs that walk and its hashing, reading beside the store. It sends the changed and deleted paths over the pipe, and the serving process imports them as it does today. So `importer.sweep()` splits into its hashing walk and its import. The first pass after start keeps its current path until the inventory moves it.
- **A build moves, and its product lands in the child's own file.** A pass whose product lives in the serving process's memory, such as the corpus warm-up, builds that product in the child. The child writes it to a derived file of its own in the state root. That file holds no canonical data, and the child can rebuild it from the store. The serving process reads it read-only in bounded steps. `keep-saves-off-the-store-thread` owns the corpus context itself, so this change moves only where its build runs.

A child gets a progress floor, so a busy service slows background work but never stops it. Spike 2's Arm B extends this shape to derivation and view ticks, which need the typed commands.

**Gate.** A contention drill on a scratch vault measures the interim. It runs a fixed request mix alone, and then beside every inventoried thread at work. The mix holds an activation on the harness's store-mode restricted arm, a find and a save acknowledgement. The interim passes when the drill shows two results over the median of five repeats:
1. Each request's p95 beside the background work is at most 1.5 times its p95 alone.
2. Every background job still finishes within its progress floor.

The nightly latency measurements run one repeat of the drill as a trend. Five-repeat runs happen only for a verdict (tasks 1.5, 4.6 and 6.6), on manual dispatch, to spare the shared runner pool. After release, the owner's private evidence checks the live service's slow calls against the background threads that overlapped them.

Bounded derivation slices and inventory memoisation are separate work in a separate change, and they ship first. Today the slice checks its deadline between batches, so one slow batch can overrun its slice.

Alternatives considered:
- **Wait for Rust.** Rejected: the store thread is one thread among many, and this is the only lever that reaches the others within weeks. Spike 1's contended run then shows what a native stage adds on top.
- **Move only the store.** Rejected for the same reason: the warm and maintenance threads keep competing with requests.
- **A child that writes through the service's authenticated surface.** Rejected: a second write path for internal work, with attribution and idempotency to prove again.
- **Yield points alone.** Rejected: a yield helps only between units of work, and a native pool ignores it.

### D6. A Rust store uses rusqlite on the existing schema, not redb

rusqlite keeps the existing schema, the alembic migrations and every SQL statement. Python keeps reading beside the store on its own connections. A rollback to the Python engine opens the same files. The crate builds with its bundled SQLite, so each release pins one SQLite version. A test checks that the store schema uses no SQLite feature that the bundled version or the oldest supported version lacks. CI already pins one job to SQLite 3.45.1. Migrations stay in Python and run before either engine opens the store.

Both engines open the store with the same durability settings: `journal_mode=WAL`, `synchronous=FULL`, `foreign_keys=ON`, `wal_autocheckpoint=0` and the same `journal_size_limit`. Both checkpoint by the same rule. A test reads these settings from each engine's connection, because the black-box suite cannot observe a sync.

Alternatives considered:
- **redb.** Rejected: every read would go through the Rust process, every store file would need a migration, and a rollback would need a reverse migration.

### D7. Free-threaded CPython is not the lever today

A free-threaded interpreter would remove the GIL waits of classes 1 and 2 without Rust. The service's model stack does not support it yet. Several dependencies publish no free-threaded build, and two turn the GIL back on when imported. CPython turns the GIL back on when it imports an extension that does not declare support, and `sys._is_gil_enabled()` reports it. The package list is in "Free-threaded CPython path" below.

The check that reopens this decision: the service profile installs on a free-threaded interpreter, imports every module, and reports the GIL off. Task 6.7 runs that check now, and task 5.1 runs it again before any Rust store work starts. A free-threaded interpreter does not load abi3 wheels, so the companion distribution would then need free-threaded builds too.

### D8. Native code ships in an optional companion distribution

The native lexical module and the store binary ship in one companion distribution, built with maturin. The main distribution names it as an extra, `evermatter[native]`. Its wheels cover manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64. The PyO3 `abi3-py311` feature gives one wheel per platform for every supported Python. The store binary has no Python ABI but needs the same platform matrix. The main distribution's wheel stays pure on every platform, and its sdist needs no Rust toolchain.

PEP 508 markers cannot tell glibc from musl, so the main distribution never requires the companion through markers. The managed install adds the extra only when the platform's tags match a published companion wheel. It refuses to build the companion from source. A runtime probe reports a missing companion, and the Python engines serve. Platforms without a companion wheel keep the pure install: Linux armv7, Windows arm64, macOS x86_64, and glibc older than the manylinux baseline.

Every install path gets the companion the same way:
- **Images.** Every image target (lean, ml, cuda and cloud, for each architecture that it builds) installs the companion from the release's `build-artifacts` wheels through `--find-links`. Each image build refuses a source build of the companion. A contributor's `docker build .` without those wheels builds an image without the extra, which serves the Python engines.
- **CI.** Each workflow builds the companion once per platform and passes the wheel to every job that installs the extra. Jobs that do not need it run `uv run --frozen` without the extra and build no Rust.
- **Worktrees.** A plain `uv sync` needs no Rust toolchain. A contributor who works on Rust builds the companion with maturin.
- **Licences.** The companion wheel carries the licence notices of its statically linked crates and of the bundled SQLite, generated at build time.

The Python store engine is a second copy of the store's rules while both engines exist. It stays temporary. The black-box suite (D4) is its parity test, and the open question asks when it retires. The macOS arm64 wheel serves CI and contributors, although the write path has no held-filesystem backend on macOS.

Alternatives considered:
- **A required companion with environment markers.** Rejected: on musl Linux the marker matches, the install resolves to the sdist, and it fails without a Rust toolchain.
- **One distribution built with maturin.** Rejected: its sdist would need a Rust toolchain on every platform without a wheel, so those platforms would stop installing.
- **A Rust builder stage in the images.** Rejected: the image would run bytes that release qualification never saw.

### D9. The engine is chosen per vault and rolls back

The host configuration holds a store engine setting for each vault: `python` (default) or `rust`. An operator command sets it, and the service applies it at the vault's next store start. Both engines use the same schema, files and durability settings (D6), so switching back needs no data conversion and loses no acknowledged write. The switch is not a one-way change and adds no upgrade barrier entry. A later change that lets the Rust engine write anything the Python engine cannot read is one-way and needs an entry.

When the Rust store process exits unexpectedly, the serving process refuses that vault's store requests as retryable and restarts the process. After repeated exits within a window, the serving process first proves that no old store process holds the writer. It then serves the vault on the Python engine for the rest of its life. Status names the engine in use and the reason.

### D10. Each commit records the kept view decisions that it drops

**The record.** A commit that drops kept view decisions writes one drop record in its own transaction. The record holds a store-wide drop sequence and either the collections that the commit names or a mark that drops every decision. The drop rule of `make-vault-store-canonical` D14 decides which:
- A collection-free commit drops nothing and writes no record.
- A commit that accounts for every change and names its collections records those collections. That record also drops every decision with no owning collection, because a written collection may start to own an unowned path.
- An unaccounted commit, and a commit that names no collection without being collection-free, record a drop of every decision.

The record commits or rolls back with its transaction. A rolled-back command leaves no record and needs none, because no snapshot outside its transaction read its rows. Every engine writes the records, the Python engine included, so the stored rows match across engines (D4). The Python writers write the record where `ReleaseCache.committing` runs today, just before `COMMIT`.

**Unaccounted keeps today's meaning.** A commit is unaccounted when its connection made a change that no writer statement counted, or when the store moved outside the writer. Each writer detects both as `ReleaseCache` does today:
- The writer counts each statement that it runs for a command as the change in the connection's total changes around it. That count includes trigger changes, as `account(conn.total_changes - before)` counts them today. The Rust writer does not use the return of rusqlite's `execute`, which leaves trigger changes out. Before `COMMIT`, the writer compares its count with the connection's total changes.
- At the start of each transaction, it compares the connection's `data_version` and schema cookie with its last check. A move means another connection's commit or a schema change.

The Python writers already do both through `ReleaseCache.account` and `check`, and the Rust writer counts the same way. Neither writer attributes statements to collections. Each command declares the collections that its statements write, and the writer trusts the declaration, as `wrote_views` trusts its names today. The black-box suite (D4) checks each command's declaration against the collection rows that the command changed. It reads the collection tables from `collection_store/schema.py`, the one source of the schema.

A command can carry rows for collection tables, as apply derived rows and commit do. Then the writer also checks each row's collection id against the declared set at runtime. A row outside the set makes the commit record a drop of every decision. The command schema file takes the collection tables and their collection-id columns from `collection_store/schema.py`, so both languages read one list (D4). This check validates input; it does not attribute statements.

Another connection's commit records a drop of every decision at the writer's next transaction. That keeps today's gap, which this change reports as old debt. A foreign raw write that moves no `txns` head stays shareable until the writer next checks.

**The reader's check.** A kept decision holds the newest drop sequence that its deciding snapshot read. Before a reader reuses it, the reader checks the drop records in its own snapshot. It decides afresh in four cases:
1. A record after the decision's names the decision's collection or drops every decision.
2. The decision has no owning collection, and any record follows the decision's.
3. The reader's newest record is older than the decision's, so the reader may read the state before a drop.
4. Pruning removed records after the decision's, so the reader's oldest record is newer than the decision's.

A snapshot that reads a commit also reads its record. Snapshot isolation therefore gives the order that `KeptProjections` gives in process today, and it holds for readers in any process. The check takes at most two index seeks per decision and snapshot, cached as `KeptView` caches its probe of `txns` today.

**Binding and tenure.** Each record holds a chained hash of the previous record's hash, its own rows and the writer's tenure id. The writer draws that id at random when its tenure starts. A kept decision holds the sequence and hash of the newest record that its snapshot read. A reader reuses it only when its own snapshot holds that record with that hash. A store restored to an older state, which then reuses sequences, therefore never matches a decision from the replaced history.
- Today's checks of the store's identity, schema cookie and file identity stay.
- The serving process closes the kept map whenever the store's writer tenure ends. A store process exit, a restart, a fallback to the Python engine and a restore each end it.
- The clocks and the count of commits in flight go only after the release-cache tests pass unchanged on the records path (task 3.6).

**Storage and retention.** A record is one row per drop sequence and named collection, or one row that marks a drop of every decision. An index on collection and sequence makes case 1 one seek for the collection and one for the mark. Records arrive at view-tick rate, because every view tick names its collection.
- The serving process reports, with its commands, the sequence of its oldest live kept decision.
- The writer keeps every record at or after that sequence. It also keeps a minimum number of the newest records, which a setting holds.
- It deletes older records in its own transactions.

A late report costs only fresh decisions (case 4), never a stale one. Spike 2 reports the table's size, each record's cost and the share of reuses that case 4 decides afresh.

**Commit notices are a hint.** The store process still sends a notice for each commit, so that `find.on_store_commit` advances the serving process's caches before their next reader. A notice carries the revisions before and after its commit, its changed paths and its resolver delta (`entries` and `deleted`). The hook takes the same arguments today. The resolver delta comes from the worker's apply. The store process never waits until the serving process reads a notice. When their buffer is full, it merges consecutive notices into one notice for their range. The merged notice keeps the first before revision, the last after revision, every path, and the deltas merged in commit order. A merge that would pass the buffer's bound becomes a gap instead.
- A notice whose before revision is not the after revision of the last applied notice shows a gap. A store restart is a gap too.
- On a gap, the serving process runs no hook for the missing commits. Each resident cache catches up from the store's recorded commits, as a reader does today. The corpus context reads the audit log since its point (`semantic_contract.advance_corpus_to_audit_point`), and the recall resolver rebuilds at its next reader.
- A lost notice therefore costs latency only. It never changes what a reader may disclose, because the drop records decide that.

**The schema change.** The drop records need one new table, the one exception to the non-goal on the store schema.
- Migration: one Alembic revision in `collection_store/migrations/versions/`, numbered in `collection_store/schema.py` as each store migration is. It adds the empty table and one index. It runs as every store migration runs, before any engine opens the store for writes.
- Page reads: the table is not one that a store-mode page read reads, so `VAULT_STORE_READ_SCHEMA_VERSION` stays. Until the migration runs, a reader shares no kept decision.
- Rollback: a vault set back to the `python` engine needs no conversion, because that engine writes and reads the same table. A release older than the migration refuses the migrated store through its compatibility id, as for every store migration. No store migration has a downgrade, and this one adds none.
- Reach: the migration lands with the first slice on the spike branch. It reaches production only with the second slice, so it never ships when Arm A wins.

Alternatives considered:
- **Announce before `COMMIT`, then wait for an acknowledgement.** The store process would announce each dropping commit, and the serving process would stop reuse and acknowledge. Rejected for three reasons. The acknowledgement puts the serving process, and its GIL, on the writer's critical path while the writer holds its write lock. A store exit or a transport failure after the acknowledgement leaves the commit's outcome unknown, so the serving process must drop everything. The protocol also guards only readers in the serving process.
- **Per-statement attribution to collections.** A pre-update hook or a changeset would name each statement's collections. Rejected: it is new work in both writers, needs a list of collection tables that both languages read, and today's writer does not do it. The black-box suite's check of declarations covers the same risk at test time.
- **No store schema change.** Rejected: an in-memory window cannot cross the process boundary without an acknowledgement, and the acknowledgement is the first alternative.

## Where store-mode disk waits come from

Where other heavy writers share the filesystem, the store thread's disk waits can be waits on the filesystem's journal rather than on the device. On a journaling filesystem, each write that grows a file, allocates or frees blocks, or changes metadata needs a journal handle. When the journal has no room, the writer waits until the filesystem checkpoints it. Every process on that filesystem shares one journal. The store thread's wait then grows with the number of such writes that it makes, while its share of the written bytes can be small. A store on a volume of its own can show a different profile.

| Source of written bytes | Mechanism | After the single store (file mode retired, replica removed) |
|---|---|---|
| The store's own commits | Each commit appends its pages to the WAL, and `synchronous=FULL` syncs the WAL at every commit. Maintenance turns, such as derivation and views, commit as well as saves. | Leaves. This is the single store. It shrinks only with fewer written pages or other WAL settings. |
| WAL checkpoints | The store thread copies the WAL into the store file after its drains (`StoreServer._checkpoint`). A reset cuts the WAL back to `wal_limit_bytes()`. The next growth allocates those blocks again, and the next cut frees them again. | Leaves. |
| In-vault replica republication | After commits settle, the replica publisher writes a full copy of the collection tables into the vault, syncs it and renames it into place. Each publication writes the whole copy, whatever the commit's size. A held publication writes nothing. | Removes (`make-vault-store-canonical` D17). |
| Remaining file projection | The projector writes page files and originals into the vault through the held filesystem. The service writes an uploaded original several times on its way: spool, held upload, vault staging and publication. | Leaves. Store mode keeps the Markdown files as a generated view (`make-vault-store-canonical` D15), so the projector and the manifest importer stay, and originals stay files. |
| Derived indexes and state files | The vector index, media job state, due state and similar files beside the store take their own commits and syncs. A small database that the service opens per call creates and deletes its WAL and shared-memory files each time. A state file that the service rewrites whole writes all of it for each change. | Shrinks a little. Task 8.1 of `make-vault-store-canonical` deletes the sidecar-sync modules of its D9 (derived drain, deferred index, freshness, graph sync and their catch-up paths). The other derived files stay. |
| Other processes and swap | Every process that writes to the same filesystem uses the same journal. Memory pressure evicts the store's cached pages, so later reads go to disk. | Leaves. |

The completed single store therefore removes the replica's whole-copy writes and the file-mode sync machinery. It leaves the store's commits and checkpoints, the projection, most derived files and every other writer on the filesystem. A store process in either language writes through the same journal, with the same syncs, WAL bytes and checkpoints. Neither the single store nor this change removes journal waits on a filesystem that other work keeps busy.

These levers act on disk waits. They are separate work outside this change and cheaper than either spike:
- Give the state root a filesystem with its own journal, or reduce the other writers on the shared one.
- Stop cutting the WAL back at every reset, so that a reset no longer frees and reallocates blocks.
- Open a per-call sidecar database once, and stop rewriting whole state files for each change.

The code levers are cheaper than spike 2 and move its baseline, so they ship before spike 2 runs. All of spike 2's arms run on one build, and its report names the levers in that build.

## Free-threaded CPython path

A free-threaded interpreter (3.14t) runs the service without the GIL only when every compiled dependency meets two conditions. It ships a free-threaded build, and each of its extension modules declares that it runs without the GIL. CPython turns the GIL back on for the whole process when it imports a module that does not declare it. Free-threaded CPython 3.14 does not load abi3 wheels, so an abi3-only package installs only from its sdist.

These pinned runtime dependencies block a free-threaded service on Linux x86_64 today:

| Package | Version | Blocker | Needed by |
|---|---|---|---|
| `safetensors` | 0.7.0 locked, 0.8.0 newest | abi3 wheels only; the sdist needs a Rust toolchain | `transformers`: the embedding, reranker and CLIP models |
| `opencv-python-headless` | 4.13.0.92 locked, 5.1.0.95 newest | abi3 wheels only | `rapidocr` in the `ocr-second-reader` extra |
| `pyclipper` | 1.4.0 | no free-threaded Linux wheel | `rapidocr` |
| `rawpy` | 0.28.0 | GIL builds only | the `image-codecs` extra |
| `ruamel.yaml.clib` | 0.2.15 | GIL builds only; `ruamel.yaml` 0.18.17 requires it before CPython 3.15 | `speechbrain` in the `diarization` extra |
| `tokenizers` | 0.22.2 locked, 0.23.3 newest | abi3 wheels only at the locked version; 0.23.3 ships a free-threaded wheel that keeps the GIL off | `transformers` and the `embeddings-onnx` extra |
| `lxml` | 6.1.1 locked, 6.2.1 checked | ships free-threaded wheels, but its import turns the GIL back on | `trafilatura`, `markitdown`, `python-pptx` and `odfdo` |
| `ctranslate2` | 4.8.0 locked, 4.9.2 checked | ships free-threaded wheels, but its import turns the GIL back on | `faster-whisper` in the `media` extra |

The other compiled dependencies checked keep the GIL off, including `numpy`, `scipy`, `onnxruntime`, `pydantic-core`, `cryptography` and `pillow`. `torch` declares GIL-free support in its source. Nobody has checked `triton` or the CUDA bindings. `protobuf`, `watchdog`, `pypdfium2`, `sqlite-vec` and the `nvidia-*` libraries install from pure or ABI-independent wheels. `PYTHON_GIL=0` forces the GIL off, but `lxml` and `ctranslate2` then run without the thread safety that they did not declare. None of this proves that the service's own code is safe without the GIL.

Once these packages ship, two parts keep their case for Rust:
- **CPU cost in hot loops.** Free threading runs Python loops in parallel, but it does not make one call faster. The lexical statistics and Okapi scoring over the caller's admitted pages keep their per-call cost. Spike 1's unloaded p50 criterion measures that gain.
- **A store process of its own.** It keeps the store's crashes out of the serving process and keeps one SQLite library per process, whatever the language.

Two parts lose their case:
- **The GIL wait.** Free threading removes classes 1 and 2. A released C call no longer waits behind a busy Python thread, and background passes use more than one core. D1's GIL reason and spike 1's contention gate then address a problem that free threading also fixes.
- **Disk waits.** A Rust writer uses the same journal with the same syncs (class 3).

## Risks / Trade-offs

- **Admission may hold the lexical stage's time.** Then no native call helps, and spike 1 stops after attribution. The cost is the sub-spans and the store-mode arm, which stay useful.
- **The native stage may show no contention gain.** The stage's readiness proof and admission still run Python before the native call. The spike measures the whole stage and each sub-span, so this shows as a failed criterion, not as a hidden cost.
- **Score parity may fail on the last bit.** The idf floor depends on summation order and the platform's `log`. The spike reports whether scores match exactly. A mismatch fails criterion 3 until a fix lands. Relaxing `tests/test_admitted_ranking_equivalence.py` would be a contract change for the owner.
- **Memory.** An in-memory index adds resident memory per vault. The spike reports it, and tantivy's on-disk postings are the fallback.
- **The coupling replacements cost work.** A drop record adds one row to each commit that drops kept decisions, and the reader's check adds one indexed probe per reuse. Revision waits add a round trip to each own-write read. Commit notices cost hook work in the serving process but never hold a commit. Spike 2's process arms carry them, so their cost shows in the verdict.
- **A command that declares too few collections keeps a stale decision.** The writer trusts each command's declaration, as `wrote_views` does today. It checks the rows that a command carries at runtime, and the black-box suite checks every command's declaration against the collection rows that it changed.
- **View ticks still hold the store queue.** In Arms B and C, a view tick holds a reservation for its whole unit, as it holds the store thread today. The process arms may therefore cut less queue wait than moving derivation alone suggests. Spike 2 reports view-tick reservation holds apart, so the verdict shows it.
- **The typed command work is large.** It touches every store call site in about 93,000 lines of store and lease code. Its second slice waits for spike 2 and keep-saves' S2 decision, and each command lands with its black-box tests.
- **Two engines are two copies of the store's rules.** The black-box suite catches a divergence in what it covers. Every engine change runs it on both engines. The Python engine retires when the owner answers the open question.
- **Build cost.** Every pull request that touches Rust pays a mostly cold build on six platforms. Pull requests that change no Rust reuse main's build. Rust review goes through the same blind review, and its compile and test loop is slower.
- **Windows toolchains.** The MSVC target builds on the hosted Windows runners. GNU-target toolchains need extra linker tools, so the build uses MSVC only.
- **File projection stays in Python.** The held-filesystem layer has separate Linux and Windows backends (`_held_fs_posix.py`, `_held_fs_windows.py`). The store process therefore sends projection work to Python and writes no vault file itself.
- **Background work finishes later under load.** A moved, yielding or waiting thread delivers its product later while requests run. The progress floor bounds the delay, and status shows each pass's age.

## Migration Plan

1. Ship the interim (D5) once its contention drill passes, and the separate slice and memoisation change. Each treatment has a setting that returns its thread to today's behaviour.
2. Ship the disk code levers as separate work, before spike 2 runs.
3. Run spike 1's attribution. If statistics, postings or scoring hold the time, build the native call and judge it. On a pass, ship group 2 behind `EVERMATTER_NATIVE_LEXICAL`.
4. Build the first slice of typed commands, the drop-record migration and the derivation worker on the spike branch. Then run spike 2's three arms on both save mixes.
5. If Arm B or Arm C wins, this change moves the remaining call sites after keep-saves decides S2 (tasks 3.3 to 3.6). It ships the drop-record migration with them. If Arm C won, build the Rust engine next. If Arm B won, a follow-up change proposes running the Python store process in production. If Arm A wins, the store stays in the serving process.
6. With the Rust engine, run the black-box suite on both engines in CI and meet D4's coverage target.
7. Switch synthetic vaults in CI and the store load drill, then the owner's own vault, then Cloud cells one cell at a time.
8. Roll back any vault by setting its engine to `python` and restarting its store. The store files need no conversion.
9. Retire the Python engine only when the owner answers the open question.

## Open Questions

1. When every vault runs the Rust store, does the Python store engine retire? Recommendation: retire it one minor release after the default install and every Cloud cell run the Rust engine. From then, the write path refuses on platforms without a native build, as it does on macOS today.
