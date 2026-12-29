set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read" DEBUG="$W/native/read-engine/target/debug/evermatter-read"
export PYTHONPATH="$W/src:$W/tests:$W/native"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
shown() {  # FILE: the counts, each red test by name, and what it said
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^drawn recalls:|^=.*(passed|failed|error).*=$" "$1" | cut -c1-400
  grep -E "^(E  |_____)" "$1" | cut -c1-900 | head -90
}
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"
}
planted() {  # NAME FILE SED ARGS: the tests must be red with this mistake planted
  local name=$1 file=$2 script=$3 code; shift 3
  cp "$file" "$T/kept"
  sed -i "$script" "$file"
  if cmp -s "$file" "$T/kept"; then echo "planted $name: the edit changed nothing"; bad="$bad planted-$name"; return; fi
  timeout 420 "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/planted-$name.txt" 2>&1; code=$?
  cp "$T/kept" "$file"
  echo "planted $name: exit $code (1 means that the tests caught it)"
  grep -E "^[0-9]+ (passed|failed)|^FAILED |^=.*(passed|failed|error).*=$" "$T/planted-$name.txt" | cut -c1-300 | head -8
  grep -E "^E  " "$T/planted-$name.txt" | cut -c1-200 | head -6
  [ "$code" = 1 ] || bad="$bad planted-$name"
}

stage "the engine, its lint and the tests of the arguments"
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
cargo build --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"
bash native/lint.sh > "$T/lint.txt" 2>&1; code=$?; said lint $code
[ $code = 0 ] || grep -E -A14 "^(error|warning)" "$T/lint.txt" | cut -c1-200 | head -60
cargo test --locked --manifest-path $M recall::asked > "$T/cargo.txt" 2>&1; said "engine tests of the arguments" $?
grep -E "^test |^test result: ok. [1-9]|panicked" "$T/cargo.txt" | head -12

DRAWN="native/test_recall_parity.py::test_a_drawn_recall_is_pythons_reply_or_is_handed_back_by_name"
PURPOSE="native/test_recall_parity.py::test_a_recall_with_a_purpose_is_left_to_python"
stage "the drawn arguments, the purpose and the nulls"
tests drawn 900 -s -p conftest "$DRAWN" "$PURPOSE" native/test_recall_parity.py::test_a_null_that_python_refuses_is_not_answered_by_the_engine

stage "the planted mistakes"
DOOR=src/evermatter/read_door_recall.py
planted times-in-full $DOOR 's/and arguments.get("response_detail") in (None, "compact"))/)/' -p conftest "$DRAWN"
planted purpose-dropped $DOOR 's/_WHOLE = ("pending_write_refs", "purpose")/_WHOLE = ("pending_write_refs",)/; s/if name != "include_timings" or value is not True}/if name != "purpose" and (name != "include_timings" or value is not True)}/' -p conftest "$DRAWN" "$PURPOSE"
planted anchor-steers $DOOR 's/return {name: value for name, value in args.items() if/return {name: args["anchor"] if name == "turn" and args.get("anchor") else value for name, value in args.items() if/' -p conftest "$DRAWN"

stage "the door's own tests and the scoreboard's"
tests door 900 -n 4 --dist worksteal tests/test_read_door_*.py tests/test_read_conformance.py tests/test_read_engine_literals.py

stage "the recall through a real service"
tests service 900 -s -p conftest native/test_read_door_recall.py -k "shadow_and_through_the_door or every_recall_but_those"

stage "the scoreboard"
PYTHONPATH="$W/benchmarks" timeout 600 "$PY" -m read_conformance --compare benchmarks/read_conformance/baseline.json > "$T/score.txt" 2>&1
said scoreboard $?
grep -E "recall-with-|^\| recall|regress|worse|no longer|missing" "$T/score.txt" | cut -c1-240 | head -30
tail -12 "$T/score.txt" | cut -c1-240

stage "recalls, as CI runs them"
if [ $SECONDS -lt 1500 ]; then
  timeout 720 "$PY" native/run_tests.py recalls > "$T/recalls.txt" 2>&1; said recalls $?
  shown "$T/recalls.txt"
else
  echo "recalls: NOT RUN, no time"; bad="$bad recalls-not-run"
fi
stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
