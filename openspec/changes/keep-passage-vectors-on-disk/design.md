# How the engine chooses passages

## Context

The engine bounds the error of half precision and reads close scores again. A sign bit gives no such bound. Even perfect scores for every finalist cannot prove which passages the cut lost.

## Goals / Non-Goals

Test whether a smaller index can free memory for text search and recall. Keep access, freshness, ties, citations and the complete Python reply contract. Leave pictures, statement vectors, fusion and Python's separate matrix alone. Add no database, extension or processor requirement.

## Decisions

### Follow the writer

Python saves the page first. Later it commits vectors, page stamps and the changed paths with a generation in the vector sidecar. Rust alone builds codes in memory. This costs a scan after restart but avoids another writer and crash recovery protocol.

In the background, stream a snapshot into immutable page blocks, in passage order. Follow the covered range of `chunk_path_log` in one snapshot. Replace each named block completely and remove empty ones. Swap the set atomically. Keep old blocks only for pinned reads. A gap, reset, changed file, vault, model fingerprint, width or centre requires a fresh load. Python answers during warm-up.

### Choose within the reader's scope

Pin the sidecar before the store so the store audit covers later edits. Read stamps on every request. Python can mark a page owed without changing the generation. Intersect released, current pages with subject, kind, person and other filters before counting a single bit. Use this same set for every reader. Unknown access, unsupported filters or uncertain coverage return the whole request to Python.

Start with a test-only module in `resident/matrix`. Supply one fixed mean per model from independent public calibration text. A hidden page must never shift another reader's ranking. Version the mean with the model and test it against full scoring.

For passage `x` and mean `m`, store the signs of `x − m`, its squared length divided by its absolute sum (zero at the mean), and `x · m`. This costs 136 bytes per passage at 1,024 dimensions, plus page metadata. Keep eight times the final budget by equal bits. Rank those again by the dot product of their signs with the full `query − m`, times the ratio, plus `x · m`.

Score up to a thousand finalists from the original floats. Batch by page and passage across a bounded pool of readers. Each transaction must match the pinned file, schema, epoch, instance, generation and model identity. Reject a mismatch. Recheck release before replying.

### Keep decisions exact

For a named page, stream every passage in bounded batches and keep its best scores and ties. If time or space runs out, hand back the entire read.

To shrink the chance sample, keep the same rows as signed bytes with per-row scales. Take the lowest stable hashes of eligible passage keys within a fixed budget. Refresh on snapshot or scope changes. Retain the original population and choice counts for each use of the median and median absolute deviation. Compare each decision with both the uncompressed sample and the full population. Sampling itself can change decisions. Keep it in shadow wherever Python needs all scores.

## Risks / Trade-offs

Budget names, codes, samples, pinned blocks, reader caches and query buffers together. Within one owner's process, give each vault separate state and readers. Serialise loads, evict idle entries first and refuse with `memory_grant` if short. A hosted cell owns one vault. Test independent cells together, each with 3 GiB and two processors, at the load in `add-service-cell-contract`.

**A cut stays experimental.** With no cut, direct exact reads may be cheaper. With a cut, return `vector_lane` to Python. Keep the existing route until the comparison justifies replacing it. Wider use needs a separate decision.

Compare with the current engine and Python's exact disk scan on identical revisions. Measure filtered and unrestricted recall, native coverage, restart to readiness, cold and warm latency and whole-service peak memory including fallback. Include large pages, concurrent writes and several vaults. Require the golden retrieval floors and the Rust core change's D10 checks on ordered replies, receipts, logs, latency and restarts. The refusal list cannot grow. Switch off and discard blocks to restore the previous path.
