## MODIFIED Requirements

### Requirement: Derived activation index
The product SHALL maintain an activation index as a disposable derived sidecar under
the machine-local state root, built only from governed structure: entity pages (title,
`aliases`, entity type, attributes), hub pages outside the immutable raw-material
folders (`Sources/`, `Evidence/`), `Products/` and `Systems/` pages,
active Planning items (title, kind, tags, execution pointer), Records collection
manifests (title, item schema field names, `claims`), and project keys. Each anchor
row SHALL carry a canonical ref, an anchor kind, a lifecycle, a structural signature
extracted without any generative model, alias/lexical terms, an optional signature
embedding produced by the configured embedding backend, typed link summaries and the
index generation. The index SHALL be rebuildable from the vault alone, SHALL be updated
incrementally on the recall freshness checkpoint with a write-generation token, SHALL
never be read by ordinary recall lanes, and SHALL never be treated as canonical truth.

#### Scenario: Rebuild equals incremental
- **WHEN** an index built incrementally across a sequence of vault writes is compared
  with an index rebuilt from scratch at the final vault state
- **THEN** the two contain the same anchor rows, aliases, categories and links, and the
  same signature text

#### Scenario: Missing index is built or reported, never faked
- **WHEN** `activate_context` is called and no index exists for the vault
- **THEN** the unmanaged runtime builds it inline within the request budget, while a
  managed runtime schedules a single-flight background build, waits for it within the
  request's warm-up allowance unless too many reads already wait and, when it has not
  landed, returns a packet with `abstained: true` and
  `abstention.reason = "index_warming"` for that request only

#### Scenario: Structured items stay out of recall
- **WHEN** a Planning item or Records item exists in the vault
- **THEN** it may appear as an activation anchor, but the activation index does not
  make it a candidate of `ask_memory`

## ADDED Requirements

### Requirement: Links Still Loading Are Not A Failed Read

While the graph of links cannot answer because its own start-up proof is pending, a recall SHALL report the missing reason `links_loading`, and say that links between notes are still loading without calling the search incomplete. Its `positions` block SHALL report `partial` with the same reason, because a page that only a link names was not read. Every other failed link lookup SHALL stay a failed read, whatever else the process still loads.

#### Scenario: First recall before the graph is proven

- **WHEN** a recall reaches a lead while the start-up proof of the graph is pending
- **THEN** the reply serves what it found and says that links between notes are still loading
- **AND** it does not say that part of memory could not be read
- **AND** its `positions` block reports `partial` with the reason `links_loading`, never `empty`

#### Scenario: A graph that fails while optional models load

- **WHEN** the lookup of a lead's links fails, the graph's start-up proof is not pending and an optional model still loads
- **THEN** the recall reports the missing reason `lane_failed` and says that part of memory could not be read
