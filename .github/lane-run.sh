export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 4200 ))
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
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own "$@";; *) one "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
swap() { python - "$@" <<'SWAP'
import sys
from pathlib import Path
file, old, new = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = file.read_text(encoding="utf-8")
assert text.count(old) == 1, (str(file), old, text.count(old))
file.write_text(text.replace(old, new), encoding="utf-8")
SWAP
}
fails() { # NAME WANTED COMMAND..: the test must fail, and with the words of WANTED
  local name=$1 wanted=$2; shift 2; "$@" > $T/$name.txt 2>&1; local rc=$?
  if [ $rc = 1 ] && grep -aqE "$wanted" $T/$name.txt; then echo "TAKEN OUT AND FOUND: $name"; grep -aE "^E  |^FAILED| passed| failed" $T/$name.txt | cut -c1-400 | head -6
  else echo "NOT FOUND: $name, exit $rc"; RED="$RED $name"; tail -30 $T/$name.txt | cut -c1-400; fi; }
case_of() { rm -rf "$T/one-case"; within python -m write_conformance --case "$1" --candidate served --layout root --out "$T/one-case"; }
rows() { one native/test_save_route.py -k "$1"; }
one native/test_record_fields.py native/test_note_supersede.py > $T/green-1.txt 2>&1; said green-1 $?
one native/test_derive_rows.py -k escape > $T/green-2.txt 2>&1; said green-2 $?
rows "what_decides_of_a_row or what_changes_beside or kept_in_files or policy_that_changes" > $T/green-3.txt 2>&1; said green-3 $?
case_of save_episode/client_without_a_label > $T/green-4.txt 2>&1; rc=$?; echo "green-4 exit $rc"; tail -4 $T/green-4.txt | cut -c1-400; [ $rc = 0 ] || RED="$RED green-4"
R=src/evermatter/save_route.py; cp $R $T/route.py
swap $R 'return confirm(fencing_token) if stands() else None' 'return confirm(fencing_token)' || RED="$RED swap-1"
fails no-watch 'FAILED.*registry' rows "what_decides_of_a_row and registry"
fails no-watch-title 'FAILED.*title' rows "what_changes_beside and title"
cp $T/route.py $R
swap $R 'partial(_unless_moved, partial(_confirm, manager, root), stands)' 'partial(_unless_moved, lambda _token: frame["digests"]["governance"], stands)' || RED="$RED swap-2"
fails first-digest-policy 'FAILED.*policy' rows "what_decides_of_a_row and policy"
fails first-digest-access 'FAILED.*access' rows "what_decides_of_a_row and access"
fails first-digest-page 'FAILED.*policy_that_changes' rows "policy_that_changes_in_a_save"
cp $T/route.py $R
S=native/read-engine/src
swap $S/record/edit.rs 'if let (Some(revision), Profile::Planning) = (&mut revise, call.profile) {' 'if let Some(revision) = &mut revise {' || RED="$RED swap-3"
swap $S/edge/text/note.rs 'pyjson::dumps(&J::Str(format!("[[{page}]]")), pyjson::UNICODE)' 'format!("\"[[{page}]]\"")' || RED="$RED swap-4"
swap $S/derive/rows_page.rs 'if reading.line_links.iter().any(|link| link.may_be_escaped) {' 'if reading.line_links.iter().any(|link| link.may_be_escaped && link.target.is_empty()) {' || RED="$RED swap-5"
swap $S/source/mod.rs 'if recap.is_client_omitted {' 'if recap.is_client_omitted && recap.is_client_omitted != recap.is_client_omitted {' || RED="$RED swap-6"
{ cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/again.txt 2>&1 || { grep -aE -A14 "^error" $T/again.txt | head -60; RED="$RED build-again"; }
export EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/again.txt | tail -1)
fails guard-of-new-fields 'a_field_of_an_edit' one native/test_record_fields.py -k python_stores
fails header-link-write 'FAILED.*escapes' one native/test_note_supersede.py
fails header-link-row 'FAILED.*escape' one native/test_derive_rows.py -k escape
fails client-omitted 'client_without_a_label' case_of save_episode/client_without_a_label
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: red"
