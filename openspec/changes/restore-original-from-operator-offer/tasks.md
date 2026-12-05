## 1. Runtime

- [x] 1.1 Keep one kept copy per digest for `missing` and `corrupt_no_copy` rows of kind `file` and `blob`. Read it as untrusted (regular file, `O_NOFOLLOW`), hash while copying, handle its rows outside the re-hash budget, and remove it only in the sweep through the `originals_restorable` index that replaces `originals_unresolved` (design D1, D6, D9). Verify: tests show a link or wrong-bytes kept copy refused with the vault unchanged; two missing ordinary filings of one digest both restore from one copy; the sweep's query plan uses the new index. It catches a kept copy unlinked or swept before every row it serves restores.
- [x] 1.2 Restore a missing row from a kept copy at the place its filing reads, under the guard (design D2, D3). Verify: tests show a shared pool object restored for both filings in one pass; a suffix-less file restored at its path; a missing member blob written compressed at its path; a retired companion refused with a code and not retried; nothing written when the owner reuses the path. It catches the three faults of the direct write and a blob restored to the pool.
- [x] 1.3 Move a damaged file that hides a good pool object to Trash (design D4); repair a damaged member blob from a kept copy in its compressed form; record `restored` only after read-back and stop retrying after a failed read-back (design D5). Verify: tests show the filing reads the pool object with no kept copy; a damaged blob restored once with one Trash copy; a row that cannot read back keeps a code and is not retried.
- [x] 1.4 Update the owner-facing advice for `missing` in `_fix` to name the operator restore. Verify: the attention finding's text test.

## 2. Offer Job

- [x] 2.1 Add `exomem cell-original-offer` (design D7). Verify: against a local restic repository, the pool object wins over a damaged file at the path, the path is used when no object exists, and nothing matching fails with no kept copy written.
- [x] 2.2 Add the job kind, the kept-copy backup exclude (design D8) and `cloud_restore_manifests.py original-offer-job`, with the Secret, the host-only mount, the affinity and the labels. Check that no admission policy or cellctl observer blocks or deletes the Job; cellctl's scope policy binds only its own service account, so no policy edit is needed. Verify: renderer tests.

## 3. Runbook and proof

- [x] 3.1 Rewrite "Restore one original" in `docs/runbooks/cloud-operator-restore.md` as two blocks with a backup-window check, and add the kept-copy line to `docs/agent-guidance/live-cell.md`.
- [x] 3.2 Rewrite the cloud-rehearsal `original-fixity` mode around the new blocks. Set a short `EXOMEM_ORIGINAL_FIXITY_PASS_SECONDS` on the cell and wait on the server's `last_pass_at`, not an exec'd pass. Seed two filings with the same bytes, then:
  1. delete a suffix-less filed original;
  2. delete the shared pool object;
  3. damage a pooled original;
  4. run the offer Job for each.

  Verify: a dispatched run on the PR's head ends with each row `restored` or `verified`, the unresolved count at 0, no exec in the runbook blocks and no restart. The Job is admitted, writes the kept path the server reads, and block 2's readiness read works.

## 4. Closure

- [ ] 4.1 After merge and the release, sync the deltas into the canonical specs, change the `original-fixity` Purpose sentence about missing originals, and run `openspec archive` with the strict gate before and after.
