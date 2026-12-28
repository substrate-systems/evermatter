set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
export PYTHONPATH="$W/src:$W/tests:$W/native"
bad=""
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2 code; shift 2
  echo "== $(date +%H:%M:%S) $name: $# arguments"
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short --durations=12 "$@" > "$T/$name.txt" 2>&1; code=$?
  echo "$name: exit $code"; [ "$code" = 0 ] || bad="$bad $name"
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) " "$T/$name.txt" | cut -c1-300
  grep -E "^(E  |_____)" "$T/$name.txt" | cut -c1-900 | head -80
  grep -E "^[0-9.]+s (call|setup|teardown)" "$T/$name.txt" | cut -c1-200
  [ "$code" != 124 ] || tail -c 1500 "$T/$name.txt"
}
git show HEAD^:.github/workflows/cell-memory-profile.yml > .github/workflows/cell-memory-profile.yml  # this run's own workflow stands there
tests workflows 300 tests/test_ci_reliability_contract.py
tests judge 300 tests/test_read_door_judge_parts.py
tests door 2400 -n 4 --dist worksteal tests/test_read_door_*.py
tests recall 2700 -n 4 --dist worksteal tests/test_recall_*.py tests/test_late_recall.py tests/test_reply_volatile.py tests/test_read_engine_gate.py \
  tests/test_reserved_admin_paths.py tests/test_recorded_positions.py tests/test_windows_read_engine_absent.py tests/test_stance_context.py
echo "== $(date +%H:%M:%S) ${bad:+RED:}${bad:-GREEN}"
[ -z "$bad" ]
