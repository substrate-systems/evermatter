export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 3000 ))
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
lines final <<'PARTS'
native/test_save_route.py -k 'what_decides_of_a_row or what_changes_beside or kept_in_files or policy_that_changes'
native/test_record_links.py
native/test_derive_rows.py
native/test_race_S2b.py
native/test_save_withdrawal.py -k one_save_of_each
native/test_record_create.py
native/test_read_page_parity.py
tests/test_linear_link_scan.py tests/test_save_audit_asked.py tests/test_cloud_plugins.py
tests/test_memory_refs.py tests/test_read_page_title_budget.py tests/test_relayout_plan_store.py
tests/test_planning_values_workflow.py tests/test_relational_collections.py
tests/test_profile_write_guard.py tests/test_prominence.py tests/test_vault_store_served.py
tests/test_collection_store_replica.py tests/test_vault_store_read_surface.py tests/test_vault_store_visibility_parity.py
PARTS
F=native/read-engine/src/derive/rows_page.rs; cp $F $T/kept.rs
python - $F <<'SWAP'
import sys
from pathlib import Path
file = Path(sys.argv[1]); text = file.read_text(encoding="utf-8")
for line in ('                ("path_head", id_head(None, page.path).into()),\n', "use crate::read::id_head;\n"):
    assert text.count(line) == 1, line
    text = text.replace(line, "")
file.write_text(text, encoding="utf-8")
SWAP
if within cargo build --release --locked --manifest-path $M > $T/planted.txt 2>&1; then
  one native/test_derive_rows.py > $T/no-head.txt 2>&1; rc=$?
  if [ $rc = 1 ] && grep -aqE "identities" $T/no-head.txt; then echo "TAKEN OUT AND FOUND: no-head"; else echo "NOT FOUND: no-head, exit $rc"; RED="$RED no-head"; fi
  grep -aE "^E  |identities|^FAILED| passed| failed" $T/no-head.txt | cut -c1-300 | head -12
else echo "THE PLANTED TREE DOES NOT BUILD"; tail -20 $T/planted.txt; RED="$RED no-head-build"; fi
cp $T/kept.rs $F
echo "== every failed test"; grep -ahE '^(FAILED|ERROR)' $T/line-*.txt | cut -c1-260 | sort -u | head -80
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: the final commit"
