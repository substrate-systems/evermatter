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
python_planted() {  # NAME FILE OLD NEW TEST: a mistake in a Python file, with which this test must fail
  local name=$1 file=$2 old=$3 new=$4; shift 4
  cp "$file" "$T/before"
  if OLD="$old" NEW="$new" "$PY" -c 'import os,sys
from pathlib import Path
file = Path(sys.argv[1]); text = file.read_text(); old = os.environ["OLD"]
sys.exit(f"found {text.count(old)} times") if text.count(old) != 1 else file.write_text(text.replace(old, os.environ["NEW"]))' "$file"; then
    timeout 600 "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/planted-$name.txt" 2>&1
    echo "PLANTED $name: exit $? (must be 1)"
    grep -E "^(FAILED|ERROR) |^E  " "$T/planted-$name.txt" | cut -c1-300 | head -6
  else
    echo "PLANTED $name: NOT PLACED"
  fi
  cp "$T/before" "$file"
}
engine_tests
stage "names that no page has, and the other page files"
tests names 1800 -p conftest native/test_missing_names_parity.py native/test_root_layout_pages_parity.py native/test_title_parity.py native/test_read_page_parity.py
stage "records queries and titles"
tests records 1800 -p conftest native/test_query_records_parity.py
stage "the guards of the repository"
tests guards 2400 -n auto $(grep '^tests/' tests/pr_guard_modules.txt)
stage "the Python modules that this change touches"
tests python 2400 -n auto tests/test_ci_reliability_contract.py tests/test_read_conformance.py tests/test_read_engine_*.py tests/test_read_door_*.py tests/test_service_ingress*.py
stage "the door in the real service"
tests service 2400 -p conftest native/test_read_door_service.py
board
stage "planted mistakes"
planted walk native/read-engine/src/read/missing.rs 'None if !listing::KEPT.is_kept() => return found,' 'None if !listing::KEPT.is_kept() && page.is_empty() => return found,' \
  native/test_missing_names_parity.py::test_a_path_that_names_nothing_is_left_to_python_until_the_vaults_files_are_listed
planted published native/read-engine/src/records/names.rs 'AND p.collection_id IN (SELECT value FROM json_each(?))' 'AND p.collection_id=(SELECT value FROM json_each(?))' \
  native/test_query_records_parity.py::test_a_title_finds_its_rows_in_every_field_of_text_as_python_does
python_planted saves src/evermatter/read_door.py 'return command if command != RECORDS_REST or asks_records(body) else None' 'return command' \
  tests/test_read_door_on.py::test_a_save_of_a_record_never_goes_to_the_door_and_a_query_does
python_planted paths scripts/ci_change_scope.py '"src/evermatter/kbdir.py", ' '' tests/test_ci_reliability_contract.py
stage "end"
