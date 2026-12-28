cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}
bash scripts/ci-install-restic.sh > /dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"; restic version
run() {
  echo "=== $1"; shift
  rm -rf "$T/bt"
  python -m pytest -q -rfEs -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1
  grep -E "^(FAILED|ERROR) tests|^SKIPPED|(passed|failed).* in [0-9]" "$T/out" | cut -c1-260
}
run "the cell's own modules" tests/test_cell_store_collections.py tests/test_cell_store_backup.py tests/test_cell_store_interrupted.py tests/test_new_cell_in_the_store.py tests/test_cloud_import_job.py
git checkout -q HEAD^ -- src
run "the repaired test, old source: both must be red" tests/test_cell_store_collections.py -k test_a_cell_logs_why_its_store_step_stopped
echo EXIT 0
