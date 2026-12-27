cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
echo "== the two dry-run tests and the replica swap, by name"
python -m pytest -q -rA -n 4 -p no:cacheprovider tests/test_vault_store_migration.py -k "a_move_refuses_a_relationships_block or a_move_reports_a_block" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|^E  |passed|failed" | cut -c1-260
python -m pytest -q -rA -n 4 -p no:cacheprovider tests/test_collection_store_migration.py -k "between-replica-renames or after-replica-install" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|^E  |passed|failed" | cut -c1-260
echo "== whole modules"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider tests/test_vault_store_embeddings.py tests/test_vault_store_migration.py tests/test_vault_store_move_files.py 2>&1 | grep -E "^(FAILED|ERROR)|^E  |passed|failed" | cut -c1-260 | tail -40
