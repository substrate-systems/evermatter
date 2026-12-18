## Why

Activation is slow because the request thread does too much Python work, not because one stage is slow. The work is spread across governance, SQLite reads, page parsing and registry loading. Much of it is the same for every turn, and each request does it again.

A partial port cannot pay for itself. This branch measured an oracle engine that answers every index stage at no cost. Activation stayed as slow as on Python, so a Rust index core alone cannot reach the bar. A published migration of a whole request path to Rust shows the same shape: a partial port saved little, and moving the whole path saved most of the CPU per request.

The owner has decided to move the read path to Rust and to read the single store instead of the filesystem. This change is the first phase. It answers one question: does a Rust child that serves owner `activate_context` end to end beat the best Python path, without changing who decides governance?

## What Changes

- **Owner activation, end to end in Rust.** A supervised Rust child serves owner `activate_context` from turn in to packet out. Every other operation and caller stays on Python.
- **Python keeps what it does best.** Python keeps the models and the encoder, ingestion and writes, and the MCP surface. It sends the encoder's vectors, the input generations and the state that has no store equivalent in the request frame.
- **The child reads the store directly, read-only.** Each child read is pinned and bounded as the Python read of the same kind is. The parent holds the pin for the child's own loads. Index loads and today's bounded vector catch-up run under a load budget. The child runs no sweep.
- **Governance authority does not move.** The child reads the stored scope rows that Python's kernel writes today, and ports the read-side decisions exactly. Python's final release check runs on every packet that the child serves.
- **The child never writes.** Its reply carries write intents: receipts, due-state claims, served-context rows and the skills invocation pin. Python applies them after the release check, filtered by what it removed. The child stops early enough to leave the release check the reserve that Python's guard gets today. Python then serves its partial packet after the release check, as it serves a budget-limited packet today. When no reply comes, Python serves the request itself, and a child that stays silent past a bound is killed. A late reply adds only refusals, after the request ends, deduplicated by request, path and outcome.
- **One input identity.** The request frame names the generation of every input that the child reads, the plane state's tombstone revision, policy, `_access.yaml` and connector-boundary digests among them. The release check runs under the same tombstone snapshot and rechecks them. A mismatch retries once, then falls back with `revision_skew` and names the input. Vector lanes follow Python's catch-up rule instead.
- **Exact parity.** The command-driving tests run on both engines, and a Rust run fails unless the child served every activation. A synthetic turn set compares packets, receipts and due-state claims over multi-turn sessions. The bar is no governance diff and no release diff.
- **A gate.** The Rust path must cut request CPU per activation to a third of the best Python path's or less, and p95 to at most 0.7 times. Process CPU per activation must not exceed Python's. Both engines run warm, under the same background load, and Rust must serve at least the lanes that Python serves. Resident memory is reported, not gated. A miss stops the programme for the owner's decision.

Soft-fail: a vault on `python` runs today's code unchanged. Any activation that the child cannot serve falls back to Python and says so.

Not in this change:
- Everything in the design's "Follow-up change" list: the governance kernel and its packaging, restricted callers, search and the other read tools, shadow, rollout, the cut-over and the companion distribution. A follow-up change is written only after the gate passes.
- Writes move to Rust later, in a change of their own.
- Moving the governance plane (`_Governance`, `_access.yaml` and the connector-boundary requirement) into store rows is its own change.
- Caching the repeated per-request work in Python is a parallel change. It raises the baseline that the gate compares against.

## Capabilities

### New Capabilities

- `search-read-core`: a supervised Rust child serves owner activation end to end from the store. The capability covers store access, the release check, write intents, parity proof, the per-vault setting, fallback, faults and status.

### Modified Capabilities

- `software-release`: the CI rule for Rust builds.

## Impact

- **Code.** A new crate under `native/read-core/`. The engine seam in `read_engine.py` gains the Rust engine for owner activation. Python gains the client, the supervisor and the intent applier.
- **Tests.** The command-driving activation tests gain a second engine, and a census test compares writes and request state. A turn-set parity run compares whole packets.
- **Build and CI.** Rust builds run only for changes under the crate, and on a nightly schedule that this programme owns.
- **Operations.** One supervised child for each managed serving process, started only when a vault selects `rust` under the test override, from a binary whose sha256 the config names. No release ships the child in this change.
- **Related changes.** `make-tool-calls-fast-on-large-vaults` carries the caching work. The amendment to `move-store-hot-paths-to-rust` D1 moves to the follow-up change with the kernel.
