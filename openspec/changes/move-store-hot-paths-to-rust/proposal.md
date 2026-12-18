## Why

Saves and reads must stay fast and steady while the service does other work. A read slows down when the same process runs a whole-vault background pass or a busy store turn. The serving process runs every request thread, the store thread and the background passes under one interpreter lock (the GIL). A request thread that calls SQLite or numpy in many short steps gives the lock back at each step. It then waits for a busy Python thread to return it (`foreground_priority`, `runtime_resources`). A long native call that keeps the lock released for its whole length, such as the encoder's forward pass, waits only once.

Warm and maintenance threads in the serving process compete with requests in the same way, and some of them have no yield point. Moving the store out of the process therefore removes only part of the contention.

Saves have two more waits. A save waits in the store queue behind derivation, view and anchor turns, because the store thread serves one turn at a time. It then waits on disk, and a change of language does not move that wait.

The owner has decided to use Rust where the evidence supports it, spike first. Python stays the right tool for model-facing work, governance, the registries, parsing and the MCP and HTTP surface. Rust is a candidate for the parts that hold the lock in many short steps or that only store and index bytes. It ships only where it beats the same shape in Python, a numpy stage, by a stated margin.

## What Changes

- **Spike 1 attributed the lexical stage and stopped at task 1.3.** New sub-spans inside the lexical stage split admission, catalogue rows, the FTS5 match, statistics, postings and scoring. A new store-mode harness arm with a restricted caller runs the ranking that production runs. Task 1.3's stop rule fired: in the busy-thread conditions that D2's bar uses, the attribution found the stage's time outside the stages that a native call would replace. The owner's private evidence names the sub-spans. So group 1 stops at task 1.3, and group 2 does not start.
- **No native lexical stage ships, and no numpy arm ships.** Spike 1 had two candidates: one GIL-released PyO3 call, and a numpy arm of the same shape. Both exist only on a diagnostic branch that is never merged. Neither ran the spike's comparison or met its criteria. This change ships no Rust, no companion distribution and no native setting.
- **Spike 1 hands its targets to Python.** Spike 1 stops. Its targets are Python-side: admission's per-request work, and the FTS5 match beside busy threads on an unspaced-script corpus. Group 3 (background work gives way to requests) is the lever for the match beside background work. The match under concurrent requests stays open. The admission fix lies outside this change. It has no issue or change yet, and its diagnosis left one design choice open.
- **Spike 2 and the production store move to `move-store-writer-out-of-process`.** Spike 2 compares today's store thread with a Python and a Rust store process. Its Python arms run once bounded derivation slices and the disk code levers ship. Its Rust arm waits until `keep-saves-off-the-store-thread` ships its S2. That change's design lists what the spike and the production store must settle.
- **The Python interim continues.** Every warm, maintenance and background thread in the serving process moves out, yields to requests or waits for a quiet gap. A low-priority child takes the read-heavy walks and builds, and opens the store read-only. The serving process keeps every store write. A contention drill gates the interim, including the child's memory. Bounded derivation slices and inventory memoisation ship first, as separate work.
- **Free-threaded CPython is not the lever today.** Several model and media dependencies publish no free-threaded build, and two turn the GIL back on when imported. Design D4 names the check that reopens it, and the interim runs that check now.

Soft-fail: each interim treatment has a setting that returns its thread to today's behaviour. When the child stops in the middle of a pass, the next child resumes it. The lexical stage keeps the Python admitted ranking. The change adds no server-side model.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `resource-governance`: warm and maintenance threads give way to requests under a measured bar. A low-priority child runs the walks and builds of whole-vault passes with a read-only store connection and a memory bound. The serving process keeps every store write.

## Impact

- **Code.** The lexical stage gained sub-spans in `lexstore.py` and `call_spans.py`. The background work: `foreground_priority.py`, `find.py`, `semantic_contract.py`, `file_watcher.py`, `vault_store/importer.py` and the modules that start warm and maintenance threads. The change adds no Rust.
- **Tests.** The harness gains sub-spans, a store-mode restricted arm and contention arms. A contention drill measures the interim.
- **Build and CI.** The nightly latency measurements run one repeat of the contention drill. No build or install needs a Rust toolchain.
- **Platforms.** Every platform keeps the pure install and the Python admitted ranking. The child lowers its CPU priority where the platform allows it.
- **Operations.** The interim adds one supervised low-priority child process. Each interim treatment has a setting that returns today's behaviour. Disk waits do not change with the language. The design names their sources and the cheaper levers outside this change.
- **Related changes.** `keep-saves-off-the-store-thread` owns the S2 split. `move-store-writer-out-of-process` holds spike 2 and the production store. `make-vault-store-canonical` owns the store schema and store mode, which spike 1's store-mode arm reuses.
