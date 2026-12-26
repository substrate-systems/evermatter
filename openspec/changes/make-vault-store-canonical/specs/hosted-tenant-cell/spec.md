## ADDED Requirements

### Requirement: A store-mode cell coordinates its writers on its own volume

Every cell process that writes the vault store SHALL run an embedded writer-lease coordinator over a database on the cell's volume, including cell-init's migration, an import's claim release and a file-mode cell whose store still holds collections. A cell without a store SHALL run no coordinator. Two processes on one volume SHALL NOT both hold the writer lease: the second SHALL be refused with `WRITER_LEASE_REQUIRED`.

#### Scenario: A second writer on the same volume is refused

- **WHEN** a process on a store-mode cell's volume holds the writer lease and a second process on that volume asks for it
- **THEN** the second process is refused with `WRITER_LEASE_REQUIRED`
- **AND** the holder keeps its lease and its writes

#### Scenario: A move stops between the collections and the pages

- **WHEN** a move put the cell's collections in the store and then refused or was killed before the pages moved
- **THEN** the cell serves its pages from files and answers and saves Records and Planning rows from the store

#### Scenario: The collection store of a file-mode cell does not open

- **WHEN** a file-mode cell starts and its collection store, its lease database or its marker is damaged
- **THEN** the cell starts, serves its pages from files and saves them as a cell without a store does
- **AND** it logs the cause, and Records and Planning in that store stay refused

#### Scenario: A process ends while it creates a collection

- **WHEN** a serving process ends after a collection's create committed and before the vault's marker names the collection
- **THEN** the next start finishes the create, or serves the cell with the create still pending
- **AND** the cell answers every row that it answered before

#### Scenario: A rolled back cell keeps its records

- **WHEN** a cell with Records collections moved and an operator's rollback returned its pages to files
- **THEN** the cell answers every Records row, those saved in store mode included

#### Scenario: A restarted process waits out its predecessor

- **WHEN** a cell's serving process restarts while its killed predecessor's lease has not yet expired
- **THEN** the new process waits until the lease expires before it writes
- **AND** it does not force the predecessor's lease free

#### Scenario: A predecessor that still renews keeps its lease

- **WHEN** a new process waits one lease lifetime and the holder still renews its lease
- **THEN** the new process is refused with `WRITER_LEASE_REQUIRED`

#### Scenario: A backup Job reads without a coordinator

- **WHEN** the backup Job reads a store-mode cell's volume
- **THEN** it opens the store read-only and starts no coordinator, and no child process that does not write the store inherits the coordinator settings

### Requirement: cell-init changes store mode only on a key rendered inside an admitted upgrade hold

cell-init SHALL migrate a vault to store mode, or roll it back to file mode, only on a key that cellctl renders inside an admitted upgrade hold. cellctl SHALL render the key only after a recorded, tagged, off-node restore point exists for that hold, keep that restore point for 14 days, and render the key to cell-init's container alone. A hold exit SHALL drop the key from the rendered Secret. A restore or a relocation SHALL leave the vault in the mode that the restored data holds.

#### Scenario: A listed cell migrates inside its hold

- **WHEN** an upgrade hold admits a cell listed for migration and records its restore point
- **THEN** cell-init receives the migrate key, migrates the vault and records the outcome

#### Scenario: A hold without a restore point renders no key

- **WHEN** the hold's backup falls back without a recorded restore point
- **THEN** cellctl renders no key and cell-init leaves the vault in its current mode

#### Scenario: Low space keeps file mode

- **WHEN** the volume cannot hold the migration's staged databases and projection
- **THEN** the cell keeps file mode and records `CELL_STORE_SPACE_SHORT`

#### Scenario: A listed cell that stays in file mode is admitted again

- **WHEN** a cell listed in `storeMigrationCellIds` is in file mode at its next hold, because its last attempt failed or a restore returned file mode
- **THEN** cellctl admits it again under a new restore point
- **AND** the operator stops the retry by removing the cell from the list or listing it for rollback

### Requirement: cell-init acts at most once on each key on one volume

cell-init SHALL record each key's restore-point id before it acts, in a record on the cell's volume outside the backup roots, and SHALL never act twice on one id recorded there. A restore of the vault and host roots SHALL leave the record in place, so an old key that a refused Secret update kept acts on nothing. A relocation onto a new volume SHALL start a new record. A start with no key SHALL keep the last outcome. An unreadable record SHALL read as unknown and SHALL act on no key.

#### Scenario: A restored volume meets the same key

- **WHEN** a cell migrated under a key, its vault and host roots are restored from the restore point, and cell-init starts again with the same key
- **THEN** cell-init does not migrate again and the vault stays in file mode

#### Scenario: A kill during migration

- **WHEN** cell-init is killed during a migration and the cell starts again
- **THEN** the cell serves in one mode, readiness reports `CELL_STORE_INTERRUPTED`, and nothing migrates a second time under that id

### Requirement: An import does not take a store-mode cell back to files

An import that replaces a cell's whole vault SHALL refuse with `IMPORT_REPLACES_STORE_VAULT` while the vault is in store mode, before it moves anything. An import into a folder of the vault SHALL keep working.

#### Scenario: An owner restores an archive over a moved cell

- **WHEN** an import of kind `restore` runs on a cell whose vault is in store mode
- **THEN** it refuses, names the folder import as the way, and leaves the vault and its state as they were

### Requirement: Readiness reports the vault mode and the last store outcome

On a Cloud cell, the readiness answer SHALL carry a `vault_store` block. Its `mode` SHALL come from the store: `file`, `store` or `unknown`. Its `last_outcome` SHALL be the last outcome in the volume's cell-init record: a `CELL_STORE_*` code, or the code of the refusal that stopped the attempt. It SHALL be null when this volume's record holds no attempt, and `unknown` when the record cannot be read. cellctl SHALL treat any other mode, or an outcome that is not code-shaped, as unknown.

#### Scenario: A migrated cell answers readiness

- **WHEN** cellctl reads the readiness answer of a cell that migrated
- **THEN** it reads mode `store` and `CELL_STORE_MIGRATED`

#### Scenario: A volume with no attempt answers readiness

- **WHEN** cellctl reads the readiness answer of a file-mode cell whose volume's record holds no attempt
- **THEN** it reads mode `file` and a null outcome, not an unknown one

#### Scenario: A refused attempt keeps its own code

- **WHEN** a migration stops on a store refusal
- **THEN** readiness reports that refusal's code as the last outcome

### Requirement: A cell backup carries the store and its coordinator

A cell backup SHALL carry the vault store database and the cell's coordinator database in the same snapshot. A cell's own restore SHALL bring both back, and the cell SHALL only open the restored coordinator database. A generation-2 or later marker on a fresh coordinator SHALL refuse with `COLLECTION_STORE_MARKER_CONFLICT`, and no code SHALL rewrite such a marker or seed a fence from it.

#### Scenario: A store-mode cell restores from its own backup

- **WHEN** a store-mode cell is restored from its own backup
- **THEN** it serves the last acknowledged page and row, its fence generation equals the marker generation, and it commits a write

#### Scenario: A later-generation marker meets a fresh coordinator

- **WHEN** a restored vault holds a generation-2 marker and its coordinator database is absent
- **THEN** the cell refuses with `COLLECTION_STORE_MARKER_CONFLICT` and changes no byte

#### Scenario: A generation-1 marker meets a fresh coordinator

- **WHEN** a restored vault holds a generation-1 marker and its coordinator database is absent
- **THEN** an operator-credentialed process may take the first fence cut and the cell serves
