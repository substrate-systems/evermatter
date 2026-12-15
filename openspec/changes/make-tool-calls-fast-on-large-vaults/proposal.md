## Why

On a large vault, a read tool call can miss its latency bar, and a save can wait behind background work. Two costs add up.

1. **The read tools' own work is heavy.** Lexical scoring, the semantic search masks and session-start context each spend more of their own CPU per call than a sub-second answer allows, whatever else runs in the process. No change to background work brings a read under a second while these stay.
2. **Background work holds what requests need.** The store thread's commit hooks wait on the resolver lock, so a one-page derivation can stall while every save queues behind it. A whole-vault link-resolver rebuild holds the resolver lock from start to end, while the store thread and the read paths wait on that lock. A catalogue fold diffs the whole vault against stored rows. The periodic sweep spends most of its time in per-path Python, and a busy vault boundary in its final media step throws away the pass's follow-up work.

## What Changes

- Give each read tool a CPU budget, and bring lexical scoring, the semantic masks and session-start context within it. Use array operations, integer ids and caches that survive writes. Native code is used only for a loop that a profile shows cannot be expressed that way.
- The store thread does not wait for a resolver build: it waits for the resolver lock only up to a short bound, and a lock wait no longer shrinks later derivation batches.
- Fold the catalogue from the store's changed-page log, not the whole vault.
- After a store commit, let writers and warm-ups reuse the current resident maps when callers require no checkpoint. Measure reader waits before moving the fallback build outside the lock.
- Make the sweep compare each file's stat, taken by the walk, with the version that it last hashed. It skips the per-file open and observation when the two match. A version within the settling window is never trusted, and a daily full-hash pass stays.
- Make a busy boundary in the sweep's final media step non-fatal, so the pass keeps its follow-up work.
- Measure, per thread, how much time holds the interpreter lock. Move bulk computation to a separate process only for a Python-bound job that the measurement names. File hashing and embedding inference already release the lock, so moving them alone would not free it. The measurement names the holders, and any work that writes stays with the single writer.
- Measure the read tools against the existing `watch-ordinary` and `watch-deep` bars, set the pending `activation-observed` threshold, and add per-span CPU budgets as contract data.
- Find and fix the causes that let the matrix load and the working-set and query-resolver warm-ups run beside a request. Include matrix catch-up. Give media eviction a yield hook.
- Make the latency watch judge each hot span's CPU, and record each call's CPU on the REST door.
- Profile and budget the other hot activation spans (skills, the vocabulary delta, carry, projection, resolve, dataset values), with caches that survive writes that do not touch them.
- The store thread tries the corpus lock without waiting for a reader's build, as it does the resolver lock.

The change ships in slices. The first slice is the sweep, the contract data, the store thread off the resolver lock and the catalogue fold; it does not by itself reach the read bar. The other items stay open as tasks of this change.

## Capabilities

### New Capabilities

- `request-latency-under-background-work`: read tools meet their observed bars while background work runs, the store thread does not wait for a resolver build, and the sweep re-reads only what moved.

### Modified Capabilities

None. The sweep keeps the contract of `live-index-freshness` "Freshness Reconciliation Bounds Missed Events".

## Impact

- The change touches:
  - lexstore scoring;
  - the other hot activation spans and their caches;
  - the latency watch and the REST door's call ledger;
  - the matrix load, the working-set and query-resolver warm-ups, and media eviction;
  - the embedding index masks;
  - session-start context;
  - the store thread's derivation and cache advance;
  - the resolver's commit hooks on the store thread;
  - the catalogue fold;
  - the importer's sweep and the file watcher;
  - `request_latency_contract.json`.
- Each slice ships in an ordinary release and needs no data migration.
- Rollback: an earlier release does the work as before. Nothing stored depends on this change.
