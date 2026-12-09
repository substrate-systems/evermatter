## ADDED Requirements

### Requirement: A cell coordinates its writers on its own volume

Every cell process that writes the vault store SHALL run an embedded writer-lease coordinator over a database on the cell's volume. Two processes on one volume SHALL NOT both hold the writer lease: the second SHALL be refused with `WRITER_LEASE_REQUIRED`. A new process SHALL wait for its predecessor's lease to expire and SHALL NOT force a release. Read-only Jobs SHALL start no coordinator, and a child process that does not write the store SHALL NOT inherit the coordinator settings.

#### Scenario: A second writer on the same volume is refused

- **WHEN** a cell's serving process holds the writer lease and an import Job on the same volume asks for it
- **THEN** the Job is refused with `WRITER_LEASE_REQUIRED`
- **AND** the serving process keeps its lease and its writes

#### Scenario: A restarted process waits out its predecessor

- **WHEN** a cell's serving process restarts while its predecessor's lease has not yet expired
- **THEN** the new process waits until the lease expires before it writes
- **AND** it does not force the predecessor's lease free

#### Scenario: A backup Job reads without a coordinator

- **WHEN** the backup Job reads a store-mode cell's volume
- **THEN** it opens the store read-only and starts no coordinator

### Requirement: A cell changes store mode only inside an admitted upgrade hold

A cell SHALL migrate its vault to store mode, or roll it back to file mode, only in cell-init and only on a key that cellctl renders inside an admitted upgrade hold. cellctl SHALL render the key only after a recorded, tagged, off-node restore point exists for that hold, and SHALL keep that restore point for 14 days. The key SHALL reach cell-init's container alone. Every hold exit SHALL drop the key. A free-space shortfall SHALL keep the cell in file mode with a named outcome code.

#### Scenario: A listed cell migrates inside its hold

- **WHEN** an upgrade hold admits a cell listed for migration and records its restore point
- **THEN** cell-init receives the migrate key, migrates the vault and records the outcome

#### Scenario: A hold without a restore point renders no key

- **WHEN** the hold's backup falls back without a recorded restore point
- **THEN** cellctl renders no key and cell-init leaves the vault in its current mode

#### Scenario: Low space keeps file mode

- **WHEN** the volume cannot hold the migration's staged databases and projection
- **THEN** the cell keeps file mode and records a space-shortfall outcome code

### Requirement: A restore never repeats a store migration

cell-init SHALL record each key's restore-point id before it acts, in a record outside the backup roots, and SHALL never act twice on one id. A restore of the vault and host roots SHALL therefore leave every consumed id in place. A start with no key SHALL keep the last outcome. A kill during an action SHALL leave the next start serving in one mode with a named outcome code, without acting again on that id. An unreadable record SHALL read as unknown and SHALL act on no key.

#### Scenario: A restored volume meets the same key

- **WHEN** a cell migrated under a key, its vault and host roots are restored from the restore point, and cell-init starts again with the same key
- **THEN** cell-init does not migrate again and the vault stays in file mode

#### Scenario: A kill during migration

- **WHEN** cell-init is killed during a migration and the cell starts again
- **THEN** the cell serves in one mode, readiness names the interrupted attempt, and nothing migrates a second time under that id

### Requirement: Readiness reports the vault mode and the last store outcome

On a Cloud cell, the readiness answer SHALL carry a `vault_store` block. Its `mode` SHALL be read from the store itself and SHALL be `file`, `store` or `unknown`. Its `last_outcome` SHALL be cell-init's last recorded outcome code, null before any attempt, or `unknown` when the record cannot be read. cellctl SHALL read only these closed protocol values and SHALL treat any other value as unknown.

#### Scenario: A migrated cell answers readiness

- **WHEN** cellctl reads the readiness answer of a cell that migrated
- **THEN** it reads mode `store` and the migration's outcome code

#### Scenario: A cell that never attempted a migration answers readiness

- **WHEN** cellctl reads the readiness answer of a file-mode cell whose record holds no attempt
- **THEN** it reads mode `file` and no outcome, not an unknown one

### Requirement: A cell backup carries the store and its coordinator

A cell backup SHALL carry the vault store database and the cell's coordinator database in the same snapshot. A cell's own restore SHALL bring both back, and the cell SHALL only open the restored coordinator database. A generation-2 or later marker on a fresh coordinator SHALL refuse with `COLLECTION_STORE_MARKER_CONFLICT`. No code SHALL rewrite a marker or seed a fence from one.

#### Scenario: A store-mode cell restores from its own backup

- **WHEN** a store-mode cell is restored from its own backup
- **THEN** it serves the last acknowledged page and row, its fence generation equals the marker generation, and it commits a write

#### Scenario: A later-generation marker meets a fresh coordinator

- **WHEN** a restored vault holds a generation-2 marker and its coordinator database is absent
- **THEN** the cell refuses with `COLLECTION_STORE_MARKER_CONFLICT` and changes no byte

#### Scenario: A generation-1 marker meets a fresh coordinator

- **WHEN** a restored vault holds a generation-1 marker and its coordinator database is absent
- **THEN** an operator-credentialed process may take the first fence cut and the cell serves
