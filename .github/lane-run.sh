cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; local r=$?; [ $r = 0 ] || R=$r; grep -aE "^(FAILED|ERROR) tests|^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -60; }
R=0
run "recall" tests/test_stored_latest_rows.py tests/test_changed_collections_leave_recall.py tests/test_deleted_pages_leave_recall.py tests/test_working_set_state.py tests/test_working_set_packet.py tests/test_working_set_temporal_currency.py tests/test_activate_context_maps.py tests/test_activate_context_request_path.py tests/test_activate_context_records_bounded_work.py tests/test_map_request_budget.py tests/test_context_views.py
run "readers" tests/test_collection_store_structured_readers.py tests/test_vault_store_served.py tests/test_release_agreement.py tests/test_replaced_source_serves_nothing.py tests/test_records_digest.py tests/test_scaffold_no_leak.py tests/test_user_notes.py
exit $R
