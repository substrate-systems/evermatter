cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
bash scripts/ci-install-restic.sh || echo "restic step failed"
export PATH="$RUNNER_TEMP/restic:$PATH"
python -m pytest -q -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv tests/test_cell_store.py tests/test_cell_store_collections.py tests/test_cell_store_held_rows.py tests/test_cell_init.py tests/test_cell_backup.py tests/test_cloud_import_job.py tests/test_cell_lease.py tests/test_runtime_readiness.py tests/test_lazy_imports.py tests/test_setting_names_in_step.py tests/test_scaffold_no_leak.py tests/test_preferred_command_names.py tests/test_cell_store_backup.py tests/test_cell_store_interrupted.py tests/test_cell_store_protocol.py tests/test_new_cell_in_the_store.py tests/test_init.py tests/test_vault_store_default_migration.py tests/test_vault_backup.py > $T/run.log 2>&1; R=$?
grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/run.log | cut -c1-300 | tail -40; exit $R
