set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read" DEBUG="$W/native/read-engine/target/debug/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
stage() { echo "== $(date +%H:%M:%S) $*"; }
stage "it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -400
  echo "STOP: does not compile"; exit 3
fi
tests() {  # NAME SECONDS ARGS: the counts, each red test by name, and what it said
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; echo "$name: exit $?"
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=.*(passed|failed|error).*=$" "$T/$name.txt" | cut -c1-260
  grep -E "^(E  |_____)" "$T/$name.txt" | cut -c1-1400 | head -150
}
planted() {  # NAME FILE OLD NEW TESTS...: a mistake in one place, with which these tests must fail
  local name=$1 file=$2 old=$3 new=$4; shift 4
  cp "$file" "$T/before"
  OLD="$old" NEW="$new" "$PY" - "$file" <<'EDIT' || { echo "PLANTED $name: NOT PLACED"; return; }
import os, sys
from pathlib import Path
file = Path(sys.argv[1])
text = file.read_text()
sys.exit(f"found {text.count(os.environ['OLD'])} times") if text.count(os.environ["OLD"]) != 1 else file.write_text(text.replace(os.environ["OLD"], os.environ["NEW"]))
EDIT
  if cargo build --locked --manifest-path $M > "$T/planted.txt" 2>&1; then
    EVERMATTER_READ_ENGINE_BINARY="$DEBUG" timeout 900 "$PY" -m pytest -q -rfE --tb=short -p conftest "$@" > "$T/planted-$name.txt" 2>&1
    echo "PLANTED $name: exit $? (must be 1)"
    grep -E "^(FAILED|ERROR) |^E  " "$T/planted-$name.txt" | cut -c1-300 | head -6
  else
    echo "PLANTED $name: does not compile"; grep -E -A8 "^error" "$T/planted.txt" | head -30
  fi
  cp "$T/before" "$file"
}
engine_tests() {
  stage "every test of the engine"
  cargo test --locked --manifest-path $M > "$T/cargo.txt" 2>&1; grep -E "^test result|FAILED|failed|panicked|error" "$T/cargo.txt" | tail -40
  grep -A12 "panicked at" "$T/cargo.txt" | cut -c1-600 | head -80
  cargo clippy --locked --manifest-path $M --all-targets > "$T/clippy.txt" 2>&1; echo "clippy, in this lane's files:"; grep -E -B1 -A4 -- "--> src/(read|records|records/.*|loose|page|calendar|filters|links|shown|recall/row_names|listing/.*)\.rs:" "$T/clippy.txt" | cut -c1-200 | head -60
  bash native/lint.sh > "$T/lint.txt" 2>&1; echo "native/lint.sh: exit $?"; tail -5 "$T/lint.txt" | cut -c1-300
  cargo build --locked --manifest-path $M 2>&1 | tail -1
  cargo build --release --locked --manifest-path $M 2>&1 | tail -1
  [ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
  export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"
}
board() {
  stage "the scoreboard"
  PYTHONPATH="$W/src:$W/benchmarks" timeout 2400 "$PY" -m read_conformance --out "$T/board" --compare benchmarks/read_conformance/baseline.json > "$T/board.txt" 2>&1
  echo "board: exit $?"; grep -E "^ratchet|^\\|" "$T/board.txt" | cut -c1-600; tail -5 "$T/board.txt" | cut -c1-900
}
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"
for part in recalls doors; do stage "$part, as CI runs them"
timeout 4200 "$PY" native/run_tests.py $part > "$T/$part.txt" 2>&1; echo "$part: exit $?"
grep -E "(passed|failed)|^(FAILED|ERROR) " "$T/$part.txt" | cut -c1-260; grep -E "^(E  |_____)" "$T/$part.txt" | cut -c1-1400 | head -120; done
stage "guards and the Python modules of the door and of records"
tests guards 2400 -n auto $(grep '^tests/' tests/pr_guard_modules.txt)
tests python 3000 -n auto tests/test_record_formats.py tests/test_record_governance.py tests/test_records_title_lookup.py tests/test_record_queries_by_view.py tests/test_restricted_query_work.py tests/test_row_name_titles.py tests/test_read_engine_*.py tests/test_read_conformance.py tests/test_read_door_*.py
stage "end"
