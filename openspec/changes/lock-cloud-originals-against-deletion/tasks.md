## 1. Prove the provider

- [ ] 1.1 On a disposable bucket created without a lock, with a retention of three days or more (the extender refuses less with its smallest margin and window): turn the lock on; set the default retention; upload a small and a large file with a key that holds only `readFiles` and `writeFiles`; read when their locks end; let the extender lock a file from before; try to delete with a key that holds every capability; hide a name and upload over another; read both by version ID; extend the replaced version's lock by its ID; confirm that the lifecycle rule deletes them after the lock ends. Record the results here. Settle the open points of D1.
- [ ] 1.2 On the same bucket, confirm that a Terraform plan after the API call shows a change in place, and that a plan before it shows a replacement that `prevent_destroy` refuses.

## 2. Bucket, keys and job

- [ ] 2.1 Add the lock and default retention to the media bucket, with a check that R equals the backup bucket's. Add the media extender key and the watcher key that reads retentions. Merge after the API call.
- [ ] 2.2 Let the chart run the extender for a list of buckets, one CronJob, service account and Secret each. Keep the backup job's rendered output unchanged.
- [ ] 2.3 Add the new secret destinations and their steps to the runbooks.

## 3. Watch

- [ ] 3.1 Check media locks with separate alerts, and count replaced versions. Pin the new key and bucket settings.
- [ ] 3.2 Test each alert, a key that cannot read retentions, and a deleted cell that raises none.

## 4. The check of references

- [ ] 4.1 `cellctl`: make the digests from the existing listing, give them to the next backup Job, read the result line, and raise the two alerts. Read an older cell's missing line as no check.
- [ ] 4.2 Collector: compare the pairs that both manifests reference, before the collection and without its credential. Test hidden, replaced, deleted, never stored, uploaded since the listing, an unknown manifest and an unreadable set.
- [ ] 4.3 Stopped cells: list once a day, and alert on a hide or second upload newer than the last backup.
- [ ] 4.4 Write the runbook for a hidden, a replaced and a gone version, and rehearse the first two on the disposable bucket.

## 5. The ceiling

- [ ] 5.1 Refuse a cell's upload above its daily ceiling with its own code. Test that the original stays on the volume and is stored the next day.

## 6. Texts, before the lock goes on

- [ ] 6.1 State the time that a released original and a deleted cell's media stay, in `cloud-cell-deletion.md`, `cloud-media-edge.md` and `cloud-key-custody.md`, and correct `infra/terraform/durability/OWNERSHIP.md`.

## 7. Release

- [ ] 7.1 Apply 2 and 3 in the order of D6. Record the first complete run, and a complete watch without an unknown, missing or short lock.
- [ ] 7.2 On a test cell, hide the name of a stored original with a separate key. See the alert, bring the original back by the runbook, and see the next check at zero.
- [ ] 7.3 When every media cell has passed the check, turn eviction on with a minimum idle age of four days or more. Record the outcome check: a delete with the account's own key is refused.
