## 1. Per-cell key hierarchy

Batch A implements the code and disposable-sandbox portion of this group.
The task boxes remain open until their stated live evidence and delivery evidence exist.
The real CSI drill passed on 2026-11-06 (design D1). Fleet migration, node-policy observations and live canary inspection remain operator-run evidence.
The media producer and tenant-lock crash recovery remain deferred to their owning implementation groups.

- [x] 1.1 Early check: on a disposable cluster with the pinned hcloud CSI driver, a StorageClass that names a per-namespace node-publish Secret through the provisioner's templates creates, mounts and remounts an encrypted volume. Record the LUKS version that the driver formats. Evidence: the drill output and `cryptsetup luksDump` header version, recorded in design D1.
- [ ] 1.2 Mint a cell root key per cell in cellctl. Wrap it under the platform master key, with the cell ID, purpose and version as additional data. Derive or wrap the volume passphrase, the restic password and, once `add-cloud-media-store` lands, the media key bundle under it. Evidence: unit tests show that two cells' keys differ, that a wrong cell ID fails to unwrap, and that no content key is wrapped directly by the master key.
- [ ] 1.3 Render each new cell's volume Secret in its own namespace, and point the cell StorageClass at it. Refuse to render a volume Secret with an empty passphrase, because the pinned driver then formats a blank volume without encryption (design D1). Evidence: a rehearsal cell's volume opens with its own passphrase and not with the shared one, and a unit test shows that cellctl refuses an empty volume passphrase.
- [ ] 1.4 Migrate existing cells one at a time, owner first, through the relocation path: stop under a hold, fresh backup, new volume under the cell's own passphrase, restore, verify, start. Delete the old volume after a soak. Remove the shared passphrase once no volume uses it. Evidence: per cell, the shared passphrase opens none of its volumes, recall, governance status and a governed write pass, and the measured downtime is recorded per size class.
- [ ] 1.5 At cell deletion, destroy every live copy of the cell root key, its content keys and any infrastructure key. Record `keys_expire_at` from the platform backup windows, counted as the D2 amendment and its task 1.5 build plan set, and report the cell's platform copies expired, never the keys destroyed, only after that date and the confirmation. Update `docs/runbooks/cloud-cell-deletion.md` with the date rule and the place each source comes from. Per the build plan: give the control-database backup bucket prefix rules that hide backup sets and WAL after 30 days and cancel unfinished uploads after one day (infrastructure repository), and apply the 30 days only after a key-watcher freshness alert on that bucket, dated by the newest finished backup, is live; check that bucket's lifecycle rules against the pinned rules on the watcher's hourly run; add `starts` and `bucket` to each retention source and render the sources from the Terraform outputs with the provider readback time; reject a zero or negative `cellctl.keyRetentionMaxAge` in the chart's schema and check it once, at the last live key; record `backup_hidden_at` and `backup_absent_at` from cellctl's deletion relay listing, and `node_snapshots_cleared_at` from K3s's `ETCDSnapshotFile` records; add those columns in a Substrate migration and compute the owner status from them at read time. Evidence: a rehearsal deletion shows no live copy at once, and its status names the platform backups that still hold copies until `keys_expire_at`; a locked-bucket deletion stays unknown until the relay sees the purge's hide with no current file, then records a date; a cell deleted before its first backup gets a date from the other windows; a held cell and a legacy-bucket cell stay unknown; a stale source gives an unknown; a listing that still finds a hidden version does not report the copies expired; and the live rendered sources carry fresh readback times.
- [ ] 1.6 Report a cell on storage without a per-cell volume key as not meeting the requirement. Record in `move-cloud-cells-to-local-storage` that its cutover must first add a per-volume LUKS2 layer under the cell's volume passphrase, and name that integration's maintained basis or custom part and its owner. Evidence: the status field on a local-storage rehearsal cell, and that change's updated design.
- [ ] 1.7 Inventory every content-bearing scratch path of a cell (the runtime's `TMPDIR`, media job scratch, import and export staging, and caches that hold content). Move each onto the cell's encrypted volume or into a memory-backed emptyDir within the memory limit, and report a cell whose scratch does not comply. Stage an owner export one part at a time, not as a whole-vault archive. Disable core dumps for cell processes, keep node swap off or encrypted, and restart a crash-locked cell in a new pod. Evidence: a canary written through capture, media processing and an owner export appears on no node path outside the cell's volume, and the memory and latency effect is recorded.

## 2. Access record

Batch B implements the code and disposable-sandbox portions of groups 2–4 together.
The implementation plan is in design D6, under "Batch B source and sandbox plan".
Its approval does not create a live bucket, move a credential, change repository administration or enforce hardware-only SSH.
These tasks stay open until their named live evidence exists.

- [ ] 2.1 Choose the shipper (Vector or fluent-bit) by fit with K3s audit files and journald, and record the choice in design D4. Create the B2 bucket with Object Lock compliance-mode default retention of at least one year, and a write-only key for the nodes. Evidence: a delete and a retention shortening with the owner key are both refused.
- [ ] 2.2 Pin the audit policy so that connect subresources, Secret access, RBAC and admission changes and certificate requests stay at Metadata or above. Ship them and the node session events (SSH login, key or certificate identity, sudo, session end) within five minutes. Strip query parameters from request URIs, and check every shipped field, including StatefulSet bodies, for Secret values and content. Evidence:
  - a rendered-policy test;
  - a rehearsal break-glass exec and Secret read found in the bucket within five minutes, without the exec command line;
  - a field check of shipped StatefulSet bodies.
- [ ] 2.3 Write a heartbeat at a configured interval, and alert the operator on a missing one. Evidence: stopping the shipper for longer than the interval produces a gap and an alert, and no service waits on the upload.

## 3. Tenant access log

- [ ] 3.1 Derive each cell's access log from the record into the control database. Use cellctl's placement history to attribute node sessions, and include image or configuration changes to cellctl. Evidence: a rehearsal break-glass exec appears in that cell's log within ten minutes, and another cell's log does not show it.
- [ ] 3.2 Serve the log from the control plane (separate repository), including for locked and stopped cells, with every field rendered as text and the received-events limit stated. Evidence: the rendered view on a stopped rehearsal cell, checked in a browser.

## 4. Access tiers and presence check

- 4.1 (The early check of the deploy tier's image-only changes.) Moved on 2026-12-01 to task 4.1 of `require-attested-cloud-deploys`.
- [ ] 4.2 Early check: find the FIDO2 path from the operator's workstation, including under WSL, for OpenSSH `-sk` keys that need a touch on every login. Evidence: a login that succeeds with a touch and fails without the authenticator, and a second login that needs a second touch.
- [ ] 4.3 Move the everyday identity's kubeconfig to the operator's machine, and rewrite the routine procedures to use it with no node login. Evidence: every runbook step marked routine runs from the operator machine. A search of the runbooks finds no node login in a routine step.
  - [ ] 4.3.1 Issue the standing routine reader of the D6 amendment (2026-11-27):
    - the ServiceAccount and its binding as their own chart template, and the `exomem:operators` binding removed, with the chart tests and the live suite moved to the new subject;
    - the issue and revoke steps in the operator-access runbook, a re-issue step after every datastore restore (`cloud-node-loss.md`, `cloud-dedicated-host.md`), and the node-side kubeconfig reads in other runbooks replaced;
    - a contract test that every rule admitting 6443 names an interface or a source;
    - the UFW rule on `wt0` in the K3s role;
    - the NetBird group and policy for TCP 6443 in the substrate-infra administration root;
    - the workstation registry row and its loopback proxy, in the workstation reader tooling, maintained outside this repository.

    Evidence: on the pinned K3s, the rehearsed issue block yields a token that reads pods and logs through `tls-server-name: kubernetes`, and is denied Secrets, exec and writes; after its Secret is deleted, new requests fail within 15 seconds. Live, from each administrator workstation: the installed reader lists pods in every namespace, and is denied Secrets and a server-side dry-run delete. A TCP probe of the node's public address on 6443 does not connect, and the applied NetBird policy names only the administrator group as its source.
- [ ] 4.4 Make node SSH accept only presence-checked `-sk` keys, or certificates that certify one. Issue break-glass only inside such a session. Evidence: a login without the authenticator is refused, and a break-glass issue from a non-admin session fails.
- [ ] 4.5 Inventory every admin-tier credential with its permissions and its side of the D6 boundary:
  - operator and recovery credentials (SSH keys, the operator's provider API token, Terraform state and backend credentials, snapshot restore credentials, escrowed server token and CA material, the escrow identity);
  - the release publisher's run-scoped token;
  - service credentials inside the runtime (the CSI controller's provider token, the server's and the agents' K3s tokens, cellctl's wrapping keys).

  Check that SOPS accepts a FIDO2 age plugin identity. Move the operator and recovery credentials into presence-gated custody, and remove every admin credential's plaintext from routine-agent environments and from secret stores that the routine or deploy identities can read. Evidence: the inventory, recorded in design D6; automation with routine credentials finds no plaintext copy; decrypting an operator credential fails without a touch; a release still publishes and the CSI driver still provisions. The deploy tier's side of the D6 boundary is in `require-attested-cloud-deploys`.
- 4.6 (Protect the release ref.) Moved on 2026-12-01 to task 4.6 of `require-attested-cloud-deploys`.
- [ ] 4.7 (Moved from `automate-cloud-releases` task 5.1.) After tasks 4.1 and 4.6 of `require-attested-cloud-deploys`, decide the custody of the CI path: an ephemeral private-network peer and a revocable ServiceAccount token for the deploy identity. Then add the path, so that a release that changes `cellctl`'s build inputs and not the chart's rolls `cellctl`, and every other workload that `operatorDeploy.workloads` lists on the cellctl image (the break-glass reaper), as an image-only change. Verify:
  - such a release rolls `cellctl` with no presence step, and records the platform Deployment, which catches a controller-only release that still waits for a person;
  - an unattested image and a change to anything but an image are denied, which catches a CI path that can change more than images.
- [ ] 4.8 Narrow break-glass to one cell per opening (D6 amendment of 2026-11-22). The cell restart costs one brief outage for the tenant whose namespace an opening named. Build:
  - remove the standing group binding;
  - add the ClusterRole `exomem-break-glass-cell`, the per-opening RoleBindings with their TTL label, the admission policy for break-glass bindings, and `cluster-signing-duration=1h`;
  - add the reaper Deployment and its admission limits; place the overdue-binding check outside the reaper, where it can read RoleBindings and reach the operator alert receiver;
  - move every call except exec (reads, writes, `pods/log`) to the admin kubeconfig in the node session, and make one mint serve both callers, reading its values from the chart's ConfigMap; each opening names only the namespaces it needs, and the restore tool renews before each wait that can outlast the time left.

  The consumers to change: `docs/runbooks/cloud-operator-access.md`, `cloud-operator-export.md`, `cloud-operator-restore.md` and `cloud-operator-import.md`; `infra/scripts/cloud_restore.sh` (its mint, `k`, `ctl` and every `manifests ... --context break-glass` call); the rehearsal modules `operator_restore_abort.py`, `original_fixity.py` and `platform.py`, and `infra/cloud-rehearsal/tests/test_units.py`; `infra/scripts/cloud_restore_manifests.py`; `docs/runbooks/cloud-node-loss.md`; and the tests that pin the standing binding and the group probes (`infra/cellctl/tests/test_platform_chart_headers.py`, `infra/cellctl/tests/test_k3s_integration.py`). Apply the signing cap in the backend-switch window of `encrypt-cloud-pod-traffic` when both are ready. Evidence:
  - server-side dry runs refuse a group binding, a binding in another cell's namespace, one with a TTL over 55 minutes, and one that names the group;
  - on the K3s Live job, an opening's credential execs in its cell, and is denied in another cell, on pod creation and on RBAC; a shell that it opened ends when the reaper restarts the pod, within the hour of the namespace's last opening; changing or deleting the binding by hand is refused, deleting its scratch namespace during a live opening completes, shortening its TTL ends it on the reaper's next pass, a reaper stopped between its two calls still restarts the pods on its next pass, the reaper's credential can neither change a binding nor read a Secret, and with the reaper scaled to zero the overdue-binding check alerts; an export opening that names only a scratch namespace leaves the live cell running;
  - a credential from an earlier opening is denied during a later one;
  - a certificate request for a year yields a certificate of at most one hour;
  - the `operator-restore-abort` rehearsal passed on disposable K3s with the narrowed role;
  - a live rehearsal opening on a scratch namespace, with the operator present, ends within the hour.

## 5. Tenant lock

- [ ] 5.1 Qualify the selected node-local unlock agent, with an inner LUKS2 layer and recovery code first, and its NRI publication plugin. Pin NRI and the disabled checkpoint API in the node role. Run every case in D3's "Proof before product code" list and record each first-read result. Use hcloud-csi chart and driver v2.24.2, which D3 requires. Run the capacity and latency checks in D3 and record them. On disposable K3s, hold the old mount while restarting a container or replacing its pod. Interrupt the agent and controller and include an already-running content job. Show a canary reads before the crash and after fresh unlock, and no content reader can read it between those points. Keep the cell pod restricted. Record the WebAuthn PRF support matrix with dates and sources. Qualify real-device passkey use before rollout.
- [ ] 5.2 Implement the cellctl, gateway and runtime halves:
  - storage of the tenant's wraps;
  - before any cell is locked, the platform chart pins hcloud-csi v2.24.2 and has passed its real-volume create, mount and remount check;
  - the chosen key channel: the production unlock agent and its NRI publication plugin;
  - unlock and handover bound to cell, operation, one-use attempt and expiry;
  - conversion with new keys and `lock_complete_at`;
  - the gateway's `CELL_LOCKED` answer from recorded state, and `locked` job status;
  - the `locking` state until the inner mapping closes;
  - cellctl's scheduling gate on reader Pods, the per-purpose job grants, and the runtime's check for the inner-layer marker before it opens a store;
  - restore and relocation waiting for unlock;
  - return to standard mode.

  Evidence: rehearsal tests that cover each scenario in `cloud-cell-key-custody`. Reject a cached or non-owner session, replay, expiry, a different cell or operation, and an obsolete placement, agent or consumer. After an unlock and a handover, search the cluster datastore, a snapshot taken during unlock, the control database and the logs for content keys and platform-unwrappable root keys. Confirm the infrastructure key opens only inner-layer ciphertext. Exercise the fresh backup, candidate failure and restore under one hold. Stop the agent or expire the grant and verify that the cell locks and retains its verified restore point. Search node paths outside the inner layer and memory for the canary.
- [ ] 5.3 Implement the control plane's flow (separate repository): the opt-in warning, recovery code generation and saved-code check, unlock and leaving the lock. Rehearse enabling the lock, crashing, unlocking with the recovery code and upgrading without a second unlock. Add passkey wrapping behind a default-off flag. Verify that a failed passkey enrolment cannot replace a working recovery-code wrap.
- [ ] 5.4 Reconcile sleep with `add-cloud-cell-sleep`, whichever change becomes canonical first. A tenant-locked cell is set never to sleep, capacity counts it as awake, and `CELL_LOCKED` stays distinct from `CELL_WAKING`. Evidence: strict OpenSpec validation of the reconciled requirements, and a rehearsal in which an idle tenant-locked cell stays awake.
- [ ] 5.5 When `add-cloud-media-store`'s privacy-copy requirement is canonical, change it to say that the media key bundle is under the cell root key, and is tenant-held in tenant-locked mode. Evidence: strict OpenSpec validation of that update.

## 6. Claims and copy

- [ ] 6.1 Update the privacy copy (separate repository) and `docs/ARCHITECTURE.md` and `docs/deployment.md` for each property as it comes into force, with the per-mode disclosures. Evidence: the copy review in `cloud-operator-access` passes, and the copy test rejects a "cannot access" claim, a "complete record" claim and a claim whose mechanism is not yet in force. The deploy-tier property is in `require-attested-cloud-deploys`.

## 7. Confidential-cell evidence (operator-rented host)

- [ ] 7.1 On a Scaleway Elastic Metal EM-I120E rented by the hour, check that the host exposes SEV-SNP. Boot an SNP guest, and verify its attestation report against the AMD key distribution service with the reported TCB. Time the recall path on the same host with SNP on and off. Check whether AMD-SB-3034's fix raises the attested TCB. Evidence: the command output and timings, recorded in design D8 to replace its unverified Scaleway entry. The host is deleted afterwards.
