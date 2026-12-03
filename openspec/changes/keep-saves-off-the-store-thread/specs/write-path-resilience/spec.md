## ADDED Requirements

### Requirement: Every Commit Records The Paths It Changed

In a store-mode vault, `write.commit` SHALL advance the commit counter and record every path it changes, refreshed and relationship-affected paths included, under that counter value, in its own transaction. Derivation and rederivation MUST NOT advance the counter. The record keeps a bounded number of recent commits, and a commit over the page-delta limit is recorded as too large to name.

#### Scenario: A relationship-only commit records its pages

- **WHEN** a commit changes only relationships
- **THEN** the counter advances and the record names the pages whose relationships changed

#### Scenario: A commit over the limit

- **WHEN** one commit changes more pages than the page-delta limit
- **THEN** the record marks it too large to name, and an advance across it is left to the builder

#### Scenario: Derivation leaves the counter alone

- **WHEN** a derivation batch runs
- **THEN** the counter and the record are unchanged

### Requirement: A Store-Mode Validity Stamp Keys On A Canonical Commit Counter

In a store-mode vault, a save's validity stamp SHALL key on the commit counter of the requirement "Every Commit Records The Paths It Changed", with the registry revisions and the configuration entries, including the access-policy fingerprint. It MUST NOT key on the store revision, which derivation also moves, nor on the audit sequence, because a relationship-only commit writes no audit row.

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

In a store-mode vault, a save SHALL advance a resident corpus context by applying the existing page delta for the paths that commits recorded since the context's point, a commit counter value. It SHALL read that point, pin its revision at or after it, then advance forward only. The cost MUST follow the pages changed. A delta over the page-delta limit, or a changed registry or policy input, is left to the background builder.

#### Scenario: A save follows a few commits

- **WHEN** a few pages changed since the resident context's point
- **THEN** the save advances the context for those pages only
- **AND** it does not reconcile every page row

#### Scenario: A refresh commit names the pages it refreshed

- **WHEN** a commit refreshes pages and changes no page bytes
- **THEN** its recorded paths name the refreshed pages and the context advances for them

#### Scenario: Derivation moved the revision and no commit landed

- **WHEN** only derivation advanced the store revision since the context's point
- **THEN** the context is current and the save reads it without a reconcile

#### Scenario: A non-owned Markdown file changes on disk

- **WHEN** a Markdown file that the store does not own changes on disk
- **THEN** the disk proof finds it and the context patches that file by the page delta, without a rebuild

#### Scenario: A bulk change exceeds the limit

- **WHEN** more pages changed than the page-delta limit allows
- **THEN** the save does not reconcile the context itself
- **AND** the background builder brings it current

### Requirement: No Corpus Build Or Reconcile Runs On The Store Thread

A corpus build or reconcile SHALL run only on the background builder, which reads in bounded snapshots and then advances by the commit path record. Work on the store thread that needs a context that is not current SHALL be refused at once with retryable `MUTATION_WARMING` and `committed: false`, and SHALL wake the builder. A save on its worker SHALL join the builder's build for at most its answer budget and MUST NOT own the build. Applying a page delta within the limit is not a build.

#### Scenario: Store-thread work meets a context that is not current

- **WHEN** work on the store thread needs a corpus context that is cold or behind by more than the limit
- **THEN** it is refused with `MUTATION_WARMING` and `committed: false`
- **AND** no build or reconcile starts on the store thread, and the builder wakes

#### Scenario: A keyed save on its worker meets a cold context

- **WHEN** a keyed save on its worker needs a cold context and the builder is building it
- **THEN** the save joins that build for at most its answer budget, then answers `MUTATION_WARMING` and keeps its input
- **AND** the store thread keeps serving other requests

#### Scenario: An unkeyed save meets a cold context

- **WHEN** an unkeyed save needs a corpus context that is cold
- **THEN** it answers `MUTATION_WARMING` at once

#### Scenario: The builder does not pin the write log

- **WHEN** the builder reads a large vault
- **THEN** it reads in bounded snapshots, then re-reads the pages that the commit path record names after its first read
- **AND** no one snapshot stays open for the whole build
