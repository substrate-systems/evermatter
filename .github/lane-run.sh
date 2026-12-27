cd "$W"
unset T
export EVERMATTER_DISABLE_EMBEDDINGS=1 XDG_STATE_HOME="$(mktemp -d)" PYTHONPATH="$W/src:$W/tests"
guards=$(grep -vE '^(#|$)' tests/pr_guard_modules.txt)
files=$(ls tests/test_due_state_*.py tests/test_media_*.py tests/test_artifact_role_*.py tests/test_pooled_media_processing.py \
  tests/test_source_backlog_projection.py tests/test_episode_backlog.py tests/test_preserve.py tests/test_backfill.py tests/test_upload_*.py \
  tests/test_markdown_original_repair*.py tests/test_identity_rewrite.py tests/test_derived_batch_receipts.py tests/test_mutation_terminal.py \
  tests/test_speech_attach_*.py tests/test_full_text_sections.py tests/test_vault_store_media.py tests/test_vault_store_served.py \
  tests/test_vault_store_binary_writers.py tests/test_vault_store_bypass_writers.py tests/test_vault_store_write_path.py \
  tests/test_collection_store_s1_gate.py tests/test_d8_replay.py tests/test_store_drain_background_reads.py tests/test_evidence_custody_default.py \
  tests/test_governance_graph_producer.py tests/test_review_dispositions.py tests/test_deferred_work_drain.py tests/test_root_writers.py)
log=$(mktemp)
echo "== with the change"
rc=0
python -m pytest -q -p no:cacheprovider -n 4 --dist loadfile --tb=short $(printf '%s\n' $guards $files | sort -u) > "$log" 2>&1 || rc=$?
grep -E '^(FAILED|ERROR) |^E  |^[0-9]+ (passed|failed).* in ' "$log" | cut -c1-240 | tail -60
echo "== without the call in preserve.py: both tests of the order must fail"
sed -i '/due_state.refresh_rewritten_pages(/d' src/evermatter/preserve.py
grep -c refresh_rewritten_pages src/evermatter/preserve.py
python -m pytest -q -p no:cacheprovider --tb=line tests/test_due_state_after_reading.py 2>&1 | grep -E '^(FAILED|ERROR)|passed|failed' | cut -c1-240
git checkout -q -- src
exit "$rc"
