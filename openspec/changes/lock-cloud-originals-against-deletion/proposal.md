## Why

An evicted original has one place left: its version in the media bucket. The versions there carry no lock, so the design rests on who holds a key that can delete. The backup bucket already uses a stronger rule: a compliance lock that no key can lift, kept ahead by a daily job. Originals deserve the same rule before eviction is used widely.

## What Changes

- The media bucket gets Object Lock with a default retention in compliance mode.
- The lock extender of `lock-cloud-backups-against-deletion` also runs for the media bucket, with its own key.
- The key watcher checks the media bucket's locks, and counts versions that a newer upload under the same name replaced.
- A cell asks regularly for each original that left its volume. When the name no longer answers, the cell reads the version back while the lock still holds it, and stores it again.
- Eviction stays off for Cloud cells until the lock, the extender, the watch and the check run.

## Capabilities

### New Capabilities

- `cloud-media-lock`: how long a stored original survives any key, who keeps that time ahead, and how a hidden original comes back.

### Modified Capabilities

None. `add-cloud-media-store` D7 and `collect-released-media` keep their contracts: a released version is still hidden by the edge and deleted by the lifecycle rule, now after its lock ends.

## Impact

- `infra/terraform/durability/media.tf`: the bucket's lock settings and one key.
- The platform chart: a second CronJob of the lock extender.
- `infra/scripts/b2_key_watcher.py` and its pinned set.
- The media store in the cell: the regular check.
- The runbooks for key custody, the media edge and cell deletion.
- Storage cost: a hidden or replaced version stays until its lock ends.
