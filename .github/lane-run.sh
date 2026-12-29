set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
shown() {
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=.*(passed|failed|error).*=$" "$1" | cut -c1-260
  grep -E "^(E  |_____)" "$1" | cut -c1-1400 | head -150
}
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  PYTHONPATH="$W/src:$W/tests:$W/benchmarks" timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"
}
bench() {  # NAME TREE [SETTING=VALUE ...]
  local name=$1 tree=$2; shift 2
  [ $SECONDS -lt 3900 ] || { echo "$name: NOT RUN, no time"; bad="$bad $name"; return; }
  ( cd "$tree" && env PYTHONPATH="$tree/src:$tree/tests:$tree/native:$tree/benchmarks" SECONDS_OF_READS=180 PAGES=30 ROWS=40 FOLDERS=600 \
      BURNERS=2.5 CALLERS=4 "$@" timeout 1500 "$PY" -m pytest -q -s --tb=short -p conftest native/test_read_door_time.py ) > "$T/$name.txt" 2>&1
  said "$name" $?
  grep -E "^== (ready|measured)" "$T/$name.txt" | cut -c1-12000
  shown "$T/$name.txt"
}
nproc
stage "the door's unit tests"
tests unit 1200 -n auto tests/test_read_door_*.py tests/test_service_ingress.py tests/test_call_ledger.py \
  tests/test_tool_failure_logging.py tests/test_ci_reliability_contract.py

stage "the engine"
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$RELEASE"
git worktree add -q "$T/before" HEAD^
cp native/test_read_door_time.py "$T/before/native/"

stage "before, 1"
bench before1 "$T/before"
stage "after, 1"
bench after1 "$W"
stage "no door"
bench alone1 "$W" ALONE=1
stage "before, 2"
bench before2 "$T/before"
stage "after, 2"
bench after2 "$W"

stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
