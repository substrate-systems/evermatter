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

stage "the check of each save, its findings, the notice and the audit"
tests check 1500 -n auto tests/test_save_check*.py tests/test_save_findings.py tests/test_save_rebuild.py tests/test_write_intake_notice.py tests/test_save_audit*.py tests/test_save_route*.py tests/test_save_door*.py
stage "the engine"
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
cargo build --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG" PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"
stage "a save by the core, right after its commit"
tests after 2400 -p conftest native/test_saves_right_after.py native/test_save_route.py
stage "a service that is killed in the middle of a save, Python alone"
tests kills 1500 -n auto tests/test_vault_store_save_kills.py tests/test_save_state.py tests/test_vault_store_relation_additions.py tests/test_ci_reliability_contract.py
stage "a save that is killed"
tests killed 2400 -p conftest native/test_save_commit_hostile.py
stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
