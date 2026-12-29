set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read" DEBUG="$W/native/read-engine/target/debug/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
# Each step says its exit code, and one that is not 0 decides the exit code of the run.
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
shown() {  # FILE: the counts, each red test by name, and what it said
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=.*(passed|failed|error).*=$" "$1" | cut -c1-260
  grep -E "^(E  |_____)" "$1" | cut -c1-1400 | head -120
}
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"
}

stage "it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -300
  echo "STOP: does not compile"; exit 3
fi
grep -E -A8 "^warning" "$T/check.txt" | cut -c1-200 | head -40

stage "lint"
bash native/lint.sh > "$T/lint.txt" 2>&1; said "lint" $?
grep -E -B12 -A6 "src/records|src/links" "$T/lint.txt" | cut -c1-220 | head -60

stage "every test of the engine"
cargo test --locked --manifest-path $M > "$T/cargo.txt" 2>&1; said "engine tests" $?
grep -E "^test result|panicked" "$T/cargo.txt" | tail -8
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"
P="$W/src:$W/tests:$W/benchmarks:$W/native"
TIMED=native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole

stage "the records reads against Python"
PYTHONPATH="$P" tests records 900 -p conftest -n auto --dist worksteal --deselect=$TIMED native/test_query_records_parity.py
PYTHONPATH="$P" EVERMATTER_READ_ENGINE_BINARY="$DEBUG" tests records-timed 300 -p conftest $TIMED

stage "the engine alone, and the neighbours that ask for records"
tests engine-alone 600 native/test_read_engine.py
PYTHONPATH="$P" tests neighbours 900 -p conftest -n auto --dist loadfile native/test_read_door_service.py \
  native/test_page_links_parity.py native/test_recall_day_parity.py

stage "the guards"
tests guards 600 tests/test_read_engine_literals.py tests/test_scaffold_no_leak.py tests/test_read_door_on.py \
  tests/test_read_door_shadow.py tests/test_read_door_recall.py

stage "the conformance scoreboard against its baseline"
PYTHONPATH="$W/src:$W/benchmarks" timeout 900 "$PY" -m read_conformance --engine "$RELEASE" --out "$T/conf" \
  --compare benchmarks/read_conformance/baseline.json > "$T/conf.txt" 2>&1; said "conformance" $?
grep -E "records-(filtered|sorted)-by-a-link|not compared|differs|^FAIL|worse|answered no case" "$T/conf.txt" | cut -c1-300 | head -30
tail -25 "$T/conf.txt" | cut -c1-240

stage "without the change: the new tests with the sources of the base"
git checkout -q HEAD^ -- src native/read-engine/src
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
PYTHONPATH="$P" timeout 600 "$PY" -m pytest -q -rfE --tb=short -p conftest native/test_query_records_parity.py \
  -k "by_a_link or links_show_as_python or export_as_json or aggregate_is_pythons" > "$T/base.txt" 2>&1
echo "base: exit $? (the new test must fail here)"
grep -E "^[0-9]+ (passed|failed)|^FAILED |^=.*(passed|failed).*=$" "$T/base.txt" | cut -c1-260
grep -E "^E  " "$T/base.txt" | cut -c1-300 | head -6
git checkout -q HEAD -- src native/read-engine/src

stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
