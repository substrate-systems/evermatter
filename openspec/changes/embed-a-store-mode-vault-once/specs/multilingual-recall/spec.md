## ADDED Requirements

### Requirement: Each page of a store-mode vault has one builder of its vectors

In store mode the re-embed job SHALL plan no initial build of a second sidecar, as an exception to the build beside the serving sidecar. The store's vector drain SHALL embed each page that the store owns into the serving sidecar. The job SHALL embed every other eligible file into that sidecar at each start, and SHALL neither encode nor remove a page that the store owns.

#### Scenario: A restored store-mode vault is embedded once

- **WHEN** a store-mode vault starts with no sidecar, or with one that the drain has already filled, and no active pointer is published
- **THEN** each page is encoded once into the serving sidecar, and no second sidecar appears

#### Scenario: A file outside the store gets its vectors

- **WHEN** a restored store-mode vault holds an eligible file that the store does not own, such as a collection's manifest
- **THEN** the job embeds that file, and the rows that the drain wrote stay as they are

### Requirement: Recall marks a store-mode vault that its vectors cover only in part

In store mode a response of the vector lane SHALL add `embeddings` to `warming.components` until the drain has compared every stored page once and the job has embedded the files outside the store. It SHALL do so again while the drain owes more pages than one retry turn takes. This also applies after a cutover from another model. No request SHALL walk the vault for the mark. An unreadable store or mode SHALL count as not covered.

#### Scenario: Recall says that a store-mode vault is partly covered

- **WHEN** the drain has embedded some pages of a restored store-mode vault and has not compared them all
- **THEN** a vector or hybrid recall answers with the embedded pages and lists `embeddings` in `warming.components`, and stops doing so when both builders are done

#### Scenario: Many pages fail to embed

- **WHEN** the drain's first pass ends and more pages are owed than one retry turn takes
- **THEN** recall keeps the mark until the retries bring the number down
