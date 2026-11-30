## MODIFIED Requirements

### Requirement: Derived Epistemic Graph Sidecar
The system SHALL maintain rebuildable SQLite graph rows derived from page bytes, frontmatter, wikilinks, source/evidence references, supersession fields, semantic blocks, and existing media metadata. In file mode, the rows SHALL live in a graph sidecar and Markdown files SHALL remain the canonical source of truth. In store mode, the rows SHALL live in the vault's canonical store and SHALL be derived on the store thread from a derivation intent that commits in the same transaction as the page bytes they derive from (`canonical-vault-store`). In both modes the rows SHALL store typed nodes, typed edges, provenance, schema version, and source freshness metadata, and MUST NOT require a graph database service.

#### Scenario: Graph builds from governed Markdown
- **WHEN** the graph index runs over a governed KB containing notes with `sources`, `supersedes`, wikilinks, and semantic sections
- **THEN** the graph rows contain nodes for files and semantic blocks
- **AND** they contain typed edges such as `derived_from`, `supersedes`, `links_to`, and `evidenced_by` where those relations are present in the source pages

#### Scenario: Sidecar can be rebuilt from files
- **WHEN** a file-mode graph sidecar is deleted and the graph index is rebuilt from the same unchanged Markdown files
- **THEN** graph context over the same seed returns equivalent nodes, edges, and provenance
- **AND** no Markdown file needs to be modified to recover the graph

#### Scenario: Store-mode graph rows follow their page's derivation intent
- **WHEN** a store-mode governed write changes a page's links
- **THEN** the page bytes and the page's derivation intent commit in one transaction
- **AND** graph context that starts after the write returns shows the new edges without a watcher event or repair, or answers with the derived-behind notice

#### Scenario: Store-mode graph rows can be re-derived from the store
- **WHEN** an operator rebuilds the graph rows of a store-mode vault
- **THEN** the rebuild derives them from the store's page bytes
- **AND** the result equals the rows the writes committed, apart from write-time and write-order columns

#### Scenario: Restricted store reads retain scalar admission parity
- **WHEN** a restricted caller reads a stored graph after a commit, on process start or during an owner pass
- **THEN** batch admission equals scalar admission for selectors, exclusions, purposes, grants, connector ceilings and tombstones, except for the differences and exceptions of the requirement "A restricted read equals the vault without the pages withheld from the reader" in the governance-kernel delta of this change
- **AND** container, bridge, RAW and unnameable-caller cases, and pages whose facts are not simple, retain the scalar chain
- **AND** a page with a pending derivation, a page in pending lineage, and an inheriting page whose row fails its proof are absent
- **AND** an ordinary page uses versioned selector facts, or a stored scope set that passes its currency proof, bound to the same snapshot's canonical page hash
- **AND** a part, frame or inheriting page whose stored scope set fails its proof is withheld until the store derives its row again, and is never evaluated from its own subject alone
- **AND** a withheld homonym changes link resolution exactly as the corpus-wide scalar algorithm does, whether the reader re-resolves the link or resolves it for the view from stored link candidates
- **AND** file-mode answers remain unchanged
