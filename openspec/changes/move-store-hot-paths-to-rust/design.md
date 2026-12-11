## Context

The serving process runs request threads, the collection store thread and whole-vault background passes in one CPython interpreter. They share one GIL. Slow requests under load fall into three classes.

1. **Python that holds the GIL.** Whole-vault background passes, such as the store corpus warm-up (`find.schedule_store_corpus_warm`) and the freshness reconcile (`file_watcher`, thread `kb-freshness-reconcile`), run as Python loops. Some reads run per-entry Python work over a whole collection. Activation runs its own working-set Python, and the lexical stage rebuilds its admitted-page statistics in Python when the admitted set or the catalogue changes.
2. **C code that releases the GIL and then waits to get it back.** A request thread releases the GIL around each short SQLite, numpy or file call. Beside a thread in class 1 it waits up to the switch interval to get the GIL back, once per call. `foreground_priority` and `runtime_resources` document this mechanism, and the service already shortens the switch interval (`EVERMATTER_GIL_SWITCH_INTERVAL_MS`). A stage that makes thousands of short calls pays the wait thousands of times. One long native call that keeps the GIL released, such as the encoder's forward pass, pays it once.
3. **Disk waits.** The store thread waits on journal commits and write-ahead log (WAL) writes. Upload and request threads wait on page reads and appends, and memory pressure turns cached reads into disk reads. A change of language does not move this class.

The store boundary today is not a data interface. `StoreServer.call(work, …)` in `collection_store/runtime.py` runs a Python closure on the store thread, in a copy of the caller's context: principal, policy snapshot and request budget. `writer_lease.call_server`, `call_store_unit`, `call_record_request` and `read_write_terminal` reach it. `vault_store.write.commit` writes pages, binary records, the projection manifest, the audit trail, the projection queue and the derivation intents in one `BEGIN IMMEDIATE`. It then advances `store_mode.revision` by one. Admission and deadlines, the derivation drain, the view and anchor work, WAL checkpoints and the replica publisher sit around that commit. Reads beside the store (`read_beside`, `read_served`, `read_slice`) run on the caller's thread with their own connections.

The store code is large. `collection_store/` and `vault_store/` hold about 81,000 lines and `writer_lease.py` about 12,000 at this change's base commit. Of the 120 test modules named `test_collection_store*`, `test_vault_store*` and `test_store_*`, 105 use `monkeypatch` or mocks. They test Python internals and cannot drive another engine unchanged.

## Goals / Non-Goals

**Goals**
- A read stage keeps its time beside busy Python threads.
- A save's acknowledgement is not dominated by its wait in the store queue under parallel uploads.
- Each step is measured before and after on the same workload, and a failed measurement stops the step.
- Every change of engine is per vault, behind a switch, and reversible without data conversion.

**Non-Goals**
- No rewrite of model-facing work: embeddings, reranking, OCR, ASR and media stay in Python.
- No change to governance, the vocabulary registries, derivation parsing, or the MCP and HTTP surface.
- No change to the store schema, its migrations or the tokenizer.
- No fix for disk waits or write volume. "Where store-mode disk waits come from" names their sources and the levers outside this change.
- No free-threaded interpreter (D7).

## Decisions

### D1. The store runs as its own Rust process, not as a PyO3 module

A Rust store runs as a separate process that the serving process starts and supervises. It owns the vault's store writer. The serving process sends it typed commands (D4) and keeps reading beside it on its own SQLite connections. SQLite's WAL mode supports this one-writer, many-reader case.

Reasons:
- **SQLite copies.** CPython reads the store through its built-in `sqlite3` module. rusqlite loaded as a PyO3 module would bring a second SQLite library into the same process, opening the same files. SQLite's "How To Corrupt An SQLite Database File" names multiple copies of SQLite in one application as a cause of lost POSIX locks and corruption.
- **GIL.** The commit, checkpoint and replica work leave the serving process's GIL entirely. A PyO3 store would take the GIL back for every callback into governance, the registries or derivation.
- **Crashes.** A panic or an abort stops only the store process. The serving process refuses that vault's store requests as retryable and restarts the store.
- **Transport.** Commands travel as length-prefixed frames over a Unix domain socket on Linux and a named pipe on Windows. The lease coordinator already serves loopback HTTP in the same process. Spike 2 measures the round trip beside the queue wait.

A pure-compute stage may still be a PyO3 module when it releases the GIL for its whole call and opens no SQLite file. Spike 1 (D2) is such a module. A build check fails when a native module for the serving process links SQLite.

Alternatives considered:
- **PyO3 module with rusqlite.** Rejected for the two SQLite copies, the GIL on callbacks and the shared crash.
- **PyO3 module that writes through Python's connections.** Rejected: every SQLite call goes back through the GIL, which is class 2 again.
- **gRPC.** Rejected: a code generator and an HTTP/2 stack in both languages for one local client.

### D2. Spike 1 is the lexical stage as one GIL-released native call

The spike replaces activation's lexical stage: the `lexical.query` span inside `LexicalStore._query_within_budget`, reached from `working_set_runtime.lexical_evidence`. It also replaces the statistics that the stage builds: `_admitted_corpus_statistics`, `_admitted_corpus`, `_page_terms`, `_document_frequency` and `bm25.CorpusStatistics.of`, and the Okapi scoring. One PyO3 call takes the query's stems, the term budget, the corroboration rule and an admitted-set handle. It returns ranked paths and scores. It releases the GIL for its whole length.

The design keeps these rules:
- **The tokenizer stays in Python.** `bm25.tokenize` stems the query and every page. The native index takes stems, never text, so one tokenizer defines the stems.
- **Scores use the caller's admitted pages only.** Document frequency, page count and average length cover the admitted pages. A page that the caller cannot see never moves a score. The `governance-kernel` spec requires this ("A read never uses a page's withheld state to choose its result").
- **Scores equal the reference.** Today's admitted ranking matches `rank_bm25.BM25Okapi` 0.2.2 exactly (`tests/test_admitted_ranking_equivalence.py`), including the idf floor, which averages over the admitted vocabulary in first-seen order. The native scorer reproduces that order. tantivy's built-in BM25 uses another idf formula and whole-index statistics, so the spike uses a custom scorer either way. For an unrestricted caller the native scorer ranks the scope with the same Okapi figures, which is the `python` rung's ranking. The golden floors gate that ranking, as they gate the FTS5 rung.
- **Small values cross the boundary.** The admitted set registers once per content digest and returns a handle, as `_admitted_statistics` caches today. Each query then crosses only stems, a limit and the handle, so the call holds the GIL only to read its arguments.
- **The index follows the catalogue.** The native index applies each page change after the write of the lexical rows commits. In file mode that write is the sidecar upsert, and in store mode it is the derivation. It records the catalogue generation it holds. On a query pinned to another generation, a missing module or a native error, the existing rung serves the stage with today's answer. The stage's span names the engine that served.
- **No SQLite in the module.** The index lives in memory or in a tantivy directory, never in a SQLite file.

The spike builds the postings store first as an in-memory index: term to sorted page ids with term frequencies, and per-page lengths. tantivy's postings are the alternative when memory or build time fails the gate. The spike code lives on a diagnostic branch and is never merged as it is. A passing spike becomes the production tasks of group 2.

**Workload.** The corpora come from `scripts/activation_lexical_latency.py` only: the Zipf corpus at 4,000 and 20,000 pages, and the unspaced-script variant (`--script japanese`). The run builds its vault in scratch and reads no real vault. Each corpus runs alone, then beside 1, 2 and 4 busy pure-Python threads at the service's switch interval. It then runs beside two threads that each upload a generated file through the same process's upload door. The run alternates the arms in the order A1, B1, B2, A2 in one session, as `keep-saves-off-the-store-thread` does. The numbers stay in the owner's private evidence; the task records the verdict per criterion.

**Metrics, before and after.** p50 and p95 of the stage's wall time; the stage thread's own CPU time and voluntary context switches; how often the named page ranks first; the golden recall and NDCG floors (`tests/test_retrieval_golden.py`); the index update cost per page write; the index build time at start; and the process's resident memory.

**Continue only if all of these hold:**
1. Beside two busy threads, the native stage's p95 is at most 1.5 times its own unloaded p95. The runs at 1 and 4 threads are reported.
2. The native stage's unloaded p50 is no worse than today's FTS5 rung.
3. The golden floors and the named-page-first rate are unchanged, and `tests/test_admitted_ranking_equivalence.py` passes against the native engine unchanged.
4. The index update per page write is no slower than today's FTS5 sidecar upsert of the same page.

If the contended p95 does not improve on today's contended p95, native stages do not fix the contention. In-process native stages then stop, and the effort moves to taking bulk passes out of the process (D5). Open question 1 asks whether spike 2 still runs in that case.

Alternatives considered:
- **Write acknowledgement first.** Rejected as the first spike. A save waits mostly in the store queue behind derivation and view turns, and then on disk. Neither changes with the language, and bounded derivation slices target the queue wait directly.
- **tantivy's own BM25.** Rejected: whole-index statistics break the admitted-pages rule, and its idf formula changes every score.
- **Rust that reads the FTS5 sidecar.** Rejected: a second SQLite copy in the process (D1).

### D3. Spike 2 is the write queue as its own Rust process

The spike runs a Rust process with a tokio runtime. One writer task owns the vault's one rusqlite write connection and takes commands from a bounded queue. It covers commit, acknowledgement and WAL checkpoint for one synthetic vault generated as the store load drill generates it (`.github/workflows/store-load-drill.yml`). A Python worker drains the derivation intents: it parses each page with today's derivation code and sends the derived rows back as a command. The serving process keeps its reads beside the store.

**Workload.** The same save script runs on both engines, with two parallel synthetic uploads, at the save rate of the store load target (`make-vault-store-canonical` D13). The arms alternate as in D2.

**Success:** under that load, the queue wait no longer dominates the acknowledgement p95, and no save is refused. The spike reports the acknowledgement p50 and p95, the queue wait, the derivation lag, the checkpoint time and every refusal by code.

Alternatives considered:
- **A Python store process.** It removes the GIL contention too, but keeps the per-call Python cost of the store turns. The spike's Python arm measures this, so the result separates the gain of the process from the gain of the language.
- **Derivation in Rust.** Rejected: derivation parsing stays in Python with the vocabulary registries.

### D4. Typed store commands come before any Rust store

Before any Rust store serves a vault, every store call becomes a typed command. A command names its operation and carries its principal, policy snapshot and request budget. It also carries the state it was decided against: the page revisions it read and the policy generation. The store applies a command only when that state still holds. Otherwise it refuses the command as retryable with nothing changed, and the serving process decides again within the request budget. This applies the S2 split of `keep-saves-off-the-store-thread` to every store call. Governance and reads run in Python, and the store receives a short, checkable unit.

One schema file defines every command and reply. Python and Rust bind to it through generated types, and a test fails when either side drifts from it. The first commands are the ones spike 2 needs: commit, apply derived rows and checkpoint. Each other call site moves when its command exists.

One adapter serves the command interface over both engines. A black-box subset of the store tests drives the store only through commands, and observes only replies and stored rows. That subset runs against every engine. The tests of Python internals stay as they are and cover the Python engine only.

Alternatives considered:
- **Port the closures as they are.** Rejected: a closure needs the Python interpreter on the store side.
- **Rewrite all store tests as black-box tests.** Rejected as a precondition: most of them test internals that a command test covers more cheaply. Each new command adds its own black-box tests.

### D5. Bulk passes leave the request process now, in Python

`nice`, `ionice` and Windows priority classes act between processes. They do not act between threads under one GIL, because a low-priority thread that holds the GIL still blocks every other thread. `foreground_priority` already lets a request run ahead of a pass at the pass's yield points, but it cannot stop a pass between them.

The interim moves whole-vault background passes into a supervised low-priority Python child, on the pattern of `sensor_worker` and `runtime_resources.lower_background_priority`. The work starts with an inventory of every in-process bulk pass. For each pass, the inventory records what it reads and produces, where the product lives, and which locks a request can wait on.
- A pass whose product is stored rows moves whole. Its writes reach the store as ordinary store requests.
- A pass whose product lives in the serving process's memory moves its build only. The child publishes the product as rows. The serving process reads them in bounded steps, never as one large load that holds the GIL. The corpus warm-up is such a pass. `keep-saves-off-the-store-thread` owns the corpus context itself, so this change moves only where its build runs.
- A pass that cannot move yet keeps running in process under `foreground_priority`, and the inventory names it.

A child gets a progress floor, so a busy service slows background work but never stops it.

Bounded derivation slices and inventory memoisation are separate work in a separate change, and they ship first. The slice deadline is checked between batches today, so one slow batch can overrun its slice.

Alternatives considered:
- **Wait for Rust.** Rejected: this is the only lever that reaches the contention within weeks. Spike 1's contended run then shows what a native stage adds on top.
- **More yield points.** Already used. A yield helps only between units of work.

### D6. The Rust store uses rusqlite on the existing schema, not redb

rusqlite keeps the existing schema, the alembic migrations, the replica and every SQL statement. Python keeps reading beside the store on its own connections. A rollback to the Python engine opens the same files. The crate builds with its bundled SQLite, so each release pins one SQLite version. A test checks that the store schema uses no SQLite feature that the bundled version or CPython's built-in version lacks. Migrations stay in Python and run before either engine opens the store.

Alternatives considered:
- **redb.** Rejected: every read would go through the Rust process, every store file would need a migration, and a rollback would need a reverse migration.

### D7. Free-threaded CPython is not the lever today

A free-threaded interpreter would remove the GIL waits of classes 1 and 2 without Rust. The service's model stack does not support it yet. Several dependencies publish no free-threaded build, and two turn the GIL back on when imported. A free-threaded wheel also does not prove that its module runs with the GIL off. CPython turns the GIL back on when it imports an extension that does not declare support, and `sys._is_gil_enabled()` reports it. The package list is in "Free-threaded CPython path" below.

The check that reopens this decision: the service profile installs on a free-threaded interpreter, imports every module, and reports the GIL off. Task 5.1 runs that check before the Rust store work starts.

### D8. Native code ships in a companion distribution

The native lexical module and the store binary ship in one companion distribution, built with maturin. It has platform wheels for manylinux x86_64, manylinux aarch64, win_amd64 and macOS arm64. The PyO3 `abi3-py311` feature gives one wheel per platform for every supported Python. The store binary has no Python ABI but needs the same platform matrix. The main distribution depends on the companion at the same version, with environment markers for those four platforms. Its own wheel stays pure, and its sdist needs no Rust toolchain.

A platform without a native build keeps installing the main distribution and runs the Python engine: musl Linux, Linux armv7, Windows arm64 and macOS x86_64. The Python store engine is then a second copy of the store's rules. It stays temporary. The black-box suite (D4) is its parity test while both engines exist, and open question 2 asks when it retires. macOS arm64 gets a wheel for CI and contributors, although the write path has no held-filesystem backend on macOS.

Alternatives considered:
- **One distribution built with maturin.** Rejected: its sdist would need a Rust toolchain on every platform without a wheel, so those platforms would stop installing.
- **A Rust builder stage in the Cloud images.** Rejected: the image would run bytes that release qualification never saw.

### D9. The engine is chosen per vault and rolls back

The host configuration holds a store engine setting for each vault: `python` (default) or `rust`. An operator command sets it, and the service applies it at the vault's next store start. Both engines use the same schema and files (D6), so switching back needs no data conversion and loses no acknowledged write. The switch is not a one-way change and adds no upgrade barrier entry. A later change that lets the Rust engine write anything the Python engine cannot read is one-way and needs an entry.

When the Rust store process exits unexpectedly, the serving process refuses that vault's store requests as retryable and restarts the process. After repeated exits within a window, the serving process first proves that no old store process holds the writer. It then serves the vault on the Python engine for the rest of its life. Status names the engine in use and the reason.

## Where store-mode disk waits come from

Most of the store thread's disk waits are waits on the filesystem's journal, not on the device. On a journaling filesystem, each write that grows a file, allocates or frees blocks, or changes metadata needs a journal handle. When the journal has no room, the writer waits until the filesystem checkpoints it. Every process on that filesystem shares one journal. So the store thread's wait grows with the number of such writes it makes while other work keeps the journal full. Its own share of the written bytes can be small.

| Source of written bytes | Mechanism | After the single store (file mode retired, replica removed) |
|---|---|---|
| The store's own commits | Each commit appends its pages to the WAL, and `synchronous=FULL` syncs the WAL at every commit. Maintenance turns, such as derivation and views, commit as well as saves. | Leaves. This is the single store. It shrinks only with fewer written pages or other WAL settings. |
| WAL checkpoints | The store thread copies the WAL into the store file after its drains (`StoreServer._checkpoint`). A reset cuts the WAL back to `wal_limit_bytes()`. The next growth allocates those blocks again, and the next cut frees them again. | Leaves. |
| In-vault replica republication | After commits settle, the replica publisher writes a full copy of the collection tables into the vault, syncs it and renames it into place. Each publication writes the whole copy, whatever the commit's size. A held publication writes nothing. | Removes (`make-vault-store-canonical` D17). |
| Remaining file projection | The projector writes page files and originals into the vault through the held filesystem. An uploaded original is written several times on its way: spool, held upload, vault staging and publication. | Leaves. Store mode keeps the Markdown files as a generated view (`make-vault-store-canonical` D15), so the projector and the manifest importer stay, and originals stay files. |
| Derived indexes and state files | The vector index, media job state, due state and similar files beside the store take their own commits and syncs. A small database that the service opens per call creates and deletes its WAL and shared-memory files each time. A state file that the service rewrites whole writes all of it for each change. | Shrinks a little. Task 8.1 of `make-vault-store-canonical` deletes the sidecar-sync modules of its D9 (derived drain, deferred index, freshness, graph sync and their catch-up paths). The other derived files stay. |
| Other processes and swap | Every process that writes to the same filesystem uses the same journal. Memory pressure evicts the store's cached pages, so later reads go to disk. | Leaves. |

The completed single store therefore removes the replica's whole-copy writes and the file-mode sync machinery. It leaves the store's commits and checkpoints, the projection, most derived files and every other writer on the filesystem. A Rust store writes through the same journal, with the same syncs, WAL bytes and checkpoints. Neither the single store nor this change removes the store thread's disk waits on a filesystem that other work keeps busy. Spike 2 runs both arms on one scratch filesystem, so disk waits fall on both arms alike.

These levers act on disk waits, and they are separate work outside this change:
- Give the state root a filesystem with its own journal, or reduce the other writers on the shared one.
- Stop cutting the WAL back at every reset, so that a reset no longer frees and reallocates blocks.
- Open a per-call sidecar database once, and stop rewriting whole state files for each change.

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

- **The spike may show no contention gain.** The stage's readiness proof still makes short SQLite calls before the native call. If those dominate, the contended p95 does not improve. The spike measures the whole stage, so this shows as a failed criterion, not as a hidden cost. D5 is then the path.
- **Score parity may fail on the last bit.** The idf floor depends on summation order and the platform's `log`. The spike reports whether scores match exactly. A mismatch fails criterion 3 until it is fixed. Relaxing `tests/test_admitted_ranking_equivalence.py` would be a contract change for the owner.
- **Memory.** An in-memory index adds resident memory per vault. The spike reports it, and tantivy's on-disk postings are the fallback.
- **The typed command work is large.** It touches every store call site in about 93,000 lines of store and lease code. It moves one command at a time, and each command lands with its black-box tests, so a partial migration stays shippable.
- **Two engines are two copies of the store's rules.** The black-box suite catches a divergence in what it covers. Every engine change runs it on both engines. The Python engine retires when open question 2 is answered.
- **Build cost.** Every pull request that touches Rust pays a mostly cold build on four platforms. Pull requests that change no Rust reuse main's build. Rust review goes through the same blind review, and its compile and test loop is slower.
- **Windows toolchains.** The MSVC target builds on the hosted Windows runners. GNU-target toolchains need extra linker tools, so the build uses MSVC only.
- **File projection stays in Python.** The held-filesystem layer has separate Linux and Windows backends (`_held_fs_posix.py`, `_held_fs_windows.py`). The store process therefore sends projection work to Python and writes no vault file itself.
- **A background pass in a child is slower.** Its product arrives later under load. The progress floor bounds the delay, and status shows the pass's age.

## Migration Plan

1. Ship the interim (D5) and the separate slice and memoisation change. Each moved pass has a setting that returns it to the request process.
2. Run spike 1 and record its verdict. On a pass, ship the native lexical stage behind `EVERMATTER_LEXICAL_BACKEND=native`, then make `auto` choose it when the module is installed and its index is current.
3. Move every store call to typed commands (D4), on the Python engine. Nothing changes for users.
4. Run spike 2 and record its verdict.
5. On a pass of both spikes, build the Rust engine. Run the black-box suite on both engines in CI.
6. Switch synthetic vaults in CI and the store load drill, then the owner's own vault, then Cloud cells one cell at a time.
7. Roll back any vault by setting its engine to `python` and restarting its store. The store files need no conversion.
8. Retire the Python engine only when open question 2 is answered.

## Open Questions

1. If spike 1's contended p95 does not improve, does spike 2 still run? Recommendation: yes. A separate process shares no GIL with the serving process, so spike 1's failure says nothing about it, and spike 2 has its own gate.
2. When every vault runs the Rust store, does the Python store engine retire? Recommendation: retire it one minor release after the default install and every Cloud cell run the Rust engine. From then, the write path refuses on platforms without a native build, as it does on macOS today.
