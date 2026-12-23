## ADDED Requirements

### Requirement: A Store-Mode Corpus Context Keys On The Audit Log

In a store-mode vault, a resident corpus context SHALL stand at an audit point, the last store audit row that its snapshot read, and at the store's lineage. It SHALL learn the pages changed after that point from the rows after it, read by the key and bounded. A row without a path, more rows than the bound, or a point past the log's end MUST send the context to the builder. Derivation MUST NOT move the point.

#### Scenario: Derivation leaves the point alone

- **WHEN** a derivation batch runs and no commit lands
- **THEN** the audit point is unchanged and the resident context stays current

#### Scenario: A rollback and a new migration force a rebuild

- **WHEN** the vault rolls back to files and migrates again while a process holds a context
- **THEN** the migration's row without a path makes the log unable to name the pages
- **AND** the process never serves a page from before the rollback

#### Scenario: A commit by another writer of the store

- **WHEN** another lease holder or an older release commits a page
- **THEN** its audit row moves the point, and the next reader gets the committed page

### Requirement: A Store-Mode Validity Stamp Keys On A Commit Key That Derivation Does Not Move

In a split save of a store-mode vault, the validity stamp SHALL key on a value that every commit that changes a contract input moves and derivation does not, with the registry revisions and the configuration entries, including the access-policy fingerprint. It MUST NOT key on the store revision alone, which derivation also moves, nor on the audit point alone, because a relationship-only commit writes no audit row.

#### Scenario: Derivation between preflight and commit leaves the stamp current

- **WHEN** a derivation batch runs after a preflight and no commit, registry or configuration input changed
- **THEN** the stamp is still current at the commit
- **AND** the save does not return to its worker

#### Scenario: A page commit moves the stamp

- **WHEN** another save commits a page after the preflight
- **THEN** the stamp is stale at the commit
- **AND** the save returns to its worker for revalidation

#### Scenario: A relationship-only commit moves the stamp

- **WHEN** a commit that changes only relationships lands after the preflight
- **THEN** the stamp is stale at the commit although the audit log gained no row

### Requirement: A Corpus Context Advances In Proportion To What Changed

In a store-mode vault, a save SHALL advance a resident corpus context by applying the existing page delta for the Markdown pages that the audit log names since the context's point. It SHALL read that point, pin its revision at or after it, then advance forward only. On the store thread the cost MUST follow the pages changed: an advance there takes at most a fixed limit of them and never derives the whole corpus.

#### Scenario: A save follows a few commits

- **WHEN** a few pages changed since the resident context's point
- **THEN** the save advances the context for those pages only
- **AND** it does not reconcile every page row

#### Scenario: Attachments do not count toward the limit

- **WHEN** one commit records more attachments than the fixed limit and no page
- **AND** at most 1024 audit rows follow the context's point
- **THEN** the context advances without a rebuild

#### Scenario: Derivation moved the revision and no commit landed

- **WHEN** only derivation advanced the store revision since the context's point
- **THEN** the context is current and the save reads it without a reconcile

#### Scenario: A non-owned Markdown file changes on disk

- **WHEN** a Markdown file that the store does not own changes on disk
- **THEN** the disk proof finds it and the context patches that file by the page delta, without a rebuild

### Requirement: A Wide Change Is Derived Off The Store Thread Before A Rebuild

A change over the fixed limit SHALL be derived off the store thread before a rebuild: by the request of a save refused for it, inside that save's wait, by another reader, or by the builder. Such an advance takes at most half of the corpus, reads only the changed pages and MAY derive all of it from states in memory. A wider change, or a changed registry, policy or lineage input, needs the builder's rebuild. Until then a save is refused as retryable, or queued where the write intake accepts it.

#### Scenario: A save follows a wide change

- **WHEN** more pages changed than the fixed limit and at most half of the corpus
- **AND** the store thread refuses a save that can wait and run again
- **THEN** the save's request advances the context and runs the save again
- **AND** the save lands without a rebuild

#### Scenario: The wait ends during the derivation

- **WHEN** a save's wait ends while its request derives a wide change
- **THEN** the save is refused with `MUTATION_WARMING` and `committed: false`, or queued where the write intake accepts it, and nothing is committed
- **AND** the background builder that the refusal woke still derives the change

#### Scenario: A wide change commits while the background builder runs

- **WHEN** a change over the fixed limit commits after the builder's running pass has read the pages
- **THEN** the builder looks again after that pass and brings the context to the change, without a save or a read

#### Scenario: More than half of the corpus changed

- **WHEN** more pages changed than half of the corpus
- **THEN** no advance takes the change, and the background builder rebuilds the context
- **AND** a save before that ends is refused with `MUTATION_WARMING` and the reason, or queued where the write intake accepts it

### Requirement: No Corpus Build Or Reconcile Runs On The Store Thread

While the corpus cache is on, a corpus build or reconcile SHALL run only on the background builder, which reads in bounded snapshots and re-reads changed pages in bounded rounds. Store-thread work that needs a context that is not current SHALL be refused at once with retryable `MUTATION_WARMING`, `committed: false` and the reason, and SHALL wake the builder. A save on its worker SHALL join the builder's build for at most its answer budget and MUST NOT own it. An advance is not a build.

#### Scenario: The corpus cache is turned off

- **WHEN** the corpus cache is turned off and a save needs a corpus context on the store thread
- **THEN** the store thread builds the context and the save is not refused with `MUTATION_WARMING`

#### Scenario: Store-thread work meets a context that is not current

- **WHEN** work on the store thread needs a corpus context that is cold or behind by more than the fixed limit
- **THEN** it is refused with `MUTATION_WARMING` and `committed: false`
- **AND** the refusal says that memory is starting up when no context is resident, and otherwise that it re-reads the notes after a change
- **AND** no build or reconcile starts on the store thread, and the builder wakes

#### Scenario: A non-owned file changes during a build

- **WHEN** a Markdown file that the store does not own changes or goes after the builder walked the files
- **THEN** the builder still publishes
- **AND** the next reader's disk proof finds the file and patches it by the page delta

#### Scenario: A keyed save on its worker meets a cold context

- **WHEN** a keyed save on its worker needs a cold context and the builder is building it
- **THEN** the save joins that build for at most its answer budget, then answers `MUTATION_WARMING` and keeps its input
- **AND** the store thread keeps serving other requests

#### Scenario: An unkeyed save meets a cold context

- **WHEN** an unkeyed save needs a corpus context that is cold
- **THEN** it answers `MUTATION_WARMING` at once

#### Scenario: The builder does not pin the write log

- **WHEN** the builder reads a large vault
- **THEN** it reads in bounded snapshots, then re-reads the pages that the audit log names after its first read, in rounds until one round's delta is within the fixed limit
- **AND** no one snapshot stays open for the whole build
