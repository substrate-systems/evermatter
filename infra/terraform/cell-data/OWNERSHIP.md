# Cell-data ownership

Owns only the Backblaze B2 cell-data member account's storage and keys: the locked
cell backup bucket, the export and import staging bucket, and six purpose-scoped
application keys (seven until the unscoped `cellctl` staging key is deleted). It never owns another account's resource, the Hetzner server,
Cloudflare, Kubernetes objects, or tenant records. Production changes use the
`cell-data/` remote-state key, and its credentials belong to the member account only.
Its provider variables are `cell_data_b2_application_key_id` and `cell_data_b2_application_key`,
unlike durability's `b2_*` names, so a `TF_VAR_b2_*` export meant for durability cannot feed it.

The backup bucket has compliance-mode Object Lock. Its lifecycle expires only
noncurrent versions, so a current restic pack never expires. A compliance lock
cannot be shortened or removed, so a longer `backup_retention_days` is hard to undo; the variable accepts 1 to 60 days.
The staging bucket has no lock; its lifecycle bounds the life of each object.

The key custodian key creates keys, and the provider cannot limit it to a bucket,
so it can mint any capability within this account. The out-of-cluster key watcher
(`infra/scripts/b2_key_watcher.py`) pins its key ID, the lock and lifecycle
settings, and every per-cell key shape. A change to a key capability or a bucket
setting here needs a matching change to the watcher's pinned set. The `cellctl`
keys cannot create keys: one reaches only the `cells/` prefix of the staging bucket,
and one only lists backup files. Until a later change deletes it, the earlier
unscoped `cellctl` staging key also exists and reaches the whole staging bucket. The protected
executor's key reaches only the `exports/` prefix of the staging bucket. Once the unscoped key is deleted,
no other key can write there. The
watcher's backup key holds only `listFiles` and `readFileRetentions` on the backup bucket. The watcher lists each deleted cell's
backup prefix and reads each current version's lock with it, and no in-cluster
component holds it. The lock extender's key lists the backup bucket, reads its default
retention and each version's lock, and extends a lock; it holds no write, delete, bypass or
key capability, and a compliance lock cannot be shortened (`infra/key-custodian`,
`keycustodian.lock_extender`).

When enabling encrypted exports in Home, set `staging_export_allowed_origins`
to its exact HTTPS origins. The staging bucket allows those origins to read
with signed GET URLs. Pin the resulting `corsRules` in the same rollout and
verify the watcher against the observed bucket settings.

Keys are created here only for the six roles above. The watcher's account-level
list-only key, and the key that applies this root when it is not the account's master
key, are operator-created. The watcher's pinned set lists every one of these keys.
