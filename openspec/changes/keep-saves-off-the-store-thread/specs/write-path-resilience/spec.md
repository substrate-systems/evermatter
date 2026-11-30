## ADDED Requirements

### Requirement: A Store-Mode Validity Stamp Keys On A Canonical Commit Counter

In a store-mode vault, a save's validity stamp SHALL key on a commit counter that `write.commit` advances in its own transaction on every commit and that derivation and rederivation never advance, with the registry revisions and the configuration entries, including the access-policy fingerprint. It MUST NOT key on the store revision, which derivation also moves, nor on the audit sequence, because a relationship-only commit writes no audit row.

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

In a store-mode vault, a save SHALL advance a resident corpus context by applying the existing page delta for the pages that the audit log names since the context's point, a pair of commit counter and audit sequence. It SHALL read that point, pin its revision at or after it, then advance forward only. The cost MUST follow the pages changed. A delta over the page-delta limit, or a changed registry or policy input, is left to the background builder.

#### Scenario: A save follows a few commits

- **WHEN** a few pages changed since the resident context's point
- **THEN** the save advances the context for those pages only
- **AND** it does not reconcile every page row

#### Scenario: Derivation moved the revision and no page changed

- **WHEN** only derivation advanced the store revision since the context's point
- **THEN** the context is current and the save reads it without a reconcile

#### Scenario: A bulk change exceeds the limit

- **WHEN** more pages changed than the page-delta limit allows
- **THEN** the save does not reconcile the context itself
- **AND** the background builder brings it current

### Requirement: No Corpus Build Or Reconcile Runs On The Store Thread

A corpus build or reconcile SHALL run only on the background builder, which reads in bounded snapshots and then advances by the audit delta. Work on the store thread that needs a context that is not current SHALL be refused at once with retryable `MUTATION_WARMING` and `committed: false`, and SHALL wake the builder. A save on its worker SHALL join the builder's build for at most its answer budget and MUST NOT own the build. Applying a page delta within the limit is not a build.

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
- **THEN** it reads in bounded snapshots, then re-reads the pages that the audit log names after its first read
- **AND** no one snapshot stays open for the whole build
