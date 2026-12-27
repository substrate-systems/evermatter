cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
echo "== the swap that fails, by name"
python -m pytest -q -rA -n 3 --timeout 600 -p no:cacheprovider tests/test_managed_collections_migration.py -k "swap_failure" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|^E  |passed|failed" | cut -c1-260
echo "== whole modules"
python -m pytest -q -n 4 --dist worksteal --timeout 900 -p no:cacheprovider tests/test_managed_collections_migration.py tests/test_collection_store_{service,runtime,s1_gate,admission,cutover,bulk,derived,edit_back,importer,ownership,snapshot,collection_snapshot,schema}.py tests/test_vault_store_{availability,derivation_queue,kept_admission,marker,ownership,read_surface,read_write,rederive,served}.py tests/test_{runtime_readiness,service_installers,service_upgrade,upgrade_second_service,upgrade_guard,managed_service_e2e,managed_layout_helpers,install_name_move,rename_compat,deploy_restart_gate,setting_names_in_step}.py 2>&1 | grep -E "^(FAILED|ERROR)|^E  |passed|failed" | cut -c1-260 | tail -80
