## 1. Check the provider

- [ ] 1.1 On two disposable buckets in two accounts, record: a small and a large file keep name, size and file info; an existing file is copied; the source key and the first account's owner key cannot delete a copy; a copy that arrives under a hidden name; the lifecycle rule deletes a hidden copy. Evidence: the results in D1, D3 and D4. Stop the change if a copy does not keep its name.

## 2. The edge

- [ ] 2.1 Add the optional second provider client and the `x-exomem-copy` header. Evidence: tests for present, absent, other size, other digest and no second bucket.
- [ ] 2.2 Read from the copy when the first bucket has lost the version. Evidence: a test for the whole file and one for a range.
- [ ] 2.3 Add the daily pass and its report. Evidence: tests for a marker, a vanished name, a failed pass and a missing copy.

## 3. The cell

- [ ] 3.1 Add `require_copy` to the store policy and to the last check before eviction. Evidence: with the policy, no copy means no eviction; an eviction and a read of the original work once the copy exists.

## 4. Operations

- [ ] 4.1 Add the copy bucket, the keys and the replication rule to Terraform. Evidence: the plans add only these.
- [ ] 4.2 Add the edge's second key and the policy to the chart, and the alerts. Evidence: chart tests with and without the second bucket.
- [ ] 4.3 Pin the keys, bucket settings and rule in the key watcher, and count hide markers in the copy. Evidence: a watcher test for each.
- [ ] 4.4 Write the runbook for missing copies, for a rescue in both buckets and for a lost first bucket. Evidence: a rescue in both buckets on disposable buckets.

## 5. Go live

- [ ] 5.1 Follow the migration plan for one cell. Evidence: the count of objects without a copy is 0; one original is evicted and opened again; one deletion reaches the copy.
- [ ] 5.2 Turn eviction on for the other cells with a store. Evidence: the policy value of each cell and no alert for a day.
