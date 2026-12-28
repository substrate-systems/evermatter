## 1. Prove the provider

- [ ] 1.1 On a disposable bucket created without a lock, with a retention of three days or more (the extender refuses less with its smallest margin and window): turn the lock on; set the default retention; upload a small and a large file with a key that holds only `readFiles` and `writeFiles`; read when their locks end; let the extender lock a file from before; try to delete with a key that holds every capability; hide a name and upload over another; read both by version ID; confirm that the lifecycle rule deletes a hidden version after its lock ends. Then bring a replaced version back as D4 says: hide the name, extend the original by its ID, delete the foreign version and the markers after the foreign lock ends, and see the original current under its old ID. Record the results here. Settle the open points of D1. Confirm that the one-time key of D1 cannot be limited to one bucket.
- [ ] 1.2 On the same bucket, confirm that a Terraform plan after the API call shows a change in place.

## 2. Bucket, keys and job

- [ ] 2.1 Add the lock and default retention to the media bucket, with R from the same documented value as the backup bucket's. Add the media extender key and the watcher key that reads retentions. Merge after the API call.
- [ ] 2.2 Let the chart run the extender for a list of buckets, one CronJob, service account and Secret each. Keep the backup job's rendered output unchanged.
- [ ] 2.3 Add the new secret destinations and their steps to the runbooks.

## 3. Watch

- [ ] 3.1 Check media locks with separate alerts, and count replaced versions. Pin the new key and bucket settings. Refuse a pinned set in which the two buckets differ in retention or margin.
- [ ] 3.2 Test each alert, a key that cannot read retentions, and a deleted cell that raises none.

## 4. The check of references

- [ ] 4.1 Chart: admit the second item of the collector volume for a backup Job and the new Secret key, with enforced pod templates and without. Test that a Job of the release before is still admitted, and that no other Job may name the key. Ship it before 4.2 renders the item.
- [ ] 4.2 `cellctl`: let every cell with a store collect, and replace `collectCells` with the switch `collect`, in the chart's checks too. Update the runbook's steps for collection and for turning the edge off. Make the stamped set from the existing listing, write it to the cell's Secret, read the result line, and raise the two alerts. Raise the first again when the digest of the missing pairs changes, keep the last reported digest and the checked time under keys of their own in `custody_observation`, carried over in each pass, so that a restart of `cellctl` loses neither, and add `mediaEdge.recordedLosses` to the set. Read an older cell's missing line as no check. Test the size limit, a failed listing, a rising count, another original at the same count, a restart between two results and a recorded loss. In the first pass after a start with another signing key, write every media cell's new credential without a restart of the cell; keep a fingerprint of the key's public half to know that it changed. Test that, that a suspended cell gets no pod and no nightly backup Job, and that a cell with these keys still drains.
- [ ] 4.3 Collector: compare the pairs that its own manifest and the set's snapshot both reference, before the collection. Test hidden, replaced, deleted, never stored, uploaded since the listing, a failed prune between the two snapshots, an unknown manifest, a snapshot that is gone and an unreadable set.
- [ ] 4.4 Stopped cells: list once a day, and alert on a hide or second upload later than the last backup plus the Job's deadline. Test that the hides of the last collection raise nothing.
- [ ] 4.5 Write the runbook for a hidden, a replaced and a gone version, and rehearse the first two on the disposable bucket. It says how to find the name and version behind a count, how to replace the provider key and the signing key in D4's order with both restarts and what waits meanwhile, how to set and lift Substrate's manual suspension of a cell, when a loss may be recorded, and to answer on the day of the mail.
- [ ] 4.6 Let the edge print each hide and each upload with the cell and the stored name. Its process sets up no logging today, so its information lines are dropped. Test it through the real entry point. Until that image runs, "Triage a burst of hides" says that a missing line proves nothing.

## 5. Eviction after a check

- [ ] 5.1 Cell: record the time when the store confirmed an original, after its reference is published, also when a stored version is reused. Store the time given to an original without one, so that a restart does not move it. Evict only originals from before `evict_stored_before`, in everyday eviction and in eviction on demand, and evict nothing without that key on a Cloud cell. Count the waiting bytes with the job-pinned bytes, only while eviction is on, and name the check in the sender's wait message. The sender's two-hour limit does not run while only a check is awaited. Once a day, let a cell that may not evict ask the store about the originals that are still on its volume, and store a gone one again; test it with eviction off and after a count above zero. The wait message says that the person can stop and run the import again later. Limit the hydration capacity by the volume and by the largest evicted original. Test a 4 GiB, a 10 GiB and a 20 GiB volume, a restore onto a smaller volume than the one that the largest original left, an original that nobody has read, before and after the checked time, one from before this release, one stored during a rollback, and a sender that waits.
- [ ] 5.2 `cellctl`: write the checked time after a zero, leave it after an unknown result, and remove it after a count above zero or a restore. Add `evictCells` and `evictAllCells`. Render eviction on only for an image that has the rule, and for each such cell whose store is off. Render the other six values for every cell that has a store or evicted originals. Take the digest from the cell's own policy. Test each case, a rollback included, that a changed selection restarts only its cell, and that a new time restarts none.
- [ ] 5.3 Test that a cell drains with a missing original, off the selection and without a checked time. Test a read of an evicted original on a cell off the selection and on a cell that was rolled back. On a volume at its floor, test that a read-back and an upload are refused as busy and that a note saves.

## 6. Texts, before the lock goes on

- [ ] 6.1 State the time that a released original (until no retained backup references it, and then the lock) and a deleted cell's media stay, in `cloud-cell-deletion.md`, `cloud-media-edge.md` and `cloud-key-custody.md`, and correct `infra/terraform/durability/OWNERSHIP.md`.

## 7. Release

- [ ] 7.1 Apply 2 and 3 in the order of D6. Record the first complete run, and a complete watch without an unknown, missing or short lock.
- [ ] 7.2 On a test cell, hide the name of a stored original with a separate key. See the alert, bring the original back by the runbook, and see the next check at zero.
- [ ] 7.3 Turn eviction on for one named cell with the values of D5. Confirm or change them from its hydration records, and then turn it on for all. Record the outcome check: a delete with the account's own key is refused.
