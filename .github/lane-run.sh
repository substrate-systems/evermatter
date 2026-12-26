set -eu
cd "$W"
python_bin=$(command -v python)
before="$T/judge-before"
git worktree add --detach "$before" HEAD^
cp tests/test_read_door_judge_parts.py "$before/tests/"
(
  cd "$before"
  set +e
  PYTHONPATH=src:tests "$python_bin" -m pytest -q --tb=short tests/test_read_door_judge_parts.py -k 'cut_search_cannot_confuse or failed_worker or filtered_line or once_only_content or partial_search_compares or recall_cut_compares or declared_fit or skill_without or receipt_cannot or reordering_hits'
  old_status=$?
  test "$old_status" -eq 1
)
PYTHONPATH=src:tests "$python_bin" -m pytest -q --tb=short tests/test_read_door_judge_parts.py
PYTHONPATH=src:tests "$python_bin" -m pytest -q --tb=short tests/test_read_door_search.py tests/test_read_door_recall.py tests/test_read_door_shadow.py tests/test_vocabulary_delta.py tests/test_read_door_serve.py
cargo build --locked --manifest-path native/read-engine/Cargo.toml
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/debug/evermatter-read"
PYTHONPATH=src:tests "$python_bin" -m pytest -q --tb=short native/test_search_parity.py native/test_read_door_search.py native/test_read_door_recall.py
