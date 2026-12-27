## Why

A context pack compares at most a few pages with each other. It took their vectors out of the corpus matrix, which holds the vectors of every page. The read door also builds this pack, in a process with a memory limit, and the matrix of a large vault exceeds that limit. In the managed worker, a pack had no proximity pairs while the matrix loaded.

## What Changes

- Every runtime reads the vectors of the packed pages from the embedding sidecar by key, in one read transaction and in blocks of bounded size.
- Pack assembly never loads the corpus matrix, never waits for it and never starts its load.
- The `truncation` entry that said the embedding matrix is still loading no longer exists, because no pack depends on that load.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `context-packs`: proximity pairs come from the packed pages' own stored rows in every runtime.

## Impact

`corpus_aware.py`, `embedding_index.py` and `context_pack.py`. No stored data, setting or argument changes. Pages that fit one block together are compared with the same products as before. In a larger pack, which is compared in parts, a score can differ in its last bits.
