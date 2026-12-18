## Why

Activation and search are slow because the request thread does too much Python work, not because one stage is slow. The work is spread across governance, SQLite reads, page parsing and registry loading. Much of it is the same for every turn, and each request does it again.

A partial port cannot pay for itself. This branch measured an oracle engine that answers every index stage at no cost. Activation stayed as slow as on Python, so a Rust index core alone cannot reach the bar. A published migration of a whole request path to Rust shows the same shape: a partial port saved little, and moving the whole path saved most of the CPU per request.

The owner has decided to move the whole read path to Rust, governance included, and to read the single store instead of the filesystem.

## What Changes

- **A Rust read path, end to end.** A supervised Rust child serves an operation from turn in to packet out. Phase 1 covers owner activation. Phase 2 adds search (`ask_memory`), the other read tools and the restricted callers.
- **Python keeps what it does best.** Python keeps the models and the encoder, ingestion and writes, and the MCP and HTTP surface. It sends the encoder's vectors to the child in the request frame.
- **The child reads the store directly, read-only.** It opens the canonical store and the SQLite sidecars on the path with read-only connections. Each child read is pinned and bounded as the Python read of the same kind is, so checkpoints see it as they see a Python read. A handshake compares the tokens that both SQLites produce for a probe text, and a mismatch falls back to Python visibly.
- **The child never writes.** Its reply carries receipt evidence and write intents. Python makes every write that a Python request makes today, once, with the same content.
- **One governance kernel per vault.** A pure Rust crate holds the governance decisions: policy compilation, membership, the decision, scope-set levels and purpose narrowing. The child links it, and Python calls it through a thin PyO3 module. A per-vault `governance_kernel` setting chooses Python's kernel, a shadow of the Rust kernel, or the Rust kernel for reads and writes alike. This reverses the earlier rule that governance stays in Python.
- **A backstop until the cut-over.** Python's final release check runs on every packet that Rust serves.
- **Exact parity, proven by fingerprints.** Every command-driving test runs on both engines, and a Rust run fails unless the child served every read. A synthetic turn set runs on both engines over one store copy, in multi-turn sessions, and compares packets, receipts and due-state claims. Diffs are kept only as fingerprints. The bar is no governance diff and no release diff.
- **A speed gate before the full port.** Phase 1 continues only when the Rust path, warm and under background load with every lane served as on Python, cuts request CPU to a third of the best Python path's or less and activation p95 to at most 0.7 times. Process CPU and total memory must not exceed Python's. A fresh evaluator re-derives both figures. A miss stops the programme for the owner's decision.
- **Shadow, then serving.** The vault's kernel moves first, through shadow to Rust. Then the per-vault `read_engine` setting takes each operation through shadow, then serving, with an instant switch back. Each step on the owner's live service needs the owner's go.

Soft-fail: a vault on `python` runs today's code unchanged. Any Rust read that cannot be served falls back to Python and says so in status.

Not in this change:
- Writes move to Rust later, on the same store layer, in a change of their own.
- Moving the governance plane (`_Governance`, `_access.yaml` and the connector-boundary requirement) into store rows is its own change. Phase 2's fully off-filesystem state depends on it. The Phase 1 spike does not.
- Caching the repeated per-request work in Python is a parallel change. It also raises the Python baseline that the gate compares against.

## Capabilities

### New Capabilities

- `search-read-core`: a supervised Rust child serves read operations end to end from the store. The capability covers store access, the governance kernel and the backstop, parity proof, the per-vault setting, shadow and fallback, faults and status.

### Modified Capabilities

- `software-release`: the companion distribution with the child binary, every install path's handling of it, and the CI rule for Rust builds and paired changes.

## Impact

- **Code.** New crates under `native/`: the read child and the governance kernel, with its PyO3 binding. The engine seam in `read_engine.py` gains the Rust and shadow engines. Python's governance functions become thin wrappers over the kernel.
- **Tests.** The command-driving tests gain a second engine. A kernel differential test compares Python's kernel with the Rust one. A turn-set parity run compares whole packets.
- **Build and CI.** Rust builds run only for changes under the crates. A pure-Python check requires the matching Rust change when a ported governance module changes.
- **Operations.** One supervised child for each managed serving process, started only when a vault selects a Rust engine. Shadow adds a process and store reads to the live service.
- **Related changes.** `move-store-hot-paths-to-rust` D1 is amended: a bounded pure kernel call may hold the GIL. `make-tool-calls-fast-on-large-vaults` carries the caching work. A new change will carry the governance-plane move.
