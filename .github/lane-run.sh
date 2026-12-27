cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
F="tests/test_semantic_segments.py tests/test_embedding_vector_reuse.py tests/test_vault_store_embeddings.py tests/test_semantic_drain.py"
N="tests/test_embedding_migration.py tests/test_deferred_work_drain.py tests/test_embedding_streaming_builds.py tests/test_fast_ack_visibility.py tests/test_deferred_write_advisory.py tests/test_live_embedding_bounds.py tests/test_index_sync.py tests/test_media_allowance.py tests/test_records_recall_embeddings.py tests/test_write_overlap_vectors.py tests/test_semantic_unit_embeddings.py tests/test_semantic_unit_reconcile.py tests/test_vault_store_sidecar_registry.py"
G='^(FAILED|ERROR)|^E  |passed|failed'
echo "== new code"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider $F $N $(grep -v '^#' tests/pr_guard_modules.txt | tr '\n' ' ') 2>&1 | grep -E "$G" | cut -c1-260 | tail -40
echo "== the named tests, new code"
K="long_timed or parked or parking or always_fail or short_timed or free_capacity or short_lines or topic_scores or one_encode or busy_model or batches_do_not"
named() { python -m pytest -q -rA -p no:cacheprovider $F -k "$K" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|passed|failed" | grep -v "PASSED.*how_many_gaps" | cut -c1-220; }
named
echo "== timestamps counted in the word budget of every page"
sed -i 's/len(li\.text\.split())/(6 + len(li.text.split()))/' src/evermatter/semantic_segments.py; git diff --stat | tail -1
K="short_lines" named
git checkout -q -- src/evermatter
echo "== the policy without the rules"
sed -i 's/embedding_index\.PARKING_RULES, //' src/evermatter/semantic_drain.py; git diff --stat | tail -1
K="parking" named
git checkout -q -- src/evermatter
echo "== all vectors kept"
sed -i 's/def _topic_scores(lines: list\[TimedLine\], embed_fn: EmbedFn, batch: int | None = None)/def _topic_scores(lines: list[TimedLine], embed_fn: EmbedFn, _batch: int | None = None, batch: None = None)/' src/evermatter/semantic_segments.py; git diff --stat | tail -1
K="holds_no_more or long_timed" named
git checkout -q -- src/evermatter
echo "== the named tests, old code"
git checkout -q HEAD~1 -- src/evermatter && git diff --cached --stat | tail -1
named
