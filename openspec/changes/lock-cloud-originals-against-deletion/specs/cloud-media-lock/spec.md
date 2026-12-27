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

### Requirement: Each backup checks its references against a listing that the edge does not touch

`cellctl` SHALL give each media cell's backup Job the set of current versions from its own listing of the bucket. The Job SHALL count the references that both its own manifest and the previous snapshot's manifest hold and that the set does not contain. `cellctl` SHALL raise an alert when that count is above zero.

#### Scenario: A compromised edge hides a referenced name

- **WHEN** the name of a referenced original is hidden, and the edge reports it as stored
- **THEN** the alert is raised at the second backup after the hide, at the latest

#### Scenario: An original was never stored

- **WHEN** the edge confirmed an upload that the bucket does not hold
- **THEN** the check counts that reference

#### Scenario: An original was stored after the listing

- **WHEN** the newest manifest references a version that the previous manifest does not
- **THEN** the check leaves it to the next backup

#### Scenario: A stopped cell

- **WHEN** a cell makes no backups, and a hide or a second upload under its prefix is newer than its last backup
- **THEN** `cellctl` raises the same alert

### Requirement: An incomplete check is unknown, never zero

A missing listing, manifest or result SHALL make the check unknown. Three unknown results in a row SHALL raise their own alert. The check SHALL NOT fail a backup and SHALL report no name.

#### Scenario: A manifest is unreadable

- **WHEN** the newest or the previous manifest is missing or unknown
- **THEN** the Job reports the check as unknown, and the backup succeeds

### Requirement: Deletion still completes

A released original and a deleted cell's originals SHALL be hidden as before, and the provider SHALL delete them after the media grace and the end of their locks, with no operator step. The extender SHALL NOT extend a hidden version.

#### Scenario: A cell is deleted

- **WHEN** the edge has hidden a deleted cell's names
- **THEN** no job extends their locks, and the last version is gone no later than the cell's last backup

### Requirement: One cell's daily uploads are bounded

The media edge SHALL refuse an upload that takes a cell above its configured bytes for the day. The cell SHALL keep such an original on its volume and try again later.

#### Scenario: A cell passes its ceiling

- **WHEN** a cell has uploaded its configured bytes for the day and offloads another original
- **THEN** the edge refuses with a code that names the ceiling
- **AND** the original stays on the volume and is stored on a later day

### Requirement: Eviction waits for the protection

Eviction SHALL stay off for Cloud cells until all of these are in place: the lock, one complete extender run, a complete watch without an unknown, missing or short lock, the daily ceiling, and one check with a result of zero for each media cell. The minimum idle age SHALL be longer than the time in which the check finds a missing version. Storing originals SHALL NOT wait for these.

#### Scenario: The extender has not completed a run

- **WHEN** the extender has no complete run for the media bucket
- **THEN** the release procedure keeps eviction off

#### Scenario: A cell runs an older release

- **WHEN** a media cell's backups give no result for the check
- **THEN** eviction stays off
