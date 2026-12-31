cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; local r=$?; [ $r = 0 ] || R=$r; grep -aE "^(FAILED|ERROR) tests|^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -60; }
R=0
run "collection files" tests/test_collection_store_views.py tests/test_collection_store_async_views.py tests/test_collection_store_edit_back.py tests/test_collection_store_swap.py tests/test_collection_store_service.py tests/test_floor_read_retries.py
run "files and store, twice" tests/test_vault_mode_parity.py
run "files and store, again" tests/test_vault_mode_parity.py
run "hosted cells" tests/test_cell_store*.py tests/test_runtime_readiness.py
run "lookups by key" tests/test_relation_queue.py tests/test_relation_queue_commands.py tests/test_relation_queue_graph_native.py tests/test_epistemic_graph.py tests/test_epistemic_graph_neighbors.py tests/test_epistemic_graph_relation_filter.py tests/test_epistemic_graph_freshness.py tests/test_epistemic_graph_dependency_sources.py tests/test_dreamer_profile_curation.py
run "moves and upgrades" tests/test_service_manager.py tests/test_vault_store_default_migration.py tests/test_vault_store_move_files.py tests/test_unattended_install.py tests/test_managed_service_e2e.py tests/test_vault_store_migration.py
run "the other changed modules" tests/test_collection_store_history.py tests/test_collection_store_migration.py tests/test_collection_store_replica.py tests/test_vault_folder_portability.py tests/test_vault_store_held.py tests/test_vault_store_redeem.py tests/test_vault_store_relationships.py tests/test_collection_store_served_import.py tests/test_vault_store_availability.py tests/test_scaffold_no_leak.py
KEEP=$R
broke() { echo "BREAK $1 (must fail)"; run "$1" "$2"; git checkout -q -- src; }
sed -i 's/refused = isinstance(error, StoreMoveFailed) and error.refused/refused = True/' src/evermatter/service_manager.py; git diff --stat | tail -1
broke "a timeout gives the attempt back" tests/test_service_manager.py::test_moves_that_never_finish_stop_costing_every_upgrade_the_same_outage
sed -i 's/default_migration.require_own_settings(Path(args.vault).resolve())/pass/' src/evermatter/__main__.py; git diff --stat | tail -1
broke "collections migrate without the guard" tests/test_vault_store_default_migration.py::test_a_move_under_the_settings_of_another_vault_leaves_both_vaults_as_they_are
exit $KEEP
