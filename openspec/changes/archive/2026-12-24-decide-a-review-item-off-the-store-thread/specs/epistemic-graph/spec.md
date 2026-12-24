# epistemic-graph delta

## MODIFIED Requirements

### Requirement: Relation review decisions revalidate one hinted source

Each relation queue group and item SHALL carry its source path and source content hash, and a decision on a newly returned item MUST echo that path. A hinted decision SHALL rederive and validate candidates only for that source page, the graph snapshot, the review fingerprint, and the content hash where required. A hintless request SHALL search only the bounded queue prefix; if no exact ref is found there, it SHALL refuse as `epistemic-inbox` says and SHALL NOT widen work or scan Markdown.

#### Scenario: Hinted acceptance stays page-local
- **WHEN** an agent accepts a current queue item with its ref, fingerprint, source path, page hash, and audit reason
- **THEN** the server rereads at most that source page before the governed edit
- **AND** it refuses drift without examining unrelated Markdown pages

#### Scenario: Legacy ref-only triage is bounded
- **WHEN** an existing client triages a relation ref without a source-path hint
- **THEN** the server resolves it only if it occurs in the bounded current queue prefix, and otherwise refuses as `epistemic-inbox` says
- **AND** it performs no activation census, full-vault candidate generation, Markdown walk, or embedding work

#### Scenario: Hintless ref outside the bounded prefix requires refresh
- **WHEN** a pre-upgrade ref identifies a deterministic candidate outside the current bounded prefix or a retired embedding-proximity candidate and no source hint can resolve it safely
- **THEN** the server refuses as `epistemic-inbox` says and preserves any recorded review state
- **AND** it does not scan the corpus, widen the queue, or recompute embeddings to recover the proposal
