## ADDED Requirements

### Requirement: A Store-Mode Validity Stamp Covers Only Canonical Inputs

In a store-mode vault, a preflight's validity stamp SHALL key on the store's last audit sequence, which only grows, with the registry revisions and the configuration entries, including the access-policy fingerprint. It MUST NOT key on the derivation revision, which every derivation batch moves. A verdict input that is derived state SHALL carry its own revision in the stamp.

#### Scenario: Derivation between preflight and commit leaves the stamp current

- **WHEN** a derivation batch runs after a preflight and no page, registry or configuration input changed
- **THEN** the stamp is still current at the commit
- **AND** the save does not return to its worker

#### Scenario: A canonical write moves the stamp

- **WHEN** another save commits a page after the preflight
- **THEN** the stamp is stale at the commit
- **AND** the save returns to its worker for revalidation

#### Scenario: A derived input that a verdict reads is covered

- **WHEN** the verdict reads stored relationship facts or media bindings
- **THEN** that state's own revision is part of the stamp
- **AND** a change to it makes the stamp stale

### Requirement: A Corpus Context Advances In Proportion To What Changed

In a store-mode vault, a preflight SHALL advance a resident corpus context by reading from the audit log the pages changed since the context's audit sequence and applying the existing page delta. The cost MUST follow the pages changed, not the pages in the vault. A delta over the page-delta limit, or a changed registry or policy input, MAY fall back to a reconcile or a rebuild.

#### Scenario: A save follows a few commits

- **WHEN** a few pages changed since the resident context's audit sequence
- **THEN** the preflight advances the context for those pages only
- **AND** it does not reconcile every page row

#### Scenario: A bulk change exceeds the limit

- **WHEN** more pages changed than the page-delta limit allows
- **THEN** the preflight falls back to the established reconcile or rebuild on the request worker

### Requirement: No Preflight Builds A Corpus Context On The Store Thread

A cold corpus build SHALL run on a reader, started by the background warm or by the first save that needs it. A keyed save that needs a cold context SHALL join the build for at most its answer budget, then answer `MUTATION_WARMING` with `committed: false` and keep its input. An unkeyed save answers at once. The store thread MUST NOT run or wait for the build.

#### Scenario: A cold context does not stall other requests

- **WHEN** a corpus build runs longer than a save's answer budget
- **THEN** a keyed save that needs it answers `MUTATION_WARMING` within that budget and its input is kept
- **AND** the store thread keeps serving other requests

#### Scenario: Code on the store thread asks for a cold context

- **WHEN** work on the store thread asks for a corpus context that is not resident
- **THEN** it is refused with `MUTATION_WARMING` and no build starts

#### Scenario: An unkeyed save meets a cold context

- **WHEN** an unkeyed save needs a corpus context that is cold
- **THEN** it answers `MUTATION_WARMING` at once
