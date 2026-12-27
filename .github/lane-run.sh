export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 4900 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
built() {
  { cargo build --locked --manifest-path $M && cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; local rc=$?
  export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
  [ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$DEBUG" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] && { echo "$1 BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"; return 0; }
  echo "$1 DOES NOT BUILD"; grep -aE -A14 "^(error|warning)" $T/build.txt | head -${2:-160}; return 1
}
GUARDS="boundary journal token txn"; S=native/read-engine/src/save; mkdir -p $T/guards
git cat-file -e HEAD^ 2>/dev/null || git fetch -q --depth=2 origin "$(git rev-parse HEAD)"
for f in $GUARDS; do cp $S/$f.rs $T/guards/ && git show HEAD^:$S/$f.rs > $T/$f.rs && cp $T/$f.rs $S/$f.rs || { echo "NO PARENT: $f.rs keeps its guard tests in the first build"; cp $T/guards/$f.rs $S/; }; done
TREE=tip
built "THE TIP" || { RED="$RED tip-build"; TREE=k6; git checkout -q HEAD^ -- native/read-engine/src; built "K6'S TREE" || { echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }; }
echo "THE TREE UNDER TEST: $TREE"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=900 -n 4 --dist worksteal "$@"; }
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own "$@";; *test_served*|*test_note_*|native/test_save_histories*) one "$@" --basetemp="$out.d";; *) one "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-500 | head -$(case "$*" in *test_served*) echo 2;; *) echo 30;; esac); }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
crate() { within cargo test --locked --manifest-path $M > $T/$1.txt 2>&1; local rc=$?; echo "$1 exit $rc, at ${SECONDS} s"; grep -aE 'FAILED|failed|^test result|panicked|^error' $T/$1.txt | head -60; [ $rc = 0 ] || RED="$RED $1"; }
crate crate-tip
grep -aE "no_header_holds|question_mark_is_left" $T/crate-tip.txt
if [ $TREE = tip ]; then
  for f in $GUARDS; do cp $T/guards/$f.rs $S/$f.rs; touch $S/$f.rs; done
  crate crate-guards; grep -aE "boundary::tests|pruning_ends|seven_days|any_folder_above|planned_before_the_commit" $T/crate-guards.txt
fi
lines joined <<'PARTS'
native/test_save_commit.py native/test_save_commit_hostile.py native/test_save_targets.py native/test_save_original.py native/test_save_manifest_claims.py
native/test_served_saves.py -k 'edit_note and nested'
native/test_served_saves.py -k 'supersede_note and nested'
native/test_note_typed.py
native/test_evidence_saves.py native/test_source_saves.py
native/test_review_SA1.py native/test_review_SA2.py native/test_review_SA3.py
native/test_note_links.py native/test_note_append.py
PARTS
EVERMATTER_READ_ENGINE_BINARY=$DEBUG one native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them > $T/timed.txt 2>&1; said timed $?
echo "== every failed test"; grep -ahE '^(FAILED|ERROR)' $T/line-*.txt $T/timed.txt | cut -c1-260 | sort -u | head -80
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: the tip and the guard tests"
