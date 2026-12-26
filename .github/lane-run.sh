# The tests of the read door and of the engine's answers, without any change to the source. Every red test is named.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -E "^(error|warning)|-->|Finished" | head -30
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -2

part() {  # part NAME SECONDS PYTEST-ARGS: the counts, each red test with its reason, and the first lines of each reason
  local name=$1 limit=$2; shift 2
  echo "== $name"
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short --durations=6 "$@" > "/tmp/part.txt" 2>&1
  echo "exit $?"
  grep -E "^[.FEsx]+( +\[ *[0-9]+%\])?$" /tmp/part.txt | cut -c1-120
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in |^[0-9.]+s (call|setup)" /tmp/part.txt | cut -c1-600
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-260 | awk '/^___/ {n = 0} n++ < 9' | head -170
}

echo "== engine units"
cargo test --release --locked --manifest-path native/read-engine/Cargo.toml recall::day 2>&1 | grep -E "^error|-->|test result: .* [1-9][0-9]* passed|FAILED|panicked" | head -30
part parity 1500 -p conftest native/test_search_parity.py native/test_recall_parity.py
part door 2700 -p conftest native/test_read_door_search.py native/test_read_door_recall.py
part "page reads" 1200 -p conftest native/test_read_door_service.py native/test_recall_behind.py native/test_page_roles_parity.py
mapfile -t near < <(grep -lE "read_door|read_engine_recall_day|recall_fit|comparison_gaps|served_context|vocabulary_delta|find_referents" tests/test_*.py)
part related 1500 "${near[@]}"
part "other recalls" 1500 -p conftest native/test_recall_day_parity.py native/test_recall_work_parity.py native/test_recall_units_parity.py native/test_recall_conversation_parity.py
