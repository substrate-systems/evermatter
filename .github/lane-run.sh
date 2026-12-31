set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
r(){ timeout 1900 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=600 -p no:cacheprovider "$@" > /tmp/t.txt 2>&1; b=$?; grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400 | tail -40; [ $b = 0 ] || tail -120 /tmp/t.txt | cut -c1-300; echo "PART $b"; }
t=0
r tests/test_vault_store_activation_listing.py tests/test_vault_store_admitted_view.py tests/test_vault_store_binary_writers.py tests/test_vault_store_browse_window.py tests/test_vault_store_canonicity.py tests/test_vault_store_category_limit.py tests/test_vault_store_corpus_scans.py tests/test_vault_store_derivation_queue.py tests/test_vault_store_drained_export.py tests/test_vault_store_embeddings.py tests/test_vault_store_graph_readers.py tests/test_vault_store_guard.py ; t=$((t|b))
r tests/test_vault_store_hub_edge_cut.py tests/test_vault_store_importer.py tests/test_vault_store_lexical_cut.py tests/test_vault_store_lifecycle_writers.py tests/test_vault_store_media.py tests/test_vault_store_mode.py tests/test_vault_store_navigation.py tests/test_vault_store_page_admission.py tests/test_vault_store_page_cut.py tests/test_vault_store_projector.py tests/test_vault_store_read_ahead.py tests/test_vault_store_read_surface.py ; t=$((t|b))
r tests/test_vault_store_readers.py tests/test_vault_store_rederive.py tests/test_vault_store_relationships.py tests/test_vault_store_resident_corpus.py tests/test_vault_store_save_warm.py tests/test_vault_store_scope_sets.py tests/test_vault_store_served.py tests/test_vault_store_sidecar_registry.py tests/test_vault_store_table_registry.py tests/test_vault_store_top_index.py tests/test_vault_store_unit_anchors.py tests/test_vault_store_visibility_parity.py ; t=$((t|b))
r tests/test_vault_store_write_cost.py ; t=$((t|b))
echo "PARTS $t"; exit $t
