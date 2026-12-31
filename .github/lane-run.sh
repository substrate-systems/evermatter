cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; local r=$?; [ $r = 0 ] || R=$r; grep -aE "^(FAILED|ERROR) |^=* ?[0-9]+ (passed|failed).* in [0-9]" "$T/out" | cut -c1-260 | tail -40; }
R=0; python --version
run "changed" tests/test_embedded_lease.py tests/test_local_store_lease.py tests/test_new_cell_in_the_store.py tests/test_init_root.py tests/test_cell_store.py tests/test_cell_store_backup.py tests/test_cell_store_collections.py tests/test_cell_store_held_rows.py tests/test_cell_store_interrupted.py tests/test_state_root_placement.py tests/test_vault_backup.py tests/test_vault_store_availability.py tests/test_vault_store_import_release.py tests/test_reserved_admin_paths.py tests/test_vault_store_default_migration.py
run "lease and service" $(ls tests/test_writer_lease*.py) tests/test_service_manager.py tests/test_vault_mode_parity.py
run "collection store" tests/test_collection_store_*.py
exit $R
