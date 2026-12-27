cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
python -m pytest -q -n 8 --timeout 900 --basetemp /tmp/d1 tests/test_vault_store_default_migration.py tests/test_service_manager.py tests/test_unattended_install.py tests/test_cell_store_collections.py tests/test_cell_store.py > $T/a.log 2>&1; R=$?
grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/a.log | cut -c1-300 | tail -60
exit $R
