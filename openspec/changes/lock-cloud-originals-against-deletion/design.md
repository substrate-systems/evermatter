## Context

- Every original is written through to the media bucket. Eviction frees the volume, and the bucket then holds the only bytes (`add-cloud-media-store` D1, D3).
- The bucket keeps versions. The edge hides a released name, and one lifecycle rule deletes a hidden or replaced version after the media grace (`collect-released-media` D2).
- No running service holds a key that deletes a version. The edge's key holds `writeFiles`, which can hide a name or upload over it. The lifecycle rule then deletes the original.
- `lock-cloud-backups-against-deletion` D2 designs the same protection for the backup bucket: a compliance lock, and an extender that keeps it ahead. The chart ships that extender switched off.
- `cellctl` lists each media cell's prefix with its own list-only key once per backup. The edge has no part in that listing (`add-cloud-media-store` D10).
- Each backup of a cell on the collect list holds a media manifest: the pairs of name and version that the vault references. The first backup after 02:00 UTC also prunes, reads the manifest of every retained snapshot and collects released names (`collect-released-media` D5). A cell off the list writes no manifest and never releases a name.
- A read by version ID still returns a hidden version's bytes (`collect-released-media` task 1.1).

## Goals / Non-Goals

**Goals**
- No key, the account owner's included, can destroy a stored original within the margin M of the last extension.
- An operator learns within two backups that the bucket no longer shows an original as its cell references it. The word comes from a listing that the edge does not touch.
- Cell deletion and the release of single originals still complete without an operator step.

**Not covered**
- **Closure of the storage account, or the loss of the provider.** A person who can sign in as the account owner can close the account, and that deletes locked files too. The backups have the same limit. `add-cloud-media-store` D7 lists what reopens a copy at another provider.
- **An edge that stores other bytes under the right name.** The check of D4 compares names and versions. The checksum beside a version is written by the edge itself, so only a read by the cell finds wrong bytes. An original that such an edge received and that was then evicted is lost.
- **A captured `cellctl` that hides slowly.** It holds the key that signs the edge's credentials, so it can hide or replace a name through the edge, and it can withhold the alert of D4. The locks still hold. The watcher runs outside the cluster and counts every hide and replaced version, but it alerts only above its budget.
- **References outside the check.** The check covers what the newest backups reference. It does not cover a version that only an older snapshot names, or a name that the collection keeps back.
- **The media key.** Without its content key an original is unreadable. A database role that can overwrite the key bundle in the cell's row can destroy that key, and only a backup of the control database brings it back. A lock on the bucket does not help. `cloud-cell-key-custody` owns that risk.
- **Confidentiality.** Cells encrypt originals before upload.
- **Originals still on a volume.** The volume and its backup cover them.

## Decisions

### D1. A compliance lock on the media bucket

The bucket gets Object Lock with a default retention of R days in compliance mode. The provider applies it to every upload, so the edge, its keys and the cells do not change.

R, M and W have one value each for both buckets. The buckets live in separate Terraform roots, so neither root can check the other. The watcher's pinned set holds both, and the watcher refuses a set in which the two retentions or margins differ. A deleted cell's media then leaves no later than its backups, and the dates that a deletion states stay true.

An installation can have a media bucket from before this change. The Terraform provider replaces a bucket when its lock flag changes (`ForceNew`, in the pinned version 0.12.1 and in 0.15.0). The storage API turns the lock on in place. So the order on such an installation is:
1. The operator calls `b2_update_bucket` once with `fileLockEnabled`, using a key that lives for this step only and holds `writeBuckets` and `writeBucketRetentions`. The provider does not limit such a key to one bucket. So the operator compares the bucket ID with the pinned one before the call, and deletes the key after it.
2. The configuration then states the lock as enabled and adds the default retention, which Terraform changes in place.

The call comes before the merge of the configuration. Between the two, every plan of the durability stack fails, because `prevent_destroy` refuses the replacement, whichever of them comes first. So the merge follows the call on the same day, and no other change of that stack is planned between them.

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

If an existing bucket refuses the default retention, the extender alone sets every lock. A new version then has no lock until the next daily run, and the watcher's budget for missing locks must allow that day. The checked time of D5 must then also wait for an extender run after the upload, or a cell could evict an original before its first lock. If this happens, D1, D3 and D5 change before the Terraform step.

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

**Every media cell collects.** The check needs the manifest that a collecting cell's backup writes. So every cell that holds a store collects, and one switch, `mediaEdge.collect`, replaces the list of collecting cells. It is on by default. Turning it off stops all collection and every check. An operator who turns the edge off drains every cell first, then turns `collect` off, then the edge. A media cell that did not collect would also keep released originals for ever.

**The set.**
- `cellctl` already lists the cell's prefix after each backup. From that listing it now also makes one digest of 8 bytes for the name and version of each **current** upload.
- The set carries the ID of the snapshot whose backup it followed. A failed listing removes the set.
- The set is one more key in the cell's Secret, beside the collector's credential. Only the backup Job mounts it, through the volume that it already has. A change of that key restarts no cell.
- The admission policy allows that volume exactly one item today. It must allow this second item, for a backup Job only, and list the key among the backup's media keys. The policy ships before `cellctl` renders the item, because a refused Job is a missing backup.
- A set holds at most 100,000 originals, which is 800 kB of the 1 MiB that a Secret may hold. Above that the result is unknown, and the log says so.

**The comparison.** It runs in every backup, before a collection. The Job writes its own manifest each time, so the check adds one read of an older manifest.
- The Job reads the manifest of the snapshot that the set names. It takes the pairs that both this manifest and its own manifest reference. Those uploads are older than the listing, so the listing must show them.
- It counts the pairs whose digest is not in the set. Such an original is hidden, replaced, deleted or was never stored. The Job reports the count and one digest over the missing pairs in its own result line, without a name.
- `cellctl` raises an alert when the count is above zero. The alert receiver mails only a change of state, so `cellctl` closes the alert and raises it again when that digest changes and the count is above zero. It keeps the last digest that it reported, and the checked time of D5, under keys of their own in the row's `custody_observation`, and carries them over in each pass. So a restart of `cellctl` loses neither, and `cellctl` needs no right to read a Secret. A failed check never fails a backup.
- When the set, either manifest or the result line is missing, or the set names a snapshot that is gone, the result is unknown. Three unknown results in a row raise their own alert.

**A stopped cell** makes no backups, apart from one before a planned move. Its last collection ends no later than the deadline of its last backup Job. `cellctl` lists its prefix once a day and raises the same alert for a hide or a second upload that is later than that. The markers and uploads carry their own time, so the rule needs no stored state.

The listing is up to one backup old, so the alert comes at the second backup after a hide, at the latest. That is two to three hours on a cell with hourly backups, and two days on a cell with one backup a day.

**Bringing an original back.** M is the time to react. While the lock holds, the cell still reads the version by its ID, so its owner sees no difference.
- *Hidden name.* The operator removes the hide marker with the rescue key (`collect-released-media` D4). The version is current again under the same ID, so every snapshot stays right.
- *Replaced version.* The operator hides the name, so the extender stops renewing the foreign version. The operator extends the original by its ID past the end of the foreign lock. When that lock has ended, the operator deletes the foreign version, if the lifecycle rule has not, and the hide markers. The original is then current again under its old ID, with no step in the cell. The key for this is limited to the media bucket, lives for the repair only and holds `listFiles`, `writeFiles`, `readFileRetentions`, `writeFileRetentions` and `deleteFiles`. The operator reads the end of the foreign lock before setting a date, because nobody can shorten it. Task 1.1 proves each step.
- *Gone version.* The runbook looks for the bytes in the volume and in older backups. If the cell still holds them, it stores the original again by itself (task 5.1). Otherwise the operator records the loss. Nothing removes the page or the reference. The operator adds the digest of the lost name and version to `mediaEdge.recordedLosses`, and `cellctl` adds it to the cell's set. The count can then return to zero, and one lost original does not stop the cell's eviction for ever. A digest that is recorded wrongly hides a real loss from the check, and the owner pays for that. So the operator records one only after the cell shows that it no longer holds the bytes.
- *Keys after a find.* The operator always replaces both the provider key of the edge and the signing key. A name can be hidden or replaced with the provider key, or with a credential that the signing key made: a cell's, or its backup Job's. The edge's log never decides which key stays, because the edge can be the attacker.
- *No entered part gets a new key.* The edge and `cellctl` get a reviewed image first. An entered cell gets Substrate's manual suspension, which stops it until the operator lifts it. Its owner has no service meanwhile. Nothing less shuts a cell out: Substrate computes a hand-written `desired_state` again, and a cell off the edge's list or with a raised number gets its next credential. A move or an export of that cell would start a Job with a credential, so none may be planned.
- *When the old credentials end.* The edge and `cellctl` read the signing key only when they start, so the operator restarts both. In the first pass after its restart, `cellctl` writes every media cell a new credential (task 4.2). Until then a cell cannot read evicted originals.

Rejected:
- **The cell asks the edge for its evicted originals.** A compromised edge answers that all is well.
- **`cellctl` compares the number of hidden names with the number that the collection hid.** An edge that hides one name in place of another keeps the numbers equal.
- **A list key in the cell.** A bucket key cannot be limited to one cell without a key per cell, and it would show every cell's names.
- **A ConfigMap for the set.** `cellctl` may write ConfigMaps only by fixed name in its own namespace, and that rule would have to open for every cell namespace.

### D5. A cell evicts only what a check has covered

**The checked time.** When a check counts zero, `cellctl` writes the capture time of the set's snapshot into the cell's store policy, as `evict_stored_before`. The cell evicts an original only if its store confirmed it before that time. The cell takes that time after it published the reference, so every such original was in the manifest that the check compared.
- Without that key a Cloud cell evicts nothing. So a new cell, a stopped cell and a cell with an unknown result need no rule of their own. None of them holds back another cell.
- An older release does not know the key and would evict without a check. So `cellctl` turns eviction on only for a cell whose image has this rule, in the same render as the image. A rollback turns it off.
- An unknown result leaves the time where it is, so nothing newer leaves the volume.
- A count above zero removes the time until a later check counts zero.
- A restore from an older snapshot removes it too.
- No result changes `eviction_enabled`, because the drain needs that key on (`add-cloud-media-store` D12), and an operator wants the drain most after an attack. `cellctl` therefore renders it on for every such cell whose store is turned off, selected or not. The drain itself needs no checked time.
- The other six values below go to every cell that has a store or still holds evicted originals, whatever its selection or image. A read and a drain bring an original back only within the hydration capacity, and without those values both fail.
- They get a floor too, `upload_floor_bytes`. A Cloud cell has none today, so originals that come back to stay could fill the volume, and then no note can be saved. Below the floor the cell refuses an upload or a read-back as busy, and notes still save.

The cell records when its store confirmed each original. An original from before this release has no such time and counts as confirmed at the start that finds it.

This wait also covers what the minimum idle age does not. That age counts from the last owner read, and an original that nobody has opened has none.

**Imports in windows.** An original that waits for its check cannot make room yet. The cell reports its bytes with the job-pinned bytes (`add-cloud-media-store` D12), so the sender waits. Today the sender stops after two hours without a new window, and a rerun goes on from there. The time that it waits for a check must not count towards that limit, because a check can take longer. One window therefore takes at least the time of two backups. On an empty 20 GiB volume with hourly backups, windows reach about 5.5 GiB and 100 GB takes about two days. Notes and indexes on the volume make the windows smaller, and with one backup a day the same import takes a month or more.

**Which cells.** `evictCells` lists the cells that evict, and `evictAllCells` selects every cell. The list is empty and the switch is off by default, so no cell evicts. One cell evicts first. Its hydration records confirm or change the values before the others follow.

| Key | First value |
| --- | --- |
| `eviction_enabled` | `true` for the selected cells |
| `eviction_target` | 0.7 |
| `eviction_margin` | 0.1 |
| `minimum_idle_seconds` | 1,209,600 (14 days) |
| `max_temporary_bytes` | 5,637,144,576 (5.25 GiB), as confirmed in `add-cloud-media-store` |
| `max_hydrations` | 1, as confirmed there |
| `upload_floor_bytes` | 536,870,912 (0.5 GiB) |

**Small volumes.** The largest file that a store accepts is a quarter of the volume. The hydration capacity is taken out of the room for an import, and 5.25 GiB leaves a 10 GiB volume none. So `max_temporary_bytes` is an upper limit. The cell uses a quarter of its volume plus 0.25 GiB when that is smaller, but never less than its largest evicted original. A volume can become smaller after an original left it, and that original must still come back. The cell works the limit out itself, so a grown volume needs no new policy. An older release does not know the limit and uses the full value.

The digest holds the policy that `cellctl` renders for that cell. So changing the selection restarts only the cells that it adds or removes, in their windows. Setting or changing one of the other six values restarts every cell that gets them once, in its window. The checked time is not part of the digest. It moves with each backup and restarts no cell.

Rejected:
- **A fixed wait of some days after the upload.** Unknown results could outlast it, and an import would wait days for each window.
- **`cellctl` switches `eviction_enabled` by the last result.** An unknown result would leave eviction on, and a count above zero would stop the drain.

### D6. Order

1. The backup extender runs, and its watch is clear.
2. A disposable bucket proves the provider's behaviour (task 1.1).
3. The runbooks and the deletion texts state the new dates.
4. The API call turns the lock on. Terraform then sets the default retention and creates the two keys. The watcher gets its new key and pins in the same step.
5. The media extender completes one run. A complete watch shows no unknown, missing or short lock.
6. The release with D4 and D5 runs. Each media cell's check starts to report.
7. The policy turns eviction on for one named cell, and later for all.

Storing originals does not wait for this order. While eviction is off, every original also stays on its volume. So the fleet switch of `add-cloud-media-store` task 6.3 may come at any point, with eviction off. Imports larger than the volume wait for step 7, because they need eviction to make room (`add-cloud-media-store` D12).

**Going back.** Object Lock cannot be turned off again. Before step 7, going back means leaving the lock in place. After it, taking a cell off the selection stops further eviction while its store is on, and reads bring evicted originals back to stay while the volume has room above the floor. Turning its store off starts the drain, also for a cell that is off the selection. On an image without the rule of D5 the drain waits for the update, because eviction is off there. Its originals stay readable. For a cell that stores more than its volume holds, this is a one-way door: its originals do not fit any more, and only a larger volume brings them all back.

## Risks / Trade-offs

- **[Nobody reacts within M]** → The alert comes again when the set of missing originals changes, not with each backup. The watcher counts the same hides from outside the cluster and alerts above its budget. A single hide that nobody answers is lost after M, so the runbook asks for an answer on the day of the mail.
- **[The extender stops for weeks]** → The watcher reports a short lock while at least M minus one day remains.
- **[A captured `cellctl` hides or replaces names and withholds the alert]** → It cannot shorten a lock or delete a version. It can hide or replace a name through the edge (see "Not covered"). The watcher does not depend on it and alerts above the budget.
- **[A released original stays longer]** → Its name is hidden once no retained backup references it, as today. From then its lock keeps it for at most R plus one day more. The deletion runbook states both times.
- **[A broken or captured cell fills the bucket, and the lock keeps the bytes]** → The extender renews current uploads until somebody hides them, so the cost runs on until then and at most R plus one day after. The physical meter alerts when a cell's stored bytes pass its headroom, and the manual suspension of D4 shuts the cell out. When its credential may have been copied, the operator raises the cell's credential number too. The price of the bytes is small beside a lost original, so no daily limit is added.
- **[The admission policy and `cellctl` disagree on the new item]** → The backup Job is refused. The policy ships first, and a test renders the Job against it.
- **[The storage account is closed or unpaid]** → Not covered. See "Not covered".

## Migration Plan

The order of D6. An older cell release ignores the lock and needs no change for it. Its backups give no result line for the check. `cellctl` reads that as "no check", which is no finding and moves no checked time. It also keeps eviction off on such a cell (D5).

## Open Questions

Task 1.1 settles the three open points of D1 before the API call on a real bucket.
