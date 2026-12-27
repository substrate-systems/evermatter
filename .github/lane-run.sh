cd "$W"
export EVERMATTER_DISABLE_EMBEDDINGS=1 XDG_STATE_HOME="$T/state" PYTHONPATH=src:tests
mkdir -p "$XDG_STATE_HOME"
uvx -q ruff check src/evermatter/due_state_rewrites.py src/evermatter/due_state.py src/evermatter/preserve.py tests/test_due_state_rewrites.py tests/test_source_backlog_projection.py
guards=$(grep -vE '^(#|$)' tests/pr_guard_modules.txt)
files=$(ls tests/test_due_state_*.py tests/test_media_*.py tests/test_artifact_role_*.py tests/test_pooled_media_processing.py \
  tests/test_source_backlog_projection.py tests/test_episode_backlog.py tests/test_preserve.py tests/test_backfill.py tests/test_upload_*.py \
  tests/test_markdown_original_repair*.py tests/test_identity_rewrite.py tests/test_derived_batch_receipts.py tests/test_mutation_terminal.py \
  tests/test_speech_attach_*.py tests/test_full_text_sections.py tests/test_vault_store_media.py tests/test_vault_store_served.py \
  tests/test_vault_store_binary_writers.py tests/test_vault_store_bypass_writers.py tests/test_vault_store_write_path.py \
  tests/test_collection_store_s1_gate.py tests/test_d8_replay.py tests/test_store_drain_background_reads.py tests/test_evidence_custody_default.py \
  tests/test_governance_graph_producer.py tests/test_review_dispositions.py tests/test_deferred_work_drain.py tests/test_root_writers.py)
rc=0
python -m pytest -q -p no:cacheprovider -n 4 --dist loadfile --tb=short $(printf '%s\n' $guards $files | sort -u) > "$T/all.log" 2>&1 || rc=$?
grep -vE '^[.sxX ]+\[ *[0-9]+%\]$' "$T/all.log" | tail -400
failed=$(grep -oE '^(FAILED|ERROR) tests/[^ ]+' "$T/all.log" | cut -d' ' -f2 | sort -u)
if [ -n "$failed" ]; then
  echo "== the same tests alone, with the change"
  python -m pytest -q -p no:cacheprovider --tb=no -rfE $failed 2>&1 | tail -40
  echo "== the same tests alone, without the change"
  git checkout -q HEAD^ -- src
  rm -f src/evermatter/due_state_rewrites.py
  python -m pytest -q -p no:cacheprovider --tb=no -rfE $failed 2>&1 | tail -40
fi
exit "$rc"
