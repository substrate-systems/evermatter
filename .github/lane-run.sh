set -u
cd "$W" || exit 1
python_bin=$(command -v python)
before="$T/judge-before"
failed=0
evaluate() {
  phase=$1
  shift
  printf '\n%s\n' "$phase"
  "$@" || failed=1
}
old_judge() (
  git worktree add --detach "$before" HEAD^ || exit 2
  cp tests/test_read_door_judge_parts.py "$before/tests/" || exit 2
  cd "$before" || exit 2
  PYTHONPATH=src:tests "$python_bin" -m pytest -q --tb=short tests/test_read_door_judge_parts.py -k 'cut_search_cannot_confuse or failed_worker or filtered_line or once_only_content or partial_search_compares or recall_cut_compares or declared_fit or skill_without or receipt_cannot or reordering_hits or search_log_scores'
  test "$?" -eq 1
)
export PYTHONPATH=src:tests
evaluate 'Old judge counterexamples' old_judge
evaluate 'Part 2 counterexamples and controls' "$python_bin" -m pytest -q --tb=short tests/test_read_door_judge_parts.py
evaluate 'Affected Python modules' "$python_bin" -m pytest -q --tb=short tests/test_read_door_search.py tests/test_read_door_recall.py tests/test_read_door_shadow.py tests/test_vocabulary_delta.py tests/test_read_door_serve.py tests/test_recall_reply_fits.py tests/test_reply_volatile.py
if cargo build --locked --manifest-path native/read-engine/Cargo.toml; then
  export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/debug/evermatter-read"
  evaluate 'Native search and recall' "$python_bin" -m pytest -q --tb=short -p conftest native/test_search_parity.py native/test_read_door_search.py native/test_read_door_recall.py
else
  failed=1
fi
exit "$failed"
