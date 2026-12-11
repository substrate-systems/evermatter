## ADDED Requirements

### Requirement: A store-mode export drains first and carries its proof in its collection member

Before it enumerates a store-mode vault, every export SHALL project the store's queued intents onto the vault under the writer lease, and SHALL refuse with `VAULT_STORE_PROJECTION_PENDING` when an intent cannot be projected. A held item SHALL NOT refuse the export. Only the export's collection member, a snapshot taken inside the drain's hold, SHALL carry a drained-export proof: the claim, the drained revision, the path and SHA-256 of every page the store owned then, and the held paths.

#### Scenario: A drained export has no projection differences

- **WHEN** a store-mode vault with queued projections is exported
- **THEN** every queued page is projected onto the vault before enumeration
- **AND** the exported tree has no projection difference from the store at the proof's revision

#### Scenario: A held item travels beside its page

- **WHEN** an export meets a page with an item held for the person
- **THEN** the store's version is exported at the page's path, the held bytes are exported beside it, and the proof names the held path

#### Scenario: The live store never carries the proof

- **WHEN** an export completes and the live vault later hands its store metadata to another copy
- **THEN** neither the live store nor the vault's replica holds a drained-export proof

#### Scenario: The operator export drains a private copy

- **WHEN** the operator prepares a restored scratch vault in store mode for export
- **THEN** the preparer drains from a private copy of the restored store and coordinator database
- **AND** the restored store, WAL, marker, instance and fence stay unchanged

#### Scenario: A forged proof adopts only the owner's own Markdown

- **WHEN** an owner edits an exported tree and rewrites its proof to match
- **THEN** an import adopts that owner's Markdown as canonical and gains no other authority

#### Scenario: An intent that cannot be projected refuses the export

- **WHEN** an export meets a queued intent that the projector cannot settle
- **THEN** the export refuses with `VAULT_STORE_PROJECTION_PENDING` and exports nothing

## MODIFIED Requirements

### Requirement: Portability operations use an explicit quiescence boundary

Source snapshot export SHALL require explicit operator authority, stopped routing, no active mutations, and stopped background writers. Export SHALL carry a snapshot of the live collection store, SHALL NOT publish the replica, and SHALL refuse a snapshot that lacks the replica's rows or that restore refuses. Restore SHALL validate into a new unserved staging root and SHALL NOT overlay an active destination. The existing destination mutation owner SHALL govern protected publication and recovery.

#### Scenario: Source reaches export quiescence

- **WHEN** an authorized operator supplies the stopped source maintenance context
- **THEN** export verifies quiescence and takes the collection member from a snapshot of the live collection store before enumeration
- **AND** a collection write that no publication has copied to the replica still travels in the member
- **AND** the export publishes nothing to the vault's replica

#### Scenario: Source remains writable

- **WHEN** routing, active mutations, or background writers contradict the stopped maintenance context
- **THEN** export refuses without reporting a complete artifact

#### Scenario: The export process cannot flush a lagging replica

- **WHEN** this process lost its writer lease or custody while the live store remains ahead of its published replica
- **THEN** export completes and its member carries the live store's head
- **AND** it does not report `COLLECTION_STORE_FLUSH_PENDING`

#### Scenario: The live store is behind the replica

- **WHEN** the replica's head, read before the snapshot, is not the live store's head or one of its ancestors in the same lineage, because another state root wrote it, on this machine or on the machine the vault moved from, or this state root is older
- **THEN** export refuses with `COLLECTION_STORE_BEHIND_COPY`, which names an export on the host that holds the writer lease, and a start of the service on this host when its state came from an older backup
- **AND** it publishes no archive

#### Scenario: A newer copy arrives during the export

- **WHEN** the replica's head, read again after the snapshot, is not the snapshot's head or one of its ancestors, because another state root published it or a sync delivered it
- **THEN** export refuses with `SOURCE_CHANGED_DURING_EXPORT`
- **AND** a store-mode export whose own hand-back published the snapshot's head does not refuse

#### Scenario: The live store records a divergence

- **WHEN** the live collection store records an unresolved divergence from the replica, in the service's process or in a process that serves no vault
- **THEN** export refuses with `COLLECTION_STORE_DIVERGED`, which names adopt-local
- **AND** it publishes no archive

#### Scenario: No live store routes the vault's collections on this host

- **WHEN** a vault folder reaches export with no live store on this host
- **THEN** export carries the replica as it lies

#### Scenario: A live store exists and the vault holds no replica

- **WHEN** a live store routes the vault's collections and no replica is in the vault
- **THEN** export takes the snapshot as its member

#### Scenario: The replica cannot be read

- **WHEN** a live store exists and the replica is there but cannot be read, before the snapshot or after it
- **THEN** export refuses with `COLLECTION_STORE_COPY_UNREADABLE`, which asks the person to wait until a sync finishes delivering the replica
