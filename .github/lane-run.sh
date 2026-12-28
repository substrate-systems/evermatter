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

stage "it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -400
  echo "STOP: does not compile"; exit 3
fi
grep -E -A8 "^warning" "$T/check.txt" | cut -c1-200 | head -60

stage "every test of the engine"
cargo test --locked --manifest-path $M > "$T/cargo.txt" 2>&1; said "engine tests" $?
grep -E "^test result|panicked" "$T/cargo.txt" | tail -8
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"

stage "the names and continuations"
PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native" tests names 600 -p conftest native/test_missing_names_parity.py

stage "random standing facts, seed by seed"
for seed in $(seq 1 24); do
  [ $SECONDS -lt 2300 ] || { echo "seed $seed and later: NOT RUN, no time"; break; }
  PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native" EVERMATTER_REVIEW_SEED=$seed timeout 300 "$PY" -m pytest -q -rfE --tb=short -p conftest \
    --log-cli-level=WARNING native/test_review_R2.py -k "test_random_standing_facts_and_tasks" > "$T/seed.txt" 2>&1; code=$?
  echo "seed $seed: exit $code, asked again $(grep -c 'a commit landed before the proof' "$T/seed.txt")"
  [ $code = 0 ] || { bad="$bad seed-$seed"; shown "$T/seed.txt" | head -20; }
  grep "a commit landed before the proof" "$T/seed.txt" | cut -c1-160 | head -4
done

stage "recalls, as CI runs them"
part recalls 720 recalls
stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
