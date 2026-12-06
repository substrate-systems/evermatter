# Plan only: mocked providers never contact a B2 account or HCP workspace.
mock_provider "b2" {}
mock_provider "random" {}

override_resource {
  target          = random_id.bucket_suffix
  override_during = plan
  values          = { hex = "1a2b3c4d" }
}

override_resource {
  target          = b2_bucket.cell_backups
  override_during = plan
  values          = { bucket_id = "mock-backup-bucket", account_id = "mock-account" }
}

override_resource {
  target          = b2_bucket.cell_staging
  override_during = plan
  values          = { bucket_id = "mock-staging-bucket" }
}

variables {
  cell_data_b2_application_key_id = "mock-only"
  cell_data_b2_application_key    = "mock-only"
  bucket_prefix                   = "exomem-private-alpha"
}

run "backup_bucket_is_private_encrypted_and_compliance_locked" {
  command = plan

  assert {
    condition = (
      b2_bucket.cell_backups.bucket_name == "exomem-private-alpha-cell-backup-1a2b3c4d" &&
      b2_bucket.cell_backups.bucket_type == "allPrivate" &&
      one(b2_bucket.cell_backups.default_server_side_encryption).mode == "SSE-B2" &&
      length(b2_bucket.cell_backups.cors_rules) == 0
    )
    error_message = "The backup bucket must be private, encrypted and closed to browser origins."
  }

  assert {
    condition = (
      one(b2_bucket.cell_backups.file_lock_configuration).is_file_lock_enabled == true &&
      one(one(b2_bucket.cell_backups.file_lock_configuration).default_retention).mode == "compliance" &&
      one(one(one(b2_bucket.cell_backups.file_lock_configuration).default_retention).period).duration == 30 &&
      one(one(one(b2_bucket.cell_backups.file_lock_configuration).default_retention).period).unit == "days"
    )
    error_message = "Every new backup version must carry a 30-day compliance-mode lock."
  }
}

run "backup_lifecycle_expires_only_noncurrent_versions" {
  command = plan

  assert {
    condition = (
      length(b2_bucket.cell_backups.lifecycle_rules) == 1 &&
      one(b2_bucket.cell_backups.lifecycle_rules).file_name_prefix == "" &&
      one(b2_bucket.cell_backups.lifecycle_rules).days_from_hiding_to_deleting == 1 &&
      one(b2_bucket.cell_backups.lifecycle_rules).days_from_starting_to_canceling_unfinished_large_files == 2 &&
      one(b2_bucket.cell_backups.lifecycle_rules).days_from_uploading_to_hiding == null
    )
    error_message = "Only noncurrent versions and unfinished uploads may expire; a current backup pack must never be hidden by the lifecycle."
  }
}

run "staging_bucket_is_private_unlocked_and_expires_objects" {
  command = plan

  assert {
    condition = (
      b2_bucket.cell_staging.bucket_name == "exomem-private-alpha-cell-staging-1a2b3c4d" &&
      b2_bucket.cell_staging.bucket_type == "allPrivate" &&
      one(b2_bucket.cell_staging.file_lock_configuration).is_file_lock_enabled == false &&
      length(b2_bucket.cell_staging.cors_rules) == 0
    )
    error_message = "The staging bucket must be private, unlocked and closed to browser origins by default."
  }

  assert {
    condition = (
      length(b2_bucket.cell_staging.lifecycle_rules) == 1 &&
      one(b2_bucket.cell_staging.lifecycle_rules).file_name_prefix == "" &&
      one(b2_bucket.cell_staging.lifecycle_rules).days_from_uploading_to_hiding == 7 &&
      one(b2_bucket.cell_staging.lifecycle_rules).days_from_hiding_to_deleting == 1 &&
      one(b2_bucket.cell_staging.lifecycle_rules).days_from_starting_to_canceling_unfinished_large_files == 2
    )
    error_message = "Staging objects must be hidden after seven days, deleted a day later, and abandoned uploads cancelled."
  }
}

run "staging_import_cors_allows_only_configured_origins" {
  command = plan

  variables {
    staging_import_allowed_origins = ["https://app.example.test"]
  }

  assert {
    condition = (
      length(b2_bucket.cell_staging.cors_rules) == 1 &&
      toset(one(b2_bucket.cell_staging.cors_rules).allowed_origins) == toset(["https://app.example.test"]) &&
      toset(one(b2_bucket.cell_staging.cors_rules).allowed_operations) == toset(["s3_put"]) &&
      length(b2_bucket.cell_backups.cors_rules) == 0
    )
    error_message = "Only the staging bucket may allow browser PUTs, and only from configured origins."
  }
}

run "encrypted_export_cors_allows_only_get_from_the_configured_origins" {
  command = plan

  variables {
    staging_import_allowed_origins = ["https://import.example.test"]
    staging_export_allowed_origins = ["https://home.example.test"]
  }

  assert {
    condition = (
      length(b2_bucket.cell_staging.cors_rules) == 2 &&
      [for rule in b2_bucket.cell_staging.cors_rules : toset(rule.allowed_origins)
        if toset(rule.allowed_operations) == toset(["s3_get"])
      ] == [toset(["https://home.example.test"])] &&
      [for rule in b2_bucket.cell_staging.cors_rules : toset(rule.allowed_origins)
        if toset(rule.allowed_operations) == toset(["s3_put"])
      ] == [toset(["https://import.example.test"])] &&
      b2_bucket.cell_staging.bucket_type == "allPrivate" &&
      length(b2_bucket.cell_backups.cors_rules) == 0
    )
    error_message = "Each browser origin must have only its configured operation on the private staging bucket."
  }
}

run "export_origins_must_be_explicit" {
  command = plan

  variables {
    staging_export_allowed_origins = ["https://*.example.test"]
  }

  expect_failures = [var.staging_export_allowed_origins]
}

run "key_custodian_creates_keys_and_nothing_else" {
  command = plan

  assert {
    condition = (
      toset(b2_application_key.key_custodian.capabilities) == toset(["listKeys", "writeKeys", "deleteKeys"]) &&
      b2_application_key.key_custodian.bucket_id == null &&
      b2_application_key.key_custodian.bucket_ids == null &&
      b2_application_key.key_custodian.name_prefix == null
    )
    error_message = "The custodian key must have exactly the account-wide key-management capabilities and no file access."
  }
}

run "cellctl_staging_key_reaches_only_the_staging_bucket" {
  command = plan

  assert {
    condition = (
      b2_application_key.cellctl_staging_cells.bucket_ids == toset(["mock-staging-bucket"]) &&
      toset(b2_application_key.cellctl_staging_cells.capabilities) == toset([
        "listBuckets", "listFiles", "readFiles", "writeFiles", "deleteFiles"
      ])
    )
    error_message = "The cellctl staging key must be limited to the staging bucket with exactly its five capabilities."
  }
}

run "cellctl_backup_key_can_only_list_the_backup_bucket" {
  command = plan

  assert {
    condition = (
      b2_application_key.cellctl_backup_list.bucket_ids == toset(["mock-backup-bucket"]) &&
      toset(b2_application_key.cellctl_backup_list.capabilities) == toset(["listBuckets", "listFiles"])
    )
    error_message = "The cellctl backup key must be limited to the backup bucket and hold only listBuckets and listFiles."
  }
}

run "key_watcher_backup_key_lists_the_backup_bucket_and_reads_its_locks" {
  command = plan

  assert {
    condition = (
      b2_application_key.key_watcher_backup_list.key_name == "exomem-cell-data-key-watcher-backup-list" &&
      b2_application_key.key_watcher_backup_list.bucket_id == null &&
      b2_application_key.key_watcher_backup_list.bucket_ids == toset(["mock-backup-bucket"]) &&
      b2_application_key.key_watcher_backup_list.name_prefix == null &&
      toset(b2_application_key.key_watcher_backup_list.capabilities) == toset(["listFiles", "readFileRetentions"])
    )
    error_message = "The key watcher's backup key must only list the backup bucket's file versions and read their locks."
  }
}

run "lock_extender_key_extends_locks_and_cannot_shorten_write_or_delete" {
  command = plan

  assert {
    condition = (
      b2_application_key.lock_extender.key_name == "exomem-cell-data-lock-extender" &&
      b2_application_key.lock_extender.bucket_id == null &&
      b2_application_key.lock_extender.bucket_ids == toset(["mock-backup-bucket"]) &&
      b2_application_key.lock_extender.name_prefix == null &&
      toset(b2_application_key.lock_extender.capabilities) == toset([
        "listBuckets", "readBucketRetentions", "listFiles", "readFileRetentions", "writeFileRetentions"
      ])
    )
    error_message = "The lock extender key must be limited to the backup bucket with exactly its five capabilities: no write, delete, bypass or key capability."
  }
}

run "controller_staging_key_is_limited_to_cells" {
  command = plan

  assert {
    condition = (
      b2_application_key.cellctl_staging_cells.name_prefix == "cells/" &&
      b2_application_key.cellctl_staging_cells.bucket_ids == toset(["mock-staging-bucket"])
    )
    error_message = "The controller's staging key must be limited to the cells/ prefix of the staging bucket."
  }

  # The first apply only adds keys: B2 restores no deleted key, and cellctl holds this one until its Secret changes.
  assert {
    condition = (
      b2_application_key.cellctl_staging.key_name == "exomem-cell-data-cellctl-staging" &&
      b2_application_key.cellctl_staging.name_prefix == null
    )
    error_message = "The unscoped staging key must stay unchanged until cellctl runs on the scoped key."
  }
}

run "only_the_executor_key_can_write_exports" {
  command = plan

  # The unscoped cellctl_staging key is left out: the second step of "Scope the staging keys" deletes it.
  # A key reaches an object under exports/ when it has no name prefix, or its prefix and exports/ share a start.
  # The key custodian is account-wide and holds no file capability: it can only mint keys, which the key watcher pins.
  assert {
    # Only the scope attributes are read: a whole key carries its sensitive secret, which crashes the failure report.
    condition = toset([
      for name, key in {
        cellctl_staging  = { capabilities = b2_application_key.cellctl_staging_cells.capabilities, bucket_ids = b2_application_key.cellctl_staging_cells.bucket_ids, name_prefix = b2_application_key.cellctl_staging_cells.name_prefix }
        executor_staging = { capabilities = b2_application_key.executor_staging.capabilities, bucket_ids = b2_application_key.executor_staging.bucket_ids, name_prefix = b2_application_key.executor_staging.name_prefix }
        cellctl_backup   = { capabilities = b2_application_key.cellctl_backup_list.capabilities, bucket_ids = b2_application_key.cellctl_backup_list.bucket_ids, name_prefix = b2_application_key.cellctl_backup_list.name_prefix }
        watcher_backup   = { capabilities = b2_application_key.key_watcher_backup_list.capabilities, bucket_ids = b2_application_key.key_watcher_backup_list.bucket_ids, name_prefix = b2_application_key.key_watcher_backup_list.name_prefix }
        lock_extender    = { capabilities = b2_application_key.lock_extender.capabilities, bucket_ids = b2_application_key.lock_extender.bucket_ids, name_prefix = b2_application_key.lock_extender.name_prefix }
        key_custodian    = { capabilities = b2_application_key.key_custodian.capabilities, bucket_ids = b2_application_key.key_custodian.bucket_ids, name_prefix = b2_application_key.key_custodian.name_prefix }
      } : name
      # A key with no bucket list is account-wide, so it reaches the staging bucket too.
      if length(setintersection(key.capabilities, ["writeFiles", "deleteFiles"])) > 0 &&
      try(contains(key.bucket_ids, "mock-staging-bucket"), true) &&
      (key.name_prefix == null || startswith("exports/x", key.name_prefix) || startswith(key.name_prefix, "exports/"))
    ]) == toset(["executor_staging"])
    error_message = "Only the executor's key, and the unscoped key until it is deleted, may write or delete under exports/ in the staging bucket."
  }

  assert {
    condition = (
      b2_application_key.executor_staging.name_prefix == "exports/" &&
      b2_application_key.executor_staging.bucket_ids == toset(["mock-staging-bucket"]) &&
      toset(b2_application_key.executor_staging.capabilities) == toset([
        "listBuckets", "listFiles", "readFiles", "writeFiles", "deleteFiles"
      ])
    )
    error_message = "The executor's key must be limited to exports/ in the staging bucket with exactly its five capabilities."
  }
}
