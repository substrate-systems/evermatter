## Why

Saves and reads must stay fast and steady while the service does other work. Today a read can take many times its idle time when the same process runs a whole-vault background pass or a busy store turn. The serving process runs every request thread, the store thread and the background passes under one interpreter lock (the GIL). A request thread that calls SQLite or numpy in many short steps gives the lock back at each step. It then waits for a busy Python thread to return it (`foreground_priority`, `runtime_resources`). A long native call that keeps the lock released for its whole length, such as the encoder's forward pass, waits only once.

Warm and maintenance threads in the serving process compete with requests in the same way, and some of them have no yield point. Moving the store out of the process therefore removes only part of the contention.

Saves have two more waits. A save waits in the store queue behind derivation, view and anchor turns, because the store thread serves one turn at a time. It then waits on disk, and a change of language does not move that wait.

The owner has decided to use Rust where the evidence supports it, spike first. Python stays the right tool for model-facing work, governance, the registries, parsing and the MCP and HTTP surface. Rust is a candidate for the parts that hold the lock in many short steps or that only store and index bytes. It ships only where it beats the same shape in Python, a numpy stage, by a stated margin.

## What Changes

- **Spike 1: attribute the lexical stage, then build natively only what holds its time.** New sub-spans inside the lexical stage split admission, catalogue rows, the FTS5 match, statistics, postings and scoring. A new store-mode harness arm with a restricted caller runs the ranking that production runs. Only the parts that hold the time move into one GIL-released PyO3 call. A numpy arm of the same shape scores in-memory postings in a few long numpy calls. Rust must beat the better of today's ranking and the numpy arm by a margin, with repeats, within the activation bar. When the numpy arm meets the bar on its own, it ships as the Python fix instead. A criterion bounds each candidate's memory and first build.
- **Spike 2 and the production store move to `move-store-writer-out-of-process`.** Spike 2 compares today's store thread with a Python and a Rust store process. Its Python arms run once bounded derivation slices and the disk code levers ship. Its Rust arm waits until `keep-saves-off-the-store-thread` ships its S2. That change's design lists what the spike and the production store must settle.
- **Python interim, starting now.** Every warm, maintenance and background thread in the serving process moves out, yields to requests or waits for a quiet gap. A low-priority child takes the read-heavy walks and builds, and opens the store read-only. The serving process keeps every store write. A contention drill gates the interim, including the child's memory. Bounded derivation slices and inventory memoisation ship first, as separate work.
- **Native code ships in an optional companion distribution.** The `native` extra carries the native lexical module, with musllinux wheels as well as manylinux. The main distribution stays a pure wheel and an sdist that need no Rust toolchain.
- **Free-threaded CPython is not the lever today.** Several model and media dependencies publish no free-threaded build, and two turn the GIL back on when imported. Design D4 names the check that reopens it, and the interim runs that check now.

Soft-fail: a missing native build or an index that trails the catalogue leaves the work on the Python admitted ranking, which ranks the same way. `EVERMATTER_NATIVE_LEXICAL=off` turns the native stage off. Status reports a missing companion, or no companion wheel for the platform, and spans name the engine that served. The change adds no server-side model.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `context-activation`: a native lexical stage for admitted ranking that keeps its time beside busy threads, kept only when group 2 runs. It ranks as the Python admitted ranking does, falls back to it, and builds its index off the request path.
- `resource-governance`: warm and maintenance threads give way to requests under a measured bar. A low-priority child runs the walks and builds of whole-vault passes with a read-only store connection and a memory bound. The serving process keeps every store write.
- `software-release`: a release with native code qualifies every companion wheel, and every image installs the qualified wheels. No native module in the serving process links SQLite. These requirements leave the delta when group 2 stops.

## Impact

- **Code.** The lexical stage: `lexstore.py`, `bm25.py` and `working_set_runtime.py`. The background work: `foreground_priority.py`, `find.py`, `semantic_contract.py`, `file_watcher.py`, `vault_store/importer.py` and the modules that start warm and maintenance threads. New: a Rust workspace for the native lexical module.
- **Tests.** The harness gains sub-spans, a store-mode restricted arm and contention arms. Rust code adds `cargo test`, `clippy` and `cargo-deny`. A contention drill measures the interim.
- **Build and CI.** Maturin builds companion wheels for manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64. The PyO3 `abi3-py311` feature lets one wheel serve every supported Python on a platform. Each workflow builds once per platform and passes the wheel to every job that installs the extra. Jobs without the extra build no Rust. A pull request that changes no Rust source reuses the last main build for the same Rust source hash.
- **Release.** Release recovery collects the six companion wheels and attests each one. Every image target installs them from the release's build artifacts, so an image runs the qualified bytes.
- **Platforms.** The base install stays pure everywhere. The managed install adds the `native` extra only where a companion wheel exists. Linux armv7, Windows arm64, macOS x86_64 and glibc older than the manylinux baseline keep the Python admitted ranking.
- **Operations.** The interim adds one supervised low-priority child process. Each interim treatment and the native stage have a setting that returns today's behaviour. Disk waits do not change with the language. The design names their sources and the cheaper levers outside this change.
- **Related changes.** `keep-saves-off-the-store-thread` owns the S2 split. `move-store-writer-out-of-process` holds spike 2 and the production store. `make-vault-store-canonical` owns the store schema and store mode, which spike 1's store-mode arm reuses.
