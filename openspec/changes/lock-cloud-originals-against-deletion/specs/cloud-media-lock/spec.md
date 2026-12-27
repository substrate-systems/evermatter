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

### Requirement: A daily check compares references with a listing that the edge does not touch

`cellctl` SHALL give each media cell's backup Job the set of current versions from its own listing of the bucket, with the snapshot that the listing followed. Once a day the Job SHALL count the references that both its own manifest and that snapshot's manifest hold and that the set does not contain. `cellctl` SHALL raise an alert when the count is above zero. Every media cell SHALL collect released media.

#### Scenario: A compromised edge hides a referenced name

- **WHEN** the name of a referenced original is hidden, and the edge reports it as stored
- **THEN** the alert is raised within two days

#### Scenario: An original was never stored

- **WHEN** the edge confirmed an upload that the bucket does not hold
- **THEN** the check counts that reference

#### Scenario: An original was stored after the listing

- **WHEN** the newest manifest references a version that the manifest of the set's snapshot does not
- **THEN** the check leaves it to the next day

### Requirement: A stopped cell's originals stay under watch

For a cell that makes no backups, `cellctl` SHALL list the prefix once a day and compare it with the first listing after the cell's last backup. A hide or a second upload that this first listing does not hold SHALL raise the same alert.

#### Scenario: The last collection hid released names

- **WHEN** the cell's last backup hid names before the first listing
- **THEN** those hides raise no alert

#### Scenario: A name is hidden while the cell is stopped

- **WHEN** a later listing shows a new hide under the cell's prefix
- **THEN** `cellctl` raises the alert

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

The operator SHALL keep eviction off until the lock, one complete extender run and a complete watch without an unknown, missing or short lock are in place. `cellctl` SHALL then turn eviction on for a cell only while it collects and its last known check counted zero. Storing originals SHALL NOT wait for these.

#### Scenario: The extender has not completed a run

- **WHEN** the extender has no complete run for the media bucket
- **THEN** the release procedure keeps eviction off

#### Scenario: A cell has no result yet

- **WHEN** a cell is new, is stopped or runs an older release
- **THEN** it evicts nothing, and other cells are not held back

#### Scenario: A check finds a missing original

- **WHEN** a cell's check counts above zero
- **THEN** eviction is off for that cell until a later check counts zero, and the cell does not restart

### Requirement: An original waits on the volume after its upload

A Cloud cell SHALL keep an original on its volume until a configured time has passed since the original was stored, whether or not an owner has read it. The time SHALL be longer than the time in which the check finds a missing version. Eviction on demand SHALL keep the same wait.

#### Scenario: Nobody has opened a fresh original

- **WHEN** an original was stored within the configured time, and no owner has read it
- **THEN** no eviction removes its local copy
