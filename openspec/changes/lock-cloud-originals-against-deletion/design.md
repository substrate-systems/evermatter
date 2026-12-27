## Context

- Every original is written through to the media bucket. Eviction frees the volume, and the bucket then holds the only bytes (`add-cloud-media-store` D1, D3).
- The bucket keeps versions. The edge hides a released name, and one lifecycle rule deletes a hidden or replaced version after the media grace (`collect-released-media` D2).
- No running service holds a key that deletes a version. The edge's key holds `writeFiles`, which can hide a name or upload over it. The lifecycle rule then deletes the original.
- `lock-cloud-backups-against-deletion` D2 designs the same protection for the backup bucket: a compliance lock, and an extender that keeps it ahead. The chart ships that extender switched off.
- `cellctl` lists each media cell's prefix with its own list-only key once per backup. The edge has no part in that listing (`add-cloud-media-store` D10).
- Each backup holds a media manifest: the pairs of name and version that the vault references. The backup Job reads the manifest of every retained snapshot (`collect-released-media` D5).
- A read by version ID still returns a hidden version's bytes (`collect-released-media` task 1.1).

## Goals / Non-Goals

**Goals**
- No key, the account owner's included, can destroy a stored original within the margin M of the last extension.
- An operator learns within two backups that the bucket no longer shows an original as its cell references it. The word comes from a listing that the edge does not touch.
- Cell deletion and the release of single originals still complete without an operator step.

**Not covered**
- **Closure of the storage account, or the loss of the provider.** A person who can sign in as the account owner can close the account, and that deletes locked files too. The backups have the same limit. `add-cloud-media-store` D7 lists what reopens a copy at another provider.
- **An edge that says "stored" and stores nothing.** The check of D4 finds the missing version within two backups. If the cell evicts the original before that, its bytes are gone. D5 therefore sets the minimum idle age above that time. Eviction on demand during an import does not wait for that age, so this gap stays open there.
- **The media key.** Without its content key an original is unreadable. A database role that can overwrite the key bundle in the cell's row can destroy that key, and only a backup of the control database brings it back. A lock on the bucket does not help. `cloud-cell-key-custody` owns that risk.
- **Confidentiality.** Cells encrypt originals before upload.
- **Originals still on a volume.** The volume and its backup cover them.

## Decisions

### D1. A compliance lock on the media bucket

The bucket gets Object Lock with a default retention of R days in compliance mode. The provider applies it to every upload, so the edge, its keys and the cells do not change.

R, M and W have one value each for both buckets. A deleted cell's media then leaves no later than its backups, and the dates that a deletion states stay true.

An installation can have a media bucket from before this change. The Terraform provider replaces a bucket when its lock flag changes (`ForceNew`, in the pinned version 0.12.1 and in 0.15.0). The storage API turns the lock on in place. So the order on such an installation is:
1. The operator calls `b2_update_bucket` once with `fileLockEnabled`, using a key that lives for this step only and holds `writeBuckets` and `writeBucketRetentions`.
2. The configuration then states the lock as enabled and adds the default retention, which Terraform changes in place.

The call comes before the merge of the configuration. Between a merge and a later call, every plan of the durability stack would fail, because `prevent_destroy` refuses the replacement.

What the provider documents ([Object Lock](https://www.backblaze.com/docs/cloud-storage-object-lock), [b2_update_bucket](https://www.backblaze.com/apidocs/b2-update-bucket)):
- An existing bucket accepts the lock, and the lock can never be turned off.
- No user can delete a version in compliance mode or shorten its lock. The lock can be extended.
- The default retention covers later uploads only. A version from before needs its own lock.
- A new upload under the same name is accepted, and the earlier version keeps its lock.
- A key with `writeBucketRetentions` can change the default later. Versions already locked keep their lock.

Confirmed earlier on a locked bucket (`automate-cell-storage-deletion` D2): a key with `writeFiles` can hide a locked version, a delete is refused while the lock holds, and the lifecycle rule deletes the hidden version once the lock ends.

Open until task 1.1:
- The Object Lock page also says that a default retention needs a bucket created with the lock. The API page contradicts it.
- Whether the default applies to an upload by a key without retention rights.
- When the lock of a large file starts.

If an existing bucket refuses the default retention, the extender alone sets every lock. A new version then has no lock until the next daily run, and the watcher's budget for missing locks must allow that day. If this happens, D1 and D3 change before the Terraform step.

Rejected:
- **A new bucket with the lock, for an installation that has one already.** Every key and pin that names the bucket would change with it.
- **A copy in a second account.** The copy follows hides, or it never follows a deletion. If it follows them, a foreign hide or an upload over the name reaches the copy too, and needs the same margin and the same alert as the lock. It also needs another account, a second set of keys, and a state in which the copy lags. It adds protection against the loss of the account only.
- **Governance mode.** A key with the bypass capability can lift it.
- **A lock without an extender.** The lock runs from the upload, so an old original has none left.

### D2. The existing extender, run a second time

A second CronJob runs the same program for the media bucket: same image, namespace rules, R, M and W, with its own service account and its own Secret. Its key is limited to the media bucket and holds the extender's five capabilities. It cannot read, write, hide or delete a file.

The backup extender goes live first (`lock-cloud-backups-against-deletion` task 2.3), so the program has run on the simpler bucket before it runs here. The two jobs start at different times. One failed job leaves the other's locks in order.

Versions that were in the bucket before the lock have none. The extender counts a version without a lock as due, so its first complete run locks them.

A leaked extender key cannot delete anything. It can set a lock far ahead, also on a hidden version, and nobody can undo that. The watcher lists only current versions, so it does not see such a lock on a hidden one. The bytes then stay longer than wanted. For a deleted cell they are unreadable, because its content keys are destroyed.

### D3. The watcher checks the media bucket too

- The watcher checks the lock of each current media version as it does for backups, with separate alerts: missing, short, long, unknown.
- The provider hides a lock from a key without `readFileRetentions`, and the watcher then reads "unknown". So a new watcher key with `listFiles` and `readFileRetentions` replaces the media key that can only list. Its ID enters the pinned set, and its two values replace the old ones in the watcher's environment.
- The watcher already counts hides outside deleted cells. It now also counts versions that a newer upload under the same name replaced, in the same window and against the same budget.
- The pinned settings of the media bucket gain the lock and its default retention. A key that weakens the default then raises the settings alert.

### D4. Each backup checks its references against a listing that the edge does not touch

A slow attacker stays below the watcher's budget. The edge itself is the attacker to plan for, because it holds the only key that writes. So the check must not ask the edge.

Two facts are needed: what the bucket shows, and what the cell references. `cellctl` knows the first, and the backup Job knows the second.

- `cellctl` already lists the cell's prefix after each backup. From that listing it now also makes one short digest of name and version for each **current** upload, and gives the set to the next backup Job in an object that only that Job mounts. A change of that object restarts no cell.
- The Job takes the pairs of name and version that both its own manifest and the previous snapshot's manifest reference. Those uploads are older than the listing, so the listing must show them.
- The Job counts the pairs whose digest is not in the set. Such an original is hidden, replaced, deleted or was never stored. The Job reports the count in its own result line, without a name.
- `cellctl` raises an alert when the count is above zero. The check needs no collector credential, so it also runs for a cell that collects nothing. It runs before the collection, and its failure never fails a backup.
- When the listing, either manifest or the result line is missing, the result is unknown. Three unknown results in a row raise their own alert. A set above its size limit is unknown too, and the log says so.
- A stopped cell makes no backups and hides nothing. For it, `cellctl` lists once a day, and any hide or second upload that is newer than its last backup raises the same alert.

The listing is up to one backup old. A hide is therefore reported at the second backup after it, at the latest.

**Bringing an original back.** M is the time to react. While the lock holds, the cell still reads the version by its ID, so its owner sees no difference.
- *Hidden name.* The operator removes the hide marker with the rescue key (`collect-released-media` D4). The version is current again under the same ID, so every snapshot stays right.
- *Replaced version.* The foreign upload has a lock of its own and cannot be removed. The operator extends the lock of the original version by its ID and repeats that until the cell has stored the bytes under a new name. A snapshot that names the old version stays right for as long as its lock is extended, so this lasts until the last such snapshot is pruned.
- *Gone version.* The runbook looks for the bytes in the volume and in older backups, and otherwise records the loss. Nothing removes the page or the reference.
- The operator also replaces the edge's key, because only that key can hide or replace.

Rejected:
- **The cell asks the edge for its evicted originals.** A compromised edge answers that all is well.
- **`cellctl` compares the number of hidden names with the number that the collection hid.** An edge that hides one name in place of another keeps the numbers equal.
- **A list key in the cell.** A bucket key cannot be limited to one cell without a key per cell, and it would show every cell's names.

### D5. A daily upload ceiling for each cell

An upload into a locked bucket cannot be deleted for R days. The edge has no byte limit for one cell today: the cell itself checks the allowance, and the physical meter only reports afterwards. So a broken or captured cell could fill the bucket at a cost that nobody can stop for R days.

The edge gets a ceiling on the bytes that one cell uploads in a day. The value is configuration, and its first value is the cell's allowance, so an ordinary import within the allowance never meets it. An upload above it is refused with its own code, and the original stays on the volume and is tried again later. The worst cost of one cell is then R times its allowance.

The count lives in the edge's memory and starts again with the edge. A compromised edge ignores it. The physical meter's alert stays the witness for both.

### D6. Order

1. The backup extender runs, and its watch is clear.
2. A disposable bucket proves the provider's behaviour (task 1.1).
3. The edge has the ceiling of D5, and the runbooks and the deletion texts state the new dates.
4. The API call turns the lock on. Terraform then sets the default retention and creates the two keys. The watcher gets its new key and pins in the same step.
5. The media extender completes one run. A complete watch shows no unknown, missing or short lock.
6. The cells run a release with the check of D4, and each media cell has one check with a result of zero.
7. Eviction is turned on. It is one setting for all cells, so every media cell must meet step 6 first. The minimum idle age is at least four days, so that an original has passed the check before it leaves its volume.

Storing originals does not wait for this order. While eviction is off, every original also stays on its volume. So the fleet switch of `add-cloud-media-store` task 6.3 may come at any point, with eviction off.
An import in windows needs eviction to make room (`add-cloud-media-store` D12), so imports larger than the volume wait for step 7.

Object Lock cannot be turned off again. Before step 7, going back means leaving the lock in place. After it, going back means `eviction_enabled: false`: no further original leaves its volume, reads bring evicted ones back, and those copies then stay.

## Risks / Trade-offs

- **[Nobody reacts within M]** → The alert repeats with each backup, and the watcher counts the same hides from outside the cluster.
- **[The extender stops for weeks]** → The watcher reports a short lock while at least M minus one day remains.
- **[A captured `cellctl` hides an alert]** → It holds no key that hides or deletes in the media bucket. The watcher does not depend on it.
- **[A released original stays longer]** → It stays until its lock ends, at most R plus one day. Its name is hidden at once. The deletion runbook states the time.
- **[An unwanted large upload cannot be deleted early]** → D5 bounds it.
- **[The storage account is closed or unpaid]** → Not covered. See "Not covered".

## Migration Plan

The order of D6. An older cell release ignores the lock and needs no change for it. Its backups give no result line for the check, and `cellctl` reads that as "no check" and not as a finding. Eviction stays off until every media cell runs the new release.

## Open Questions

Task 1.1 settles the three open points of D1 before the API call on a real bucket.
