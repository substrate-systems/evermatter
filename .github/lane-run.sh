cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; local r=$?; [ $r = 0 ] || R=$r; grep -aE "^(FAILED|ERROR) tests|^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -60; }
R=0
run "changed modules and guards" $(git diff --name-only HEAD~1 -- tests | grep '/test_[^/]*\.py$' | tr "\n" " ") $(grep -v "^#" tests/pr_guard_modules.txt | tr "\n" " ")
run "kept saves" tests/test_vault_store_kept_admission.py tests/test_cloud_kept_save.py tests/test_kept_save_answers.py tests/test_write_intake*.py tests/test_records_receipt_names_the_row.py tests/test_collection_store_service.py
run "held, projection, import" tests/test_held_operation.py tests/test_vault_store_projector.py tests/test_vault_store_importer.py tests/test_vault_store_rollback_stops.py tests/test_vault_store_case_fold.py
run "moves and backups" $(ls tests/test_vault_backup*.py tests/test_vault_store_migrat*.py tests/test_collection_store_migration*.py tests/test_service_standby*.py tests/test_init*.py tests/test_server_runtime*.py 2>/dev/null | tr "\n" " ")
run "history and export" tests/test_record_history*.py tests/test_vault_portab*.py
run "hosted cells" $(ls tests/test_cell_store*.py | tr "\n" " ") tests/test_runtime_readiness.py
exit $R
