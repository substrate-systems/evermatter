cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
bash scripts/ci-install-restic.sh || echo "restic step failed"
export PATH="$RUNNER_TEMP/restic:$PATH"
python -m pytest -q -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv tests/test_cell_store.py tests/test_cell_store_collections.py tests/test_cloud_import_job.py tests/test_cell_lease.py tests/test_new_cell_in_the_store.py tests/test_cell_init.py tests/test_vault_store_default_migration.py tests/test_vault_store_availability.py > $T/run.log 2>&1; R=$?
tail -12 $T/run.log | cut -c1-400; grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/run.log | cut -c1-300 | tail -60; exit $R
