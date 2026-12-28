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
  grep -E "^(E  |_____|native/.*: in )" "$1" | cut -c1-1200 | head -150
}
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"
}

stage "it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -500
  echo "STOP: does not compile"; exit 3
fi
grep -E -A8 "^warning" "$T/check.txt" | cut -c1-200 | head -80

stage "the engine that Python asks"
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"

stage "the neighbourhood, Python and the engine"
tests graph 1500 -n 4 -p conftest native/test_graph_context_parity.py

stage "every test of the engine"
cargo test --locked --manifest-path $M > "$T/cargo.txt" 2>&1; said "engine tests" $?
grep -E "^test result|FAILED|failed|panicked|error" "$T/cargo.txt" | tail -40
grep -A12 "panicked at" "$T/cargo.txt" | cut -c1-600 | head -80
stage "lint"
bash native/lint.sh > "$T/lint.txt" 2>&1; said "native/lint.sh" $?; tail -60 "$T/lint.txt" | cut -c1-240
"$PY" -m ruff check native src/evermatter/read_engine_graph_context_state.py 2>&1 | tail -20

stage "the guards of the repository"
tests guards 1200 -n auto $(grep '^tests/' tests/pr_guard_modules.txt)

stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
