cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
CHANGED="src/evermatter/vault_portability.py src/evermatter/collection_store/history.py src/evermatter/record_history.py tests/test_vault_mode_parity.py tests/test_collection_store_history.py tests/test_vault_folder_portability.py"
SRC="src/evermatter/vault_portability.py src/evermatter/collection_store/history.py src/evermatter/record_history.py"
show() { grep -E "^(PASSED|FAILED|ERROR|XFAIL|XPASS)|^E  |passed|failed" | cut -c1-400; }
echo "== lint"
python -m ruff check $CHANGED 2>&1 | tail -20
echo "== privacy gate"
python scripts/validate-public-artifacts.py --repository 2>&1 | tail -8
echo "== comparison, with the repairs"
EVERMATTER_VAULT_PARITY_SEEDS=6 python -m pytest -q -rA -n 4 --timeout 600 -p no:cacheprovider tests/test_vault_mode_parity.py 2>&1 | show | tail -60
echo "== changed unit tests, with the repairs"
python -m pytest -q -rA -n 4 --timeout 600 -p no:cacheprovider tests/test_collection_store_history.py tests/test_vault_folder_portability.py 2>&1 | show | grep -E "imported|withheld_change|rebaseline|collision_code|FAILED|ERROR|^E  |passed|failed" | tail -60
echo "== new tests on the source before the repairs"
git checkout -q HEAD^ -- $SRC
python -m pytest -q -rA -n 4 --timeout 600 -p no:cacheprovider tests/test_vault_mode_parity.py -k "history_status or sibling or backlink or surface" 2>&1 | show | tail -40
python -m pytest -q -rA -n 4 --timeout 600 -p no:cacheprovider tests/test_collection_store_history.py tests/test_vault_folder_portability.py -k "imported_collection_vouches or withheld_change or rebaseline_acknowledges or collision_code" 2>&1 | show | tail -40
git checkout -q HEAD -- $SRC
git status --short | head
echo "== neighbours, with the repairs"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider tests/test_vault_portability.py tests/test_cloud_export.py tests/test_cloud_export_steps.py tests/test_cloud_operator_portability.py tests/test_vault_store_drained_export.py tests/test_vault_store_case_fold.py tests/test_record_history.py tests/test_record_history_natural_key.py tests/test_record_source_custody.py tests/test_records_retraction.py tests/test_incident_regressions.py tests/test_incident_structured_capture.py tests/test_collection_store_governance.py tests/test_collection_store_ownership.py tests/test_collection_store_export.py tests/test_vault_store_read_surface.py tests/test_sensitivity_lineage.py tests/test_planning_results.py tests/test_episode_records_leaf.py tests/test_rows_in_every_answer.py tests/test_collection_link_values.py tests/test_collection_title_while_creating.py tests/test_media_store.py 2>&1 | show | tail -60
echo "== repository-wide guard modules"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider $(grep -v '^#' tests/pr_guard_modules.txt | grep -v '^$') 2>&1 | show | tail -40
