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
grep -E "^test result|FAILED|failed|panicked|error" "$T/cargo.txt" | tail -40
grep -A12 "panicked at" "$T/cargo.txt" | cut -c1-600 | head -80
stage "lint"
bash native/lint.sh > "$T/lint.txt" 2>&1; said "native/lint.sh" $?; tail -60 "$T/lint.txt" | cut -c1-240
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"

stage "pages and searches, as CI runs them"
part ps 1800 "pages and searches"

stage "the scoreboard"
PYTHONPATH="$W/src:$W/benchmarks" timeout 900 "$PY" -m read_conformance --out "$T/board" --compare benchmarks/read_conformance/baseline.json > "$T/board.txt" 2>&1; said board $?
grep -E "^ratchet|^\\|" "$T/board.txt" | cut -c1-600; tail -25 "$T/board.txt" | cut -c1-900

stage "the guards of the repository"
tests guards 1200 -n auto $(grep '^tests/' tests/pr_guard_modules.txt)

stage "the Python modules of the door, the engine, the ingress and the row names"
tests python 1200 -n auto tests/test_ci_reliability_contract.py tests/test_read_conformance.py tests/test_read_engine_*.py tests/test_read_door_*.py tests/test_service_ingress*.py \
  tests/test_row_name_*.py tests/test_record_word_*.py tests/test_records_title_lookup.py tests/test_collection_title_while_creating.py

stage "a planted mistake: a title over REST carries its rows once more as a text, as a query does"
FILE=native/read-engine/src/records.rs
cp $FILE "$T/before"
"$PY" - $FILE <<'EDIT'; placed=$?
import sys
from pathlib import Path
file = Path(sys.argv[1])
text = file.read_text()
call = "titles::serve(&query, lookup, wanted, names.map(|names| window.opened(names)).transpose()?)\n"
more = call.rstrip("\n") + """.map(|(mut reply, records)| {
                        if let (false, J::Obj(members)) = (admitted.state.flat, &mut reply) {
                            members.push(("rendered".to_owned(), J::str("")));
                        }
                        (reply, records)
                    })
"""
sys.exit(f"found {text.count(call)} times") if text.count(call) != 1 else file.write_text(text.replace(call, more))
EDIT
if [ "$placed" = 0 ] && cargo build --locked --manifest-path $M > "$T/planted.txt" 2>&1; then
  EVERMATTER_READ_ENGINE_BINARY="$DEBUG" timeout 600 "$PY" -m pytest -q -rfE --tb=short -p conftest \
    native/test_query_records_parity.py::test_a_title_finds_every_spelling_of_a_name_and_the_typed_one_first > "$T/planted-rest.txt" 2>&1
  code=$?; echo "PLANTED rest: exit $code (must be 1)"; [ $code = 1 ] || bad="$bad planted"
  grep -E "^(FAILED|ERROR) |^E  " "$T/planted-rest.txt" | cut -c1-400 | head -8
else
  echo "PLANTED rest: NOT PLACED"; bad="$bad planted"; grep -E -A8 "^error" "$T/planted.txt" | head -30
fi
cp "$T/before" $FILE

stage "beside the list: the door in the real service"
tests service 900 -p conftest native/test_read_door_service.py
if [ $SECONDS -lt 2760 ]; then
  stage "beside the list: recalls, as CI runs them"
  part recalls 720 recalls
else
  echo "recalls: NOT RUN, no time"
fi
stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
