## MODIFIED Requirements

### Requirement: A supported filesystem adapter serves a local disk or a mounted NAS

The `filesystem` adapter, which also answers to the name `filesystem-test`, SHALL write versioned ciphertext objects under its root and SHALL delete an object only for the removal of a Source. It SHALL NOT create its root. The root SHALL carry a store-identity marker that names the configured store and holds a random identity. Only an explicit owner declaration SHALL write the marker, and it SHALL refuse a root on the vault's own device.

#### Scenario: An unmounted NAS is unavailable, not empty

- **WHEN** a `filesystem` store's mount point exists but the NAS is not mounted, so the marker is absent
- **THEN** no upload writes under the mount point
- **AND** its replicas keep their recorded state, and the status shows the store as unavailable

#### Scenario: A volume that leaves as an operation starts

- **WHEN** the volume of a `filesystem` store goes away after its marker was last read and before an upload, a read or a `head` holds its root
- **THEN** the operation reports the store as unavailable, a version is not reported absent, and nothing is written under the empty mount point
- **AND** a check quarantines no replica of that store

#### Scenario: Another disk answers to the same name

- **WHEN** a root's marker names the configured store but holds an identity other than the one that the declaration recorded
- **THEN** the store is unavailable and no upload reaches that root

#### Scenario: An owner declares a store

- **WHEN** the owner declares a store whose root is a mounted directory on another device
- **THEN** the root's marker names that store
- **AND** a root on the vault's own device is refused and gets no marker

#### Scenario: A store on a Windows drive in WSL

- **WHEN** the owner declares a store whose root is on a mount that refuses an atomic no-replace rename but supports hard links
- **THEN** the declaration succeeds, and uploads, reads and `head` work
- **AND** opening the vault or the state root on that mount is still refused

#### Scenario: A removed Source's replica

- **WHEN** the owner removes a Source whose original has a replica in an available `filesystem` store and no other live binding lists that version
- **THEN** that object is deleted, and no other object in the store changes

#### Scenario: A removal while the store is away

- **WHEN** the owner removes a Source while the `filesystem` store with its replica is unavailable
- **THEN** the replica is reported as remaining, and the service asks again for other bindings and then deletes it when the store is back

## ADDED Requirements

### Requirement: A filesystem store proves its recorded identity

The declaration SHALL record the marker's identity in the media ledger, and a later declaration SHALL refuse a root whose marker holds another identity. When the root or its marker is absent, names another store or holds an identity other than the recorded one, the adapter SHALL refuse uploads, reads and `head`, and the store SHALL be unavailable.

#### Scenario: A second declaration of another disk

- **WHEN** the owner declares a store again and the root's marker holds an identity other than the recorded one
- **THEN** the declaration is refused and the recorded identity stays

### Requirement: A filesystem store is read through one held view

The adapter SHALL read the marker through the same held view of the root that the operation then reads or writes, so that a volume that goes away in between leaves an unavailable store and never an empty one. An unavailable store SHALL NOT be taken as proof that a replica is gone.

#### Scenario: A check while the store is away

- **WHEN** a check asks for a replica while its store is unavailable
- **THEN** the replica keeps its recorded state and is not reported as gone

### Requirement: A filesystem store needs few file operations

The adapter SHALL need only descriptor-relative operations, create-only publication through a no-replace hard link, directory flushing and unlink. It SHALL serve a root on a mount that refuses an atomic no-replace rename, such as a Windows drive in WSL. It SHALL refuse a root that lacks one of the operations that it needs. A caller that needs an atomic no-replace rename on such a mount SHALL get a refusal and SHALL NOT get a replacing rename.

#### Scenario: A root without hard links

- **WHEN** the owner declares a store whose root supports no hard links
- **THEN** the declaration is refused and nothing is written there

### Requirement: A version that a removal deletes is not damage

When the removal of a Source deletes a replica version, the service SHALL first retire the rows, the queued copies and the damage record of that version. A check, a rebuild or an offload SHALL NOT record the missing version as damaged and SHALL NOT queue a new copy of it.

#### Scenario: A rebuild after a removal

- **WHEN** the replica ledger is rebuilt after a removal deleted a version
- **THEN** no filing is quarantined and no copy is queued for that version
