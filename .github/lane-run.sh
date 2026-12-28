cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
python -m pytest -q -rA --timeout 300 -p no:cacheprovider tests/test_cell_store_collections.py -k "way_back or rollback" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|^E  |passed|failed" | cut -c1-260
