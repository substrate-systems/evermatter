cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; local r=$?; [ $r = 0 ] || R=$r; grep -aE "^(FAILED|ERROR) tests|^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -60; }
R=0
run "parity" tests/test_vault_mode_parity.py
run "receipts and views" tests/test_collection_store_projection_access.py tests/test_collection_store_release_boundary.py tests/test_collection_store_governance.py tests/test_collection_store_async_views.py tests/test_collection_store_views.py tests/test_collection_store_view_paths.py tests/test_collection_store_summary.py tests/test_collection_store_edit_back.py tests/test_collection_store_structured_readers.py tests/test_collection_store_file_writers.py tests/test_collection_store_release_cache.py
run "service" tests/test_collection_store_service.py
run "governance and commands" tests/test_governance_egress.py tests/test_mutation_terminal.py tests/test_records_receipt_names_the_row.py tests/test_record_memory_command.py tests/test_plan_memory_command.py tests/test_planning_governance.py
exit $R
