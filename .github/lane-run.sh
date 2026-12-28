cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
F="tests/test_semantic_segments.py tests/test_embedding_vector_reuse.py tests/test_vault_store_embeddings.py tests/test_semantic_drain.py tests/test_long_pages_get_vectors.py"
N="tests/test_linear_link_scan.py tests/test_embedding_migration.py tests/test_deferred_work_drain.py tests/test_embedding_streaming_builds.py tests/test_fast_ack_visibility.py tests/test_deferred_write_advisory.py tests/test_live_embedding_bounds.py tests/test_index_sync.py tests/test_media_allowance.py tests/test_records_recall_embeddings.py tests/test_write_overlap_vectors.py tests/test_semantic_unit_embeddings.py tests/test_semantic_unit_reconcile.py tests/test_vault_store_sidecar_registry.py"
G='^(FAILED|ERROR)|^E  |passed|failed'
echo "== the wide run, new code"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider $F 2>&1 | grep -E "$G" | cut -c1-260 | tail -40
K="stop_after or stop_between or save_is_found or passed_over or save_during or met_a_taken or stream_of_saves or bulk or admits_more or parked"
named() { python -m pytest -q -rA --timeout 300 -p no:cacheprovider tests/test_vault_store_embeddings.py tests/test_semantic_drain.py -k "$K" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|^E  |passed|failed" | cut -c1-240; }
echo "== the named tests, new code"; named
broken() { echo "== $1"; sed -i "$2" "$3"; git diff --stat | tail -1; named | grep -v ^PASSED; git checkout -q -- src/evermatter; }
V=src/evermatter/vault_store/vectors.py; D=src/evermatter/semantic_drain.py
broken "a long page waits for its batch" 's/if long_page or len(batch) >= publication/if len(batch) >= publication/' $V
broken "no publication before the topics" 's/waiting=waiting, before_topics=flush/waiting=waiting, before_topics=lambda: None/' $V
broken "a failed publication forgets its pages" 's/index.record_store_stamps(failed)/(lambda b: (batch.clear(), index.record_store_stamps(failed), batch.extend(b)))(list(batch))/' $V
broken "a stop drops the finished pages" 's/flush()  # The pages finished before the stop.*/pass/' $V
broken "no end of the turn for a save" 's/save_first = (long_page or rel in renewing)/save_first = (rel in renewing)/' $V
broken "a held save has no precedence" 's/ahead = self._held if .*/ahead = frozenset()/' $D
broken "held saves without a limit" 's/ahead = self._held if .*/ahead = self._held/' $D
broken "a page saved again is not held" 's/held.add(receipt.rel_path)  # saved again.*/pass/' $D
