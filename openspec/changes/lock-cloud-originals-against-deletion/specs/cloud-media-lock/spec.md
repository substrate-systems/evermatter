## ADDED Requirements

### Requirement: No key destroys a stored original within the margin

The media bucket SHALL apply a compliance-mode retention to every upload, and a scheduled job SHALL keep the lock of every current version at least the margin ahead. The retention SHALL NOT exceed the backup bucket's retention.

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

#### Scenario: Someone weakens the bucket's default retention

- **WHEN** the bucket's settings differ from the pinned ones
- **THEN** the watcher raises its settings alert

### Requirement: A cell brings back an original that the store hid

A cell SHALL ask for the recorded version of each evicted original at least every seven days. It SHALL restore a hidden or replaced one from its version and store it again. It SHALL report a version that is gone, and SHALL keep the page and the reference.

#### Scenario: A foreign hide

- **WHEN** the name of a referenced evicted original is hidden
- **THEN** the cell reads the recorded version, verifies its digest and stores it again as a current version

#### Scenario: The version is gone

- **WHEN** the recorded version no longer exists
- **THEN** the cell reports one lost original, and the page and its reference stay

#### Scenario: The edge does not answer

- **WHEN** the edge or the provider cannot be reached
- **THEN** the cell reports no loss and asks again later

### Requirement: Deletion still completes

A released original and a deleted cell's originals SHALL be hidden as before, and the provider SHALL delete them after the media grace and the end of their locks, with no operator step. The extender SHALL NOT extend a hidden version.

#### Scenario: A cell is deleted

- **WHEN** the edge has hidden a deleted cell's names
- **THEN** no job extends their locks, and the last version is gone no later than the cell's last backup

### Requirement: Eviction waits for the protection

Eviction SHALL stay off for Cloud cells until the lock, one complete extender run, the watch without a missing or short lock, and the cell's check are in place.

#### Scenario: The extender has not completed a run

- **WHEN** the extender has no complete run for the media bucket
- **THEN** the release procedure keeps eviction off
