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
- Spike 2 shows which store shape keeps views fresh and stops queue wait from dominating a save's acknowledgement under parallel uploads. Here "dominates" means more than half of the acknowledgement p95.
- Each step has a before and after measurement on the same workload and build, with repeats. A failed measurement stops the step.
- The simplest shape that meets the bars ships. Rust ships only where it beats the same shape in Python by a stated margin.

**Non-Goals**
- No rewrite of model-facing work: embeddings, reranking, OCR, ASR and media stay in Python.
- No port of governance or admission. `_request_admitted_paths` stays in Python.
- No change to the vocabulary registries, derivation parsing, or the MCP and HTTP surface.
- No change to the store schema, its migrations or the tokenizer.
- No store process, store command or store engine in production. Spike 2's code stays on a branch that never merges (D9).
- No change to find's `EVERMATTER_LEXICAL_BACKEND` values or to the ranking of unrestricted callers.
- No fix for disk waits or write volume. "Where store-mode disk waits come from" names their sources and the levers outside this change.
- No free-threaded interpreter (D7).

## Decisions

### D1. A store of its own runs as a separate process, not as a PyO3 module

When the store leaves the serving process, it runs as a separate process that the serving process starts and supervises. That process owns the vault's store writer. The serving process sends it commands (D4) and keeps reading beside it on its own SQLite connections. SQLite's WAL mode supports this one-writer, many-reader case. Spike 2 (D3) measures this shape in Python and in Rust.

Reasons:
- **SQLite copies.** CPython reads the store through its built-in `sqlite3` module. A PyO3 module with rusqlite would bring a second SQLite library into the same process, opening the same files. SQLite's "How To Corrupt An SQLite Database File" names multiple copies of SQLite in one application as a cause of lost POSIX locks and corruption.
- **GIL.** The commit, checkpoint and derivation work leave the serving process's GIL entirely. A PyO3 store would take the GIL back for every callback into governance, the registries or derivation.
- **Crashes.** A panic or an abort stops only the store process. The serving process refuses that vault's store requests as retryable and restarts the store.
- **Transport.** Commands travel as length-prefixed frames over a Unix domain socket on Linux and a named pipe on Windows. Spike 2 measures the round trip beside the queue wait.

A pure-compute stage may still be a PyO3 module when it releases the GIL for its whole call and opens no SQLite file. Spike 1's native call (D2) is such a module. A build check fails when a native module for the serving process links SQLite.

**What the process boundary breaks.** Four couplings assume that the writer lives in the serving process. Spike 2 handles each only as far as a fair measurement needs (D4). The follow-up change must settle each one for production (D9).
- **Commit hooks.** Derivation calls `find.on_store_commit` in the serving process to update its caches (`vault_store/derivation.py`). In the spike, the store process sends a notice for each commit. The notice carries the revisions around the commit, its changed paths and its resolver delta (`entries` and `deleted`). The serving process runs the hook from the notice.
- **Own-write reads.** `StoreServer._await_own_writes` scopes a busy read by the in-process queue. In the spike, each reply carries its commit revision, and an own-write read waits for that revision.
- **Kept view decisions.** The writer's release cache (`collection_store/governance.py`) drops kept view decisions by the rule of `make-vault-store-canonical` D14. A commit of another connection drops every kept decision, so each commit of a store process would void them all. D14 names the risk that the rule guards: a stale kept decision can release bytes that a fresh decision withholds.
- **The release cache across ticks.** A view tick resumes its history sweep from the writer's release cache. The same rule clears that whole cache at each commit of another connection, so a tick in another process would always start cold.

In the spike, commit notices keep each Python process's release cache current, kept decisions included (D4). That is safe only on a vault with no other reader, which is why the spike's branch never merges. Spike 2's process arms carry these shortcuts, so their costs show in its result.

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

**Stop rule.** When attribution stops the spike or any criterion fails, group 2 does not start. The native lexical requirements then leave this change's delta before archive. When criterion 1's ratio is above 0.7, other in-process native stages stop too. Spike 1's verdict does not gate spike 2.

Alternatives considered:
- **Write acknowledgement first.** Rejected as the first spike. A save waits mostly in the store queue and then on disk. Neither changes with the language, and bounded derivation slices target the queue wait directly.
- **Native admission.** Rejected: admission is governance, which stays in Python.
- **tantivy's own BM25.** Rejected: whole-index statistics break the admitted-pages rule, and its idf formula changes every score.
- **Rust that reads the FTS5 sidecar.** Rejected: a second SQLite copy in the process (D1).

### D3. Spike 2 compares three store shapes with the same turn mix

Spike 2 is a diagnostic measurement. Its code lives on a branch that never merges, and its verdict decides whether a follow-up change proposes a store process (D9). The spike runs three arms on one synthetic vault that the store load drill generates (`.github/workflows/store-load-drill.yml`). The spike adds one collection whose history spans more than 64 pages. Each arm runs two parallel uploads at the save rate of the store load target (`make-vault-store-canonical` D13). Every arm runs the same turns: saves, derivation, view and anchor ticks, and checkpoints.
- **Arm A: today's store thread** in the serving process, after bounded derivation slices ship.
- **Arm B: a Python store process.** Today's store code serves the spike's commands (D4) as the vault's writer, in a process of its own.
- **Arm C: a Rust store process.** One tokio writer task owns the vault's one rusqlite write connection and takes commands from a bounded queue.

In Arms B and C, one separate Python worker process runs derivation and view ticks (D4). The two arms then differ only in the writer's language. All arms run on one build and one scratch filesystem, so each disk lever applies to every arm alike. The spike does not price the worker split on its own. A follow-up change that proposes Arm B can measure a Python writer that runs derivation itself.

**Scratch vaults only.** Spike 2 runs on scratch vaults with no reader outside its own turns. Its shortcuts therefore need to keep the measurement fair, not to guard disclosure. D4 names each shortcut, and the report lists them. A real vault needs the production rules that D9 leaves to the follow-up change.

**Save mixes.** Each arm runs two save mixes, because the stamp depends on keep-saves' S2 decision (D4).
- **The stamped mix.** One save in five is stampless: a restricted caller, unmatched status dependencies or a stale definitions witness. The other saves carry a stamp of keep-saves' keys, which the store checks. One in five is a stress choice with no measured source: it makes lent locks frequent enough to price. When keep-saves reports the live share of saves that ran whole, the stamped mix uses that share instead.
- **The whole mix.** Every save runs whole under a lent write lock, as every save would if keep-saves closes S2.

In Arm A, a stampless or whole save runs on the store thread, as it does today.

**Metrics.** Each arm reports its acknowledgement p50 and p95, queue wait, derivation lag and checkpoint time. It also reports the command round trip, every refusal by code, and stale refusals with their retries. For each lent lock, it reports how long the store waits for the lock's return, with view ticks apart from whole saves. It also reports the queue wait of the derivation applies and checkpoints behind lent locks. Arms B and C also report stale applies, lend overruns and the largest notice backlog. In Arm A, the same holds are the store thread's view-tick and whole-save turns. The arms run as five repeats in the alternating order of D2.

**View freshness.** Each arm also reports how fresh its views stay:
- **View lag:** the time from a commit to the publication of the views that it moved, as p50 and p95.
- **Pending views:** the views still pending at the end of each repeat.
- **History sweep progress:** the pages that each tick queues, and the ticks that the long history's sweep takes to complete.

The history check passes when the long history's sweep completes under the upload load within the repeat.

**Verdict.** The verdict uses the mix that matches keep-saves' S2 decision. Until keep-saves decides S2, it uses both mixes, and an outcome holds only when both mixes give it. When the mixes give different outcomes, the verdict takes the one that comes later in the list below. Each ratio compares acknowledgement p95 over the median of five repeats. A process arm wins only when its history check passes. Its view lag p95 must also be no worse than Arm A's, within the spread of the repeats. The verdict has three outcomes, checked in this order:
1. **Arm C wins** when its p95 is at most 0.7 times Arm B's and at most 0.7 times Arm A's. It must also show no more refusals than Arm B, and queue wait must not dominate. A follow-up change then proposes the Rust store process (D9).
2. **Arm B wins** when its p95 is at most 0.7 times Arm A's and queue wait no longer dominates. A follow-up change then proposes the Python store process (D9).
3. **Arm A wins** in every other case. The store stays in the serving process, and no follow-up store change opens.

Arm B may well be the simpler shape that delivers fast, steady saves sooner. It reuses today's store code and needs no second engine. The spike exists to show whether Rust adds enough on top of it.

Alternatives considered:
- **Two arms: today's thread against Rust.** Rejected: Arm C would win by moving derivation and view turns off the queue, which a Python process does too.
- **Derivation inside Arm B's writer.** Rejected for the verdict: Arm C would then win on topology, not on language.
- **Derivation in Rust.** Rejected: derivation parsing stays in Python with the vocabulary registries.

### D4. Spike 2 drives its store processes through four commands

A store process cannot run a Python closure, so Arms B and C take commands. On the spike branch, one schema file defines the spike's commands and replies. Python and Rust bind to it through generated types. The commands are commit, apply derived rows, checkpoint and lend the write lock. Production call sites do not change, and the branch never merges (D9).

**Derivation.** The worker derives rows at its own snapshot and sends them as an apply. The apply carries each page's revision in `store_derivation_queue`, which a later save of the page moves. The store refuses the apply as retryable, with nothing changed, when a revision has moved. The worker then derives the newer revision.

**View ticks run under a lent write lock.** A view tick reads its own writes. `reconcile_views` runs inside `Writer._mutation`, which stages publications, runs `_precommit` and rechecks every path guard before its commit. On the way, `history.queue_pages` marks history pages in `projection_state`. `PublicationBatch.previous` then reads that table again on the same connection. So a tick cannot read beside the store and send its writes at the end without a rewrite. Instead, the worker borrows the write lock:
1. The worker sends a lend command. The store process finishes its current command, holds no transaction, and replies.
2. The worker runs `Writer._mutation` and `reconcile_views` unchanged, in its own `BEGIN IMMEDIATE` on its own write connection.
3. The worker commits, then returns the lock with the collections that it wrote and the history reselections that it made.
4. The store process sends the commit's notice and takes its next command.

No other commit falls between the tick's reads and its commit, as inside today's transaction. The staged files' intents travel in that commit, so recovery reads them as it does today. A view tick therefore holds the queue for its whole unit, as it holds the store thread today. Before its `COMMIT`, the holder checks the lend's deadline, which a setting holds. Past the deadline, it rolls back and returns the lock, and its views wait for the next tick. The store process cannot end a lent transaction itself, so the report counts each overrun. When a holder's process exits, SQLite releases its lock and the store process takes the lock back.

**Whole saves.** In Arms B and C, a stampless save runs today's save code in the serving process under a lent write lock. So does every save of the whole mix. While it holds the lock, the serving process sends that store no other command.

**Stamped saves.** The serving process decides a stamped save and sends it as a commit with its stamp. The stamp holds the keys that `keep-saves-off-the-store-thread` task 3.6 defines: the page revisions read, the registry revisions, the configuration entries and the policy generation. The spike adds no key of its own. The store refuses a commit as retryable, with nothing changed, when one of its keys has moved. The serving process then decides the save once more, and after a second refusal it runs the save whole.

**One long-lived release cache in each Python process.** A view tick depends on the writer's release cache across ticks. `queue_pages` resumes the history sweep from `ReleaseCache.queued_history_sweep`, and one tick queues at most 64 pages. A cold cache restarts the sweep at page 1. Today `ReleaseCache.check` clears the whole cache when another connection commits, which in Arms B and C is nearly every commit. A long history would then never complete its sweep. So on the spike branch, the worker keeps one release cache for the whole run, and so does the serving process's writer:
- Each commit notice carries a commit number, the collections that the commit wrote and its history reselections with their new-row flags.
- The cache drops its collection states and kept view decisions for each named collection. It replays each reselection through `discard_history`, as the store thread's cache takes it in Arm A.
- A collection-free commit drops nothing. A commit that names no collection set drops everything, as `clear` does.
- The lend reply carries the number of the store process's last commit. The holder applies every notice up to that number before it begins. Its cache then skips the `data_version` clear in `check`.

A reader could reuse a kept decision between a commit and its notice. That is unsafe on a real vault, and the spike has no such reader (D3). The notice channel has no bound on the spike branch, and the report shows its largest backlog.

No wait under a lent lock forms a cycle:
- While it lends the lock, the store process waits only for the lock's return or the holder's exit. It asks the serving process nothing.
- The holder sends the store no command while it holds the lock. Before it begins, it waits only for notices that the store process has already sent.
- The store process never waits until a process reads a notice.
- Lend commands queue in arrival order, so a second lend waits at most until the first lock returns.

Alternatives considered:
- **Read beside the store, then send a view tick's writes.** Rejected: a tick reads its own writes on the write connection, so this needs a rewrite of `reconcile_views`.
- **A statement session through the store's connection.** Rejected for the spike: every statement's round trip would enter the tick's hold, and Arm C would need a SQL proxy. The follow-up change may still choose it.
- **A fresh release cache for each tick.** Rejected: the history sweep would restart at page 1 at each tick. Arms B and C would then show a stall that Arm A does not have.
- **Port the closures as they are.** Rejected: a closure needs the Python interpreter on the store side.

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

A child gets a progress floor, so a busy service slows background work but never stops it. Spike 2's worker process extends this shape to derivation and view ticks, which need the spike's commands (D4).

**Gate.** A contention drill on a scratch vault measures the interim. It runs a fixed request mix alone, and then beside every inventoried thread at work. The mix holds an activation on the harness's store-mode restricted arm, a find and a save acknowledgement. The interim passes when the drill shows two results over the median of five repeats:
1. Each request's p95 beside the background work is at most 1.5 times its p95 alone.
2. Every background job still finishes within its progress floor.

The nightly latency measurements run one repeat of the drill as a trend. Five-repeat runs happen only for a verdict (tasks 1.5, 3.5 and 4.6), on manual dispatch, to spare the shared runner pool. After release, the owner's private evidence checks the live service's slow calls against the background threads that overlapped them.

Bounded derivation slices and inventory memoisation are separate work in a separate change, and they ship first. Today the slice checks its deadline between batches, so one slow batch can overrun its slice.

Alternatives considered:
- **Wait for Rust.** Rejected: the store thread is one thread among many, and this is the only lever that reaches the others within weeks. Spike 1's contended run then shows what a native stage adds on top.
- **Move only the store.** Rejected for the same reason: the warm and maintenance threads keep competing with requests.
- **A child that writes through the service's authenticated surface.** Rejected: a second write path for internal work, with attribution and idempotency to prove again.
- **Yield points alone.** Rejected: a yield helps only between units of work, and a native pool ignores it.

### D6. Arm C uses rusqlite on the existing schema, not redb

Arm C's writer uses rusqlite with its bundled SQLite, on the existing schema and with today's SQL statements. Python keeps reading beside it on its own connections. A run can return the vault to Arm A's code on the same files. Migrations stay in Python and run before any arm opens the store.

Every arm opens the store with the same durability settings: `journal_mode=WAL`, `synchronous=FULL`, `foreign_keys=ON`, `wal_autocheckpoint=0` and the same `journal_size_limit`. Every arm checkpoints by the same rule. A spike check reads these settings from each arm's connection, so a difference in syncs cannot decide the verdict.

Alternatives considered:
- **redb.** Rejected: every read would go through the Rust process, every store file would need a migration, and a rollback would need a reverse migration.

### D7. Free-threaded CPython is not the lever today

A free-threaded interpreter would remove the GIL waits of classes 1 and 2 without Rust. The service's model stack does not support it yet. Several dependencies publish no free-threaded build, and two turn the GIL back on when imported. CPython turns the GIL back on when it imports an extension that does not declare support, and `sys._is_gil_enabled()` reports it. The package list is in "Free-threaded CPython path" below.

The check that reopens this decision: the service profile installs on a free-threaded interpreter, imports every module, and reports the GIL off. Task 4.7 runs that check now. The follow-up change runs it again before any Rust store work starts (D9). A free-threaded interpreter does not load abi3 wheels, so the companion distribution would then need free-threaded builds too.

### D8. Native code ships in an optional companion distribution

The native lexical module ships in a companion distribution, built with maturin. The main distribution names it as an extra, `evermatter[native]`. Its wheels cover manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64. The PyO3 `abi3-py311` feature gives one wheel per platform for every supported Python. The main distribution's wheel stays pure on every platform, and its sdist needs no Rust toolchain.

PEP 508 markers cannot tell glibc from musl, so the main distribution never requires the companion through markers. The managed install adds the extra only when the platform's tags match a published companion wheel. It refuses to build the companion from source. A runtime probe reports a missing companion, and the Python admitted ranking serves. Platforms without a companion wheel keep the pure install: Linux armv7, Windows arm64, macOS x86_64, and glibc older than the manylinux baseline.

Every install path gets the companion the same way:
- **Images.** Every image target (lean, ml, cuda and cloud, for each architecture that it builds) installs the companion from the release's `build-artifacts` wheels through `--find-links`. Each image build refuses a source build of the companion. A contributor's `docker build .` without those wheels builds an image without the extra, which serves the Python admitted ranking.
- **CI.** Each workflow builds the companion once per platform and passes the wheel to every job that installs the extra. Jobs that do not need it run `uv run --frozen` without the extra and build no Rust.
- **Worktrees.** A plain `uv sync` needs no Rust toolchain. A contributor who works on Rust builds the companion with maturin.
- **Licences.** The companion wheel carries the licence notices of its statically linked crates, generated at build time.

Alternatives considered:
- **A required companion with environment markers.** Rejected: on musl Linux the marker matches, the install resolves to the sdist, and it fails without a Rust toolchain.
- **One distribution built with maturin.** Rejected: its sdist would need a Rust toolchain on every platform without a wheel, so those platforms would stop installing.
- **A Rust builder stage in the images.** Rejected: the image would run bytes that release qualification never saw.

### D9. This change stops at spike 2's verdict

The owner's agreed order is design, then spike, then measure. This change therefore carries spike 2 as a diagnostic measurement on a branch that never merges. It ships no store process, store command or store engine. A follow-up change proposes production store work only with spike 2's verdict and measurements. When Arm A wins, no such change opens.

Production semantics across processes need the most design: kept view decisions, the release cache, restore and retention. Spike 2 needs none of them to measure fairly, and its verdict may make them unnecessary.

**What the follow-up must settle.** Spike 2's shortcuts are not safe on a real vault. The follow-up change settles each item below before a store process serves one. The labels in brackets name findings of this change's design review.
1. **Production commands.** Every call site of `StoreServer.call`, `call_store_unit`, `call_record_request` and `read_write_terminal` moves to a typed command. One schema file defines them, and a test fails when a binding drifts from it.
2. **Saves.** Commands take the validity stamp of `keep-saves-off-the-store-thread` task 3.6, or every save runs whole if keep-saves closes S2. The serving process decides a stale save again once, within keep-saves' bar of 1% stale refusals.
3. **Kept view decisions across processes.** The candidate design writes a drop record in each commit's own transaction. A reader checks the records in its own snapshot before it reuses a decision. This design rejects announce-and-acknowledge: it puts the serving process's GIL on the writer's critical path and guards one process only.
4. **Retention of drop records** [N1]. A decision pins the oldest record that it read for its whole life, which can be the writer's whole tenure. A clean check rebinds the decision to the newest record, and a cap bounds retention. A pruned record then costs a fresh decision, never a stale one.
5. **Carried rows and a schema map** [N2, M4-3]. A runtime check of carried rows against declared collections needs one constant in `collection_store/schema.py`. It maps each collection table to its collection column, or to its `row_id` path through `item_rows`. The check resolves `row_id` rows at runtime, including rows that the same command inserts.
6. **Restore and tenure** [M4-2]. Each kept decision binds to its store's history, so a restored store that reuses sequences never matches an older decision. The kept map closes whenever the writer's tenure ends.
7. **View ticks in production** [V1']. The follow-up chooses the write mechanism. The options are a lent write lock, a statement session through the store's connection, or a rewrite of `reconcile_views` into a write set. The worker's release cache needs an invalidation that does not trust a lossless notice stream. It keeps the new-row rule of `_history_reselection`. A lent-lock commit must not drop every decision as another connection's commit.
8. **Reads under a reservation** [L2]. A production unit may decide from reads beside the store under a reservation. Its reads then begin after the store grants the reservation, so its snapshot shows the reserved revision. A Python connection can keep a read transaction open across that point.
9. **The reader's cost** [L1]. The reuse check of an owned decision takes three index seeks: the binding, the collection and the drop-all mark. The follow-up prices it at three.
10. **Tests and archive** [L3, L5]. The release-cache tests pass unchanged with the in-process clocks and the in-flight count both off, before either goes. Every store requirement has a merged production task, not only a spike-branch task.
11. **Per-statement attribution** [L4]. The standard library's `sqlite3` exposes no pre-update hook, which is the reason to reject attribution. The runtime check of item 5 needs the table map either way.
12. **Notices and own-write reads.** The notice buffer gets a bound. A full buffer merges notices, and an overflow or a restart counts as a gap. After a gap, each cache catches up from the store's recorded commits. An own-write read waits for its command's commit revision.
13. **The schema change.** Drop records need one store table and its migration. Store migrations have no downgrade, and an older release refuses a migrated store through its compatibility id.
14. **The Rust engine, if Arm C wins.** D7's free-threading check runs again first. The bundled SQLite of rusqlite pins one version, and a check holds the schema to the oldest supported SQLite. The serving process supervises and restarts the store process, and returns a vault to Python after repeated exits. An operator chooses the engine per vault, and a rollback needs no data conversion. The store binary joins the companion distribution. A black-box suite proves parity on both engines, because most store test modules mock Python internals. File projection stays in Python. The owner decides when the Python store engine retires.

Alternatives considered:
- **Specify production cross-process semantics before measuring.** Rejected: each production rule would wait on a measurement that may remove the need for it. Spike 2 needs none of those rules to measure fairly.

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
- **Spike 2's shortcuts cost less than production rules.** Notices, revision waits and the lent lock price a process boundary without its disclosure guards. The follow-up change prices its own rules, starting from spike 2's lend holds and notice backlog.
- **View ticks still hold the store queue.** In Arms B and C, a view tick holds the lent lock for its whole unit, as it holds the store thread today. The process arms may therefore cut less queue wait than moving derivation alone suggests. Spike 2 reports lend holds with view ticks apart, so the verdict shows it.
- **Production store work is large.** It touches every store call site in about 93,000 lines of store and lease code, and most store test modules mock Python internals. This change therefore stops at spike 2's verdict (D9).
- **Build cost.** Every pull request that touches Rust pays a mostly cold build on six platforms. Pull requests that change no Rust reuse main's build. Rust review goes through the same blind review, and its compile and test loop is slower.
- **Windows toolchains.** The MSVC target builds on the hosted Windows runners. GNU-target toolchains need extra linker tools, so the build uses MSVC only.
- **Background work finishes later under load.** A moved, yielding or waiting thread delivers its product later while requests run. The progress floor bounds the delay, and status shows each pass's age.

## Migration Plan

1. Ship the interim (D5) once its contention drill passes, and the separate slice and memoisation change. Each treatment has a setting that returns its thread to today's behaviour.
2. Ship the disk code levers as separate work, before spike 2 runs.
3. Run spike 1's attribution. If statistics, postings or scoring hold the time, build the native call and judge it. On a pass, ship group 2 behind `EVERMATTER_NATIVE_LEXICAL`.
4. On a branch that never merges, build the spike's commands, the worker and Arms B and C. Then run spike 2's three arms on both save mixes.
5. If Arm B or Arm C wins, propose the follow-up change with the verdict and the measurements (D9). If Arm A wins, the store stays in the serving process.
6. Roll back the native lexical stage with `EVERMATTER_NATIVE_LEXICAL=off`, and each interim treatment with its own setting.

## Open Questions

None in this change. D9 lists what the follow-up change must settle, including when a Python store engine would retire.
