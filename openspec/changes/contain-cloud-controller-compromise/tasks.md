## 1. Key custody (first)

- [ ] 1.1 The operator creates the cell-data member account in the provider's account group and stores its key-creating key and the watcher's list key in BWS. Evidence: the group lists both accounts, and the new account holds only the cell backup bucket and the staging bucket for exports and imports (task 1.4).
- [x] 1.2 Add the key custodian in its own namespace, on the control-plane node (`keyCustodian.nodeSelector`), behind a default-deny NetworkPolicy. It writes only `cell-object-store-key` in cell namespaces and its ConfigMap `exomem-key-custodian-purges` in its own namespace. Add the chart check that keeps it out of every namespace `cellctl` can write. On a platform with one node, the custodian shares that node with the cells (D9 Residual); task 1.6 closes that. Evidence: `test_key_custodian_chart.py` shows that the custodian's namespace is outside the namespace pattern that admission lets `cellctl` write; the K3s Live job shows that `cellctl` cannot patch or read `cell-object-store-key`, and that admission refuses every other custodian write; `test_custodian.py` shows that the custodian creates only the per-cell shape.
- [ ] 1.3 Add the key watcher as a scheduled CI job, with key IDs from Terraform outputs (copied into the watcher's pinned-set secret, not read at run time), `readBucketRetentions`, `readBucketEncryption`, `readBucketReplications`, a heartbeat and its own receiver credential. Evidence: on a disposable bucket, a rogue key, a cloned key, a changed default retention and a deleted watcher key each raise an alert.
- [x] 1.4 After `lock-cloud-backups-against-deletion` task 2.1 creates the locked bucket in the cell-data account, move per-cell key creation for new cells to the custodian, pointed at that bucket; give `cellctl` a staging-bucket key and a list-only backup key, and delete its parent key. Export and import objects move to a staging bucket in the cell-data account. The custodian deletes a deleted cell's key, and hides its prefix only on a signed deletion grant (D9 amendment, `automate-cell-storage-deletion`). For a cell created before the switch, the operator's cleanup script deletes every file version under its prefix in the old bucket, and `cellctl` holds no bucket-wide credential in the old account, only the stored prefix-limited keys of those cells until they migrate. Evidence: no key in the cluster except the custodian's can create keys in either account. `infra/terraform/cell-data/keys.tf` gives `cellctl` only the staging key and the list-only backup key; only `custodian.py` creates keys; `cloud-hosted-retirement.md` records the old controller key as destroyed; and the key watcher's scheduled runs pass, so the provider lists no key in either account outside the pinned set.
- [ ] 1.5 After step 1.4, rotate or revoke what the parent key could actually reach. Terraform state has lived in HCP Terraform since 2026-07-22, so first inspect the legacy state bucket's prior versions; treat any pre-HCP state found there as exposed. Revoke the retired Hosted tunnel token and Access service token through the Hosted retirement disposal, retire the unused legacy state-backend keys, and rotate any other credential that a readable bucket held. Evidence: the inspection result, the revocations, and the key watcher's first clean run with no key outside the pinned set.
- [ ] 1.6 Close the D9 residual on a platform with one node: the chart enforces a placement that keeps every cell off the custodian's node (a taint that no cell tolerates, or anti-affinity) once the platform has a second node, or every cell sets a sandbox `runtimeClassName`. Evidence: a chart test refuses a render that breaks the placement.

## 2. Early checks

- [x] 2.1 Render every cell StatefulSet and Job kind from `cellctl` and list each command, argument vector and environment name. Evidence: the closed sets for D3, checked against the rendered manifests.
- [ ] 2.2 Check that a ValidatingAdmissionPolicy expression can compare environment values with chart-rendered literals for every container and init container, null-safe. Evidence: the K3s Live job admits the rendered set and refuses each forged write.
- [x] 2.3 List every caller of the bearer in the gateway and the cell. Evidence: the dual-accept plan covers each one.

## 3. Cell checks in report mode

- [x] 3.1 Make the gateway proof mandatory behind a report-mode switch, and log the credential that each request used.
- [x] 3.2 Add the grant verifier and the URL destination check to `cell-export` and `cell-import` in report mode, and relay the signed grant from the request rows to their Jobs. `cell-restore` takes the same check when task 4.1 adds it, and restore grants wait for a Substrate restore request flow.
- [x] 3.3 Substrate (separate repository): add the grant key and sign export and import grants on the request rows. Restore grants move to task 3.5.
- [ ] 3.4 Accept a valid gateway proof without the bearer on `/mcp`, `/upload` and `/download`, and bind the owner from the proof (D1 migration step 1). Let the cell start without the token, and let every reader of the cell's own ID, capture's scope included, take it from `EXOMEM_CLOUD_CELL_ID`. Evidence: a rehearsal cell serves a request with only a proof, and refuses a request with neither credential.
- [ ] 3.5 Substrate (separate repository): add a restore request flow and sign restore grants on it, before task 5.1 enforces restore.

## 4. Command pin

- [ ] 4.1 Add `exomem cell-backup` and `exomem cell-restore`, run restic with argument vectors, and render backup and restore Jobs through them. Give `cell-restore` the grant verifier and destination check of 3.2 in report mode, and relay the restore grant from its request row once Substrate has a restore request flow.
- [ ] 4.2 Add the admission rules for the closed pod template, the trust anchors, the cell ID and the minimum release. Move the gateway's public key from its Secret to a chart value, so that the policy pins it as a literal (design, "Tasks 3.1 and 3.2"). Add forged-write cases in the K3s Live job for each field that D3 names. Evidence: each forged write is denied, and every rendered kind is admitted.
- [ ] 4.3 Encrypt owner exports to the grant's recipient, and serve the cell's import recipient on a gateway-authenticated route. Substrate (separate repository): the browser-side key pair, decryption after download, and recipients in the grants.

## 5. Enforcement

- [ ] 5.1 Switch the proof, grant and destination checks to refuse, after a release with no would-be refusals from legitimate traffic. Before the switch, give the cell a current-plus-next verifying key set (or dual signing at the gateway), so that a key rotation does not refuse legitimate traffic. Also before the switch, give the gateway its signing key, and every cell the proof key, whenever the gateway is enabled, not only under artifact transport or an upload list. Move the in-cell rehearsal probes and `scripts/passage_evidence_latency.py` to a path that carries a valid proof (design, "Task 2.3").

## 6. Backup custody

- [ ] 6.1 Generate the backup password in `cell-init`, write the escrow copy, and read the password in `cell-backup`.
- [ ] 6.2 Move existing cells one at a time, owner first, into new repositories with `exomem cell-backup-migrate` (new master key, `restic copy`), together with `lock-cloud-backups-against-deletion` task 3.1. Destroy each platform-wrapped password only after `restic check --read-data` passes and every old snapshot appears by original ID. Evidence: the old platform password opens no snapshot in the new repository, and a rehearsal cell restores from escrow after its volume is deleted.
- [ ] 6.3 Deliver signed mode statements, with their own audience, on the tenant-lock key channel, keep the highest generation on the volume, and refuse a downgrade. Evidence: a forged or replayed standard-mode statement to a locked rehearsal cell produces no operator escrow copy.
- [ ] 6.4 When a cell leaves tenant-locked mode, start an empty repository at the next generation, erase the locked-period password before the root key is re-wrapped, and hide the locked-period repository. Evidence: the operator's escrow copy opens no snapshot from the locked period.

## 7. Retirements and alerts

- [ ] 7.1 After task 5.1, after a release whose logs show no bearer-only request, and once every cell runs the image of task 3.4: retire the bearer key from the gateway, `cellctl` and the chart, and remove the cell's fallback from the proof key to the upload key. Drop the bearer from the cell manifest spec, the scratch restore, `scripts/cell_memory_profile.py` and the import-guidance benchmark worker, and the fleet key from the rehearsal platform (design, "Task 2.3").
- [ ] 7.2 Add the attack-signal evaluator to the access record pipeline, once `make-cloud-cells-operator-resistant` task 2 is in force.

## 8. Egress (later phase)

- [ ] 8.1 Add the platform egress proxy and narrow cell Job egress to it.
