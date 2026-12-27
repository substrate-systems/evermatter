export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 5700 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -200; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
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
within cargo test --locked --manifest-path $M > $T/crate.txt 2>&1; rc=$?; grep -aE 'FAILED|failed|^test result|panicked|^error' $T/crate.txt | head -60; [ $rc = 0 ] || RED="$RED crate"
lines joined <<'PARTS'
native/test_save_chain.py -k 'three_times and (note or recap)'
native/test_save_chain.py -k 'queued and (note or recap)'
native/test_record_saves.py native/test_record_control_rows.py
native/test_query_records_parity.py
native/test_record_create.py
native/test_save_route.py
tests/test_collection_store_governance.py tests/test_records_unproven_release.py tests/test_owner_identity.py
tests/test_semantic_connectivity_lane.py tests/test_access.py tests/test_access_entry_places.py tests/test_recover_access_rules.py
tests/test_save_state.py tests/test_save_route.py tests/test_save_route_opening.py tests/test_root_unique_names.py
PARTS
# Alone on the machine: red in g6 beside three other suites, with a call that was answered as still running.
for turn in 1 2 3; do
  own tests/test_store_save_settling.py -k 'cancelled_save_leaves_it' > $T/settling-$turn.txt 2>&1; said settling-$turn $? 20
done
# Red in g6 with 0 steps different: what the harness itself says it did not find.
one native/test_note_fields.py -k 'root-fields_on_a_save' > $T/fields.txt 2>&1; rc=$?
echo "fields exit $rc, at ${SECONDS} s"; [ $rc = 0 ] || RED="$RED fields"
grep -aE "found [0-9]+ of|not in \[|^E +Steps:|^E .*(broken|Broken|Red|missed)| passed| failed" $T/fields.txt | cut -c1-600 | head -30
echo "== every failed test"; grep -ahE '^(FAILED|ERROR)' $T/line-*.txt $T/settling-*.txt $T/fields.txt | cut -c1-260 | sort -u | head -80
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: the join of the later main"
