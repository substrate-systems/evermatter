## Why

Saves and reads must stay fast and steady while the service does other work. Today a read can take many times its idle time when the same process runs a whole-vault background pass or a busy store turn. The serving process runs every request thread, the store thread and the background passes under one interpreter lock (the GIL). A request thread that calls SQLite or numpy in many short steps gives the lock back at each step. It then waits for a busy Python thread to return it (`foreground_priority`, `runtime_resources`). A long native call that keeps the lock released for its whole length, such as the encoder's forward pass, waits only once.

The owner has decided to use Rust where the evidence supports it, spike first. Python stays the right tool for model-facing work, governance, the registries, parsing and the MCP and HTTP surface. The parts that hold the lock in many short steps, or that only store and index bytes, are the candidates for Rust.

## What Changes

- **Spike 1: the lexical stage as one native call.** Activation's lexical stage (postings, admitted-page statistics and Okapi scoring) runs as one PyO3 call. The call releases the GIL for its whole length and opens no SQLite file. A measurement on the synthetic corpora of `scripts/activation_lexical_latency.py`, alone and beside busy Python threads and two parallel uploads, decides whether native stages continue.
- **Typed store commands.** The store's interface becomes typed commands. Each command carries its principal, policy snapshot, request budget and the revisions it was decided against. Python closures no longer run on the store thread. One adapter drives a black-box subset of the store tests against any engine.
- **Spike 2: the write queue as its own Rust process.** A Rust process owns commit, acknowledgement and checkpoint for one synthetic vault, while Python drains the derivation intents. A measurement under two parallel uploads decides whether the full Rust store goes ahead.
- **A Rust store engine, per vault, behind a switch (gated on both spikes).** A Rust process serves the typed commands with rusqlite on the existing schema. Python keeps reading beside it on its own connections. An operator chooses the engine per vault. It defaults to Python and rolls back with no data conversion.
- **Python interim, starting now.** Whole-vault background passes leave the request process for a low-priority Python process. Bounded derivation slices and inventory memoisation ship first, in a separate change.
- **Native code ships in a companion distribution.** Platform wheels carry the native module and the store binary. The main distribution stays a pure wheel and an sdist that need no Rust toolchain. A platform without a native build keeps the Python engine.
- **Free-threaded CPython is not the lever today.** Several model and media dependencies publish no free-threaded build, and two turn the GIL back on when imported. Design D7 names the check that reopens it.

Default-off and soft-fail: the native lexical stage and the Rust store engine are off by default. A missing native build or an index that trails the catalogue leaves the work on today's Python path. A store process that keeps failing returns its vault to the Python engine. Status and spans name the engine that served. The change adds no server-side model.

## Capabilities

### New Capabilities

- `store-engine`: typed store commands, engine parity, a per-vault engine switch with rollback, store process supervision, and no SQLite in the serving process's native modules.

### Modified Capabilities

- `context-activation`: a native lexical stage that keeps its time beside busy threads. It ranks the caller's admitted pages as the reference Okapi scorer does, and falls back to the existing rung.
- `resource-governance`: whole-vault background passes run outside the request process at lower priority.
- `software-release`: a release with native code qualifies every platform wheel with the Python distributions.

## Impact

- **Code.** The lexical stage: `lexstore.py`, `bm25.py` and `working_set_runtime.py`. The store boundary and its callers: `collection_store/runtime.py`, `vault_store/write.py`, `vault_store/derivation.py` and `writer_lease.py`. The background passes: `find.py`, `semantic_contract.py` and `file_watcher.py`. New: a Rust workspace for the native module and the store binary.
- **Tests.** The store tests split into a black-box subset that drives both engines and the existing tests of Python internals. Rust code adds `cargo test`, `clippy` and `cargo-deny`.
- **Build and CI.** Maturin builds native wheels for manylinux x86_64, manylinux aarch64, win_amd64 and macOS arm64. The PyO3 `abi3-py311` feature lets one wheel serve every supported Python on a platform. Each workflow builds once per platform and passes the wheel to every job that imports it. A pull request that changes no Rust source reuses the last main build for the same Rust source hash. The Windows and macOS matrix installs its platform's wheel. Every pull request that touches Rust pays a mostly cold build.
- **Release.** Release recovery collects the wheels from four runners and attests each one. Cloud images for amd64 and arm64 install the release's own wheel for their architecture, so an image runs the qualified bytes.
- **Platforms.** The companion distribution's sdist needs a Rust toolchain. Platforms that install only the pure wheel today keep installing and run the Python engine: musl Linux, Linux armv7, Windows arm64 and macOS x86_64. The Python store engine is then a temporary second copy with a parity test (design D8).
- **Operations.** The Rust store is one more supervised process per store-mode vault. The engine switch is reversible and adds no upgrade barrier. Disk waits do not change with the language or the engine. The design names their sources and the levers outside this change.
- **Related changes.** `keep-saves-off-the-store-thread` splits a save into a worker preflight and a short store-thread unit; the typed commands generalise that unit. `make-vault-store-canonical` owns the store schema, store mode and its load target, which the spikes reuse.
