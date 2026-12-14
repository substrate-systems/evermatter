## ADDED Requirements

### Requirement: Reranker Preload Is Opt-In Off macOS

When model preload is on, warm-up SHALL NOT load the cross-encoder reranker on a host other than
macOS unless `EVERMATTER_PRELOAD_RERANKER` is set truthy. Without that load, warm-up SHALL mark the
`reranker` readiness component ready in its usual place in the order.

#### Scenario: Preload leaves the reranker to its first use

- **WHEN** a Linux or Windows service starts with model preload on and `EVERMATTER_PRELOAD_RERANKER` unset
- **THEN** warm-up loads no reranker model and imports no torch for it
- **AND** the `reranker` readiness component becomes ready after `embeddings` and before `clip`
- **AND** the resolved resource policy reports `preload_reranker: false`

#### Scenario: A worker with no visible CUDA device checks whether to rerank

- **WHEN** a Linux or Windows worker with no visible CUDA device checks whether to rerank a search automatically
- **THEN** the device probe SHALL select the CPU without importing torch
- **AND** checking GPU memory and clearing the idle cache SHALL leave torch unloaded if the worker has never used it

#### Scenario: macOS keeps the reranker preload

- **WHEN** a macOS service starts with model preload on and `EVERMATTER_PRELOAD_RERANKER` unset
- **THEN** warm-up loads the reranker before it marks the `reranker` component ready

#### Scenario: The setting restores the reranker preload

- **WHEN** the service starts with model preload on and `EVERMATTER_PRELOAD_RERANKER=1`
- **THEN** warm-up loads the reranker before it marks the `reranker` component ready

## MODIFIED Requirements

### Requirement: Eager Boot Escape Hatch

Setting `EXOMEM_EAGER_BOOT` truthy SHALL restore the previous fully-synchronous boot: `build_server()`
SHALL run the complete warm sequence (lexical caches, then embedding, reranker, and CLIP preloads)
to completion before returning, identical in ordering and soft-fail behavior to the background warm
sequence, just performed inline. The reranker preload in that sequence follows the reranker preload
policy, as the background sequence does.

#### Scenario: Eager boot blocks until warm-up completes

- **WHEN** exomem starts with `EXOMEM_EAGER_BOOT` set truthy
- **THEN** `build_server()` does not return until the lexical caches and all enabled model preloads
  have finished or soft-failed
- **AND** no readiness component ever reports `should_defer` as true during that process's lifetime,
  since the warm window has already closed by the time requests are served

#### Scenario: Eager boot preserves today's blocking behavior

- **WHEN** `EXOMEM_EAGER_BOOT` is set truthy
- **THEN** the observable boot behavior (order of log lines, soft-fail handling, total blocking
  time) matches the pre-instant-start boot sequence, except that the reranker loads only when the
  reranker preload policy asks for it
