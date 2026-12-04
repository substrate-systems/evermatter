-- Mirrors the migration 0100 stanza of Substrate's scripts/exomem-cloud-grants.sql (make-cloud-cells-operator-resistant
-- task 1.5): cellctl's UPDATE on the key-expiry evidence columns. The migration itself is read from its Substrate commit
-- (`artifact_refs` in substrate-contract.json). The grants script at that commit also grants columns that later
-- migrations add, so it cannot run on a database built to the pin. This stanza stands in until the contract pin reaches
-- that commit; the pinned grants script then replaces this file.
--
-- It runs after the pinned grants script, which revokes every earlier grant on the cell table. cellctl already reads
-- the whole table.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'exomem_cellctl') THEN
    GRANT UPDATE (backup_hidden_at, backup_absent_at, node_snapshots_cleared_at)
      ON exomem_cloud_cells TO exomem_cellctl;
  END IF;
END
$$;
