cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() {
  echo "=== $1"; shift
  rm -rf "$T/bt"
  python -m pytest -q -rfEs -n 4 --durations 6 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1
  grep -E "^(FAILED|ERROR) |^SKIPPED|(passed|failed|error).* in [0-9]|s call " "$T/out" | cut -c1-260
  grep -E "^E   +(Asser|assert|KeyE|Attr|sqlite|Fail)" "$T/out" | cut -c1-300 | head -30
}
OWN="tests/test_new_cell_in_the_store.py tests/test_cell_store_backup.py tests/test_cell_store_collections.py tests/test_cloud_import_job.py"
run "the change's own four modules" $OWN
run "the other modules of the cell, its import and its start" \
  tests/test_cell_init.py tests/test_cell_store.py tests/test_cell_store_held_rows.py tests/test_cell_store_interrupted.py \
  tests/test_cell_store_protocol.py tests/test_cloud_import_discard.py tests/test_cloud_import_image.py \
  tests/test_cloud_import_recipient.py tests/test_cloud_operator_portability.py tests/test_init_root.py \
  tests/test_runtime_readiness.py tests/test_vault_store_default_migration.py tests/test_vault_store_import_release.py \
  tests/test_vault_store_rollback_stops.py tests/test_adoption_consume.py tests/test_import_filing.py \
  tests/test_enroll_from_recording.py
run "the guards of the whole repository" $(grep -vE '^\s*(#|$)' tests/pr_guard_modules.txt | sed -E 's#^(tests/)?#tests/#')
echo "=== the same four modules on the source before the change: the new behaviour must be red"
git checkout -q HEAD^ -- src
run "own modules, old source" $OWN
git checkout -q HEAD -- src
echo EXIT 0
