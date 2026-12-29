set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read" DEBUG="$W/native/read-engine/target/debug/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
shown() {  # FILE: the counts, each red test by name, and what it said
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=.*(passed|failed|error).*=$" "$1" | cut -c1-260
  grep -E "^(E  |_____)" "$1" | cut -c1-600 | head -${2:-60}
}

stage "it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -200
  echo "STOP: does not compile"; exit 3
fi
grep -E -A8 "^warning" "$T/check.txt" | cut -c1-200 | head -40

stage "every test of the engine"
cargo test --locked --manifest-path $M > "$T/cargo.txt" 2>&1; said "engine tests" $?
grep -E "^test result|panicked" "$T/cargo.txt" | tail -8

stage "the lint"
bash native/lint.sh > "$T/lint.txt" 2>&1; said "lint" $?
grep -E -A8 "^(error|warning)" "$T/lint.txt" | cut -c1-200 | head -60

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
timeout 500 "$PY" -m pytest -q -rfE --tb=short -p conftest $NEW $PEOPLE > "$T/people.txt" 2>&1; said "people with the repairs" $?
shown "$T/people.txt"

stage "the new tests with the engine's search as it was: both must fail"
mkdir -p "$T/kept"
cp native/read-engine/src/search/mod.rs native/read-engine/src/search/people.rs "$T/kept/"
git show HEAD^:native/read-engine/src/search/mod.rs > native/read-engine/src/search/mod.rs
git show HEAD^:native/read-engine/src/search/people.rs > native/read-engine/src/search/people.rs
builds
timeout 400 "$PY" -m pytest -q -rfE --tb=short -p conftest $NEW > "$T/was.txt" 2>&1; echo "new tests, engine as it was: exit $? (1 expected)"
shown "$T/was.txt" 30
cp "$T/kept/mod.rs" "$T/kept/people.rs" native/read-engine/src/search/
builds

stage "midnight between the two answers, by a moved clock"
sudo apt-get update > "$T/apt.txt" 2>&1
sudo apt-get install -y faketime >> "$T/apt.txt" 2>&1; said "faketime installed" $?
export LIBFAKETIME=$(find /usr/lib -name 'libfaketime.so.1' | head -1)
echo "library: ${LIBFAKETIME:-none}"
mkdir -p "$T/probe" "$T/night"
cat > "$T/probe/probe_midnight.py" <<'PY'
"""Move the process's clock between Python's answer and the engine's, at one recall of a test."""
import datetime as dt
import os
import sys
from pathlib import Path

import pytest

CLOCK = Path(os.environ["FAKETIME_TIMESTAMP_FILE"])


@pytest.fixture(autouse=True)
def moved_clock(monkeypatch):
    module = sys.modules["test_recall_parity"]
    real, calls = module.engine_recall, [0]

    def moved(*args):
        if calls[0] == int(os.environ["PROBE_AT"]):
            before = dt.datetime.now(dt.UTC)
            midnight = dt.datetime.combine(before.date() + dt.timedelta(days=1), dt.time(), dt.UTC)
            jump = int((midnight - before).total_seconds()) + 2 if os.environ["PROBE_CROSS"] == "1" else 180
            fresh = CLOCK.with_suffix(".new")
            fresh.write_text(f"+{int(CLOCK.read_text()) + jump}")
            os.replace(fresh, CLOCK)
            with open(os.environ["PROBE_LOG"], "a") as log:
                log.write(f"moved {jump} s: {before:%d %H:%M:%S} -> {dt.datetime.now(dt.UTC):%d %H:%M:%S}\n")
        calls[0] += 1
        return real(*args)

    monkeypatch.setattr(module, "engine_recall", moved)
PY
night() {  # LABEL CROSS AT START TEST
  local label=$1 cross=$2 at=$3 start=$4 test=$5 one="$T/night/$1-$2-$3-${5##*::}" now target
  now=$(date -u +%s); target=$(date -u -d "today $start" +%s)
  [ "$target" -gt "$now" ] || target=$((target + 86400))
  echo "+$((target - now))" > "$one.clock"
  : > "$one.moved"
  env TZ=UTC LD_PRELOAD="$LIBFAKETIME" FAKETIME_TIMESTAMP_FILE="$one.clock" FAKETIME_NO_CACHE=1 \
      DONT_FAKE_MONOTONIC=1 FAKETIME_DONT_FAKE_MONOTONIC=1 NO_FAKE_STAT=1 \
      PROBE_AT="$at" PROBE_CROSS="$cross" PROBE_LOG="$one.moved" PYTHONPATH="$T/probe:$PYTHONPATH" \
      timeout 400 "$PY" -m pytest -q -rfE --tb=short -p conftest -p probe_midnight "native/$test" > "$one.txt" 2>&1
  local code=$?
  echo "$label cross=$cross at=$at ${test##*::}: exit $code; $(grep -E '(passed|failed|error)' "$one.txt" | tail -1 | cut -c1-90); $(head -1 "$one.moved")"
  [ $code = 0 ] || grep -E "^E  " "$one.txt" | head -5 | cut -c1-260
}
D=test_recall_day_parity.py P=test_recall_parity.py
V=$D::test_a_conversation_hears_of_new_vocabulary_once
TESTS="$V $D::test_the_agenda_of_a_store_is_pythons $D::test_the_rows_of_a_reached_collection_are_pythons
$D::test_the_sums_of_a_named_page_are_pythons $D::test_a_caller_gets_each_carried_block_once
$D::test_what_is_due_on_a_reached_page_is_pythons $P::test_the_engine_adds_each_part_of_a_recall_as_python_does
$P::test_a_null_that_python_refuses_is_not_answered_by_the_engine $P::test_each_mark_that_ends_a_sentence_parts_two_rare_words
$P::test_a_collection_in_the_vault_does_not_stop_its_recalls $P::test_a_collection_that_files_hold_is_left_to_python
$P::test_the_public_recalls_are_answered $P::test_row_names_hand_the_turn_to_python_even_when_only_a_count_is_due"
matrix() {  # LABEL CROSS START
  local t n=0
  for t in $TESTS; do
    [ $SECONDS -lt 2000 ] || { echo "$1 cross=$2 ${t##*::} and later: NOT RUN, no time"; break; }
    night "$1" "$2" 0 "$3" "$t" > "$T/night/line-$n" &
    n=$((n + 1))
    [ $((n % 3)) != 0 ] || wait
  done
  wait
  for t in $(seq 0 $((n - 1))); do cat "$T/night/line-$t"; done
}
cp native/test_recall_parity.py "$T/kept/test_recall_parity.py"
git show HEAD^:native/test_recall_parity.py > native/test_recall_parity.py
stage "the tests as they were: a jump of three minutes at noon, then midnight"
night was 0 0 "12:00" "$V"
night was 0 6 "12:00" "$V"
night was 1 6 "23:57" "$V"
matrix was 1 "23:57"
cp "$T/kept/test_recall_parity.py" native/test_recall_parity.py
stage "the repaired tests, midnight"
night now 1 6 "23:57" "$V"
matrix now 1 "23:57"

git status --short | head
stage "the pages and searches, as CI runs them"
timeout 900 "$PY" native/run_tests.py "pages and searches" > "$T/searches.txt" 2>&1; said "pages and searches" $?
shown "$T/searches.txt" 60
stage "the recalls, as CI runs them"
timeout 720 "$PY" native/run_tests.py recalls > "$T/recalls.txt" 2>&1; said "recalls" $?
shown "$T/recalls.txt" 60
stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
