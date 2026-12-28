set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
export PYTHONPATH="$W/src:$W/tests"
echo "== 0. it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -400
  echo "STOP: does not compile"; exit 3
fi
tests() {  # NAME SECONDS ARGS: the counts, each red test by name, and what it said
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; echo "exit $?"
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) " "$T/$name.txt" | cut -c1-260
  grep -E "^(E  |_____)" "$T/$name.txt" | cut -c1-900 | head -150
}
echo "== 1. every test of the engine"
cargo test --locked --manifest-path $M 2>&1 | grep -E "^test result|FAILED|failed|panicked|error" | tail -20
cargo clippy --locked --manifest-path $M --all-targets 2>&1 | grep -E "^(warning|error)" | sort | uniq -c | tail -5
cargo build --release --locked --manifest-path $M 2>&1 | tail -2
[ -x "$W/native/read-engine/target/release/evermatter-read" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
echo "== 2. searches and recalls against Python, each reply through the door's proof"
tests t24 3000 -p conftest native/test_search_paging_parity.py native/test_search_parity.py native/test_search_hunt.py native/test_recall_parity.py native/test_recall_behind.py native/test_query_records_parity.py native/test_recheck_L1.py native/test_folded_names_parity.py native/test_vector_search_parity.py
echo "== 3. the door"
tests t26 1500 tests/test_read_door_*.py tests/test_read_engine*.py
echo "== 4. the door in the real service"
tests t28 2400 -p conftest native/test_read_door_search.py native/test_read_door_service.py
echo "== 5. the scoreboard"
PYTHONPATH="$W/src:$W/benchmarks" timeout 1800 "$PY" -m read_conformance --out "$T/board" --compare benchmarks/read_conformance/baseline.json 2>&1 | cut -c1-1500 | tail -60
