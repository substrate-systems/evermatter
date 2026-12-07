# The key custodian is the only key that creates object-store keys (contain-cloud-controller-compromise D9).
# The provider allows key creation only on an account-level key, so it cannot be limited to a bucket.
resource "b2_application_key" "key_custodian" {
  key_name = "exomem-cell-data-key-custodian"
  # B2 capability names are protocol tokens.
  capabilities = ["listKeys", "writeKeys", "deleteKeys"]
}

# The staging key cellctl held before the staging prefixes. It reaches the whole bucket, exports/ included. B2 keys are
# immutable, so adding a prefix here would replace the key in use. A later change deletes this resource once cellctl
# runs on cellctl_staging_cells ("Scope the staging keys" in docs/runbooks/cloud-key-custody.md).
resource "b2_application_key" "cellctl_staging" {
  key_name     = "exomem-cell-data-cellctl-staging"
  bucket_ids   = [b2_bucket.cell_staging.bucket_id]
  capabilities = ["listBuckets", "listFiles", "readFiles", "writeFiles", "deleteFiles"]
}

# cellctl presigns and removes legacy export and import objects, which all sit under cells/<cell_id>/. It cannot
# create keys or reach a backup. The prefix keeps it off exports/, which only the executor's key can change
# (contain-cloud-controller-compromise D4).
resource "b2_application_key" "cellctl_staging_cells" {
  key_name     = "exomem-cell-data-cellctl-staging-cells"
  bucket_ids   = [b2_bucket.cell_staging.bucket_id]
  name_prefix  = "cells/"
  capabilities = ["listBuckets", "listFiles", "readFiles", "writeFiles", "deleteFiles"]
}

# The protected executor owns the encrypted exports under exports/<cell_id>/ (contain-cloud-controller-compromise D4):
# multipart upload and completion, the exact-version read, and cleanup. It is the only key that can mutate that prefix.
resource "b2_application_key" "executor_staging" {
  key_name     = "exomem-cell-data-executor-staging"
  bucket_ids   = [b2_bucket.cell_staging.bucket_id]
  name_prefix  = "exports/"
  capabilities = ["listBuckets", "listFiles", "readFiles", "writeFiles", "deleteFiles"]
}

# cellctl lists backup versions for bookkeeping only. listBuckets stays because S3-compatible
# tools need it even on a restricted key (infra/key-custodian/src/keycustodian/storage/interface.py).
resource "b2_application_key" "cellctl_backup_list" {
  key_name     = "exomem-cell-data-cellctl-backup-list"
  bucket_ids   = [b2_bucket.cell_backups.bucket_id]
  capabilities = ["listBuckets", "listFiles"]
}

# The out-of-cluster key watcher lists each deleted cell's backup prefix with this key
# (automate-cell-storage-deletion D4). No in-cluster component holds it, so a compromised cluster
# cannot blind the watcher's view of a purge. It also reads each current version's lock end, to
# alert when the lock extender misses a run (lock-cloud-backups-against-deletion D2).
resource "b2_application_key" "key_watcher_backup_list" {
  key_name   = "exomem-cell-data-key-watcher-backup-list"
  bucket_ids = [b2_bucket.cell_backups.bucket_id]
  # B2 capability names are protocol tokens: listFiles lists versions, start entries and hide markers,
  # and readFileRetentions shows each version's lock end. Neither changes a file or a lock.
  capabilities = ["listFiles", "readFileRetentions"]
}

# The backup lock extender (lock-cloud-backups-against-deletion D2) keeps every current backup version's
# compliance-mode lock ahead of the margin. It may list the bucket, read its default retention, read each
# version's lock and extend it, and nothing else. It holds no bypassGovernance and no write, delete or key
# capability, and a compliance lock can never be shortened or removed, so the key cannot remove a backup.
# A leaked key can lock any current or hidden version in compliance mode past the job's date limit
# (design D2, "Residual").
resource "b2_application_key" "lock_extender" {
  key_name   = "exomem-cell-data-lock-extender"
  bucket_ids = [b2_bucket.cell_backups.bucket_id]
  # B2 capability names are protocol tokens. listBuckets and readBucketRetentions let the extender refuse
  # a retention longer than the bucket's; listFiles and readFileRetentions find the versions that are due;
  # writeFileRetentions extends one.
  capabilities = ["listBuckets", "readBucketRetentions", "listFiles", "readFileRetentions", "writeFileRetentions"]
}
