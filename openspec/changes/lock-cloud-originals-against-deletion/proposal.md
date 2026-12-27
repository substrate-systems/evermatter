## Why

An evicted original has one place left: its version in the media bucket. The versions there carry no lock, so the design rests on who holds a key that can hide or delete. The backup bucket uses a stronger rule: a compliance lock that no key can lift, which a scheduled job extends (`lock-cloud-backups-against-deletion`). Originals need the same rule before eviction is used widely.

A lock only gives time. Somebody must also learn that a name was hidden, from a source that the media edge does not control.

## What Changes

- The media bucket gets Object Lock with a default retention in compliance mode.
- The lock extender of `lock-cloud-backups-against-deletion` also runs for the media bucket, with its own key.
- The key watcher checks the media bucket's locks, and counts versions that a newer upload under the same name replaced.
- Each backup checks every stored original that it references against `cellctl`'s own listing of the bucket. A reference that the listing does not confirm raises an alert, and a runbook brings the original back within the margin.
- The media edge gets a daily upload ceiling for each cell, because a locked upload cannot be deleted early.
- Eviction stays off for Cloud cells until the lock, the extender, the watch, the check and the ceiling run.

## Capabilities

### New Capabilities

- `cloud-media-lock`: how long a stored original survives any key, who extends that time, and how a hidden original is noticed.

### Modified Capabilities

- `cloud-media-collection`: a hidden or superseded version now stays until its lock ends as well as the grace.

The active changes `add-cloud-media-store` and `automate-cell-storage-deletion` say that the media bucket has no lock. This change corrects their text.

## Impact

- `infra/terraform/durability/media.tf`: the bucket's lock settings, the extender's key, and a wider watcher key.
- The platform chart: a second CronJob of the lock extender.
- `infra/scripts/b2_key_watcher.py` and its pinned set.
- `cellctl` and the backup Job's collector: the check of references against the listing.
- The media edge: the daily ceiling.
- The runbooks for key custody, the media edge and cell deletion.
- Storage cost: a hidden or replaced version stays until its lock ends.
