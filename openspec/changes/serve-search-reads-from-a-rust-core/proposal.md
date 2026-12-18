## Why

Recall and context compilation are slow under load. A request spends most of each stage waiting, not on its own CPU. It waits for the interpreter lock (the GIL) and for a core, behind the store thread, the background passes and other requests in the same Python process. Spike 1 (`move-store-hot-paths-to-rust` D2) showed that a native call inside that process does not remove those waits. The lexical stage's time lay in admission and in the FTS5 candidate match, outside what an in-process call replaces.

The owner has decided to build the critical serving parts in Rust, and not to serve from one process. The search indexes are the largest shared state that every request reads. A separate process can hold them and answer many reads at once, outside the GIL. Python keeps governance, the registries and the surfaces.

Expected effect: the index stages' compute, and their waits for the GIL and a core, leave the serving process. This change alone does not make activation sub-second. Admission's per-request work and the remaining Python CPU are separate work, and the drill reports how much remains.

## What Changes

- **A read core.** A new Rust process, supervised by the serving process, holds the resident search indexes of each vault that selects it: the vector chunk and semantic-unit matrices, the lexical postings and the CLIP matrix. It selects candidates, computes statistics, ranks them and runs filtered KNN on a thread pool. It opens no SQLite file.
- **Python feeds the core.** Today's cache-maintenance code reads the sidecars in bounded batches and sends them to the core instead of filling Python's own matrices. The lexical index is content-addressed: the core keeps term counts by page path and identity, and asks for the stemmed text of an identity it does not hold. The serving process keeps one resident copy of each index, in the core, and its own load paths refuse for a vault on `rust`.
- **Governance stays in Python.** Python decides the admitted set and sends its identity. The core ranks over that set only. Python decides every returned candidate again through today's admission and receipt path. Lexical results are exactly today's. Vector scores agree within a stated floating-point tolerance, so only results within that tolerance of each other or of a threshold can change order or side.
- **Exact snapshots.** A lexical read is keyed by the identities and attributes of the caller's own snapshot, so it can only be served at that snapshot. No read waits for a load. A cold or lagging index makes its lane report why.
- **Visible degradation and a cold fallback.** A slow reply degrades its stage as a budget skip does. Repeated crashes or protocol errors switch the vault to the Python read path, which loads lazily as it does today. Status names the engine and the reason for a fallback.
- **A per-vault setting.** The read engine is `python` (the default) or `rust`. Switching back needs no data conversion.
- **A companion distribution.** The core ships as the binary of the companion distribution `evermatter-native`, installed at the release's exact version only where a wheel matches the platform. Platforms without it keep the Python read path. The companion is released only after the drill meets its bar.
- **Only the managed service uses the core.** One-shot commands keep the Python read path.
- **A gain bound first.** Before the crate is built, an oracle engine answers the index stages at no cost. The work stops if even that does not cut activation's contended p95 enough.

Soft-fail: a vault on `python` runs today's code unchanged. A vault on `rust` falls back to `python` after repeated core failures.

## Capabilities

### New Capabilities

- `search-read-core`: a separate process serves the resident search indexes. The capability covers the governance boundary, the snapshot rules, the feed, request priority, failure and fallback, status and the per-vault setting.

### Modified Capabilities

- `software-release`: the companion distribution with the read core binary, its wheels and every install path's handling of it.

## Impact

- **Code.** A new crate `native/read-core/`. A Python client and its supervision. The readers of the three indexes get an engine seam: find, activation (`working_set`, `working_set_runtime`), `domain_profile_selection`, `topic_brief`, `passage_evidence`, `corpus_aware`, warm-up, and the CLIP-orphan and audit sweeps. The feed changes the cache-maintenance code in `embedding_index.py`, `clip_index.py` and `lexstore.py`.
- **Tests.** A differential test compares the two engines on rankings, candidate sets and withheld pages. It runs in the pull request tier whenever a pull request touches the read paths that the engines share, and on every push to `main`. Cargo tests cover the crate. A frame-schema test fails when a binding drifts.
- **Build and CI.** CI builds the core once per run when a pull request touches the paths the engines share, and runs the differential test and the canary on `rust`. The release builds the companion wheels on a per-platform matrix. A plain `uv sync` needs no Rust toolchain.
- **Operations.** One supervised child process for each managed serving process, started only when a vault selects `rust`. A contention drill gates the release of the companion and the switch of any real vault. If the drill misses, the merged code stays off, because `python` is the default.
- **Related changes.** `move-store-hot-paths-to-rust` holds spike 1, the background interim (D3) and the companion shape (D5). `move-store-writer-out-of-process` holds the store writer. Admission caching across requests is separate work, and the drill reports results with and without it.
