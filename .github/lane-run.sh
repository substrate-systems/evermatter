export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 6800 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
built() {
  { cargo build --locked --manifest-path $M && cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; local rc=$?
  export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
  [ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$DEBUG" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] && { echo "$1 BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"; return 0; }
  echo "$1 DOES NOT BUILD"; grep -aE -A14 "^(error|warning)" $T/build.txt | head -${2:-160}; return 1
}
git cat-file -e HEAD^ 2>/dev/null || git fetch -q --depth=2 origin "$(git rev-parse HEAD)"
TREE=joined
built "THE JOINED TREE" || { RED="$RED joined-build"; TREE=tip; git checkout -q HEAD^ -- native src tests benchmarks; built "THE OLDER TIP WITH THE GUARD TESTS" || { echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }; }
echo "THE TREE UNDER TEST: $TREE"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own "$@";; *test_served*|*test_note_*) one "$@" --basetemp="$out.d";; *) one "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-600 | head -30; }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 500; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
crate() { within cargo test --locked --manifest-path $M > $T/$1.txt 2>&1; local rc=$?; echo "$1 exit $rc, at ${SECONDS} s"; grep -aE 'FAILED|failed|^test result|panicked|^error' $T/$1.txt | head -60; [ $rc = 0 ] || RED="$RED $1"; }
crate crate
grep -aE "no_header_holds|question_mark_is_left|boundary::tests|pruning_ends|seven_days|any_folder_above|planned_before_the_commit" $T/crate.txt
# The frames and their strict types first, then each command that the strict types have not met, then what a run still owes.
lines joined <<'PARTS'
native/test_save_protocol.py native/test_save_once.py
tests/test_save_reply_contract.py tests/test_save_route.py tests/test_due_state_after_reading.py tests/test_source_backlog_projection.py tests/test_corpus_build_steps.py tests/test_semantic_connectivity_lane.py tests/test_records_unproven_release.py
native/test_served_saves.py -k 'exposes_another'
native/test_source_file_saves.py
native/test_served_saves.py -k 'add_observation and nested'
native/test_served_saves.py -k 'edit_note and nested'
native/test_served_saves.py -k 'supersede_note and nested'
native/test_source_saves.py
native/test_evidence_saves.py
native/test_served_saves.py -k 'save_episode and nested'
native/test_served_saves.py -k 'add_plan_item and nested'
native/test_served_saves.py -k 'edit_plan_item and nested'
native/test_served_saves.py -k 'change_records and nested'
native/test_evidence_file_saves.py
native/test_note_small_edits.py
native/test_record_saves.py
native/test_save_route.py
native/test_save_commit.py native/test_save_commit_hostile.py native/test_save_targets.py native/test_save_original.py native/test_save_manifest_claims.py
native/test_note_typed.py
native/test_review_SA1.py native/test_review_SA2.py native/test_review_SA3.py
native/test_note_links.py native/test_note_append.py
native/test_served_saves.py -k 'add_observation and root'
native/test_served_saves.py -k 'supersede_note and root'
native/test_served_saves.py -k 'save_episode and root'
native/test_served_saves.py -k 'add_plan_item and root'
native/test_served_saves.py -k 'edit_plan_item and root'
native/test_served_saves.py -k 'change_records and root'
PARTS
# The due item of a kept file: which text each side's list is about, where the two still differ.
grep -ahE "due-state|artifact-role-state|fingerprint" $T/line-native_test_source_file_saves* | cut -c1-600 | sort -u | head -20
EVERMATTER_READ_ENGINE_BINARY=$DEBUG one native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them > $T/timed.txt 2>&1; said timed $?
echo "== reasons that a frame did not fit"; grep -ahoE "bad_frame|engine_protocol|refused a field in a [a-z_]+ request: '[^']*'" $T/line-*.txt | sort | uniq -c | head -20
echo "== every failed test"; grep -ahE '^(FAILED|ERROR)' $T/line-*.txt $T/timed.txt | cut -c1-260 | sort -u | head -80
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: the joined tree with the strict types"
