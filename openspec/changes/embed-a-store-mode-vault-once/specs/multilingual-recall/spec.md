## ADDED Requirements

### Requirement: The store's drain alone builds the first vectors of a store-mode vault

In store mode the re-embed job SHALL plan no initial build, as an exception to the build beside the serving sidecar. The store's vector drain SHALL be the only builder of a serving sidecar that is empty or already in the recall encoder's space. A migration from another model's space SHALL stay the job's work.

#### Scenario: A restored store-mode vault is embedded once

- **WHEN** a store-mode vault starts with no sidecar, or with one that the drain has already filled, and no active pointer is published
- **THEN** the job plans no build, the drain encodes each page once into the serving sidecar, and no second sidecar appears

### Requirement: Recall marks a store-mode vault until every page is compared once

A response of the vector lane SHALL add `embeddings` to `warming.components` until the drain has compared every stored page with the serving sidecar once. This applies to pages and semantic units, after a restore, an import or a change of mode. The drain's cursor SHALL supply that fact, never a walk of the vault. An unreadable store or mode SHALL count as not compared.

#### Scenario: Recall says that a store-mode vault is partly covered

- **WHEN** the drain has embedded some pages of a restored store-mode vault and has not compared them all
- **THEN** a vector or hybrid recall answers with the embedded pages and lists `embeddings` in `warming.components`, and stops doing so when the drain's first pass ends
