set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
r(){ timeout 1900 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=600 -p no:cacheprovider "$@" > /tmp/t.txt 2>&1; b=$?; grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400 | tail -40; [ $b = 0 ] || tail -120 /tmp/t.txt | cut -c1-300; echo "PART $b"; }
t=0
r tests/test_vault_store_admission_batches.py tests/test_vault_store_availability.py tests/test_vault_store_browse_drill.py tests/test_vault_store_bypass_writers.py tests/test_vault_store_case_fold.py tests/test_vault_store_corpus_census.py tests/test_vault_store_default_migration.py tests/test_vault_store_disk_never_decides.py tests/test_vault_store_edge_view_rows.py tests/test_vault_store_governed_writers.py tests/test_vault_store_graph_state.py tests/test_vault_store_held.py ; t=$((t|b))
r tests/test_vault_store_import_release.py tests/test_vault_store_kept_admission.py tests/test_vault_store_lifecycle_kills.py tests/test_vault_store_marker.py tests/test_vault_store_migration.py tests/test_vault_store_move_files.py tests/test_vault_store_ownership.py tests/test_vault_store_page_catalogue.py tests/test_vault_store_parent_readers.py tests/test_vault_store_ranked_rows.py tests/test_vault_store_read_freshness.py tests/test_vault_store_read_write.py ; t=$((t|b))
r tests/test_vault_store_redeem.py tests/test_vault_store_relation_additions.py tests/test_vault_store_rename_pressure.py tests/test_vault_store_rollback_stops.py tests/test_vault_store_scope_pass.py tests/test_vault_store_search_requests.py tests/test_vault_store_sidecar_cut.py tests/test_vault_store_structure_readers.py tests/test_vault_store_text_merge.py tests/test_vault_store_twin.py tests/test_vault_store_unit_readers.py tests/test_vault_store_wal_bound.py ; t=$((t|b))
r tests/test_vault_store_write_path.py ; t=$((t|b))
echo "PARTS $t"; exit $t
