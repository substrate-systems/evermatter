cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
bash scripts/ci-install-restic.sh || echo "restic step failed"
export PATH="$RUNNER_TEMP/restic:$PATH"
python -m pytest -q -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv tests/test_cell_store.py tests/test_cell_store_collections.py tests/test_cloud_import_job.py tests/test_cell_init.py tests/test_cell_lease.py tests/test_vault_store_availability.py tests/test_vault_store_default_migration.py tests/test_vault_store_migration.py tests/test_vault_store_import_release.py tests/test_vault_store_lifecycle_kills.py tests/test_collection_store_s1_gate.py $(grep -l "VAULT_STORE_CLOUD_CELL\|EVERMATTER_CLOUD_CELL\"" tests/test_*.py | sort) > $T/run.log 2>&1; R=$?
tail -12 $T/run.log | cut -c1-400; grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/run.log | cut -c1-300 | tail -60; exit $R
