## ADDED Requirements

### Requirement: Vector Search Has One Form

The system SHALL serve vector search over the embedding and CLIP sidecars by an exact
scan: of the process-resident matrix, or of the stored rows block by block where chunk
scoring is in disk mode. It SHALL NOT load a SQLite extension for vector search and SHALL
NOT keep a second copy of the vectors for it.

#### Scenario: Search needs no extension

- **WHEN** vector search runs on a Python whose `sqlite3` cannot load extensions
- **THEN** it returns the scan's ranked results

### Requirement: Leftovers Of The Removed Vector Search Are Harmless

`EVERMATTER_VEC_BACKEND` and `EVERMATTER_VEC_QUANT` are not settings: a process that has
either one SHALL start and search as if it had neither. A sidecar that still holds the
`vec0` tables of an earlier release SHALL open, take writes and be searched without the
extension, and nothing SHALL read or write those tables.

#### Scenario: A leftover setting changes nothing

- **WHEN** a process runs with `EVERMATTER_VEC_BACKEND=sqlite-vec` or
  `EVERMATTER_VEC_QUANT=binary`
- **THEN** it reports no error for the setting
- **AND** vector search returns what it returns without it

#### Scenario: A sidecar with the old tables keeps working

- **WHEN** a sidecar holds `vec0` tables and no `vec0` module is loaded
- **THEN** a write commits and a search returns the written rows
- **AND** a purge and a rebuild succeed

### Requirement: Embedding Matrix Is Loaded Once Per Process

The system SHALL load the embedding (and CLIP) vector matrix from its sidecar at most once
per unchanged sidecar state and reuse it across `find` calls, via a process-shared
per-vault index instance. A new call site MUST NOT construct an index whose in-memory
matrix starts empty and forces a full reload. Startup warm-up MUST prime the shared matrix
that `find` will use.

#### Scenario: Repeated finds reuse a single matrix load

- **WHEN** two or more `find` requests run against a vault whose embedding sidecar has not
  changed between them
- **THEN** the vector matrix is loaded from the sidecar at most once for that unchanged
  state
- **AND** the later requests reuse the loaded matrix rather than re-reading and
  re-stacking every row

#### Scenario: Warm-up primes the matrix find actually uses

- **WHEN** startup warm-up loads the embedding matrix and a subsequent `find` runs with the
  sidecar unchanged
- **THEN** that `find` reuses the warmed matrix without a fresh full load

## MODIFIED Requirements

### Requirement: Retrieval Architecture Changes Are Deferred Until Measured

The system SHALL NOT adopt a retrieval-architecture change (a new vector index backend,
LSH, ANN, or a new vector database) without per-lane timing measurement identifying the
lane and cost the change addresses. A new retrieval architecture
(including an ANN index) SHALL be considered only with that evidence: a measured lane cost
it addresses, plus the golden floors as its recall gate.

#### Scenario: Backend adoption is evidence-gated

- **WHEN** a change adopts a new vector backend
- **THEN** the latency-vs-scale harness records the cost curve before the swap and after it
- **AND** the golden retrieval floors hold in every shipped configuration

#### Scenario: Further rewrites remain deferred until measured

- **WHEN** a future ANN index or retrieval rewrite is proposed
- **THEN** it is adopted only with per-lane measurement identifying the cost it addresses
- **AND** the golden retrieval floors gate its recall

#### Scenario: Change adds measurement before retrieval rewrite

- **WHEN** this change is implemented
- **THEN** the existing BM25, vector, keyword, CLIP, graph, temporal, fusion, rerank, and auto-widen
  paths remain the retrieval architecture
- **AND** the new behavior is limited to timing visibility, result serialization, cache reuse, and
  freshness-safe invalidation

## REMOVED Requirements

### Requirement: Process-Lifetime Embedding Matrix Cache

**Reason**: It described warm-up and matrix loading for two search backends, and one is removed.

**Migration**: `Embedding Matrix Is Loaded Once Per Process` states what stays.

### Requirement: SQL-Native Vector Search Backend

**Reason**: The opt-in `vec0` search is removed. The in-memory scan, which was the default, is the only form.

**Migration**: None needed. Remove `EVERMATTER_VEC_BACKEND` if it is set; it is not read.

### Requirement: Opt-In Quantized Vector Mode

**Reason**: The binary-quantized search was part of the removed `vec0` search.

**Migration**: None needed. Remove `EVERMATTER_VEC_QUANT` if it is set; it is not read.
