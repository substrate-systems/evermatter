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
engine_tests
stage "records over MCP and over REST, titles by row names, and what is wrong with a query"
tests records 3000 -p conftest -n auto --dist worksteal native/test_query_records_parity.py --deselect native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole
stage "pages that do not exist, and the other page files"
tests missing 1500 -p conftest -n auto --dist worksteal native/test_missing_names_parity.py
tests pages 3000 -p conftest -n auto --dist worksteal native/test_read_page_parity.py native/test_title_parity.py native/test_root_layout_pages_parity.py native/test_page_roles_parity.py native/test_cited_by_parity.py native/test_read_units_parity.py native/test_page_links_parity.py native/test_folded_names_parity.py --deselect native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them
stage "the guards of the engine's text and the door's own tests"
tests guards 1500 -n auto tests/test_read_engine_literals.py tests/test_read_engine_settings.py tests/test_read_door_recall.py tests/test_read_door_serve.py tests/test_read_door_search.py tests/test_read_door_on.py
stage "the door in the real service"
tests door 1500 -p conftest native/test_read_door_service.py -k "with_the_defaults or records_query or page_read"
board
stage "planted mistakes"
planted text native/read-engine/src/records/whole.rs 'parts[..kept].iter().map(|part| J::Obj(part.row.clone())).collect()' 'parts[..kept].iter().map(|part| J::Obj(with_id(part))).collect()' native/test_query_records_parity.py -k "rest or filtered_page"
planted field native/read-engine/src/records/names.rs 'found.entry((different, group.scope, row_id)).or_insert(group);' 'found.insert((different, group.scope, row_id), group);' native/test_query_records_parity.py -k "every_field_of_text"
planted uncounted native/read-engine/src/records/names.rs 'if refers {
            unchecked.collections += 1;' 'if refers {
            unchecked.collections += 0;' native/test_query_records_parity.py -k "every_field_of_text"
planted column native/read-engine/src/records.rs '        .chain(args.columns.iter().flatten().map(String::as_str))
        .chain(args.sort_by.as_deref())' '        .chain(args.sort_by.as_deref())
        .chain(args.columns.iter().flatten().map(String::as_str))' native/test_query_records_parity.py -k "what_is_wrong"
planted prior native/read-engine/src/read/missing.rs '|| left(reader, named, stem)?' '|| (left(reader, named, stem)? && false)' native/test_missing_names_parity.py -k "does_not_exist"
planted offset native/read-engine/src/read.rs '        Some(cut) if cut.fields.iter().any(|(name, _)| name == "window") => None,
' '' native/test_missing_names_parity.py -k "continuation"
stage "end"
