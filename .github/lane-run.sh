bash scripts/ci-install-restic.sh; export PATH="$RUNNER_TEMP/restic:$PATH"
cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
python -m pytest -v -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv tests/test_cell_store_collections.py tests/test_cell_store.py tests/test_cell_store_held_rows.py tests/test_cell_store_interrupted.py tests/test_cell_store_backup.py tests/test_vault_store_default_migration.py tests/test_collection_store_migration.py tests/test_collection_store_served_import.py > $T/run.log 2>&1; R=$?
grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/run.log | cut -c1-300 | tail -60; exit $R
