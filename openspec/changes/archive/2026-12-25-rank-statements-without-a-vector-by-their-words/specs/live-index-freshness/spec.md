## MODIFIED Requirements

### Requirement: Query-Time Generation Validation Prevents Mixed Stale Reads
Before returning or traversing a semantic-unit candidate, recall/context SHALL compare its parent source hash/generation with the current on-disk parent and SHALL reject a missing parent, hash mismatch, schema mismatch, or mixed generations across joined lexical/vector/graph records, except the vector that an unchanged statement keeps. Independent sidecar transactions MAY temporarily omit fresh candidates, but MUST NOT expose stale identity/content/category/relation state as current.

#### Scenario: Partial sidecar update cannot mix generations
- **WHEN** Markdown and lexical rows are current but vector or graph rows still carry the prior parent generation
- **THEN** recall may return current lexical results with degradation but does not join or surface the stale vector/graph state
- **AND** in a search with an exact filter, the older vector of an unchanged statement still ranks that statement

#### Scenario: Committed file invalidates all old rows immediately
- **WHEN** Markdown commits before any derived sidecar transaction completes
- **THEN** old rows fail the current on-disk source-hash check and are not returned as current

#### Scenario: Missed delete cannot leak a unit
- **WHEN** a parent is absent on disk but a sidecar still contains its prior records
- **THEN** query-time validation rejects those records and reconcile records/removes the orphaned generation

## ADDED Requirements

### Requirement: Rejected Unit Records Mark Their Drift
A bounded current-parent hash cache MAY be used only when invalidated by filesystem identity/stat changes. Rejected records SHALL mark deterministic index drift/degradation for reconcile. In a search with an exact filter that still ranks by vectors, the marker `statements_without_vector` SHALL take the place of the degradation for rejected vectors.

#### Scenario: A search without an exact filter meets an older vector
- **WHEN** a statement search without an exact filter finds a vector from an older image of a page
- **THEN** the vector lane is reported as failed, and the word matches answer
