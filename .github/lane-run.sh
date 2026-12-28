cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
F="tests/test_semantic_segments.py tests/test_embedding_vector_reuse.py tests/test_vault_store_embeddings.py tests/test_semantic_drain.py tests/test_long_pages_get_vectors.py"
N="tests/test_linear_link_scan.py tests/test_embedding_migration.py tests/test_deferred_work_drain.py tests/test_embedding_streaming_builds.py tests/test_fast_ack_visibility.py tests/test_deferred_write_advisory.py tests/test_live_embedding_bounds.py tests/test_index_sync.py tests/test_media_allowance.py tests/test_records_recall_embeddings.py tests/test_write_overlap_vectors.py tests/test_semantic_unit_embeddings.py tests/test_semantic_unit_reconcile.py tests/test_vault_store_sidecar_registry.py"
G='^(FAILED|ERROR)|^E  |passed|failed'
echo "== the wide run, new code"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider $F 2>&1 | grep -E "$G" | cut -c1-260 | tail -40
K="long_timed or parked or admits_more or short_timed or free_capacity or short_lines or topic_scores or one_encode or busy_model or over_the_budget or cut_in_batches or stop_during_a_transcript or stop_between or save_during"
R="busy_model or topic_scores_holds or cut_in_batches or stop_during_a_transcript or stop_between or save_during or parked or keep_failing"
named() { python -m pytest -q -rA -p no:cacheprovider $F -k "$K" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|passed|failed" | grep -v "PASSED.*how_many_gaps" | cut -c1-240; }
failing() { K="$R" named | grep -v ^PASSED; }
echo "== the named tests, new code"
named
broken() { echo "== $1"; sed -i "$2" "$3"; git diff --stat | tail -1; failing; git checkout -q -- src/evermatter; }
V=src/evermatter/vault_store/vectors.py
I=src/evermatter/embedding_index.py
broken "a stop publishes nothing" 's/        flush()  # The pages finished/        pass  # The pages finished/' $V
broken "a long page waits for its batch" 's/if long_page or len(batch) >= publication/if len(batch) >= publication/' $V
broken "no end of the turn for a save" 's/save_first = (long_page or rel in renewing)/save_first = (rel in renewing)/' $V
broken "the first page saved goes first" '/plan.work.reverse()/d' $V
broken "a page saved again keeps its first place" '/named.pop(path, None)/d' $V
broken "a stop is not seen inside an encode" '/foreground_priority.check_cancelled()/d' src/evermatter/embeddings.py
broken "the charge looks at the first batch alone" 's/for end in range(span, len(sizes))/for end in range(0)/' src/evermatter/semantic_segments.py
broken "a page scored at once takes no admission" '/batch = preparation.reserve_topics/,/return _chunks/s/with runtime_resources.model_admission():/with contextlib.nullcontext() if batch is None else runtime_resources.model_admission():/' src/evermatter/embeddings.py
broken "only the count before this one takes its turn" 's/CASE WHEN attempts >= ? THEN 0 ELSE attempts END/CASE WHEN attempts > ? THEN 0 ELSE attempts END/' $I
broken "a parked page whose retry fails counts on" 's/PARKED_ATTEMPTS, _FIRST_PARKED_ATTEMPTS,$/PARKED_ATTEMPTS, PARKED_ATTEMPTS,/' $I
broken "the parked count did not go up" 's/^PARKED_ATTEMPTS = (1 << 30) + 2/PARKED_ATTEMPTS = (1 << 30) + 1/' $I
