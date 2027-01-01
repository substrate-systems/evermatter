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
- **AND** its readiness answer says that collections are refused, with the code, as it does while the step that moves them is unfinished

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

### Requirement: The controller authorizes first creation on a new claim

With store creation enabled, cellctl SHALL record first provisioning durably before applying a claim and bind that record to the claim UID before starting a pod. Only cell-init SHALL receive the optional `store-create` Secret key as `EVERMATTER_CLOUD_STORE_CREATE=1` during that first initialization. A completed init, service history, a restore or a replacement volume SHALL NOT authorize creation. With store creation off, existing installations retain their startup behaviour.

#### Scenario: An interrupted first start resumes on the same claim

- **WHEN** the controller restarts before first initialization completes
- **THEN** it can issue the signal again for that recorded claim alone
- **AND** observing completed initialization removes the key without changing the pod template

#### Scenario: The rollout is paused

- **WHEN** creation is enabled for a set of digests only, and the selected initial image, including a pin or paused rollout fallback, is outside that set
- **THEN** the cell waits without starting that image

#### Scenario: The operator turns creation off while a new cell waits

- **WHEN** the operator turns store creation off, for every image and for each named one, and no pod of a new cell has started
- **THEN** cellctl ends that cell's creation record and starts it on files
- **AND** creation enabled again later grants that cell nothing

#### Scenario: A new cell comes up on files despite its grant

- **WHEN** a new cell completes its first initialization with a creation grant and its readiness reports file mode, or no mode
- **THEN** cellctl does not call the cell ready, and the row reports `STORE_CREATION_WRONG_MODE`, or `STORE_CREATION_UNCONFIRMED` until a mode is read
- **AND** the cell becomes ready when it reports a store, or when the operator turns store creation off

### Requirement: The operator enables store creation for named images or for every image

Store creation SHALL be off by default. The operator SHALL be able to enable it for a set of image digests, or for every image that cellctl starts a new cell on. Each choice SHALL require the store backup checks.

#### Scenario: A release changes the fleet image

- **WHEN** creation is enabled for every image and a release sets a fleet image that no list names
- **THEN** a new cell gets its creation grant on that image without an operator's change
- **AND** a cell that was used before gets no grant

#### Scenario: Creation is enabled without the backup checks

- **WHEN** the operator enables creation for a digest or for every image while the store backup checks are off
- **THEN** the chart and cellctl refuse the configuration

### Requirement: A new cell can start in the store

On the first initialization of an empty volume with `EVERMATTER_CLOUD_STORE_CREATE=1`, cell-init SHALL create the vault in store mode, and SHALL first record the creation outside the backup roots. A later start SHALL finish an unfinished creation, also without the signal. When the cell has a recorded backup and its vault is on files, cell-init SHALL withdraw the creation instead. The signal SHALL NOT change an existing vault.

#### Scenario: A new cell starts in the store

- **WHEN** cell-init runs on an empty volume with the creation signal
- **THEN** the vault is in store mode before the cell first serves

#### Scenario: A first start is killed

- **WHEN** the process dies at any point of the creation and the cell starts again without the signal
- **THEN** the creation finishes, or starts again where nothing was published, and the cell never serves files

#### Scenario: An earlier image served the vault of an unfinished creation

- **WHEN** a creation was killed, an image that does not know the creation record served the vault on files, and the cell with its recorded backup starts on this image
- **THEN** the vault stays on files with its pages, the record is gone, and only the operator's key can move the cell

#### Scenario: The signal meets an existing vault

- **WHEN** the signal is present and the volume already holds a file-mode vault
- **THEN** cell-init leaves that vault in file mode

### Requirement: A cell created in the store never starts a second history

A cell that was created in the store and lost its store SHALL refuse in cell-init with `VAULT_STORE_ELSEWHERE`, and its serving process SHALL refuse too. When its volume holds no vault at all, cell-init SHALL refuse with `CELL_STORE_LOST` instead of creating a new one. A whole-vault import SHALL refuse in both cases. The creation record SHALL NOT decide the mode of a vault that exists: a rollback on the operator's key and a restore each leave the cell in the mode that its vault holds.

#### Scenario: The store of a created cell is missing

- **WHEN** a cell that was created in the store starts with its vault and without its store
- **THEN** cell-init refuses with `VAULT_STORE_ELSEWHERE`, and neither it nor the serving process opens an empty or a file-mode vault

#### Scenario: The vault of a created cell is missing

- **WHEN** a cell that was created in the store starts on a volume without a vault
- **THEN** cell-init refuses with `CELL_STORE_LOST` and creates no vault
- **AND** a cell for which cellctl reports a recorded backup is refused with `CELL_INIT_EMPTY_VOLUME_REFUSED` instead

#### Scenario: A created cell is restored to its file period

- **WHEN** a created cell was rolled back, moved in again, and is then restored from the restore point of its file period
- **THEN** it starts on files and offers the operator another attempt

### Requirement: cell-init changes an existing vault's store mode only on a key rendered inside an admitted upgrade hold

cell-init SHALL migrate a vault to store mode, or roll it back to file mode, only on a key that cellctl renders inside an admitted upgrade hold. cellctl SHALL render the key only after a recorded, tagged, off-node restore point exists for that hold, keep that restore point for 14 days, and render the key to cell-init's container alone. A hold exit SHALL drop the key from the rendered Secret. A restore or a relocation SHALL leave the vault in the mode that the restored data holds.

#### Scenario: A listed cell migrates inside its hold

- **WHEN** an upgrade hold admits a cell listed for migration and records its restore point
- **THEN** cell-init receives the migrate key, migrates the vault and records the outcome

#### Scenario: A listed conversion has a size estimate

- **WHEN** an upgrade applies a migration target with a recorded restore point and the operator has configured a page count and a time budget per page
- **THEN** the ordinary readiness deadline from target apply gains their product, up to the absolute catalogue rebuild deadline
- **AND** other holds, backups and ordinary initialization retain their deadlines

#### Scenario: A hold without a restore point renders no key

- **WHEN** the hold's backup falls back without a recorded restore point
- **THEN** cellctl renders no key and cell-init leaves the vault in its current mode

#### Scenario: Low space keeps file mode

- **WHEN** the volume cannot hold the migration's staged databases and projection
- **THEN** the cell keeps file mode and records `CELL_STORE_SPACE_SHORT`

#### Scenario: A listed cell keeps its failure until the operator permits one retry

- **WHEN** the last migration or rollback failed, was interrupted or has an unknown outcome
- **THEN** a later upgrade SHALL pin no store action and request no migration restore point, even after the operator removes and restores the list entry
- **AND** an ordinary upgrade leaves the outcome intact
- **AND** after repair the operator may map the listed cell to the failure's readiness reference `vault_store.retry_after` in `storeMigrationRetryAfter`
- **AND** only a matching reference admits a retry and cell-init checks it again before consuming the new restore point
- **AND** an unreadable record permits no retry and a later failure needs its own reference

#### Scenario: A cell moves to a new volume after a failed attempt

- **WHEN** a store attempt starts, no later read confirms the mode it asked for, and the cell's own record is lost or never held it
- **THEN** cellctl SHALL keep the attempt's reference in the cell's custody observation, written before the pod starts, and SHALL pin no store action until the operator names that reference
- **AND** cellctl logs the reference that it waits for
- **AND** the record goes when the serving cell reports the mode that the attempt asked for

#### Scenario: A restore returns a successfully migrated cell to files

- **WHEN** a listed cell converts, does not become ready in time and is restored to file mode
- **THEN** that conversion SHALL count as failed, readiness SHALL supply its `retry_after` reference, and no new attempt starts until the operator names it
- **AND** the same rule applies to a rollback that a restore undid

#### Scenario: A used retry entry stays in the values

- **WHEN** a listed cell's last outcome succeeded, no attempt is open and a retry reference is still configured for it
- **THEN** cellctl ignores the reference, and the next listed migration or rollback starts without it

#### Scenario: A list without backup checks is refused

- **WHEN** the operator lists a cell to migrate, or an image that creates a store, while store backup checks are off
- **THEN** the chart and cellctl refuse the configuration, and a rollback list alone stays valid

#### Scenario: A cell with Source erasure is listed

- **WHEN** the operator lists a cell to migrate whose owner enabled captured-Source erasure
- **THEN** the chart and cellctl refuse the configuration, because store mode refuses every erasure

### Requirement: A named cell changes its store mode on the image it runs

cellctl SHALL start an upgrade hold for a cell that the operator names for migration or rollback, also when no other image is due, with the image that the cell runs as the hold's target. It SHALL start such a hold only inside the cell's own upgrade window and never while the rollout is paused. A named cell that waits for another image SHALL start no such hold: the upgrade hold that changes its image SHALL carry the action.

#### Scenario: A named cell moves without a release

- **WHEN** the operator names a file-mode cell that already runs the current image and its upgrade window opens
- **THEN** cellctl stops the cell, records a restore point, starts the same image with the migrate key and ends the hold when the cell is ready
- **AND** an image update that is due for another cell waits until that hold ends

#### Scenario: The restore point cannot be taken

- **WHEN** the restore point of a hold that keeps the cell's image fails
- **THEN** the hold ends without applying a key and the cell serves as before
- **AND** the row records the move as failed with the reason, and no named cell starts until the operator takes that cell off the list

#### Scenario: A move misses its readiness deadline

- **WHEN** a cell does not become ready in time after the migrate key was applied on its own image
- **THEN** cellctl restores the restore point on that image and pauses the rollout, and no other named cell starts

#### Scenario: A cell is lost after it served in its new mode

- **WHEN** a cell became ready after its store action and its pod is lost before the hold ends
- **THEN** cellctl pauses the rollout and keeps the target running, and restores nothing over the saves made since

### Requirement: Named cells change their store mode one after another

A hold with a store action SHALL run alone: it starts beside no upgrade, restore or move of another cell, and no upgrade of another cell starts while it runs. Of several named cells that could start in one pass, only the first in the named order SHALL start. No cell SHALL start its action while another named cell's attempt runs, failed or cannot be read; its image update MAY go on without the action.

#### Scenario: One named cell failed

- **WHEN** a named cell's attempt failed and the next named cell's window opens
- **THEN** the next cell stays as it is until the failed cell moves or the operator no longer names it

### Requirement: A store move is known by its own mark and its recorded state

The upgrade hold of a store move SHALL carry its own mark that it changes no image, and cellctl SHALL treat its target as applied only after it recorded that apply. The cell's custody record SHALL name the wanted action, SHALL say whether it is `listed`, `moving`, `moved`, `failed` or `unclear` and since when, and SHALL drop a `listed` record of a cell that the operator no longer names.

#### Scenario: A move starts while a catalogue build yields

- **WHEN** a move's hold starts by annotation, because catalogue builds on the node must end first, and the cell still runs
- **THEN** the next pass stops the cell and takes the restore point, and records no failure

#### Scenario: A rollback that a restore undid

- **WHEN** a cell named for rollback serves the store after an attempt that a restore put back
- **THEN** its record says `failed` with the action `rollback`

### Requirement: cell-init acts at most once on each key on one volume

cell-init SHALL record each key's restore-point id before it acts, in a record on the cell's volume outside the backup roots, and SHALL never act twice on one id recorded there. A restore of the vault and host roots SHALL leave the record in place, so an old key that a refused Secret update kept acts on nothing. A relocation onto a new volume SHALL start a new record. A start with no key SHALL keep the last outcome. An unreadable record SHALL read as unknown and SHALL act on no key.

#### Scenario: A restored volume meets the same key

- **WHEN** a cell migrated under a key, its vault and host roots are restored from the restore point, and cell-init starts again with the same key
- **THEN** cell-init does not migrate again and the vault stays in file mode

#### Scenario: A kill during migration

- **WHEN** cell-init is killed during a migration and the cell starts again
- **THEN** the cell serves in one mode, readiness reports `CELL_STORE_INTERRUPTED`, and nothing migrates a second time under that id

#### Scenario: A killed conversion leaves a cell that still backs up

- **WHEN** a migration, or the clean-up that follows it, is killed before the store commit and the cell starts again
- **THEN** cell-init returns the vault to plain file mode before it serves, and the strict backup check passes
- **AND** a retry that the operator names can record its restore point and migrate

### Requirement: A cell finishes a move's collections step before it serves

When a file-mode cell starts and the collections step of an earlier move put its store in place without finishing, cell-init SHALL finish that step before the cell serves, also without a key. A failure to finish it SHALL be logged by its code, SHALL keep the pages served, and SHALL be tried again at the next start. A move SHALL NOT go on to the pages while that step is unfinished.

#### Scenario: A move is killed inside its collections step

- **WHEN** cell-init is killed after the store holds the collections and before its fence, copy or marker is finished, and the cell starts again
- **THEN** the cell serves its pages from files and its Records and Planning from the store, with every row
- **AND** a retry that the operator names moves the cell

#### Scenario: The copy of the store fails once

- **WHEN** the disk is full while a move writes the store's copy, and has room again when the same start tries once more
- **THEN** the move counts as failed and the cell serves its Records and Planning

### Requirement: Readiness says when a move left collections in files

When a cell's move succeeded but left Records or Planning collections in files, the `vault_store` block SHALL carry `collections_in_files`: their number at the end of the move, or `unknown` when it could not be read. The block SHALL omit it when every collection moved.

#### Scenario: One collection's import refuses

- **WHEN** a cell moves and one of its collections cannot be imported
- **THEN** its pages are in the store, every collection stays in files, and readiness carries their number

### Requirement: An import does not take a store-mode cell back to files

An import that replaces a cell's whole vault SHALL refuse with `IMPORT_REPLACES_STORE_VAULT` while the vault is in store mode, before it moves anything. An import into a folder of the vault SHALL keep working.

#### Scenario: An owner restores an archive over a moved cell

- **WHEN** an import of kind `restore` runs on a cell whose vault is in store mode
- **THEN** it refuses, names the folder import as the way, and leaves the vault and its state as they were

### Requirement: Readiness reports the vault mode and the last store outcome

On a Cloud cell, the readiness answer SHALL carry a `vault_store` block. Its `mode` SHALL come from the store: `file`, `store` or `unknown`. Its `last_outcome` SHALL be the last outcome in the volume's cell-init record: a `CELL_STORE_*` code, or the code of the refusal that stopped the attempt. It SHALL be null when this volume's record holds no attempt, and `unknown` when the record cannot be read. cellctl SHALL treat any other mode, or an outcome that is not code-shaped, as unknown.

#### Scenario: An operator needs to authorize another attempt

- **WHEN** a cell reports a recorded failure with a consumed restore point
- **THEN** readiness supplies an opaque `retry_after` reference for that attempt and omits the snapshot ID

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

- **WHEN** a vault restored without store backup checks holds a generation-2 marker and its coordinator database is absent
- **THEN** the cell refuses with `COLLECTION_STORE_MARKER_CONFLICT` and changes no byte

#### Scenario: A generation-1 marker meets a fresh coordinator

- **WHEN** a vault restored without store backup checks holds a generation-1 marker and its coordinator database is absent
- **THEN** an operator-credentialed process may take the first fence cut and the cell serves

#### Scenario: An incomplete snapshot fails before retention runs

- **WHEN** the operator enables store backup checks and a store-mode cell finishes a backup
- **THEN** the Job checks the exact snapshot for the state manifest, store, coordinator, any captured derived database and their non-empty write-ahead logs
- **AND** if the listing fails or omits a required file, the Job reports failure before pruning or reporting a restore point
- **AND** the Job forgets that refused snapshot, and no other
- **AND** a file-mode cell that keeps its collections in the store passes the same check
- **AND** a cell with neither pages nor collections in a store needs no store listing

#### Scenario: A broken page stops the prune

- **WHEN** store backup checks are enabled, a backup has its complete snapshot, and SQLite's quick check finds a fault in the store or the coordinator, or the store cannot be read
- **THEN** the Job reports `BACKUP_STORE_DAMAGED`, prunes nothing and keeps the new snapshot
- **AND** a planned move, or an upgrade that waits for its backup, goes no further, and the cell's volume stays as it was
- **AND** an upgrade that runs beside its backup goes on, and its rollback puts the attempt's own clone back with the damage that it had
- **AND** a word index that does not match its text is not a fault, in a backup or in a restore

#### Scenario: A volume without a store-mode row lost its store or its log

- **WHEN** the state manifest names a store that is missing or unreadable, or the vault's replica holds a store claim that the store neither holds nor has since left
- **THEN** the backup and the restore SHALL refuse the volume and never read it as file mode
- **AND** a conversion killed before its commit, with its store and claim present, passes as file mode

#### Scenario: A restore cannot establish the recorded store

- **WHEN** store backup checks are enabled and the incoming state manifest or mode row indicates a store
- **THEN** the restore requires the store and coordinator to exist and refuses a store-mode row that the manifest does not name
- **AND** a failure reports `RESTORE_STORE_INCOMPLETE` and leaves the cell stopped
- **AND** cellctl restores that copy no second time, and starts the cell once the operator repaired the volume and marked the hold's restore point as restored
