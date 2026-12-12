## Why

Model preload loads every model at startup and pins it, so no request pays a model load. Off
macOS the cross-encoder reranker runs on torch. Loading it imports torch, transformers and
sentence-transformers into the serving worker, together with the CUDA libraries, at about
1.6 GB of resident memory. The rerank stage runs only when a caller asks for it, or by policy on
an accelerator that the serving worker never has, so a preloaded reranker usually holds that
memory for nothing.

## What Changes

- Model preload leaves the reranker to its first use off macOS. The new setting
  `EVERMATTER_PRELOAD_RERANKER` puts it back in the preload set. macOS keeps today's preload,
  because auto-rerank there runs on the Metal GPU.
- `mode.resolved()`, and through it `status.policy`, reports `preload_reranker`.
- While preload is on, a reranker loaded at first use stays resident, as preloaded models do.
- The eager-boot escape hatch preloads the reranker only when that policy asks.

## Impact

- Affected spec: `instant-start` (the eager-boot requirement, and a new reranker preload
  requirement).
- Affected code: `mode.py`, `warmup.py`.
- A host with preload on pays one cold reranker load inside its first rerank request after a
  start, as a host without preload does today. Setting `EVERMATTER_PRELOAD_RERANKER=1` and
  restarting restores the previous behaviour.
