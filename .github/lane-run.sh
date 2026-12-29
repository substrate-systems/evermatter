set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read" DEBUG="$W/native/read-engine/target/debug/evermatter-read"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }

stage "it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -200
  echo "STOP: does not compile"; exit 3
fi
stage "every test of the engine"
cargo test --locked --manifest-path $M > "$T/cargo.txt" 2>&1; said "engine tests" $?
grep -E "^test result|panicked|^test .*FAILED" "$T/cargo.txt" | tail -12
stage "the lint"
bash native/lint.sh > "$T/lint.txt" 2>&1; said "lint" $?
grep -E -A8 "^error" "$T/lint.txt" | cut -c1-200 | head -60

stage "the new engine test with the list as it was: it must fail"
cp native/read-engine/src/search/listing.rs "$T/listing.rs"
sed -i '/filters\.clone()\.beside(widening\.added\.len())?;/d' native/read-engine/src/search/listing.rs
git diff --stat
cargo test --locked --manifest-path $M the_categories_that_ties_add > "$T/was.txt" 2>&1; echo "new test, list as it was: exit $? (101 expected)"
grep -E "^test |^test result: FAILED|panicked|left:|right:" "$T/was.txt" | cut -c1-200 | head -12
cp "$T/listing.rs" native/read-engine/src/search/listing.rs
git status --short | head

stage "the environment and the builds of the CI parts"
uv sync --frozen --extra embeddings-onnx > "$T/sync.txt" 2>&1; said "sync" $?
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt" 2>> "$T/sync.txt"
uv pip install --python "$PY" onnx --constraints "$T/locked.txt" >> "$T/sync.txt" 2>&1; said "onnx" $?
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"

stage "the pages and searches, as CI runs them"
timeout 1800 "$PY" native/run_tests.py "pages and searches" > "$T/searches.txt" 2>&1; said "pages and searches" $?
grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=.*(passed|failed|error).*=$|[0-9]+ passed" "$T/searches.txt" | cut -c1-260 | head -60
grep -E "^(E  |_____)" "$T/searches.txt" | cut -c1-600 | head -80
stage "midnight UTC between the two answers: the clock starts shortly before it, and one recall waits for it"
export PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"
mkdir -p "$T/probe" "$T/night" "$T/kept"
cat > "$T/probe/probe_midnight.py" <<'PY'
"""Let midnight UTC pass between Python's answer and the engine's, at one recall of a test. The clock never jumps."""
import datetime as dt
import os
import sys
import time

import pytest
import time_machine


@pytest.fixture(autouse=True)
def late_clock(monkeypatch):
    module = sys.modules["test_recall_parity"]
    real, calls = module.engine_recall, [0]
    cross = os.environ["PROBE_CROSS"] == "1"
    midnight = dt.datetime.combine(dt.datetime.now(dt.UTC).date() + dt.timedelta(days=1), dt.time(), dt.UTC)
    start = midnight - (dt.timedelta(seconds=100) if cross else dt.timedelta(hours=12))

    def said(line):
        with open(os.environ["PROBE_LOG"], "a") as log:
            log.write(line + "\n")

    with time_machine.travel(start, tick=True):
        def late(*args):
            if cross and calls[0] == int(os.environ["PROBE_AT"]):
                if dt.datetime.now(dt.UTC) >= midnight:
                    said("NOT PROBED: midnight passed before this recall")
                else:
                    said(f"waited from {dt.datetime.now(dt.UTC):%H:%M:%S}")
                    while dt.datetime.now(dt.UTC) < midnight + dt.timedelta(seconds=1):
                        time.sleep(0.5)
            calls[0] += 1
            return real(*args)

        monkeypatch.setattr(module, "engine_recall", late)
        yield
PY
night() {  # LABEL CROSS AT TEST
  local label=$1 cross=$2 at=$3 test=$4 one="$T/night/$1-$2-$3-${4##*::}"
  : > "$one.said"
  env PROBE_AT="$at" PROBE_CROSS="$cross" PROBE_LOG="$one.said" PYTHONPATH="$T/probe:$PYTHONPATH" \
      timeout 450 "$PY" -m pytest -q -rfE --tb=short --timeout=420 -p conftest -p probe_midnight "native/$test" > "$one.txt" 2>&1
  local code=$?
  echo "$label cross=$cross at=$at ${test##*::}: exit $code; $(grep -E '[0-9]+ (passed|failed|error)' "$one.txt" | tail -1 | cut -c1-60); $(head -1 "$one.said")"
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
    [ $((n % 5)) != 0 ] || wait
  done
  wait
  for t in $(seq 0 $((n - 1))); do cat "$T/night/line-$t"; done
}
vocabulary() {  # LABEL
  night "$1" 0 0 "$V" > "$T/night/v0" &
  night "$1" 1 0 "$V" > "$T/night/v1" &
  night "$1" 1 6 "$V" > "$T/night/v2" &
  night "$1" 1 13 "$V" > "$T/night/v3" &
  wait
  cat "$T/night/v0" "$T/night/v1" "$T/night/v2" "$T/night/v3"
}
cp native/test_recall_parity.py "$T/kept/repaired.py"
git show HEAD^:native/test_recall_parity.py > native/test_recall_parity.py
stage "the recall tests without the repair"
vocabulary was
STOP=2500; matrix was
cp "$T/kept/repaired.py" native/test_recall_parity.py
stage "the recall tests with the repair"
vocabulary now
STOP=3300; matrix now
git status --short | head
stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
