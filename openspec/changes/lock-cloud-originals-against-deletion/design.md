## Context

- Every original is written through to the media bucket. Eviction frees the volume, and the bucket then holds the only bytes (`add-cloud-media-store` D1, D3).
- The bucket keeps versions. The edge hides a released name, and one lifecycle rule deletes a hidden or replaced version after the media grace (`collect-released-media` D2).
- No running service holds a key that deletes a version. A key with `writeFiles` can still hide a name or upload over it, and the lifecycle rule then deletes the original. A key with `deleteFiles` can delete it at once.
- The backup bucket has a compliance lock, and the lock extender keeps it ahead (`lock-cloud-backups-against-deletion` D2).
- A read by version ID still returns a hidden version's bytes (`collect-released-media` task 1.1).

## Goals / Non-Goals

**Goals**
- No key, the account owner's included, can destroy an original that has left its volume within the margin M of the last extension.
- A hidden or replaced original that a cell still references comes back within the margin, without a person.
- Cell deletion and the release of single originals still complete by themselves.

**Non-Goals**
- Protection against the closure of the storage account, or the loss of the provider. A person who can sign in as the account owner can close the account, and that deletes locked files too. The backups have the same limit. `add-cloud-media-store` D7 lists what reopens a copy at another provider.
- Confidentiality. Cells encrypt originals before upload.
- Originals still on a volume. The volume and its backup cover them.

## Decisions

### D1. A compliance lock on the media bucket

The bucket gets Object Lock with a default retention of R days in compliance mode. The provider applies it to every upload, so the edge, its keys and the cells do not change.

R is at most the backup bucket's R. A deleted cell's media then leaves no later than its backups, and the dates that a deletion states stay true.

An installation can have a media bucket from before this change. The Terraform provider replaces a bucket when its lock flag changes (version 0.15.0, `ForceNew`), and the storage API turns the lock on in place. So on such an installation one API call, `b2_update_bucket` with `fileLockEnabled`, comes first. Then the configuration states the lock as enabled and adds the default retention, which Terraform changes in place. The bucket's `prevent_destroy` refuses a plan in the wrong order.

What the provider documents ([Object Lock](https://www.backblaze.com/docs/cloud-storage-object-lock), [b2_update_bucket](https://www.backblaze.com/apidocs/b2-update-bucket)):
- An existing bucket accepts the lock, and the lock can never be turned off.
- No user can delete a version in compliance mode or shorten its lock. The lock can be extended.
- The default retention covers later uploads only. A version from before needs its own lock.
- A new upload under the same name is accepted, and the earlier version keeps its lock.
- A key with `writeBucketRetentions` can change the default later. Versions already locked keep their lock.

Confirmed earlier on a locked bucket (`automate-cell-storage-deletion` D2): a key with `writeFiles` can hide a locked version, a delete is refused while the lock holds, and the lifecycle rule deletes the hidden version once the lock ends.

Not documented, and task 1.1 shows: that the default applies to an upload by a key without retention rights, and when the lock of a large file starts.

Rejected:
- **A new bucket with the lock, for an installation that has one already.** Every key and pin that names the bucket would change with it.
- **A copy in a second account.** The copy follows hides, or it never follows a deletion. If it follows them, a foreign hide or an upload over the name reaches the copy too, and needs the same margin and the same alert as the lock. It also needs another account, a second set of keys, and a state in which the copy lags. It adds protection against the loss of the account only.
- **Governance mode.** A key with the bypass capability can lift it.
- **A lock without an extender.** The lock runs from the upload, so an old original has none left.

### D2. The existing extender, run a second time

A second CronJob runs the same program for the media bucket: same image, namespace rules, margin M and window W, with its own service account and its own Secret. Its key is limited to the media bucket and holds the extender's five capabilities. It cannot read, write, hide or delete a file.

The two jobs start at different times. One failed job leaves the other's locks in order.

Versions that were in the bucket before the lock have none. The extender counts a version without a lock as due, so its first complete run locks them.

The key can set a lock far ahead. Such a version stays longer than wanted, and the watcher reports it. The cell's content keys are destroyed at its deletion, so the bytes stay unreadable.

### D3. The watcher checks the media bucket too

- The watcher checks the lock of each current media version as it does for backups, with separate alerts: missing, short, long, unknown.
- It already counts hides outside deleted cells. It now also counts versions that a newer upload under the same name replaced, in the same window.
- The pinned settings of the media bucket gain the lock and its default retention. A key that weakens the default then raises the settings alert. The extender locks what was uploaded meanwhile.

### D4. A cell asks for its evicted originals

A slow attacker can stay below the hide budget. Only the cell knows which originals it still references, so the cell checks them.

- In the background pass, the cell sends a HEAD for the recorded version of each evicted original. The whole set is asked at least every seven days, a few at a time, after user work.
- When the edge answers that the name is hidden or shows another version, the cell reads the recorded version by its ID, verifies its digest, puts it on the volume and offloads it again as a new version.
- When the version itself is gone, the cell records the original as lost and reports a count. It never removes the page or the reference.
- An unreachable edge is no finding. The pass stops and tries again later.
- The cell reports two counts with its health: originals brought back, and originals lost. Either one above zero raises an alert to the operator.

Seven days plus the watcher's hourly run stay well below M.

### D5. Order

1. A disposable bucket proves the provider's behaviour (task 1.1).
2. The API call turns the lock on. Terraform then sets the default retention and creates the extender's key, and the watcher gets its new pins in the same step.
3. The media extender completes one run. The watcher reports no missing and no short lock.
4. The cells run a release with the check of D4.
5. Eviction is turned on.

Object Lock cannot be turned off again. Before step 5, going back means no more than leaving the lock in place. After it, going back means `eviction_enabled: false`; the drain then brings no file back by itself, and reads keep hydrating.

## Risks / Trade-offs

- **[A key hides names, and nobody reacts within M]** → The hide count, the cell's own check, and the return of the original without a person.
- **[The extender stops for weeks]** → The watcher reports a short lock from outside the cluster, while at least M minus one day remains.
- **[A released original stays longer]** → It stays until its lock ends, at most R plus one day. Its name is hidden at once. The deletion runbook states the time.
- **[An unwanted large upload cannot be deleted early]** → The edge's limits per cell bound it, and the storage meter shows it.
- **[The storage account is closed or unpaid]** → Not covered. See Non-Goals.

## Migration Plan

The order of D5. An older cell release ignores the lock and needs no change for it. It lacks the check of D4, so eviction stays off for the fleet until every cell runs the new release.

## Open Questions

Task 1.1 can change D1 and D2. It runs before the Terraform step.
