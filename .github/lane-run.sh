cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
echo "== whole modules on the joined state"
python -m pytest -q -n 4 --dist worksteal --timeout 900 -p no:cacheprovider tests/test_cell_store.py tests/test_cell_store_interrupted.py tests/test_cell_store_collections.py tests/test_cell_store_backup.py tests/test_vault_store_move_files.py tests/test_vault_store_rollback_stops.py tests/test_collection_store_swap.py tests/test_collection_store_migration.py tests/test_vault_store_migration.py tests/test_vault_store_default_migration.py tests/test_records_reads_last_commit.py tests/test_service_manager.py tests/test_unattended_install.py tests/test_managed_collections_migration.py 2>&1 | grep -E "^(FAILED|ERROR)|^E  |passed|failed" | cut -c1-260 | tail -80
echo "== the import that must not load its source, alone, with and without the read repair"
python -m pytest -q -p no:cacheprovider tests/test_collection_store_importer.py -k without_loading_the_source 2>&1 | grep -E "^E  |passed|failed" | cut -c1-200
