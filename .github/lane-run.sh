cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
F="tests/test_semantic_segments.py tests/test_embedding_vector_reuse.py tests/test_vault_store_embeddings.py tests/test_semantic_drain.py"
G='^(FAILED|ERROR)|^E  |passed|failed'
echo "== new code"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider $F $(grep -v '^#' tests/pr_guard_modules.txt | tr '\n' ' ') 2>&1 | grep -E "$G" | cut -c1-260 | tail -40
echo "== the named tests, new code"
K="long_timed or parked or always_fail or short_timed or free_capacity or without_topic_scores"
python -m pytest -q -rA -p no:cacheprovider $F -k "$K" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|passed|failed" | cut -c1-220
echo "== the named tests, old code"
git checkout -q HEAD~1 -- src/evermatter && git diff --cached --stat | tail -1
python -m pytest -q -rA -p no:cacheprovider $F -k "$K" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|passed|failed" | cut -c1-220
