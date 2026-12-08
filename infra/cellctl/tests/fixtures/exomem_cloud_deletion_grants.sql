-- Reduced local mirror of Substrate migration 0084_exomem_cloud_deletion_grants.sql. The contract pin
-- carries the canonical migration. This fixture keeps only its deletion_grant column and omits
-- deletion_stopped_at, the live-cell constraint and the finality and stop-time triggers; it remains because
-- control_test_contract.py has not been reordered to read 0084 as a pinned artifact.

-- The deletion grant: an Ed25519 JWT that Substrate signs when it deletes a cell.
ALTER TABLE exomem_cloud_cells ADD COLUMN deletion_grant text;

-- No grants stanza here: cellctl already reads the whole table and gets no write on this column. The final
-- pinned grants application gives substrate_app the write once the column exists.
