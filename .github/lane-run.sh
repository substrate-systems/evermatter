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
  grep -E "^(E  |_____|native/.*: in )" "$1" | cut -c1-1200 | head -100
}
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"
}

stage "every test of the engine"
cargo test --locked --manifest-path $M > "$T/cargo.txt" 2>&1; said "engine tests" $?
grep -E "^test result|FAILED|failed|panicked|^error" "$T/cargo.txt" | tail -40
stage "lint"
bash native/lint.sh > "$T/lint.txt" 2>&1; said "native/lint.sh" $?
grep -A3 -E "src/graph/" "$T/lint.txt" | cut -c1-200 | head -40
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"

stage "the neighbourhood, Python and the engine"
tests graph 1500 -n 4 -p conftest native/test_graph_context_parity.py
stage "the engine alone, with the list of the test modules"
PYTHONPATH="$W/src" tests engine 900 -n 4 native/test_read_engine.py

stage "pages and searches, as CI runs them"
timeout 2400 "$PY" native/run_tests.py "pages and searches" > "$T/ps.txt" 2>&1; said "pages and searches" $?
shown "$T/ps.txt"

stage "the Python modules of the door and the engine"
tests python 1200 -n auto tests/test_read_engine_*.py tests/test_read_door_*.py
stage "the guards of the repository"
tests guards 1200 -n auto $(grep '^tests/' tests/pr_guard_modules.txt)

stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
