export EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:tests:benchmarks PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
export XDG_STATE_HOME=$(mktemp -d /tmp/state.XXXXXXXX)
one() { n=$(basename "$1" .py); python -m pytest -q --tb=short -p no:cacheprovider --timeout=600 "$1" > "$T/$n" 2>&1; echo "$1 exit=$?"; grep -aE '^(FAILED|ERROR) |(passed|failed|error)' "$T/$n" | cut -c1-240 | tail -12; }
export -f one
printf "%s\n" tests/test_capture_nudge_files.py tests/test_cloud_upload_sessions.py tests/test_membench_tool_selection_canonical.py tests/test_nudge_diet.py tests/test_one_step_upload.py tests/test_planning_values_workflow.py tests/test_plugin_sync.py tests/test_profile_write_guard.py tests/test_prominence.py tests/test_repository_docs_reads.py tests/test_retrieve_nudge_working_set.py tests/test_timing_assertion_hygiene.py tests/test_upload_block.py tests/test_upload_tokens.py | xargs -P 3 -I{} bash -c 'one {}'
for f in "$T"/test_*; do grep -aq "^FAILED\|^ERROR" "$f" && { echo "== $f"; grep -aE "^E  " "$f" | head -30 | cut -c1-300; }; done; true
