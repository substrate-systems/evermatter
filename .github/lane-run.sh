cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}
bash scripts/ci-install-age.sh; export PATH="$RUNNER_TEMP/age:$PATH"
echo "== age $(age --version 2>&1)"
python -m pytest -v -rs -n 4 --timeout 900 --basetemp /tmp/nv tests/test_new_cell_in_the_store.py tests/test_cloud_import_job.py tests/test_cell_store.py > $T/run.log 2>&1; R=$?
grep -E '^FAILED|^ERROR|^SKIPPED|^E  | passed| failed' $T/run.log | cut -c1-300 | tail -40
echo "== replay $(grep -c 'PASSED.*swap_boundary' $T/run.log) passed"; exit $R
