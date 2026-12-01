-- Mirrors the Substrate migration that adds what cellctl's own listings observed after a cell was deleted
-- (make-cloud-cells-operator-resistant task 1.5) and its grants stanza. It stands in for both until the contract
-- pin in substrate-contract.json reaches a Substrate commit that has them; the pinned files then replace this one.

-- backup_hidden_at: the newest hide marker under the cell's backup prefix, recorded at the first listing that
--   shows no current file. A locked-bucket cell's expiry window counts from it.
-- backup_absent_at: the first listing that shows no file version under the cell's backup prefix.
-- node_snapshots_cleared_at: the first time the cluster listed no node-local datastore snapshot taken before
--   the cell's last live key.
-- NULL means not observed yet, never "absent".
ALTER TABLE exomem_cloud_cells
  ADD COLUMN backup_hidden_at timestamptz,
  ADD COLUMN backup_absent_at timestamptz,
  ADD COLUMN node_snapshots_cleared_at timestamptz,
  ADD CONSTRAINT exomem_cloud_cells_node_snapshots_check CHECK (
    node_snapshots_cleared_at IS NULL OR last_live_key_destroyed_at IS NOT NULL);

-- The grants stanza. It runs after the pinned grants script, which revokes every earlier grant on the cell
-- table. cellctl already reads the whole table.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'exomem_cellctl') THEN
    GRANT UPDATE (backup_hidden_at, backup_absent_at, node_snapshots_cleared_at)
      ON exomem_cloud_cells TO exomem_cellctl;
  END IF;
END
$$;
