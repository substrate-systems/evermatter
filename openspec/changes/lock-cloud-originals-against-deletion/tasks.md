## 1. Prove the provider

- [ ] 1.1 On a disposable bucket created without a lock, with a one-day retention: turn the lock on; set the default retention; upload a small and a large file with a key that holds only `readFiles` and `writeFiles`; read when their locks end; let the extender lock a file from before; try to delete with a key that holds every capability; hide a name and upload over another; read both by version ID; confirm that the lifecycle rule deletes them after the lock ends. Record the results here.
- [ ] 1.2 On the same bucket, confirm that a Terraform plan after the API call shows a change in place, and that a plan before it shows a replacement that `prevent_destroy` refuses.

## 2. Bucket, key and job

- [ ] 2.1 Add the lock and default retention to the media bucket, with a check that R is at most the backup bucket's. Add the media extender key.
- [ ] 2.2 Let the chart run the extender for a list of buckets, one CronJob, service account and Secret each. Keep the backup job's rendered output unchanged.
- [ ] 2.3 Add the new secret destination and its steps to the runbooks.

## 3. Watch

- [ ] 3.1 Check media locks with separate alerts, and count replaced versions. Pin the new bucket settings.
- [ ] 3.2 Test each alert, and a deleted cell that raises none.

## 4. Cell

- [ ] 4.1 Add the regular check and the return of a hidden or replaced original. Test hidden, replaced, gone and unreachable, and a restart in the middle.
- [ ] 4.2 Report the two counts and alert on them.

## 5. Release

- [ ] 5.1 Apply 2 and 3 in the order of D5. Record the first complete run and a watcher run without a missing or short lock.
- [ ] 5.2 On a test cell, evict an original, hide its name with a separate key, and see it return.
- [ ] 5.3 Turn eviction on. Record the outcome check: a delete with the account's own key is refused.
- [ ] 5.4 Update the time that the deletion runbook states for a released original.
