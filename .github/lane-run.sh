set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read" DEBUG="$W/native/read-engine/target/debug/evermatter-read"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
shown() {  # FILE: the counts, each red or skipped test by name, and what it said
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR|SKIPPED) |^=.*(passed|failed|error).*=$" "$1" | cut -c1-260
  grep -E "^(E  |_____)" "$1" | cut -c1-600 | head -${2:-60}
}

stage "the environment of the CI parts, with the encoder that the vector tests build"
uv sync --frozen --extra embeddings-onnx > "$T/sync.txt" 2>&1; said "sync" $?
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt" 2>> "$T/sync.txt"
uv pip install --python "$PY" onnx --constraints "$T/locked.txt" >> "$T/sync.txt" 2>&1; said "onnx" $?

builds() {
  cargo build --locked --manifest-path $M 2>&1 | tail -1
  cargo build --release --locked --manifest-path $M 2>&1 | tail -1
  [ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
}
builds
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"
export PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"

NEW="native/test_vector_search_parity.py::test_a_search_by_people_without_words_is_served_where_vectors_and_reranking_are_on native/test_vector_search_parity.py::test_a_search_by_people_with_words_goes_back_before_it_is_encoded"
PEOPLE="native/test_search_parity.py::test_search_by_people_matches_the_worker"

stage "the searches by people, with the repairs"
timeout 500 "$PY" -m pytest -q -rfEs --tb=short -p conftest $NEW $PEOPLE > "$T/people.txt" 2>&1; said "people with the repairs" $?
shown "$T/people.txt"

stage "the new tests with the engine's search as it was: both must fail"
mkdir -p "$T/kept"
cp native/read-engine/src/search/mod.rs native/read-engine/src/search/people.rs "$T/kept/"
git show HEAD^:native/read-engine/src/search/mod.rs > native/read-engine/src/search/mod.rs
git show HEAD^:native/read-engine/src/search/people.rs > native/read-engine/src/search/people.rs
builds
timeout 400 "$PY" -m pytest -q -rfEs --tb=short -p conftest $NEW > "$T/was.txt" 2>&1; echo "new tests, engine as it was: exit $? (1 expected)"
shown "$T/was.txt" 30
cp "$T/kept/mod.rs" "$T/kept/people.rs" native/read-engine/src/search/
builds

stage "midnight UTC between the two answers: Python's clock is moved, and the engine takes its day from Python"
mkdir -p "$T/probe" "$T/night"
cat > "$T/probe/probe_midnight.py" <<'PY'
"""Move the clock between Python's answer and the engine's, at one recall of a test."""
import datetime as dt
import os
import sys

import pytest
import time_machine


@pytest.fixture(autouse=True)
def moved_clock(monkeypatch):
    module = sys.modules["test_recall_parity"]
    real, calls = module.engine_recall, [0]
    cross = os.environ["PROBE_CROSS"] == "1"
    midnight = dt.datetime.combine(dt.datetime.now(dt.UTC).date() + dt.timedelta(days=1), dt.time(), dt.UTC)
    start = midnight - (dt.timedelta(minutes=30) if cross else dt.timedelta(hours=12))
    with time_machine.travel(start, tick=True) as clock:
        def moved(*args):
            if calls[0] == int(os.environ["PROBE_AT"]):
                before = dt.datetime.now(dt.UTC)
                if cross:
                    clock.move_to(midnight + dt.timedelta(seconds=2), tick=True)
                else:
                    clock.shift(180)
                with open(os.environ["PROBE_LOG"], "a") as log:
                    log.write(f"moved {before:%d %H:%M:%S} -> {dt.datetime.now(dt.UTC):%d %H:%M:%S}\n")
            calls[0] += 1
            return real(*args)

        monkeypatch.setattr(module, "engine_recall", moved)
        yield
PY
night() {  # LABEL CROSS AT TEST
  local label=$1 cross=$2 at=$3 test=$4 one="$T/night/$1-$2-$3-${4##*::}"
  : > "$one.moved"
  env PROBE_AT="$at" PROBE_CROSS="$cross" PROBE_LOG="$one.moved" PYTHONPATH="$T/probe:$PYTHONPATH" \
      timeout 400 "$PY" -m pytest -q -rfE --tb=short -p conftest -p probe_midnight "native/$test" > "$one.txt" 2>&1
  local code=$?
  echo "$label cross=$cross at=$at ${test##*::}: exit $code; $(grep -E '[0-9]+ (passed|failed|error)' "$one.txt" | tail -1 | cut -c1-90); $(head -1 "$one.moved")"
  [ $code = 0 ] || grep -E "^E  " "$one.txt" | head -6 | cut -c1-300
}
D=test_recall_day_parity.py P=test_recall_parity.py
V=$D::test_a_conversation_hears_of_new_vocabulary_once
TESTS="$D::test_the_agenda_of_a_store_is_pythons $D::test_the_rows_of_a_reached_collection_are_pythons
$D::test_the_sums_of_a_named_page_are_pythons $D::test_a_caller_gets_each_carried_block_once
$D::test_what_is_due_on_a_reached_page_is_pythons $P::test_the_engine_adds_each_part_of_a_recall_as_python_does
$P::test_a_null_that_python_refuses_is_not_answered_by_the_engine $P::test_each_mark_that_ends_a_sentence_parts_two_rare_words
$P::test_a_collection_in_the_vault_does_not_stop_its_recalls $P::test_a_collection_that_files_hold_is_left_to_python
$P::test_the_public_recalls_are_answered $P::test_row_names_hand_the_turn_to_python_even_when_only_a_count_is_due"
matrix() {  # LABEL
  local t n=0
  for t in $TESTS; do
    [ $SECONDS -lt $STOP ] || { echo "$1 ${t##*::} and later: NOT RUN, no time"; break; }
    night "$1" 1 0 "$t" > "$T/night/line-$n" &
    n=$((n + 1))
    [ $((n % 4)) != 0 ] || wait
  done
  wait
  for t in $(seq 0 $((n - 1))); do cat "$T/night/line-$t"; done
}
vocabulary() {  # LABEL
  night "$1" 0 0 "$V" > "$T/night/v0" &
  night "$1" 0 6 "$V" > "$T/night/v1" &
  night "$1" 1 0 "$V" > "$T/night/v2" &
  night "$1" 1 6 "$V" > "$T/night/v3" &
  wait
  cat "$T/night/v0" "$T/night/v1" "$T/night/v2" "$T/night/v3"
}
cp native/test_recall_parity.py "$T/kept/test_recall_parity.py"
cp "$T/kept/test_recall_parity.py" "$T/kept/repaired.py"
git show HEAD^:native/test_recall_parity.py > native/test_recall_parity.py
stage "the tests as they were: a jump of three minutes at noon, then midnight"
vocabulary was
STOP=1500; matrix was
cp "$T/kept/repaired.py" native/test_recall_parity.py
stage "the repaired tests, the same"
vocabulary now
STOP=2100; matrix now
git status --short | head

stage "the changed test files and the recall day tests, whole, on the real clock"
timeout 1000 "$PY" -m pytest -q -rfEs --tb=short -p conftest -n auto --dist worksteal native/test_recall_day_parity.py native/test_recall_parity.py native/test_vector_search_parity.py > "$T/files.txt" 2>&1; said "test files" $?
shown "$T/files.txt" 60
stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
