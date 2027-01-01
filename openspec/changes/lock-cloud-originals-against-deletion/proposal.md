## Why

An evicted original has one place left: its version in the media bucket. The versions there carry no lock, so the design rests on who holds a key that can hide or delete. The backup bucket uses a stronger rule: a compliance lock that no key can lift, which a scheduled job extends (`lock-cloud-backups-against-deletion`). Originals need the same rule before eviction is used widely.

A lock only gives time. Somebody must also learn that a name was hidden, from a source that the media edge does not control.

## What Changes

- The media bucket gets Object Lock with a default retention in compliance mode.
- The lock extender of `lock-cloud-backups-against-deletion` also runs for the media bucket, with its own key.
- The key watcher checks the media bucket's locks, and counts versions that a newer upload under the same name replaced.
- Each backup checks every stored original that it and the backup before the listing reference against `cellctl`'s own listing of the bucket. A reference that the listing does not confirm raises an alert, and a runbook brings the original back within the margin.
- Every cell with stored media collects released media, so every such cell has this check.
- An original leaves its volume only after a check has found it in the bucket. `cellctl` gives each cell the time up to which its originals are checked.

## Capabilities

### New Capabilities

- `cloud-media-lock`: how long a stored original survives any key, who extends that time, and how a hidden original is noticed.

### Modified Capabilities

- `cloud-media-collection`: a hidden or superseded version now stays until its lock ends as well as the grace, and every cell with a store collects.

The active changes `add-cloud-media-store` and `automate-cell-storage-deletion` say that the media bucket has no lock. This change corrects their text.

## Impact

- `infra/terraform/durability/media.tf`: the bucket's lock settings, the extender's key, and a wider watcher key.
- The platform chart: a second CronJob of the lock extender.
- `infra/scripts/b2_key_watcher.py` and its pinned set, which also holds the check that both buckets keep the same retention.
- `cellctl` and the backup Job's collector: the set, the check and the checked time for each cell.
- The chart's admission policy for `cellctl`: a second item in the backup Job's collector volume and one more key in the cell's Secret. The rights of `cellctl` do not change.
- One chart switch, `mediaEdge.collect`, replaces the list `mediaEdge.collectCells`. Two values, `evictCells` and `evictAllCells`, select the cells that evict. `recordedLosses` lists the originals that an operator recorded as lost.
- The cell's media store: it records when the store confirmed an original, and evicts only originals from before the checked time.
- `add-cloud-media-store` and `add-original-retention-choice`: their texts on eviction and on the list of collecting cells.
- The runbooks for key custody, the media edge and cell deletion.
- Storage cost: a hidden or replaced version stays until its lock ends.
