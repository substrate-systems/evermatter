## ADDED Requirements

### Requirement: No key destroys a stored original within the margin

The media bucket SHALL apply a compliance-mode retention to every upload, and a scheduled job SHALL keep the lock of every current version at least the margin ahead. The retention SHALL equal the backup bucket's retention.

#### Scenario: The account owner's key deletes a version

- **WHEN** a key with every capability deletes a current media version
- **THEN** the provider refuses, and the bytes stay readable by version ID

#### Scenario: A version from before the lock

- **WHEN** the extender finds a current version without a lock
- **THEN** it sets a compliance lock that ends after the margin

#### Scenario: A name is hidden or uploaded over

- **WHEN** a key hides a current version, or uploads another version under its name
- **THEN** the earlier version stays until its lock ends, at least the margin minus one day later

### Requirement: The watch covers media locks and replaced versions

The key watcher SHALL report a current media version whose lock is missing, short, too long or unreadable, and SHALL count hidden and replaced versions outside deleted cells against its budget.

#### Scenario: The extender stops

- **WHEN** the extender has not run and a current version's lock falls below the margin
- **THEN** the watcher raises the alert for a short lock

#### Scenario: The watcher's key cannot read retentions

- **WHEN** the provider withholds the retention of a current version
- **THEN** the watcher reports the locks as unknown, and never as in order

#### Scenario: Someone weakens the bucket's default retention

- **WHEN** the bucket's settings differ from the pinned ones
- **THEN** the watcher raises its settings alert

### Requirement: Each backup compares its references with a listing that the edge does not touch

`cellctl` SHALL give each media cell's backup Job the set of current versions from its own listing of the bucket, with the snapshot that the listing followed. The Job SHALL count the references that both its own manifest and that snapshot's manifest hold and that the set does not contain. `cellctl` SHALL raise an alert when the count is above zero. Every media cell SHALL collect released media.

#### Scenario: A compromised edge hides a referenced name

- **WHEN** the name of a referenced original is hidden, and the edge reports it as stored
- **THEN** the alert is raised at the second backup after the hide, at the latest

#### Scenario: An original was never stored

- **WHEN** the edge confirmed an upload that the bucket does not hold
- **THEN** the check counts that reference

#### Scenario: An original was stored after the listing

- **WHEN** the newest manifest references a version that the manifest of the set's snapshot does not
- **THEN** the check leaves it to the next backup

### Requirement: A stopped cell's originals stay under watch

For a stopped cell that makes no backups, `cellctl` SHALL list the prefix once a day. A deleted cell is not a stopped cell: its purge hides every name, and the deletion watch covers it. A hide or a second upload that is later than the cell's last backup plus the deadline of its Job SHALL raise the same alert.

#### Scenario: The last collection hid released names

- **WHEN** the collection of the cell's last backup hid names within the Job's deadline
- **THEN** those hides raise no alert

#### Scenario: A name is hidden while the cell is stopped

- **WHEN** a later listing shows a new hide under the cell's prefix
- **THEN** `cellctl` raises the alert

### Requirement: A finding is mailed again when it changes, and a recorded loss leaves it

`cellctl` SHALL close and raise the alert of a cell's check again when the set of missing originals differs from the one that it last reported and is not empty, also after a restart of `cellctl`. The operator SHALL be able to record a lost original by the digest of its name and version, and the check SHALL then leave it out.

#### Scenario: More originals are hidden after the first mail

- **WHEN** a cell's count rises from one to three while its alert is active
- **THEN** the operator gets a second mail

#### Scenario: Another original goes missing at the same count

- **WHEN** one original came back, another one is missing, and `cellctl` restarted between the two backups
- **THEN** the alert is raised again and the operator gets a new mail

#### Scenario: An original is lost for good

- **WHEN** the operator records the loss
- **THEN** the next check counts zero when nothing else is missing, and the cell may evict again

### Requirement: An incomplete check is unknown, never zero

A missing or oversized set, a missing manifest, a set whose snapshot is gone or a missing result SHALL make the check unknown. Three unknown results in a row SHALL raise their own alert. The check SHALL NOT fail a backup and SHALL report no name.

#### Scenario: A manifest is unreadable

- **WHEN** one of the two manifests is missing or unknown
- **THEN** the Job reports the check as unknown, and the backup succeeds

#### Scenario: A backup failed between two checks

- **WHEN** the set followed an older snapshot than the previous one
- **THEN** the Job compares with the manifest of the set's own snapshot

### Requirement: Deletion still completes

A released original and a deleted cell's originals SHALL be hidden as before, and the provider SHALL delete them after the media grace and the end of their locks, with no operator step. The extender SHALL NOT extend a hidden version.

#### Scenario: A cell is deleted

- **WHEN** the edge has hidden a deleted cell's names
- **THEN** no job extends their locks, and the last version is gone no later than the cell's last backup

### Requirement: Eviction waits for the protection

The operator SHALL keep eviction off until the lock, one complete extender run and a complete watch without an unknown, missing or short lock are in place. Storing originals SHALL NOT wait for these. No cell SHALL evict by default.

#### Scenario: The extender has not completed a run

- **WHEN** the extender has no complete run for the media bucket
- **THEN** the release procedure keeps eviction off

### Requirement: Every cell can bring its evicted originals back

`cellctl` SHALL give the hydration capacity and the upload floor to every cell that has a store or still holds evicted originals, whatever its selection for eviction, its image or its store switch. The cell SHALL refuse a read-back or an upload as busy when it would leave less than the floor free, and SHALL still save notes. The cell SHALL limit the capacity to a quarter of its volume plus 0.25 GiB, or to its largest evicted original when that is larger.

#### Scenario: A cell is restored onto a smaller volume

- **WHEN** an owner opens an evicted original that is larger than a quarter of the new volume, and the volume has room
- **THEN** the cell brings the original back and serves it

#### Scenario: A cell is taken off the selection

- **WHEN** an owner opens an evicted original on a cell that no longer evicts, and the volume has room
- **THEN** the cell brings the original back and serves it

#### Scenario: A cell with evicted originals is rolled back

- **WHEN** an owner opens an evicted original after the cell returned to an older release, and the volume has room
- **THEN** the cell brings the original back and serves it

#### Scenario: The volume has no room for a read-back

- **WHEN** a read-back would leave less than the floor free
- **THEN** the cell answers busy, the original stays in the store, and a note still saves

#### Scenario: A small volume takes an import

- **WHEN** a folder import starts on an empty volume of 10 GiB
- **THEN** the cell offers room for a window

### Requirement: A cell evicts only originals that a check has covered

When a check counts zero, `cellctl` SHALL give the cell the capture time of the set's snapshot. A Cloud cell SHALL evict an original only when its store confirmed it before that time, whether or not an owner has read it, and SHALL evict nothing without that time. An unknown result SHALL leave the time unchanged. A count above zero or a restore from an older snapshot SHALL remove it. A changed time SHALL restart no cell. `cellctl` SHALL turn eviction on only for a cell whose image has this rule.

#### Scenario: Nobody has opened a fresh original

- **WHEN** an original was stored after the checked time, and volume use is above the target
- **THEN** eviction skips it, also when no owner has read it

#### Scenario: A cell has no result yet

- **WHEN** a cell is new or is stopped
- **THEN** it has no checked time or keeps its last one, and other cells are not held back

#### Scenario: A cell returns to an older release

- **WHEN** a selected cell is rolled back to an image without this rule
- **THEN** `cellctl` renders its eviction off with that image

#### Scenario: A check finds a missing original

- **WHEN** a cell's check counts above zero
- **THEN** the cell evicts nothing until a later check counts zero

#### Scenario: A cell drains after an attack

- **WHEN** the operator takes a cell whose check counted above zero off the selection and turns its store off
- **THEN** the cell drains as `add-cloud-media-store` states

#### Scenario: An import waits for a check

- **WHEN** an import series needs room that only unchecked originals hold
- **THEN** the cell reports their bytes with the job-pinned bytes, and the sender waits without counting that time towards its limit
