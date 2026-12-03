## ADDED Requirements

### Requirement: Cell backups survive a compromised credential

Cloud cell backups SHALL live in a bucket with Object Lock in compliance mode and a default retention period. No running service and no single key SHALL be able to remove a backup version before its retention ends. A delete by a backup credential SHALL hide a version, not remove it.

After the extender's first complete pass, the platform SHALL keep every current version locked for at least 23 more days while scheduled runs reach due versions within their windows. A version hidden while the margin holds SHALL remain locked for at least 23 days. The job that extends locks SHALL run outside the controller and outside every namespace the controller can write. It SHALL hold no capability that shortens or removes a lock, and it SHALL reach every due version within its run window. A key watcher outside the cluster SHALL raise one alert when a current version has no lock or a governance-mode lock (`BACKUP_LOCK_MISSING`), another when its compliance-mode lock ends sooner than the margin (`BACKUP_LOCK_SHORT`), and another when its lock ends more than the retention period plus one day ahead (`BACKUP_LOCK_LONG`). These alerts SHALL cover the effects of a missed, refused, failed or partial run of the job. The job SHALL refuse to set a retention date more than the retention period plus one day ahead, because a compliance-mode extension cannot be undone. The job SHALL check its clock against the object store's time before each run, and refuse when they disagree. The job SHALL refuse to run when its configured retention period is longer than the bucket's default retention, or when it cannot read that retention.

A lifecycle rule SHALL remove only hidden versions whose lock has expired, and never a current version.

The deletion record SHALL state the forecast end of the cell's backup window separately from the end of the platform key windows and the observed absence of backup versions. The backup forecast SHALL stay unknown without a matching, fresh retention source and its recorded start.

The extender SHALL stay disabled until live admission enforces `contain-cloud-controller-compromise` D3 for every workload allowed to hold a writer key for the locked backup bucket. Older Jobs and Pods that held those keys outside D3 SHALL drain before activation. Each writer key for this bucket reachable outside D3 SHALL be retired, and write authorizations that it issued SHALL be invalid or expired.

No in-cluster component other than the key custodian SHALL hold a key that can create keys or change the locked bucket's settings. A key watcher outside the cluster SHALL raise an alert when the bucket's Object Lock, default retention, lifecycle rules or bucket type differ from their pinned values.

Import and export staging objects SHALL NOT be stored in the locked bucket.

A separate growth watch SHALL raise an alert for a cell whose completed retained backup versions exceed the configured byte ceiling. The watch SHALL count hidden versions. A failed measurement SHALL leave an active alert in place. The receiver SHALL retain each cell's state and send a summary for newly crossed thresholds in a report.

A procedure SHALL restore a cell's backup repository from its hidden versions. A rehearsal SHALL prove it.

#### Scenario: The controller deletes every backup

- **WHEN** an identity holding everything the controller holds deletes every object under every cell's backup prefix while the scheduled runs keep the lock margin
- **THEN** every version remains for at least 23 days, including packs written long before, and the recovery procedure restores each repository

#### Scenario: A minted key removes the default retention

- **WHEN** a key removes the locked bucket's default retention
- **THEN** the key watcher raises an alert at its next run, and existing locks keep their recorded deadlines

#### Scenario: An old pack is hidden

- **WHEN** a restic pack written 60 days ago is hidden today while the scheduled runs keep the lock margin
- **THEN** its version stays locked for at least 23 more days

#### Scenario: The extender misses a run

- **WHEN** the extender misses a run and a current version's lock falls below 23 days
- **THEN** the key watcher raises an alert at its next run

#### Scenario: The extender computes a wrong date

- **WHEN** the extender computes a retention date more than the retention period plus one day ahead
- **THEN** it sends no update with that date, stops pending work, and reports a partial run with the confirmed extensions. The key watcher raises an alert at its next run after a current version's lock falls below 23 days.

#### Scenario: The extender's clock runs fast

- **WHEN** the extender's local clock is a year ahead of the object store's time
- **THEN** it applies no extension, its run fails, and the key watcher raises an alert at its next run after a current version's lock falls below 23 days

#### Scenario: The extender's retention exceeds the bucket's

- **WHEN** the extender's configured retention period is longer than the bucket's default retention, or the provider withholds that retention
- **THEN** it applies no extension and its run fails

#### Scenario: The provider does not confirm coverage

- **WHEN** a listing page omits its cursor, a version's retention is unreadable, or an update response does not confirm the requested lock on that version
- **THEN** the extender reports a partial run and counts only confirmed extensions

#### Scenario: An incomplete watch finds a lock failure

- **WHEN** the key watcher observes a lock failure and cannot check the entire listing
- **THEN** it raises `BACKUP_LOCK_UNKNOWN` and the observed lock alert, and sends no clear states

#### Scenario: Restic prunes

- **WHEN** a cell's backup runs `forget --prune`
- **THEN** it succeeds, the pruned packs become hidden versions, and a lifecycle rule removes them after their retention ends

#### Scenario: An export is deleted

- **WHEN** a tenant deletes a completed export
- **THEN** its object is removed without waiting for a backup retention period

#### Scenario: The deleted cell's backup files are hidden

- **WHEN** the deletion listing records the hide and the retained source states how long the backup window lasts
- **THEN** the deletion record gives the backup expiry forecast while hidden versions can still exist

#### Scenario: Hidden backup versions exceed the ceiling

- **WHEN** a complete listing finds completed versions above the ceiling under a cell's prefix, including versions hidden from current listings
- **THEN** the report marks the cell above the ceiling and the operator receives one summary for the new crossing

#### Scenario: An earlier prefix could not be measured

- **WHEN** a later window finishes a pass that had an earlier incomplete listing
- **THEN** the report keeps the pass incomplete and leaves the unchecked cell at its last known state
