## Why

Activation is slow because the request thread does too much Python work, not because one stage is slow. The work is spread across governance, SQLite reads, page parsing and registry loading. Much of it is the same for every turn, and each request does it again.

A partial port cannot pay for itself. This branch measured an oracle engine that answers every index stage at no cost. Activation stayed as slow as on Python, so a Rust index core alone cannot reach the bar. A published migration of a whole request path to Rust shows the same shape: a partial port saved little, and moving the whole path saved most of the CPU per request.

Background work in the serving process also inflates the request's own CPU under load. A loaded comparison against today's Python would credit a port for removing that contention, which a Python change can remove too.

The owner has decided to move the read path to Rust and to read the single store instead of the filesystem. This change is the first phase, a spike. It answers one question: does a Rust read binary that serves owner `activate_context` end to end beat the best Python path, without changing who decides governance?

## What Changes

- **A live-shaped instrument first.** The gate harness runs the managed service on a store copy, with its real background threads, a writer and a second client. It sweeps quiet and several load levels.
- **The Python half second, with an early stop.** Python's client, release check and intent applier run against a replay child that returns recorded packets and intents. The harness measures Python's remainder and the span that holds its tail. When the port would need more than a pre-registered fourfold speed-up to fit the quiet budget, the programme stops before the port.
- **The port third, inside the harness only.** A Rust read binary ports owner activation from turn in to packet out, reading the store copy read-only. Nothing ships it, and nothing serves through it outside the harness.
- **Reads are pinned.** The Python thread that waits for a binary read holds the pin that a Python read of the same kind takes. A missing reply ends with the binary's exit before the pin is released.
- **Governance authority does not move.** The binary reads the stored scope rows that Python's kernel writes today, and ports the read-side decisions exactly. Python's final release check runs on every packet that the binary serves, Python renders every held block itself, the map, the turn slice and task context included, and guards each as today.
- **The binary never writes.** Its reply carries write intents. Python applies them after the release check, filtered by what it removed. A deadline, a missing reply or a skew counts as not served: Python serves the request on its own path, and discards every reply for it.
- **Large state crosses by digest.** Plane state and the due-state projection cross as digests, and the binary keeps a cache keyed by digest.
- **One input identity.** The request frame names the generation of every input that the binary reads. A mismatch retries once, then falls back with `revision_skew`. Vector lanes follow Python's catch-up rule instead.
- **Exact parity.** The command-driving tests run on both engines, and a Rust run fails unless the binary served every activation. A synthetic turn set compares packets, receipts and due-state claims over multi-turn sessions. The bar is no governance diff and no release diff.
- **A gate.** The quiet arm passes when the Rust path's activation wall p50 is within 1 s, scaled down when the store copy runs lighter than live. It reports the intrinsic CPU ratio. Loaded arms compare only against decontended Python on the same build: p95 at most 0.7 times, and process CPU no higher. A loaded arm with no decontended Python is not judged. Rust must serve at least the lanes that Python serves. Memory is reported, not gated. A miss stops the programme for the owner's decision.

Not in this change:
- Everything in the design's "Follow-up change" list: live serving with supervision, partial deadline packets, the guard-reserve port, the per-vault setting and status, the binary's distribution, `release_store` and Windows, the governance kernel, restricted callers, search and the other read tools, shadow, rollout and the cut-over. A follow-up change is written only after the gate passes.
- Writes move to Rust later, in a change of their own.
- Moving the governance plane (`_Governance`, `_access.yaml` and the connector-boundary requirement) into store rows is its own change.
- Caching the repeated per-request work in Python, and moving background work out of the serving process, are their own changes. They raise the baseline that the gate compares against.

## Capabilities

### New Capabilities

- `search-read-core`: inside the gate harness, a Rust read binary serves owner activation end to end from the store. The capability covers the replay child and stop rule, store access and pins, the release check, write intents, state by digest, parity proof and the gate.

### Modified Capabilities

- `software-release`: the CI rule for Rust builds.

## Impact

- **Code.** A new crate under `native/read-core/`. The engine seam in `read_engine.py` gains the Rust engine for owner activation under the harness override. Python gains the client, the replay child, the loader thread and the intent applier.
- **Tests.** The command-driving activation tests gain a second engine, and a census test compares writes and request state. A turn-set parity run compares whole packets.
- **Build and CI.** Rust builds run only for pull requests that change the crate.
- **Operations.** None. No release ships the binary, and no setting selects it.
- **Related changes.** `make-tool-calls-fast-on-large-vaults` carries the caching work. The amendment to `move-store-hot-paths-to-rust` D1 moves to the follow-up change with the kernel.
