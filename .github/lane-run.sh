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
  grep -E "^(E  |_____)" "$1" | cut -c1-1400 | head -150
}
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"
}
part() {  # NAME SECONDS PART: a part of the engine's Python tests, as CI runs it
  timeout "$2" "$PY" native/run_tests.py "$3" > "$T/$1.txt" 2>&1; said "$1" $?
  shown "$T/$1.txt"
}

stage "the category counts and the door's Python tests"
tests python 1500 -n auto tests/test_near_categories.py tests/test_closed_folder_category_counts.py tests/test_counts_follow_the_policy.py tests/test_search_totals_are_exact.py tests/test_request_paths_budget.py tests/test_read_door_*.py tests/test_record_governance.py
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE"
stage "the door in the real service"
tests service 900 -p conftest native/test_read_door_service.py
stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
