## ADDED Requirements

### Requirement: A running import waits while the vault is read-only

The remaining rows of a running import are new vault content, not admitted work. While the vault serves read-only, a running import SHALL commit no batch and SHALL keep its state and its checkpoint. Its status SHALL say that it waits because the vault is read-only. It SHALL continue once a process without the mode serves the vault. The wait SHALL NOT move the import's deadline. This SHALL apply to every server, a self-hosted one included.

#### Scenario: The mode begins during an import

- **WHEN** an import runs and the service restarts in read-only mode
- **THEN** no further row is stored, and the import's status says that it waits because the vault is read-only
- **AND** `store.held.running_imports` is 1

#### Scenario: The mode ends

- **WHEN** a process without the mode serves the vault again before the import's deadline
- **THEN** the import continues from the same row and completes

## MODIFIED Requirements

### Requirement: Reads report the work that the mode holds

While the vault serves read-only, `store.held` SHALL count the work that waits for a person or the operator, by kind: `kept_saves`, `import_stages` (working or parked), `projection_intents` (under a hold) and `running_imports`. A kind SHALL be `null` while it cannot be read. Every admitted item that is not terminal, except a media job and a paused import job, SHALL count in `pending` or one kind. No result SHALL present the drain as finished while any count is above 0 or `null`.

#### Scenario: Held work keeps the drain open

- **WHEN** a read-only vault has no queued work, one kept save and one parked import stage
- **THEN** `store.pending` is 0, `store.held.kept_saves` and `store.held.import_stages` are 1, and nothing says that the drain has finished

#### Scenario: A running import keeps the drain open

- **WHEN** a read-only vault has no queued work and one import that began before the mode
- **THEN** `store.pending` is 0, `store.held.running_imports` is 1, and nothing says that the drain has finished

#### Scenario: A media job keeps no drain open

- **WHEN** a read-only vault holds one queued media job and one blocked because its engine is missing, and no other work
- **THEN** `store.pending` is 0 and each `store.held` kind is 0
