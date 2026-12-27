## MODIFIED Requirements

### Requirement: The media bucket deletes only hidden or superseded versions

The media bucket SHALL carry one bucket-wide lifecycle rule. The rule SHALL delete a version a configured number of days after a hide or a newer upload made it non-current. The number of days SHALL come from a variable that has no default for a stack with the media bucket. The bucket SHALL NOT hide a version by age. A non-current version SHALL stay until its lock ends. A current version SHALL survive the rule. No process in the cluster SHALL hold a key that deletes versions.

#### Scenario: The number of days is unset

- **WHEN** the durability stack with the media bucket is planned without a value for the condemned days
- **THEN** the plan fails and no rule changes

#### Scenario: A current version outlives the grace

- **WHEN** a version is current, and more than the configured days pass
- **THEN** the bucket keeps the version

#### Scenario: A hide marker is removed within the grace

- **WHEN** the operator deletes the hide marker of a name before the configured days pass
- **THEN** the version is current again and keeps its content

#### Scenario: The grace ends before the lock

- **WHEN** a version was hidden, its grace has passed, and its lock still holds
- **THEN** the bucket keeps the version until the lock ends, and then deletes it without an operator step

### Requirement: Hides are detected and can be rescued within the grace

`cellctl` SHALL report the count of hidden names of each cell, with at most a few of the names. The out-of-cluster key watcher SHALL alert when the hide markers since its last run exceed a pinned budget. It SHALL NOT count those under the prefix of a cell in Substrate's deletion set (`automate-cell-storage-deletion`). When it cannot read that set, it SHALL raise `DELETIONS_UNKNOWN` and count every marker.

#### Scenario: A hide burst exceeds the budget

- **WHEN** the number of new hide markers exceeds the pinned budget between two watcher runs
- **THEN** the watcher alerts with a count and a reason token and no name

#### Scenario: A deleted cell's purge hides every name

- **WHEN** the media edge purges a cell in Substrate's deletion set and hides every name under its prefix
- **THEN** the watcher counts none of those hide markers against the budget

#### Scenario: The deletion set cannot be read

- **WHEN** the watcher cannot read Substrate's deletion set
- **THEN** it raises `DELETIONS_UNKNOWN` and counts every hide marker against the budget

#### Scenario: A single owner deletion

- **WHEN** an owner deletes one recording and a hold hides its name
- **THEN** `cellctl` lists the hidden name for the cell and the watcher raises no alert

#### Scenario: A rescued name that a sidecar still references

- **WHEN** a compromised edge hides a name that a live sidecar references, and the operator deletes its hide marker within the grace
- **THEN** the version is current again and the next hold does not hide the name, because a referenced name is never a candidate

## REMOVED Requirements

### Requirement: The edge condemns a name only for a collector credential

**Reason**: It named the cells that collect in a list. Every cell with a store now collects.

**Migration**: The three requirements below keep its rules for the credential and the edge, and replace the list with one switch.

## ADDED Requirements

### Requirement: Only a collector credential condemns a name

The media edge SHALL offer one more operation, `condemn`, which hides a name. It SHALL accept `condemn` only from a collector credential, which `cellctl` signs with the audience `exomem-media-edge-collector`, and SHALL refuse every other operation from that credential. It SHALL derive the prefix from the credential's cell ID. The edge SHALL offer no list or delete route. `cellctl` SHALL hold no capability to hide or delete.

#### Scenario: A runtime credential asks to condemn

- **WHEN** a runtime credential calls `condemn`
- **THEN** the edge refuses it and hides nothing

#### Scenario: A collector credential names another cell's object

- **WHEN** a collector credential calls `condemn` for a name that exists only under another cell's prefix
- **THEN** the edge resolves the name under the credential's own prefix and hides nothing

#### Scenario: Both credential kinds meet the route check

- **WHEN** a caller of either audience asks the edge to list, delete or hide by any route other than `condemn`
- **THEN** no such route exists

### Requirement: A repeated condemn hides nothing

The edge SHALL hide a name only when a HEAD by name still shows the name. HEAD by name SHALL report the status `condemned` for a version that exists while its name is hidden, and for a version whose name has a different current version.

#### Scenario: A name is condemned twice

- **WHEN** a collector credential calls `condemn` for a name that is already hidden
- **THEN** the edge hides nothing again and reports success

### Requirement: Every cell with a store collects

The active set that `cellctl` publishes SHALL carry a `collectors` map with an entry for each cell that holds a store, while the chart's `mediaEdge.collect` is on. A cell whose store is turned off but whose store identity still exists SHALL keep its entry. A cell without a store SHALL have no entry and no collector credential. With `mediaEdge.collect` off, the map SHALL be empty.

#### Scenario: A new cell gets a store

- **WHEN** the edge starts to serve a cell
- **THEN** the next published set holds a collector entry for the cell, and its backup Job holds a collector credential

#### Scenario: A cell is deleted

- **WHEN** a cell no longer holds a store
- **THEN** the next published set has no collector entry for it

#### Scenario: The operator stops collection

- **WHEN** the operator turns `mediaEdge.collect` off
- **THEN** the next published set lists no collector, no backup Job holds a collector credential, and no cell's checked time moves

### Requirement: The media bucket's watcher only reads, and a hide can be undone in time

The key watcher's key for the media bucket SHALL list files and read retentions there, and nothing else. Its alerts SHALL carry a count and a reason token and SHALL NOT carry a name. The grace period SHALL exceed the watcher's interval plus the operator's response time. The operator SHALL be able to rescue a name by deleting its hide marker with the out-of-cluster cleanup key.

#### Scenario: The watcher's key leaks

- **WHEN** someone holds the watcher's key
- **THEN** they can list names and read lock dates, and cannot read, write, hide or delete a file
