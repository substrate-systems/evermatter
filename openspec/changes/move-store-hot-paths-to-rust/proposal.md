## Why

Saves and reads must stay fast and steady while the service does other work. Today a read can take many times its idle time when the same process runs a whole-vault background pass or a busy store turn. The serving process runs every request thread, the store thread and the background passes under one interpreter lock (the GIL). A request thread that calls SQLite or numpy in many short steps gives the lock back at each step. It then waits for a busy Python thread to return it (`foreground_priority`, `runtime_resources`). A long native call that keeps the lock released for its whole length, such as the encoder's forward pass, waits only once.

Warm and maintenance threads in the serving process compete with requests in the same way, and some of them have no yield point. Moving the store out of the process therefore removes only part of the contention.

Saves have two more waits. A save waits in the store queue behind derivation, view and anchor turns, because the store thread serves one turn at a time. It then waits on disk, and a change of language does not move that wait.

The owner has decided to use Rust where the evidence supports it, spike first. Python stays the right tool for model-facing work, governance, the registries, parsing and the MCP and HTTP surface. Rust is a candidate for the parts that hold the lock in many short steps or that only store and index bytes. It ships only where it beats the same shape in Python.

## What Changes

- **Spike 1: attribute the lexical stage, then build natively only what holds its time.** New sub-spans inside the lexical stage split admission, catalogue rows, the FTS5 match, statistics, postings and scoring. A new store-mode harness arm with a restricted caller runs the ranking that production runs. Only the parts that hold the time move into one GIL-released PyO3 call. The gate compares the stage's contended p95 with today's on the same arm, with a margin and repeats, within the activation bar.
- **Spike 2: three store shapes with the same turn mix.** Today's store thread, a Python store process and a Rust store process run the same saves, derivation, view ticks and checkpoints. Both store processes take derivation and view ticks from the same Python worker process, so they differ only in the writer's language. A view tick there runs under a reservation, so no commit falls between its reads and its commit. Rust proceeds only if it beats the Python process by a stated margin. The Python process may be the simpler shape that delivers the outcome sooner.
- **Typed store commands, in two slices.** The first slice (commit, apply derived rows, checkpoint and reserve) serves spike 2. The rest waits for spike 2's verdict and for `keep-saves-off-the-store-thread` to decide its S2. Commands carry keep-saves' validity stamp, and stampless saves keep a whole path. Each commit that drops kept view decisions records the drop in its own transaction, in one new store table. The serving process decides a stale save again at most once. If keep-saves closes S2, every save takes the whole path.
- **A Rust store engine, per vault, behind a switch (only if spike 2 picks Rust).** A Rust process serves the typed commands with rusqlite on the existing schema. Python keeps reading beside it on its own connections. An operator chooses the engine per vault. It defaults to Python and rolls back with no data conversion.
- **Python interim, starting now.** Every warm, maintenance and background thread in the serving process moves out, yields to requests or waits for a quiet gap. A low-priority child takes the read-heavy walks and builds, and the serving process keeps every store write. A contention drill gates the interim. Bounded derivation slices and inventory memoisation ship first, in a separate change.
- **Native code ships in an optional companion distribution.** The `native` extra carries the native module and the store binary, with musllinux wheels as well as manylinux. The main distribution stays a pure wheel and an sdist that need no Rust toolchain.
- **Free-threaded CPython is not the lever today.** Several model and media dependencies publish no free-threaded build, and two turn the GIL back on when imported. Design D7 names the check that reopens it, and the interim runs that check now.

Default-off and soft-fail: the native lexical stage and the Rust store engine are off by default. A missing native build or an index that trails the catalogue leaves the work on the Python admitted ranking, which ranks the same way. A store process that keeps failing returns its vault to the Python engine. Status and spans name the engine that served. The change adds no server-side model.

## Capabilities

### New Capabilities

- `store-engine`: typed store commands with keep-saves' validity stamp, a whole path and bounded retries. It also covers engine parity, durability-settings parity, and drop records that keep the release cache's drop rule inside each commit. Commit notices only speed up the serving process's caches. It adds a per-vault engine switch with rollback. It supervises the store process and keeps SQLite out of the serving process's native modules.

### Modified Capabilities

- `context-activation`: a native lexical stage for admitted ranking that keeps its time beside busy threads. It ranks as the Python admitted ranking does, falls back to it, and builds its index off the request path.
- `resource-governance`: warm and maintenance threads give way to requests under a measured bar. A low-priority child runs the walks and builds of whole-vault passes, and the serving process keeps every store write.
- `software-release`: a release with native code qualifies every companion wheel, and every image installs the qualified wheels.

## Impact

- **Code.** The lexical stage: `lexstore.py`, `bm25.py` and `working_set_runtime.py`. The store boundary and its callers: `collection_store/runtime.py`, `collection_store/governance.py`, `collection_store/schema.py` with one new migration, `vault_store/write.py`, `vault_store/derivation.py` and `writer_lease.py`. The background work: `foreground_priority.py`, `find.py`, `semantic_contract.py`, `file_watcher.py` and the modules that start warm and maintenance threads. New: a Rust workspace for the native module and the store binary.
- **Tests.** The store tests split into a black-box suite that drives both engines and the existing tests of Python internals. The harness gains sub-spans, a store-mode restricted arm and contention arms. Rust code adds `cargo test`, `clippy` and `cargo-deny`.
- **Build and CI.** Maturin builds companion wheels for manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64. The PyO3 `abi3-py311` feature lets one wheel serve every supported Python on a platform. Each workflow builds once per platform and passes the wheel to every job that installs the extra. Jobs without the extra build no Rust. A pull request that changes no Rust source reuses the last main build for the same Rust source hash.
- **Release.** Release recovery collects the six companion wheels and attests each one. Every image target installs them from the release's build artifacts, so an image runs the qualified bytes.
- **Platforms.** The base install stays pure everywhere. The managed install adds the `native` extra only where a companion wheel exists. Linux armv7, Windows arm64, macOS x86_64 and glibc older than the manylinux baseline keep the Python engines.
- **Operations.** A store process is one more supervised process per store-mode vault. The engine switch is reversible and adds no upgrade barrier. The drop-record table is one additive store migration, and an older release refuses the migrated store as it refuses every store migration. Disk waits do not change with the language or the engine. The design names their sources and the cheaper levers outside this change.
- **Related changes.** `keep-saves-off-the-store-thread` owns the S2 split, its validity stamp and its whole path, which the typed commands reuse. `make-vault-store-canonical` owns the store schema, store mode and its load target, which the spikes reuse.
