## MODIFIED Requirements

### Requirement: Caller Can Bound Reranker Candidate Count

The system SHALL expose optional `rerank_max_candidates` on product recall and canonical find paths. When reranking runs, the scorer SHALL receive at most `min(3 * limit, rerank_max_candidates)` candidates. A picture search that takes turns MAY add half of `limit`, rounded up, to `3 * limit`, within the same cap. An explicit cap MUST be at least `limit` and no greater than the existing hard candidate ceiling; omission SHALL preserve current behavior.

#### Scenario: Caller selects a small rerank batch
- **WHEN** `limit=5`, reranking is enabled, and `rerank_max_candidates=5`
- **THEN** exactly the leading five available fused candidates are passed to the reranker
- **AND** optional-lane failure still returns deterministic fused results

#### Scenario: Caller supplies an invalid cap
- **WHEN** the cap is smaller than the requested result limit or exceeds the hard ceiling
- **THEN** the request fails locally with a validation error before model invocation

#### Scenario: A picture search takes turns
- **WHEN** `limit=4`, reranking runs without a cap, and every picture that holds the query's words stands behind the first 12 places
- **THEN** the reranker scores those 12 pictures and the first two that hold the words
