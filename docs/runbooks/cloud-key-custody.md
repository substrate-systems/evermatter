<!-- authority:non-specification -->

# Evermatter Cloud key custody

Names that start with `EXOMEM_` in this runbook are secret names or control-plane settings that read only that name. [Cloud platform deploy](cloud-platform-deploy.md#setting-names) lists them.

Each cell reads and writes its backups with one object-store key. The key custodian creates
that key. `cellctl` holds no credential that creates or deletes keys. In the founder account it holds no credential that
reads, writes or deletes files; its one key there can only list the media bucket.
It still holds the stored per-cell key of each cell created before the switch, limited to that cell's prefix, until the cell migrates.

## Credentials

Terraform creates the credentials below except the per-cell keys, the purge keys and the operator keys. The cell-data
keys come from `infra/terraform/cell-data/keys.tf`. The four media keys come from `infra/terraform/durability/media.tf`.
No media key can delete a file version. A captured edge key can still hide a name, and the media bucket's
lifecycle rule deletes a hidden version when the grace period ends. The key watcher's hide budget and the
grace period bound that exposure: see "Triage a burst of hides" in `cloud-media-edge.md`.
Each credential has one holder.

| Credential | Account | Restricted to | Capabilities | Held by |
| --- | --- | --- | --- | --- |
| `exomem-cell-data-key-custodian` | cell-data | None. B2 allows key creation only on an account-level key. | `listKeys`, `writeKeys`, `deleteKeys` | The key custodian, in Secret `exomem-key-custodian-b2` |
| `exomem-cell-data-cellctl-staging` | cell-data | The whole staging bucket | `listBuckets`, `listFiles`, `readFiles`, `writeFiles`, `deleteFiles` | `cellctl`, until "Scope the staging keys" moves it to the scoped key and deletes this one |
| `exomem-cell-data-cellctl-staging-cells` | cell-data | The staging bucket and the prefix `cells/` | `listBuckets`, `listFiles`, `readFiles`, `writeFiles`, `deleteFiles` | `cellctl`, for exports, imports and the staging sweep of a deletion, in Secret `exomem-cloud-cell-data-staging` |
| `exomem-cell-data-executor-staging` | cell-data | The staging bucket and the prefix `exports/` | `listBuckets`, `listFiles`, `readFiles`, `writeFiles`, `deleteFiles` | Nobody yet. The protected executor will hold it for encrypted exports. Once the unscoped key is deleted, no other key can write there. |
| `exomem-cell-data-cellctl-backup-list` | cell-data | The locked backup bucket | `listBuckets`, `listFiles` | `cellctl`, to count backup versions for the log and to relay deletion grants |
| `exomem-cell-data-key-watcher-backup-list` | cell-data | The locked backup bucket | `listFiles`, `readFileRetentions` | The key watcher, to list each deleted cell's backup prefix and to read the lock end of each current backup version, in secrets `B2_WATCHER_BACKUP_LIST_KEY_ID` and `B2_WATCHER_BACKUP_LIST_KEY` of environment `key-watcher` |
| Lock extender | cell-data | Backup bucket | Object Lock maintenance | The extender's own Secret and namespace. See [cell-data Terraform](../../infra/terraform/cell-data/keys.tf). |
| `<prefix>-media-edge` | founder | The media bucket | `readFiles`, `writeFiles` | The media edge, in Secret `exomem-media-edge-b2` |
| `<prefix>-media-edge-list` | founder | The media bucket | `listFiles` | The media edge, to find a deleted cell's names for its purge, in Secret `exomem-media-edge-list` |
| `<prefix>-cellctl-media-list` | founder | The media bucket | `listBuckets`, `listFiles` | `cellctl`, to meter each cell's stored bytes and to relay deletion grants. Source: `infra/terraform/durability/media.tf` |
| `<prefix>-key-watcher-media-list` | founder | The media bucket | `listFiles` | The key watcher, to count hide markers, in secrets `B2_WATCHER_MEDIA_KEY_ID` and `B2_WATCHER_MEDIA_KEY` of environment `key-watcher` |
| `control_db_backup_watch` of the control-durability root | The control database's account | The control-database backup bucket and its backup-set prefix | `listBuckets`, `listFiles` | The key watcher, to read the newest backup's age, in secrets `B2_WATCHER_CONTROL_DB_KEY_ID` and `B2_WATCHER_CONTROL_DB_KEY` of environment `key-watcher`. The operator's key-retention render reads the same key from the same names, to read the bucket's lifecycle rules. |
| One key per cell | cell-data | The locked backup bucket and the prefix `cells/<cell_id>/` | `listBuckets`, `listFiles`, `readFiles`, `writeFiles`, `deleteFiles` | The cell's backup and restore Jobs, in Secret `cell-object-store-key` |
| One purge key per deleted cell | cell-data | The locked backup bucket and the prefix `cells/<cell_id>/` | `listFiles`, `writeFiles` | The key custodian, for one pass of at most one hour. It deletes the key after the pass. |
| Operator key | founder | None. B2 allows key deletion only on an account-level key. | `listKeys`, `deleteKeys`, `listBuckets`, `listFiles`, `deleteFiles` | The operator, for the old bucket's clean-up only |
| Operator rescue key | cell-data or founder | One bucket: the locked backup bucket or the media bucket | `listFiles`, `deleteFiles` | The operator, for `--rescue` only. Create it for the rescue and delete it after. |

The key custodian creates each per-cell key and each purge key. `cellctl` cannot create that Secret.
Until D3 is in force, `cellctl` can render a Job that reads the Secret, so it can reach a cell's key by that route.
No other credential can create or delete a key.

## Scope the staging keys

B2 keys are immutable, and the provider restores no deleted key. So the scoped `cellctl` key and the executor key
are new keys. The first apply only adds them, and `cellctl` keeps the unscoped key until its Secret changes. A
later change deletes the unscoped key in a second apply. Until step 4, the key watcher reports the two new keys
as unpinned. Those alerts are expected for that window.

1. Use the HCP Terraform credentials, as [Cloud Terraform backend](cloud-terraform-backend.md) says.
   Map the BWS entries `EXOMEM_CELL_DATA_B2_MASTER_KEY_ID` and `EXOMEM_CELL_DATA_B2_MASTER_KEY` to `TF_VAR_cell_data_b2_application_key_id` and `TF_VAR_cell_data_b2_application_key`, through `bwsx-run`.
2. Plan the cell-data root: `infra/scripts/plan.sh cell-data <plan file>`
   Expect `2 to add, 0 to change, 0 to destroy`: `cellctl_staging_cells` and `executor_staging`. If the plan holds any other change, stop.
3. With the operator's approval, apply the saved plan: `infra/scripts/apply_saved_plan.sh cell-data <plan file>`
4. Pin both new key IDs. Do steps 7 to 11 of "Replace the watcher's backup list key", but add the IDs to the `cell-data` account's `pinned_key_ids` and keep the old ID. Read the IDs from the outputs `cellctl_staging_cells_application_key_id` and `executor_staging_application_key_id`.
5. Prepare the SOPS handoff as "Preconditions" in [Secret handoff and rotation](cloud-secrets.md#preconditions) says.
6. Write version `v2` of `cellctl`'s staging Secret from the scoped key. Expect the new file `infra/secrets/cloud/exomem-cloud-cell-data-staging.v2.sops.json`:
   `terraform -chdir=infra/terraform/cell-data output -json | jq -c '{keyId: .cellctl_staging_cells_application_key_id.value, applicationKey: .cellctl_staging_cells_application_key.value}' | infra/scripts/secret_handoff.py --matrix infra/contracts/secret-destinations-v1.json --repository-root "$PWD" --secret cloud_cloud_cell_data_staging --version v2 --destination k3s.cloud.exomem-cloud-cell-data-staging.active --source stdin`
7. In `infra/contracts/active-secret-selection-v1.json`, set `k3s.cloud.exomem-cloud-cell-data-staging.active` to `v2`.
8. Have the secret-release custodian sign a new registry pair, as "Signed active-secret registry" in [Secret handoff and rotation](cloud-secrets.md#signed-active-secret-registry) says.
9. Merge the new ciphertext, the selection and the new pair under `infra/contracts/active-secret-registries/` through a pull request.
10. Set `EVERMATTER_ACTIVE_SECRET_REGISTRY` and `EVERMATTER_ACTIVE_SECRET_REGISTRY_PUBLIC_KEY` to the new pair. Do "Apply the active secrets" in [Cloud platform deploy](cloud-platform-deploy.md#apply-the-active-secrets).
11. Restart `cellctl` so that it reads the new Secret, and wait for the rollout:
    `kubectl --namespace exomem-cloud rollout restart deployment/cellctl && kubectl --namespace exomem-cloud rollout status deployment/cellctl --timeout=10m`
12. Start an export of a running cell through the product. Expect it to reach `ready`. An import and a deletion's staging sweep use the same key under `cells/`.
13. Merge the change that deletes `b2_application_key.cellctl_staging` from `infra/terraform/cell-data/keys.tf`.
14. Plan the cell-data root again. Expect `0 to add, 0 to change, 1 to destroy`, the deletion of `cellctl_staging`. If the plan holds any other change, stop.
15. With the operator's approval, apply the saved plan: `infra/scripts/apply_saved_plan.sh cell-data <plan file> --allow-destructive 'b2_application_key.cellctl_staging'`
16. Remove the old staging key ID from `pinned_key_ids`, with steps 7 to 11 of "Replace the watcher's backup list key".
17. Run the watcher once: `gh workflow run b2-key-watcher.yml`.

Expected result: the watcher run ends with `0 active` for both accounts, and a second export of a running cell reaches `ready`.

## Pin the media keys

The key watcher reports a key or a bucket setting that its pinned set does not list. The set is the GitHub
Actions secret `KEY_WATCHER_PINNED_SET` in environment `key-watcher`. GitHub never returns a secret's value,
so the current document is the copy that you keep from the last time you wrote it. The set is live state.
Never replace it from a template; read the current value, change it and write it back.

1. Plan the durability root for the media resources only, then apply that plan with the operator's approval:
   `infra/scripts/plan.sh durability <plan file> -target='b2_bucket.cloud_media[0]' -target='b2_application_key.cloud_media_edge[0]' -target='b2_application_key.cloud_media_edge_list[0]' -target='b2_application_key.cellctl_media_list[0]' -target='b2_application_key.key_watcher_media_list[0]'`
   Expect five adds: the media bucket and the keys `cloud_media_edge`, `cloud_media_edge_list`,
   `cellctl_media_list` and `key_watcher_media_list`. If the plan holds any other change, stop.
   A full durability plan can hold other changes. Apply: `infra/scripts/apply_saved_plan.sh durability <plan file>`
   The plan needs `cloud_media_condemned_days`, because the bucket's lifecycle rule deletes hidden and
   superseded versions after that grace. Choose it as "Turn on collection" in `cloud-media-edge.md` says.
2. Open your copy of the current pinned set. In the `founder` account, add the IDs from the four outputs
   `cloud_media_edge_application_key_id`, `cloud_media_edge_list_application_key_id`,
   `cloud_media_list_application_key_id` and `key_watcher_media_list_application_key_id` to `pinned_key_ids`.
   Skip an ID that the list already holds.
3. In that account's `buckets`, add the media bucket under its ID from `cloud_media_bucket_id`, if it is
   missing. Copy each setting from the provider's `b2_list_buckets` response for that bucket.
   The fields are `bucketType`, `fileLockEnabled`, `defaultRetention`, `lifecycleRules`,
   `defaultServerSideEncryption`, `replicationConfiguration` and `corsRules`.
4. Write the value back: `gh secret set KEY_WATCHER_PINNED_SET --env key-watcher < <your file>`
5. Run the watcher once: `gh workflow run b2-key-watcher.yml`. Expect the run to end with `0 active` for both accounts.

Until step 4, the watcher reports the new key as unpinned. The alert is expected for that window.
A bucket setting that differs from the copy shows as a reason token that names the field and no value.

## Pin the media watch

Do this before step 14 of "Turn on collection" in `cloud-media-edge.md`. The media bucket's first apply
already created the watcher's media key and set the grace period, and "Pin the media keys" pinned both.
Agree the change with the owner of `contain-cloud-controller-compromise` first, because that change owns the pinned set.

1. Open your copy of the current pinned set.
2. In the `founder` account, check that `pinned_key_ids` holds the ID from
   `key_watcher_media_list_application_key_id`. Add it if it is missing.
3. In that account's `buckets`, compare the media bucket's `lifecycleRules` with the provider's current value
   from `b2_list_buckets`. Expect `daysFromHidingToDeleting` equal to the grace period. Replace a value that differs.
4. Add the media watch to the `founder` account, with the budget and window that you chose:
   `"media": {"bucket_id": "<media bucket id>", "key_id_env": "B2_WATCHER_MEDIA_KEY_ID", "key_env": "B2_WATCHER_MEDIA_KEY", "hide_budget": <budget>, "window_hours": <hours>}`
5. Write the value back: `gh secret set KEY_WATCHER_PINNED_SET --env key-watcher < <your file>`
6. Run the watcher once: `gh workflow run b2-key-watcher.yml`.
   Expect `0 active` for both accounts and a line `account founder: <n> media hides in the window`.

`window_hours` is the period that `hide_budget` covers. Keep it at 2 or more, because a scheduled run can
start late. Until step 5, the watcher reports a missing key ID as unpinned and a changed lifecycle rule as drift.
A pinned set without `media` still parses, and its watcher counts no hides.

## Pin the deletion watch

The deletion watch lets the key watcher report each deleted cell's purge (`automate-cell-storage-deletion` D4).
Do this before the purge is turned on, after "Pin the media watch". Agree the change with the owner of
`contain-cloud-controller-compromise` first, because that change owns the pinned set.

1. Run steps 2 to 6 with the HCP Terraform credentials, as [Cloud Terraform backend](cloud-terraform-backend.md) says.
   Map the BWS entries `EXOMEM_CELL_DATA_B2_MASTER_KEY_ID` and `EXOMEM_CELL_DATA_B2_MASTER_KEY` to `TF_VAR_cell_data_b2_application_key_id` and `TF_VAR_cell_data_b2_application_key`, through `bwsx-run`.
   For step 3, also map the durability root's bootstrap key to `TF_VAR_b2_application_key_id` and `TF_VAR_b2_application_key`.
2. Plan the cell-data root: `infra/scripts/plan.sh cell-data <plan file>`
   Expect one add, `key_watcher_backup_list`, and no other change.
3. If the media bucket was applied before Terraform defined `cloud_media_edge_list`, plan the durability root
   for that key only: `infra/scripts/plan.sh durability <plan file> -target='b2_application_key.cloud_media_edge_list[0]'`
   Expect one add. A full durability plan can hold other changes. A media bucket applied with all four keys,
   as "Pin the media keys" step 1 does, needs no plan here.
4. With the operator's approval, apply each saved plan: `infra/scripts/apply_saved_plan.sh <root> <plan file>`
5. Store the watcher's backup list key ID in BWS prod:
   `terraform -chdir=infra/terraform/cell-data output -raw key_watcher_backup_list_application_key_id | bwsx-secret set --project prod EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY_ID --format opaque-line`
6. Store the key the same way: output `key_watcher_backup_list_application_key`, BWS name `EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY`.
7. Pipe each value from BWS into its GitHub secret:
   `bwsx-run EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY_ID -- sh -c 'printf "%s" "$EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY_ID"' | gh secret set B2_WATCHER_BACKUP_LIST_KEY_ID --env key-watcher`
   Do the same for `EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY` into `B2_WATCHER_BACKUP_LIST_KEY`.
8. Set the address of Substrate's deletion set. It has the same capability as `KEY_WATCHER_ALERT_URL`:
   `bwsx-run EXOMEM_KEY_WATCHER_ALERT_URL -- sh -c 'printf "%s" "$EXOMEM_KEY_WATCHER_ALERT_URL"' | sed -E 's#/api/(exomem|evermatter)/alerts/#/api/evermatter/cell-deletions/#' | gh secret set KEY_WATCHER_DELETIONS_URL --env key-watcher`
9. Open your copy of the current pinned set.
10. In the `cell-data` account, add the ID from `key_watcher_backup_list_application_key_id` to `pinned_key_ids`.
11. If you planned step 3, add the ID from `cloud_media_edge_list_application_key_id` to `pinned_key_ids` in the `founder` account.
   Skip an ID that the list already holds.
12. Add the deletion watch at the top level, with the skew margin that you chose (the design proposes 60 minutes):
   `"deletions": {"account": "cell-data", "media_account": "founder", "backup_key_id_env": "B2_WATCHER_BACKUP_LIST_KEY_ID", "backup_key_env": "B2_WATCHER_BACKUP_LIST_KEY", "purge_capabilities": ["listFiles", "writeFiles"], "skew_margin_minutes": <minutes>}`
   On a platform without the media watch, set `media_account` to `null`.
13. Parse the file with the watcher before you write it. Run this in `infra/scripts`:
   `python3 -c 'import sys, b2_key_watcher as w; w.parse_pinned_set(open(sys.argv[1]).read())' <your file>`
   Expect no output.
14. Write the value back: `gh secret set KEY_WATCHER_PINNED_SET --env key-watcher < <your file>`
15. Keep the written file as your current copy, and the copy before it for undo.
   Keep both private, outside any scratch folder.
16. Run the watcher once: `gh workflow run b2-key-watcher.yml`.
   Expect `0 active` for both accounts and a line `deletions: <n> in the set, <w> watched: ...`.

The watcher reads the backup retention from the backup bucket's pinned `defaultRetention`, and the media
grace from the media bucket's pinned lifecycle rule. It refuses a `purge_capabilities` equal to the per-cell
shape. Until step 14, the watcher reports the new keys as unpinned. Until Substrate serves the deletion set,
expect `deletions: unknown (DELETIONS_UNKNOWN)` and that alert. A pinned set without `deletions` still
parses, and its watcher watches no deletion.

## Run the lock extender

The lock extender is a daily CronJob that keeps every current version in the locked backup bucket under a
compliance-mode lock at least the margin ahead (`lock-cloud-backups-against-deletion` D2). Its numbers are
the retention period R (30 days), the margin M (23 days) and the run window W (6 hours), in the chart's
`lockExtender` values. A version is due if it has no lock, a governance lock or a compliance lock that ends
before M plus one day plus W. The extender spreads target dates across the period from that threshold plus
one day to R. It preserves any later governance deadline within the guard. If the deadline exceeds the guard,
the extender skips the version and counts it as refused.

A compliance-mode extension cannot be undone. So the extender refuses to run when its clock differs from the
provider's by more than 5 minutes, when R is longer than the bucket's default retention, or when it cannot read
that retention. It never sets a date more than R plus one day ahead. It runs from its own namespace, with a key
that can lengthen a lock and nothing else. It holds no alert credential: the key watcher alerts on the locks
that fall short, so a refused run is a missed run, and the alerts of "Turn on the check" cover it.

The extender is off by default. It runs from the digest-pinned `keyCustodian.image`. The follow-up release that
adds its Secret contract needs an upgrade barrier.

### Create the key

1. Use the HCP Terraform credentials, as [Cloud Terraform backend](cloud-terraform-backend.md) says.
   Map the BWS entries of the cell-data key as step 1 of "Pin the deletion watch" says.
   Expect `terraform` to read the cell-data state with no error.
2. Plan the cell-data root: `infra/scripts/plan.sh cell-data <plan file>`
   Expect one add, `lock_extender`, and no other change. If the plan holds any other change, stop.
3. With the operator's approval, apply the saved plan: `infra/scripts/apply_saved_plan.sh cell-data <plan file>`
   Expect `1 added, 0 changed, 0 destroyed`.
4. Store the key ID in BWS prod:
   `terraform -chdir=infra/terraform/cell-data output -raw lock_extender_application_key_id | bwsx-secret set --project prod EXOMEM_LOCK_EXTENDER_B2_KEY_ID --format opaque-line`
   Expect no output and exit status 0.
5. Store the key the same way: output `lock_extender_application_key`, BWS name `EXOMEM_LOCK_EXTENDER_B2_KEY`.
   Expect no output and exit status 0.

### Pin the key in the watcher

Pin the key right after creating it. The watcher reports a key that its pinned set does not list.

1. Open your copy of the current pinned set. Never write it from a template: it is live state.
2. In the `cell-data` account, add the ID from `lock_extender_application_key_id` to `pinned_key_ids`.
   Expect the list to hold the new ID once.
3. Parse the file with the watcher before you write it. Run this in `infra/scripts`:
   `python3 -c 'import sys, b2_key_watcher as w; w.parse_pinned_set(open(sys.argv[1]).read())' <your file>`
   Expect no output.
4. Write the value back: `gh secret set KEY_WATCHER_PINNED_SET --env key-watcher < <your file>`
   Expect `Set Actions secret KEY_WATCHER_PINNED_SET for environment key-watcher`.
5. Keep the written file as your current copy, and the copy before it for undo.
6. Run the watcher once: `gh workflow run b2-key-watcher.yml`.
   Expect `0 active` for both accounts and no reason token for the new key.

### Deliver the Secret

The extender's Secret reaches its namespace through the secret-destination contract, as the key custodian's
`exomem-key-custodian-b2` does. The destination, its selection, its SOPS file and a re-signed registry need the key,
so they cannot come before the Terraform apply of "Create the key". They go into a follow-up pull request after it.
The namespace comes first, so that the secret apply can write into it and the release adopts it.
Once that pull request is merged, every secret apply writes into this namespace, so keep it while `lockExtender.enabled` is `false`.

The follow-up pull request adds one secret to the matrix, copied from `cloud_key_custodian_b2` and changed in four fields:

| Field | Value |
| --- | --- |
| Secret name | `cloud_lock_extender_b2` |
| Destination ID | `k3s.lock-extension.exomem-lock-extender-b2.active` |
| `target` | `infra/secrets/cloud/exomem-lock-extender-b2.{version}.sops.json` |
| `namespace` and `kubernetes_secret` | `exomem-lock-extension` and `exomem-lock-extender-b2` |

Keep the source `stdin`, the value shape `json-object` and the key set `keyId`, `applicationKey`.
[Secret handoff and rotation](cloud-secrets.md) owns the commands below. Read its "Preconditions" first.

1. Create the extender's namespace.
   `kubectl create namespace exomem-lock-extension`
   Expect `namespace/exomem-lock-extension created`.
2. Label the namespace as owned by Helm.
   `kubectl label namespace exomem-lock-extension app.kubernetes.io/managed-by=Helm`
   Expect `namespace/exomem-lock-extension labeled`.
3. Annotate the namespace with the release name and the release namespace.
   `kubectl annotate namespace exomem-lock-extension meta.helm.sh/release-name=exomem-platform meta.helm.sh/release-namespace=exomem-platform`
   Expect `namespace/exomem-lock-extension annotated`.
4. Check that BWS holds both values that steps 4 and 5 of "Create the key" stored. The check prints no value.
   `bwsx-run EXOMEM_LOCK_EXTENDER_B2_KEY_ID,EXOMEM_LOCK_EXTENDER_B2_KEY -- sh -c 'test -n "$EXOMEM_LOCK_EXTENDER_B2_KEY_ID" && test -n "$EXOMEM_LOCK_EXTENDER_B2_KEY"'`
   Expect no output and exit status 0.
5. In a new worktree from `origin/main`, copy the matrix entry `cloud_key_custodian_b2` in `infra/contracts/secret-destinations-v1.json`.
   Expect two entries that differ only by name.
6. Change the copy's four fields to the values in the table.
   Expect no other field to differ from the custodian's entry.
7. Set `repo_root` and `matrix` as "Preconditions" in [Secret handoff and rotation](cloud-secrets.md) says.
   Expect `echo "$matrix"` to print the path of the matrix in your worktree.
8. Validate the route without reading a value.
   `infra/scripts/secret_handoff.py --matrix "$matrix" --repository-root "$repo_root" --secret cloud_lock_extender_b2 --version v1 --destination k3s.lock-extension.exomem-lock-extender-b2.active --source stdin --dry-run`
   Expect `handoff policy accepted`.
9. Set `SOPS_AGE_RECIPIENTS` to the off-node recipients and `SOPS_AGE_KEY_FILE` to the offline identity.
   Expect both variables set in the shell.
10. Write the SOPS file from BWS. `jq` reads both values from its environment, so no value is on a command line.
    `bwsx-run EXOMEM_LOCK_EXTENDER_B2_KEY_ID,EXOMEM_LOCK_EXTENDER_B2_KEY -- sh -c 'jq -n "{keyId: env.EXOMEM_LOCK_EXTENDER_B2_KEY_ID, applicationKey: env.EXOMEM_LOCK_EXTENDER_B2_KEY}"' | infra/scripts/secret_handoff.py --matrix "$matrix" --repository-root "$repo_root" --secret cloud_lock_extender_b2 --version v1 --destination k3s.lock-extension.exomem-lock-extender-b2.active --source stdin`
    Expect `secret handoff completed` and the new file `infra/secrets/cloud/exomem-lock-extender-b2.v1.sops.json`.
11. In `infra/contracts/active-secret-selection-v1.json`, add `"k3s.lock-extension.exomem-lock-extender-b2.active": "v1"` to `destinations`.
    Expect the new destination in the selection.
12. Sign a new registry and public-key pair, as "Signed active-secret registry" in [Secret handoff and rotation](cloud-secrets.md#signed-active-secret-registry) says.
    Expect `active-secret registry pair published`.
13. Verify the pair with the `--verify-only` command in that section.
    Expect the verifier to confirm the active destinations and exit with status 0.
14. Add the pair under the next version in `infra/contracts/active-secret-registries/`.
    Expect the signed pair in the new registry directory.
15. Add platform operator-step barrier `lock-extender-secret` for this pull request's first release.
    Follow [Upgrade barriers](../../CONTRIBUTING.md#upgrade-barriers-a-one-way-or-operator-step-change-adds-its-entry).
    Expect the barrier to link to "Deliver the Secret".
16. Merge the pull request as the repository's delivery rules say.
    Expect the merge on `main`.
17. Set `EVERMATTER_ACTIVE_SECRET_REGISTRY` and `EVERMATTER_ACTIVE_SECRET_REGISTRY_PUBLIC_KEY` to the new pair's `.json` and `.public.pem` files.
    Expect both variables name existing files.
18. Do "Apply the active secrets" in [Cloud platform deploy](cloud-platform-deploy.md#apply-the-active-secrets).
    Expect `Applied active destination k3s.lock-extension.exomem-lock-extender-b2.active at v1`.
19. Read the Secret's key names and no values.
    `kubectl --namespace exomem-lock-extension get secret exomem-lock-extender-b2 --output jsonpath='{.data}' | jq 'keys'`
    Expect `["applicationKey","keyId"]`.

### Rehearse on a disposable bucket

Do this before the first enabled run. The rehearsal checks the provider's clock, the restricted-key listing and
update calls, an equal-date repeat, and whether the key can convert governance to compliance without shortening
the lock. It also checks that the client recognises a refusal for one version. It uses R of 7 days, M of 3 days
and W of 1 hour. A spread target falls between 5 days and 1 hour and 7 days ahead. Allow 8 days for the locks to
expire before deleting the bucket.
Use B2 CLI version 4. The commands below were not run against the provider when this runbook was written:
`b2 <command> --help` shows any flag that differs in your version.

1. In the cell-data account, create a bucket with Object Lock and no default retention.
   `b2 bucket create --file-lock-enabled exomem-lock-extender-rehearsal allPrivate`
   Expect the bucket ID on one line. Note it as `<rehearsal bucket id>`.
2. Create a key limited to that bucket, with exactly the extender's five capabilities.
   `b2 key create --bucket exomem-lock-extender-rehearsal exomem-lock-extender-rehearsal listBuckets,readBucketRetentions,listFiles,readFileRetentions,writeFileRetentions`
   Expect the key ID and the application key, on one line.
3. Upload a file that has no lock, then a file with a governance lock that ends in 2 days.
   `b2 file upload --no-progress exomem-lock-extender-rehearsal <local file> none.bin`
   Then `b2 file upload --no-progress --file-retention-mode governance --retain-until <2 days ahead, as UTC seconds> exomem-lock-extender-rehearsal <local file> governance.bin`
   Expect two uploads, each with a file ID.
4. Upload a file with a compliance lock that ends in 1 day, then one with a compliance lock that ends in 6 days.
   `b2 file upload --no-progress --file-retention-mode compliance --retain-until <1 day ahead, as UTC seconds> exomem-lock-extender-rehearsal <local file> short.bin`
   Then the same with `<6 days ahead, as UTC seconds>` and the name `long.bin`.
   Expect two uploads. The bucket now holds one version in each of four states.
5. Load the rehearsal key into the environment from a Bash prompt.
   `read -r -p 'Rehearsal key ID ' LOCK_EXTENDER_B2_KEY_ID && read -r -s -p 'Rehearsal application key ' LOCK_EXTENDER_B2_APPLICATION_KEY && export LOCK_EXTENDER_B2_KEY_ID LOCK_EXTENDER_B2_APPLICATION_KEY`
   Expect the application key input to stay hidden.
6. Run the extender once against the rehearsal bucket. Run it in `infra/key-custodian`.
   `uv run --frozen python -m keycustodian.lock_extender --retention-days 7 --margin-days 3 --window-hours 1 --manual --parallelism 2 --bucket-id <rehearsal bucket id>`
   Expect `result=complete due=3 extended=3 refused=0`. It leaves `long.bin`, whose lock ends after the threshold of 4 days and 1 hour.
7. Read each version's lock.
   `b2 file info b2id://<file id>`
   Expect `none.bin`, `governance.bin` and `short.bin` in compliance mode, each ending between 5 days and 1 hour and 7 days ahead.
   Expect `long.bin` unchanged, and `governance.bin` no longer in governance mode.
8. Send an equal-date repeat for one version, with the file's current end of lock in milliseconds.
   `uv run --frozen python -c 'import os, sys; from keycustodian.storage.b2_locks import B2LockClient; c = B2LockClient(os.environ["LOCK_EXTENDER_B2_KEY_ID"], os.environ["LOCK_EXTENDER_B2_APPLICATION_KEY"]); c.authorize(); c.extend(sys.argv[1], sys.argv[2], int(sys.argv[3])); print("repeat accepted")' <file name> <file id> <end of lock in milliseconds>`
   Expect `repeat accepted`. If B2 refuses it, stop: a retried update would fail the run, and the design must change.
9. Hide `long.bin` in the rehearsal bucket with `b2 file hide`.
   Expect a hide marker. Note its file ID.
10. Repeat the command from step 8 with `long.bin`, the hide marker's ID and the same future date.
    Expect `Refused`. B2 documents HTTP 405 for a hide marker.
11. Delete the key. Keep the bucket for 8 days, then delete it.
    `b2 key delete <rehearsal key id>`
    Expect the key to disappear from `b2 key list`.

If step 6 ends partial, read its reason in "Read a failed run" and stop before enabling the extender.

### Confirm the backup writer cutover

The extender shares its renewal window across tenants. Check the writers to the locked backup bucket.
Keep the extender disabled until the operator records the cutover.

1. Verify the deployed D3 admission policy for every workload allowed to hold a backup writer key, including `cell-backup-migrate`.
   Use task 4.2 evidence in [contain-cloud-controller-compromise](../../openspec/changes/contain-cloud-controller-compromise/design.md).
   Expect closed workload templates in force.
2. Wait for older Jobs and Pods that held a backup writer key outside D3 to finish.
   Expect no such workload still running. Admission only checks new writes.
3. Check provider inventory and the credential cutover record for keys reachable outside D3.
   Expect evidence that none existed or that each one has been revoked or expired.
4. Verify that previously issued write authorizations are invalid or expired.
   Use the provider's revocation evidence and validity limits for those authorizations.
   Expect no retained write authority from the retired keys.
5. Verify backup and restore with any replacement credentials.
   Expect both Jobs to succeed under the closed templates.

### Enable the extender

First complete "Deliver the Secret", "Pin the key in the watcher", "Rehearse on a disposable bucket", and
"Confirm the backup writer cutover".

1. In the private values file, set `keyCustodian.image` to the digest from the first released tag that contains
   `infra/key-custodian/src/keycustodian/lock_extender.py`, or a later release that contains it. Get the digest
   as "Choose the releases" says.
   Set `lockExtender.enabled` to `true`. Keep `retentionDays` equal to the bucket's default retention and `marginDays` equal to the watcher's margin.
   Expect the file to hold `lockExtender.enabled: true` and a digest for the image.
2. Render the chart.
   `helm template exomem-platform infra/helm/platform --namespace exomem-platform --no-hooks --values "${EVERMATTER_PLATFORM_VALUES:?set EVERMATTER_PLATFORM_VALUES}" | grep -c 'keycustodian.lock_extender'`
   Expect `1`. The chart refuses a threshold at or above R, an image without a digest, and a namespace that `cellctl` can write.
3. Do "Review the release" in [Cloud platform deploy](cloud-platform-deploy.md#render-and-upgrade-the-release).
   Expect the extender's objects and a custodian Deployment image change if the digest changes. Review other release changes separately.
4. Run [Upgrade with the command](cloud-platform-deploy.md#upgrade-with-the-command).
   If `lock-extender-secret` is open, pass `--crossed lock-extender-secret` after applying and checking the Secret.
   Expect a successful platform Deployment and a schedule for the CronJob.
   `kubectl --namespace exomem-lock-extension get cronjob lock-extender`
5. After the first scheduled run, read its result as "Read a failed run" describes.
   Expect `result=complete` with `extended` equal to `due`. A partial run leaves the coverage unverified.
6. If the run is partial, resolve its reported reason and check the next run.
   Expect a complete pass before relying on the margin. Every run starts its listing at the first page.
7. Do "Turn on the check", with the key watcher's margin equal to `lockExtender.marginDays`.
   Expect `backup lock: clear` in the watcher's log.

For an extra run, copy the CronJob's Job template to a new Job with a unique name and add `--manual` to its
arguments. Check that no extender Job is active. Start outside the scheduled window and leave at least W
plus 5 minutes before the next schedule. The extra run starts its window from the provider's time.

### Read a failed run

Each run ends with one log line: `lock extender: result=complete|partial`, then `reason=` for a partial run, then the
counts `due`, `extended` and `refused` and the `elapsed` seconds. On a partial run, `due` covers the pages processed
and `extended` counts acknowledged updates. The line holds no file name, file ID, cell ID or date.
Read the latest one with `kubectl --namespace exomem-lock-extension logs job/<job name> | grep 'lock extender: result='`.
Find the Job name with `kubectl --namespace exomem-lock-extension get jobs`. The CronJob keeps the last 3 complete
and 3 failed Jobs. A partial run exits with status 1, so its Job shows as failed.
The extender stops sending requests when it reaches the deadline or a fatal error. Earlier and in-flight requests can take effect.

| Reason | Meaning | Action |
| --- | --- | --- |
| `clock` | The local clock differs from the provider's by more than 5 minutes, or the provider sent no readable time. | Check the node's time sync. The next run retries. |
| `retention` | `lockExtender.retentionDays` is longer than the bucket's default retention, or the provider withheld or garbled it. | Compare the chart's value with the bucket's default retention. Follow "Change the retention period". Never lower the bucket's retention first. |
| `guard` | A new date would lie more than R plus one day ahead. | Stop. Suspend the CronJob: `kubectl --namespace exomem-lock-extension patch cronjob lock-extender --patch '{"spec":{"suspend":true}}'`. This is a defect in the extender: report it with the log line. |
| `deadline` | The run started after its window closed, reached its deadline, or received SIGTERM. | Check the start time, `elapsed` and `due`. If scheduled runs keep reaching their deadline, raise `lockExtender.parallelism` or `windowHours` within the threshold rule. Verify a complete pass. |
| `listing` | A listing call failed or returned an unreadable page, cursor or entry. | Check the provider's status and that the key holds `listFiles` and `readFileRetentions`. The next run retries. |
| `provider` | A request failed, the provider did not confirm an update, or the extender skipped a governance lock beyond the guard. An unconfirmed update may already have applied. | Check the key and its capabilities. If `refused` stays above 0, check current versions for governance locks and read their deadlines. Contact the provider if the failures persist. |
| `internal` | A defect in the extender. The line adds `detail=` with an error class and the innermost source file and line, never the message. | Report the line. Locks stay as they were or longer. |

A run that never started, such as a node that cannot schedule the Pod, writes no line. The watcher's alerts
cover it as they cover any missed run. A missed run that leaves every lock above the margin raises nothing.
After a long control-plane interruption, check for a complete pass after recovery and a fresh `backup lock: clear`.
Until both appear, the lock margin is unverified.

### Change the retention period

R lives in three places: the bucket's default retention (`backup_retention_days` in Terraform), the chart's
`lockExtender.retentionDays`, and the `defaultRetention` that the watcher's pinned set holds for the bucket.
The extender refuses to run while the chart's R is longer than the bucket's, so the order matters.
Keep `marginDays` plus one day plus `windowHours` below the new R: the chart refuses the render otherwise.

To raise R, Terraform goes first:

1. Set `backup_retention_days` in the cell-data root. Plan it, then apply it with the operator's approval.
   Expect one change, to the bucket's default retention.
2. Set `defaultRetention` of the backup bucket in the pinned set, as "Pin the media keys" step 3 does for the media bucket.
   Expect the watcher to report no drift on its next run.
3. Set `lockExtender.retentionDays` in the private values file. Upgrade the release.
   Expect the next run to end `result=complete`.

To lower R, the chart goes first:

1. Set `lockExtender.retentionDays` in the private values file. Upgrade the release.
   Expect the next run to end `result=complete`. A lower R only lowers the dates that later runs set. It never shortens a lock.
2. Set `backup_retention_days` in the cell-data root. Plan it, then apply it with the operator's approval.
   Expect one change, to the bucket's default retention.
3. Set `defaultRetention` of the backup bucket in the pinned set.
   Expect the watcher to report no drift on its next run.

## Turn on the backup lock watch

The backup lock watch alerts when a current version in the locked backup bucket has its lock end sooner than
the margin allows, or later than the retention period plus a day (`lock-cloud-backups-against-deletion` D2).
A missing or short lock shows that the lock extender missed a run, failed or skipped a version. A long lock shows a runaway
extension. The watcher lists the current version of every name in the backup bucket on each run.
It uses the deletion watch's backup list key, and it needs the capability `readFileRetentions` on that key.
Do this after "Pin the deletion watch". Agree the change with the owner of `contain-cloud-controller-compromise`
first, because that change owns the pinned set.

### Replace the watcher's backup list key

Adding a capability replaces the key, and the provider restores no deleted key. The old key stops working at step 3.
Until step 6, the deletion watch cannot list a backup prefix. Until step 10, the watcher reports the old key as
missing and the new key as unpinned. Those alerts are expected for that window. The apply keeps the new key ID
and key in sensitive outputs, so steps 4 and 5 read them from Terraform.

1. Use the HCP Terraform credentials, as [Cloud Terraform backend](cloud-terraform-backend.md) says.
   Map the BWS entries `EXOMEM_CELL_DATA_B2_MASTER_KEY_ID` and `EXOMEM_CELL_DATA_B2_MASTER_KEY` to `TF_VAR_cell_data_b2_application_key_id` and `TF_VAR_cell_data_b2_application_key`, through `bwsx-run`.
2. Plan the cell-data root: `infra/scripts/plan.sh cell-data <plan file>`
   Expect `1 to add, 0 to change, 1 to destroy`, the replacement of `key_watcher_backup_list`. If the plan holds any other change, stop.
3. With the operator's approval, apply the saved plan: `infra/scripts/apply_saved_plan.sh cell-data <plan file> --allow-destructive 'b2_application_key.key_watcher_backup_list'`
4. Store the new key ID in BWS prod, in place of the old value:
   `terraform -chdir=infra/terraform/cell-data output -raw key_watcher_backup_list_application_key_id | bwsx-secret set --project prod EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY_ID --format opaque-line`
5. Store the new key the same way: output `key_watcher_backup_list_application_key`, BWS name `EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY`.
6. Pipe each value from BWS into its GitHub secret, in place of the old value:
   `bwsx-run EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY_ID -- sh -c 'printf "%s" "$EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY_ID"' | gh secret set B2_WATCHER_BACKUP_LIST_KEY_ID --env key-watcher`
   Do the same for `EXOMEM_KEY_WATCHER_BACKUP_LIST_B2_KEY` into `B2_WATCHER_BACKUP_LIST_KEY`.
7. Open your copy of the current pinned set. Never write it from a template: it is live state.
8. In the `cell-data` account, replace the old key ID in `pinned_key_ids` with the ID from step 4.
9. Parse the file with the watcher before you write it. Run this in `infra/scripts`:
   `python3 -c 'import sys, b2_key_watcher as w; w.parse_pinned_set(open(sys.argv[1]).read())' <your file>`
   Expect no output.
10. Write the value back: `gh secret set KEY_WATCHER_PINNED_SET --env key-watcher < <your file>`
11. Keep the written file as your current copy, and the copy before it for undo.
    Keep both private, outside any scratch folder.
12. Run the watcher once: `gh workflow run b2-key-watcher.yml`.

Expected result: the run ends with `0 active` for both accounts and a line `deletions: <n> in the set, <w> watched: ...`.
The new key lists the backup bucket and reads each version's lock end, and no check uses that yet.

### Turn on the check

Do this only after the lock extender has finished its first complete run that extended versions
("Enable the extender", step 7). Before that run, every pack older than 7 days has no lock or a short one, and the alerts stay on.

1. Open your copy of the current pinned set.
2. In the `deletions` object, add `backup_lock` with the extender's margin in days.
   The watcher refuses a margin within a day of the bucket's retention:
   `"backup_lock": {"margin_days": 23}`
3. Parse the file with the watcher before you write it: run the command of step 9 above. Expect no output.
4. Write the value back: `gh secret set KEY_WATCHER_PINNED_SET --env key-watcher < <your file>`
5. Keep the written file as your current copy, and the copy before it for undo.
6. Run the watcher once: `gh workflow run b2-key-watcher.yml`. Read the run's duration.
   Expect `0 active` for both accounts and a line `backup lock: clear`.
7. If the run takes more than 15 minutes, raise `timeout-minutes` in `.github/workflows/b2-key-watcher.yml`, which stops a run at 20.
   A run that the timeout stops sends no heartbeat.

Expected result: the receiver holds `BACKUP_LOCK_MISSING`, `BACKUP_LOCK_SHORT`, `BACKUP_LOCK_LONG` and `BACKUP_LOCK_UNKNOWN` inactive.
The log names only the active lock tokens, never a count of versions.

`margin_days` must equal the margin in the lock extender's chart. Raise one without the other and the check
runs under the extender's margin: the watcher stays quiet about a lock that the extender would extend later.
The extender's own threshold absorbs its run window.
The watcher reports a version as missing when it has no lock or a governance-mode lock, because a key with the
bypass capability can lift a governance lock. It reports a version as short when its compliance-mode lock ends before the margin.
The two stay apart: a missing lock that stays active would hide the short locks of a later refused run,
because the receiver does not email an active alert again.
It reports a version as long when its compliance lock ends more than the retention period plus one day ahead.
A name whose newest version is a hide marker has no current version, so the watcher skips it.
A pinned set without `backup_lock` still parses, and its watcher lists no locks. To undo, remove `backup_lock`
and write the set back. The receiver keeps the last state of each token until you resolve it there.

| Alert | Meaning | Action |
| --- | --- | --- |
| `BACKUP_LOCK_MISSING` | At least one current version has no lock or a governance-mode lock | Read the lock extender's last log line. A version that was uploaded after the last run waits for the next one. A version that stays missing after a complete run is one the extender skipped: find why in "Read a failed run". |
| `BACKUP_LOCK_SHORT` | At least one current version has a compliance-mode lock that ends sooner than the margin | Check the lock extender's last run: see "Read a failed run". |
| `BACKUP_LOCK_LONG` | At least one current version has a compliance lock that ends more than the retention period plus one day ahead | Stop the lock extender and read its log. A lock cannot be shortened. |
| `BACKUP_LOCK_UNKNOWN` | The watcher could not read every current version's lock. It reports any missing, short or long lock it saw. Only a complete scan can clear those alerts. | Act on any lock alerts that accompany this one. Check the listing, the backup-list credential and its `readFileRetentions` capability. |

### Switch to parallel listing

Prepare the switch before the fleet reaches 2,000 cells. Start qualification when a watch exceeds ten minutes or an extender run takes more than half of W.

1. Select the signed custodian image digest and watcher revision that support parallel listing. Record both for qualification.
2. Compare the exact current names and version IDs from flat and parallel listings on a disposable locked bucket. Require identical sets.
3. Include root names, names equal to prefixes, paths outside `cells/`, and pagination at the root, `cells/` and one leaf.
4. At fleet load, require a complete watch within ten minutes and a complete extender run within half of W, including due updates.
5. After qualification, pin the tested custodian image digest in the platform values. Verify that the default-branch watcher contains the tested code.
6. Set `lockExtender.parallelListing` to `true` in the platform values.
7. Set `deletions.backup_lock.parallel_listing` to `true` in the current watcher pinned set.
8. Verify a complete extender run and `backup lock: clear` in the next watch.

To return to flat listing, set `lockExtender.parallelListing` to `false` and remove
`deletions.backup_lock.parallel_listing` from the watcher pinned set. Remove the watcher field before
rolling back its code. The earlier parser rejects an unknown field even when its value is `false`.

## Watch the age of the control-database backup

The control-database backup bucket hides backup sets and WAL files after the age that its rules pin, and
deletes a hidden version one day later. A nightly backup that stopped would leave the last set to that rule
after about 26 days. The key watcher therefore alerts when the newest finished backup set is older than the
pinned age, and when the bucket's lifecycle rules differ from the pinned rules. pgBackRest writes a set's `backup.manifest` when the backup completes, so the watcher dates each set
by that file.
The alert needs the list-only key that the control-durability root creates for this bucket.

1. Take the key from the control-durability root's outputs `control_db_backup_watch_key_id` and `control_db_backup_watch_key`.
   Store them as secrets `B2_WATCHER_CONTROL_DB_KEY_ID` and `B2_WATCHER_CONTROL_DB_KEY` of environment `key-watcher`.
   The key-retention render reads the same two names.
2. Read the bucket ID from the provider's bucket list for that key. The key sees one bucket.
3. Open your copy of the current pinned set. Add the top-level object `control_backup`.
   `prefix` is the backup sets' prefix, `<repository path>/backup/<stanza>/20`. `max_age_hours` is 36.
   `lifecycle_rules` is the bucket's `lifecycleRules` array, copied as is from the bucket list of step 2:
   `"control_backup": {"bucket_id": "<bucket id>", "prefix": "<backup set prefix>", "key_id_env": "B2_WATCHER_CONTROL_DB_KEY_ID", "key_env": "B2_WATCHER_CONTROL_DB_KEY", "max_age_hours": 36, "lifecycle_rules": [<the bucket's rules>]}`
4. Parse the file with the watcher before you write it. Run this in `infra/scripts`:
   `python3 -c 'import sys, b2_key_watcher as w; w.parse_pinned_set(open(sys.argv[1]).read())' <your file>`
   Expect no output.
5. Write the value back: `gh secret set KEY_WATCHER_PINNED_SET --env key-watcher < <your file>`
6. Keep the written file as your current copy, and the copy before it for undo.
7. Run the watcher once: `gh workflow run b2-key-watcher.yml`.

Expected result: the run prints `control backup: clear`, and the receiver holds `CONTROL_BACKUP_STALE`,
`CONTROL_BACKUP_RULES_DRIFT` and `CONTROL_BACKUP_LISTING_FAILURE` inactive. The log names no bucket, prefix or key.

A prefix with no finished backup counts as stale, so pin the watch only after the first nightly backup completes.
A pinned set without `control_backup` still parses, and its watcher lists nothing. To undo, remove `control_backup`
and write the set back. The receiver keeps the last state of each token until you resolve it there.

| Alert | Meaning | Action |
| --- | --- | --- |
| `CONTROL_BACKUP_STALE` | The newest `backup.manifest` under the backup-set prefix is older than `max_age_hours`, or the prefix holds none | Check the nightly backup job and its last run. Fix it before the bucket's age rule reaches the last set. |
| `CONTROL_BACKUP_RULES_DRIFT` | The bucket's lifecycle rules differ from the pinned `lifecycle_rules`, or the key no longer lists the bucket | Compare the rules with the control-durability root's last apply. A planned change updates the pinned rules in the same step. Otherwise restore the rules, then render the key retention sources again. |
| `CONTROL_BACKUP_LISTING_FAILURE` | The watcher could not list the prefix: the key is missing, the provider refused it, or the listing failed. The run sends no `CONTROL_BACKUP_STALE`. | Check the secrets `B2_WATCHER_CONTROL_DB_KEY_ID` and `B2_WATCHER_CONTROL_DB_KEY`. |

## Clean up after a cell deletion

The key custodian and the media edge purge every deleted cell's prefixes in the locked backup bucket and the
media bucket, on the cell's deletion grant. The custodian also deletes the cell's key in the cell-data account.
See "Purge a deleted cell's storage" in `cloud-cell-deletion.md`. The script has no apply mode for those buckets.

This section covers only the old founder bucket. A cell created before the key custodian keeps its backups
there, which has no lock and no executor. `cellctl` holds that cell's stored key until the cell migrates, but it
deletes neither the key nor the files. When such a cell reaches `deleted`, `cellctl` raises the platform alert
`cell-storage-cleanup-pending-<cell_id>`. It raises the alert again after each restart. The row keeps the cell's
B2 key ID as the mark of that clean-up.

The alert, `observed_at` and `updated_at` are inputs that `cellctl` controls. A compromised `cellctl`
could use them to get a live cell's key deleted. Act only on what the control database says.

1. Run this read-only query on the control database.
   `SELECT cell_id, desired_state, observed_state FROM exomem_cloud_cells WHERE cell_id = '<cell_id>';`
2. If the query shows no row, or `desired_state` is not `deleted`, stop. Treat the alert as a possible `cellctl` compromise.
3. Export the operator key for the `founder` account.
   `export CELL_CLEANUP_B2_KEY_ID=<key id> CELL_CLEANUP_B2_APPLICATION_KEY=<application key>`
4. Run the dry run for `founder`. It changes nothing and prints counts only. Take the old cloud bucket's ID
   from the `cloud_backup_bucket_id` output of `infra/terraform/durability`.
   Check the corresponding `cloud_backup_bucket_name` output to confirm the intended bucket; pass its ID to `--bucket-id`.
   `infra/scripts/cell_storage_cleanup.py <cell_id> --account founder --bucket-id <old cloud bucket id>`
5. If the dry run shows `keys_found` or `files_found` above 0, run its command again with `--apply`.
   This deletes the key and every file version under `cells/<cell_id>/` in the old bucket, hidden versions included.
   The old bucket has no lock, so no grace applies. Expect `keys_deleted` equal to `keys_found` and
   `files_deleted` equal to `files_found`.
6. Run the dry run again. The clean-up is complete when it shows `keys_found=0` and `files_found=0`.
   The alert does not show completion.

The script deletes only keys that the provider lists with the exact prefix `cells/<cell_id>/`, and only
versions that the provider lists under that prefix. Every step is safe to repeat.
The listing includes unfinished large files, and the script sends the same
[delete-file-version call](https://www.backblaze.com/apidocs/b2-delete-file-version) for each of them.
This runbook does not rely on that call to cancel an unfinished upload, because that provider behaviour
is unverified here. The final dry run counts unfinished files in `files_found`, so it shows any that remain.
If `keys_found` is more than 1, stop and ask why the provider holds two keys for one cell.

## Media bucket of a deleted cell

The media bucket stays in the founder account. Its only writer is the media edge, and no service holds
`deleteFiles` on it. `cellctl` reports a cell `deleted` only after the edge shows a set without the cell
(`add-cloud-media-store` D6, D9). After the cell's `purge_after`, the edge's purge pass hides each current name
under `cells/<cell_id>/`. The bucket's lifecycle rule deletes each hidden version when the media grace ends,
and cancels each unfinished large file. The key watcher reports each step with `CELL_DELETION_PENDING`,
`CELL_DELETION_HIDDEN` and `CELL_DELETION_ANOMALY`. Run no apply mode here: the script has none for this bucket.

Within the media grace, you can rescue a wrong deletion. Add the cell to the hold list `cellDeletion.holdCells`
first, then run the script with `--rescue`. A rescued file is ciphertext. "Hold a cell", "Release a hold" and
"Rescue hidden files" in `cloud-cell-deletion.md` give the steps, with the key and the dry run below.

1. Export an operator key for the founder account that is limited to the media bucket, with `listFiles` and
   `deleteFiles`. Deleting a hide marker deletes a file version. It needs no key capability.
   `export CELL_CLEANUP_B2_KEY_ID=<key id> CELL_CLEANUP_B2_APPLICATION_KEY=<application key>`
2. Run the dry run. Take the media bucket's ID from the `cloud_media_bucket_id` output of `infra/terraform/durability`; check `cloud_media_bucket_name` for the intended bucket.
   `infra/scripts/cell_storage_cleanup.py <cell_id> --account media --bucket-id <media bucket id>`
   Expect `uploads_found`, `hides_found` and `unfinished_found`. It changes nothing.

After the media grace, the dry run shows `uploads_found=0` and `unfinished_found=0`. If a current name remains after `purge_after` plus 1 day, the watcher
raises `CELL_DELETION_ANOMALY:<cell_id>`: follow "Triage an anomaly" in `cloud-cell-deletion.md`.
Delete the operator key when you finish.

## Staging objects of a deleted cell

Exports and imports stage their objects in the staging bucket under `cells/<cell_id>/`. No row tracks
them after the cell is gone. Before a cell reaches `deleted`, `cellctl` lists that prefix with its staging key,
deletes every version, delete marker and unfinished upload, and lists it again to prove it is empty.

The staging bucket also expires its objects. The lifecycle rule in `infra/terraform/cell-data/storage.tf`
(`cell_staging`) hides an object after `staging_object_expiry_days` (default 7 days) and deletes it
one day later. It cancels an unfinished upload after 2 days. The deletion does not wait for this lifecycle.

## Cut over from the old object-store account

Do this once. It moves object-store key creation from `cellctl` to the key custodian. It takes two Helm
releases, then one later step that cannot be undone: "Destroy the old controller key".

After release A, `cellctl` presigns, reads and removes export and import objects only in the staging bucket.
An export or import object left in the old bucket is orphaned.

### Choose the releases

The key custodian is in release 0.157.0 and later. The cell-deletion purge is in release 0.171.0 and later.
Take the `cellctl.image` digest from the cellctl attestation asset of the release that you choose.
The asset is named `evermatter-image-cellctl-<commit>-<digest>-<run>-<attempt>.sigstore.json`; a release cut before the name switch names it `exomem-image-cellctl-...`. Check the digest with
`gh attestation verify oci://ghcr.io/substrate-systems/evermatter-cellctl@sha256:<digest> --repo substrate-systems/evermatter --signer-workflow substrate-systems/evermatter/.github/workflows/release-please.yml --source-ref refs/tags/v<version>`.
The command passes only when the repository's release workflow signed the image on that release tag.
A release cut before the repository moved published its image as `ghcr.io/artexis10/exomem-cellctl`, built by `Artexis10/exomem`; verify it with
`gh attestation verify oci://ghcr.io/artexis10/exomem-cellctl@sha256:<digest> --owner artexis10 --signer-workflow Artexis10/exomem/.github/workflows/release-please.yml --source-ref refs/tags/v<version>`.
That command names the owner, not the repository: GitHub reports the moved repository as not found when `--repo` names it.
Use that one `cellctl.image` digest in both releases.

A release has a key custodian image of its own when its assets include a file named
`evermatter-image-key-custodian-<commit>-<digest>-<run>-<attempt>.sigstore.json` (`exomem-image-key-custodian-...` on a release cut before the name switch). Take the `keyCustodian.image` digest from that asset.
Check the digest with
`gh attestation verify oci://ghcr.io/substrate-systems/evermatter-key-custodian@sha256:<digest> --repo substrate-systems/evermatter --signer-workflow substrate-systems/evermatter/.github/workflows/release-please.yml --source-ref refs/tags/v<version>`.
A release without that asset runs the key custodian from the `cellctl` image, and its chart refuses the value `keyCustodian.image`.
The key custodian Deployment has no image pull secret. Before a cluster first runs the key custodian image, set the `evermatter-key-custodian` package's visibility to public in the organisation's GitHub package settings.

| Release | Content | `keyCustodian.enabled` |
| --- | --- | --- |
| A | The chart at the chosen release, the new `cellctl.image` digest, `cellData` and the cell-data Secrets | `false` |
| B | Release A, plus the key custodian and, to turn on the purge, `cellDeletion.grantPublicKeys` | `true` |

Release A starts the backup key conversion: see "Cross the backup key conversion" in
[Cloud platform deploy](cloud-platform-deploy.md#cross-the-backup-key-conversion). A failed wait in one combined release
would roll `cellctl` back after the conversion. In release B, only key custodian objects can roll back.
The chart keeps the key custodian namespace.

A cell that is created between the two releases has no object-store key, so its backup Jobs cannot start until
the key custodian's first sweep. This repository has no switch that pauses sign-ups, because Substrate admits
each new cell. Run release B right after release A.

### Prepare release A

1. Set `EVERMATTER_PLATFORM_VALUES` and `EVERMATTER_UPGRADE_DIR`, as "Review the release" in [Cloud platform deploy](cloud-platform-deploy.md#render-and-upgrade-the-release) says.
2. Run this read-only query for exports on the control database. Expect no rows.
   `SELECT export_id, cell_id, observed_state FROM exomem_cloud_exports WHERE observed_state IS NULL OR observed_state IN ('packing','ready') OR upload_id IS NOT NULL OR archive_version_id IS NOT NULL;`
3. Run this read-only query for imports. Expect no rows.
   `SELECT import_id, cell_id, observed_state FROM exomem_cloud_imports WHERE observed_state IS NULL OR observed_state NOT IN ('done','failed','expired','discarded');`
4. If a query returns rows, wait until `cellctl` ends them on their deadlines, or end them through the product. Run both queries again.
5. Run the key watcher once. Expect `0 active` for both accounts. If it reports a key, resolve that first.
   `gh workflow run b2-key-watcher.yml`
6. Create the key custodian's namespace, so that the secret apply can write into it and release B adopts it.
   `kubectl create namespace exomem-key-custody`
7. Label the namespace as owned by Helm.
   `kubectl label namespace exomem-key-custody app.kubernetes.io/managed-by=Helm`
8. Annotate the namespace with the release name and the release namespace.
   `kubectl annotate namespace exomem-key-custody meta.helm.sh/release-name=exomem-platform meta.helm.sh/release-namespace=exomem-platform`
9. Set `EVERMATTER_ACTIVE_SECRET_REGISTRY` and `EVERMATTER_ACTIVE_SECRET_REGISTRY_PUBLIC_KEY` to the
   `cloud-production-v2` pair under `infra/contracts/active-secret-registries/`.
   The pair adds the three cell-data credentials and drops `exomem-cloud-b2-key-management`.
   Dropping a destination does not delete its Secret. The old controller Secret stays until "Destroy the old controller key".
10. Run the secret apply in [Cloud platform deploy](cloud-platform-deploy.md). Expect 17 verified destinations.
11. List the two Secrets of `cellctl`. A missing Secret keeps `cellctl` down until the wait times out.
    `kubectl --namespace exomem-cloud get secret exomem-cloud-cell-data-staging exomem-cloud-cell-data-backup-list`
12. List the Secret of the key custodian. Release B needs it.
    `kubectl --namespace exomem-key-custody get secret exomem-key-custodian-b2`
13. Save the live values of the release as a reference. They are private: keep them out of tickets and chat.
    `helm get values exomem-platform --namespace exomem-platform > "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/live-values.yaml"`
14. Remove `cellctl.b2AccountId` and `cellctl.b2KeyManagementSecretName` from the private values file. The chart schema refuses both keys.
15. Set `cellData.backupBucketName`, `cellData.backupBucketId` and `cellData.stagingBucketName` from the `infra/terraform/cell-data` outputs.
    The staging bucket must differ from the backup bucket.
16. Set `cellData.endpoint` to the account's S3 endpoint, the value `s3ApiUrl` in the `b2_authorize_account` response.
17. Set `cellctl.image` to `ghcr.io/substrate-systems/evermatter-cellctl@sha256:<digest>` (`ghcr.io/artexis10/exomem-cellctl` for a release cut before the repository moved), the digest from "Choose the releases". The schema refuses a tag while `cellctl` is on.
18. Keep `cellctl.b2BucketName`, `cellctl.b2BucketId` and `cellctl.b2Endpoint`. A cell made before the switch still backs up to the old bucket with its stored key.
19. If the file sets `cellStorage.local.maxCellGib`, set a whole number, never `null`. Helm deletes a `null` key, and the schema then refuses the render.
    If `cellStorage.maxCellGib` is also set, use the same number, or the render fails with `must agree`.
20. Set `keyCustodian.enabled` to `false`.
21. If the release has a key custodian image of its own, set `keyCustodian.image` to `ghcr.io/substrate-systems/evermatter-key-custodian@sha256:<digest>`, the digest from "Choose the releases". The schema refuses the key custodian without it.

Expected result: the private values file holds the keys above. Its render has no `key-custod` object.
`helm template exomem-platform infra/helm/platform --namespace exomem-platform --no-hooks --values "${EVERMATTER_PLATFORM_VALUES:?set EVERMATTER_PLATFORM_VALUES}" | grep -c key-custod`
prints `0`.

### Run release A

1. Do "Review the release" in [Cloud platform deploy](cloud-platform-deploy.md#render-and-upgrade-the-release). Expect no error, and no object of the key custodian in the diff.
2. Do "Before the upgrade" under "Cross the backup key conversion" in the same runbook.
3. Run the queries of steps 2 and 3 of "Prepare release A" again. Expect no rows.
4. Do steps 1 and 3 of "Upgrade the release" in the same runbook. Step 3 has no `--atomic`.
5. If the upgrade fails, do "If the upgrade fails" in the same runbook.
6. After a rollback, stop. Do not run release B.
7. After a rollback, start again at step 1 once you know the cause of the failure.
8. Wait until `cellctl` is Ready. Its liveness probe restarts the pod when its heartbeat file is older than 120 seconds.
   `kubectl --namespace exomem-cloud get pods --selector app.kubernetes.io/name=cellctl`
9. Wait until each cell pod is replaced once. Allow up to 10 minutes for each cell.
   `kubectl get pods --all-namespaces --selector app.kubernetes.io/name=exomem-cell`
10. Note the time when the last cell pod is Ready, as `date -u +%FT%TZ` prints it. It is the rollout end.
11. Do "Verify" in the same runbook.
12. Read the `cellctl` pod again. If `RESTARTS` is above 0, find the cause before release B.
13. Compare the converted cells with all cells, for each desired state.
   `psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --command "SELECT desired_state, count(*) AS cells, count(cell_root_key_wrapped) AS converted FROM exomem_cloud_cells GROUP BY desired_state ORDER BY desired_state"`

Expected result: the `cellctl` pod is Ready and has 0 restarts. Every cell pod is Ready and was replaced once.
In the query of step 13, `converted` equals `cells` for each `running` and `read_only` row, and it is 0 for `deleted`.
A `stopped` cell converts when it next starts. The temporary copy of the key columns stays until release B ends.

### Run release B

1. If you turn on the purge, do steps 1 to 5 of "Turn on the purge" in [Cloud cell deletion](cloud-cell-deletion.md#turn-on-the-purge). Skip its step 6: step 4 below is that upgrade.
2. Set `keyCustodian.enabled` to `true` in the private values file.
3. Do "Review the release" in [Cloud platform deploy](cloud-platform-deploy.md#render-and-upgrade-the-release). Expect the diff to add only objects of the key custodian. If it changes `cellctl`, stop.
4. Do steps 1 and 2 of "Upgrade the release" in the same runbook. Step 2 has `--atomic`. Then do "Verify".
5. If the purge is on and the platform has the media edge, do step 7 of "Turn on the purge".
6. List the pod of the key custodian. Expect `key-custodian` Ready on the control-plane node.
   `kubectl --namespace exomem-key-custody get pods --output wide`
7. Read its log. Expect `key custodian:` lines, and no line with `not served`, `not read`, `cannot be read` or `sweep failed`.
   `kubectl --namespace exomem-key-custody logs deployment/key-custodian`
8. Count the cell namespaces.
   `kubectl get namespaces --output name | grep -cE '^namespace/(exo|evm)-cell-'`
9. Count the cell key Secrets.
   `kubectl get secrets --all-namespaces --field-selector metadata.name=cell-object-store-key --output name | wc -l`
10. Compare the two counts. Expect them equal. A deleting cell, or a cell that a deletion grant names, has no key.
11. Run the key watcher once. Expect `0 active` for both accounts.
    `gh workflow run b2-key-watcher.yml`
12. Do "After the backup key conversion" in [Cloud platform deploy](cloud-platform-deploy.md#after-the-backup-key-conversion). Use the rollout end of release A.

Expected result: the key custodian runs, and each live cell has the Secret `cell-object-store-key`.
The temporary copy of the key columns is deleted.

The key custodian also makes a key for each cell that was created before the switch. Such a cell ignores that key
and keeps its stored key until it migrates. The key watcher counts each such key as a per-cell key.

If the wait of release B fails, `--atomic` rolls the release back to release A. It removes the key custodian objects
and keeps the key custodian namespace. `cellctl` does not change.

## Destroy the old controller key

**Warning:** this section destroys the old account-wide controller key at the provider. The provider restores no
deleted key. The Terraform source of that key, `cloud_controller`, is no longer in `infra/terraform`, so no apply
can create it again. A `cellctl` from before release A reads that key as the non-optional `keyId` and
`applicationKey` of the old controller Secret. After step 3, that `cellctl` does not start, so a rollback to a
release before release A fails. Fix forward only.

Do this section only when all of these are true:

- Release B runs and the key custodian is Ready.
- The `cellctl` pod has 0 restarts over a soak that the operator chose.
- The key watcher reports `0 active` for both accounts.
- The operator approves the destroy.

1. Plan the durability root. Expect exactly one destroy, `b2_application_key.cloud_controller[0]`. If the plan holds another destroy, stop.
   `infra/scripts/plan.sh durability <plan>`
   The bucket's CORS header casing can show as an in-place update.
2. Apply that plan. This deletes the old account-wide key at the provider. Expect the apply to end without an error.
   `infra/scripts/apply_saved_plan.sh durability <plan> --allow-destructive 'b2_application_key.cloud_controller[0]'`
3. Delete the old controller Secret.
   `kubectl delete secret exomem-cloud-b2-key-management --namespace exomem-cloud`
4. Record its absence proof in the [retirement disposal](cloud-hosted-retirement.md) row for
   `k3s.cloud.exomem-cloud-b2-key-management.active`. Its SOPS artifact is already gone from the tree.
5. Open your copy of the current pinned set. Never write it from a template: it is live state.
6. In the `founder` account, remove the deleted key's ID from `pinned_key_ids`.
7. Write the pinned set back.
   `gh secret set KEY_WATCHER_PINNED_SET --env key-watcher < <your file>`
8. Run the key watcher once. Expect `0 active` for both accounts.
   `gh workflow run b2-key-watcher.yml`

Until step 7, the watcher reports the pinned key as missing. The alert is expected for that window.

Expected result: the key watcher reports `0 active` for both accounts. Only the key custodian holds a credential that can
create keys: see "Credentials".
