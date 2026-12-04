## Why

Any credential that writes a Cloud cell's backups can also delete them:
- each cell's object-store key has `deleteFiles`;
- the controller's parent key has `deleteFiles`, and it can create more keys;
- the Cloud bucket has no Object Lock.

So one compromised controller, or one leaked key, can destroy every tenant's backups, and no one can recover them. The recovery and database buckets already use Object Lock. The cluster snapshot bucket already uses a write-only upload key. The Cloud backups have neither.

## What Changes

- **Backups move to a dedicated bucket with Object Lock in compliance mode.** The import and export staging objects stay in the existing bucket, so the lock does not hold them.
- **Daily extensions keep a 23-day lock margin.** A long-lived restic pack can be near expiry when an attacker hides it. The daily job extends due versions before they reach the margin. A hide leaves the version locked until its recorded deadline. Missed runs can reduce the time left to recover, so the watcher alerts when a lock falls below the margin. The job refuses dates more than 31 days ahead.
- **A delete hides a backup; it does not remove it.** Restic's `forget` and `prune` keep their behaviour: they hide the packs they no longer need. Every hidden version stays until its lock expires. A bucket lifecycle rule removes it after that, and no running service holds a credential that can do so sooner.
- **No running service can shorten the lock.** Compliance mode cannot be shortened or removed by any key, the account owner's included, until each version's retention ends.
- **Recovery from a mass deletion is a runbook procedure.** The procedure restores a cell's repository from its hidden versions.
- **Cell deletion follows the lock.** A deleted cell's backup versions expire when their retention ends. The deletion record states that date, as `make-cloud-cells-operator-resistant` D2 requires.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `cloud-platform-operations`: a new requirement that cell backups survive a compromised credential.

## Impact

- **Terraform:** the locked backup bucket and its lifecycle rule, in the cell-data account. Key creation moves to the key custodian of `contain-cloud-controller-compromise` D9.
- **cellctl:** the repository location and the migration of existing repositories. The key custodian of `contain-cloud-controller-compromise` D9 creates the per-cell keys for the new bucket.
- **Runbooks:** recovery from a mass deletion, and the stated expiry of deleted cells' backups.
- **Cost:** storage of hidden versions for the retention period (task 1.2 measures it).

**Not changed:** the backup format, the backup schedule and restic's retention policy.
