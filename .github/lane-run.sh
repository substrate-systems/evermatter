export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 1700 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -200; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
export EVERMATTER_SAVE_TEST_BINARY=$(realpath "$EVERMATTER_SAVE_TEST_BINARY")
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=900 -n 4 --dist worksteal "$@"; }
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own "$@";; *test_served*) one "$@" --basetemp="$out.d";; *) one "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-500 | head -$(case "$*" in *test_served*) echo 2;; *) echo 30;; esac); }; return $rc; }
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
lines final <<'PARTS'
native/test_record_links.py
native/test_save_route.py -k 'what_decides_of_a_row or what_changes_beside or kept_in_files or policy_that_changes'
native/test_derive_rows.py
native/test_review_due_entry.py -k binds_as_in_python
native/test_approval_list_parity.py -k access_file
tests/test_access_entry_places.py tests/test_save_state.py tests/test_root_selectors.py
PARTS
one native/test_approval_list_parity.py -k two_states -s > $T/ledger.txt 2>&1; said ledger $?; grep -aE "revoked first|answered|assert" $T/ledger.txt | cut -c1-300 | head
one native/test_review_state_races.py -k working_folder > $T/folder.txt 2>&1; said folder $?; tail -40 $T/folder.txt | cut -c1-300
S=native/read-engine/src
swap $S/record/links.rs 'if held.is_none() && Path::new(name).extension().is_some() {' 'if held.is_none() && name.is_empty() && Path::new(name).extension().is_some() {' || RED="$RED swap-31"
cargo test --no-run --locked --manifest-path $M > $T/again.txt 2>&1 || { grep -aE -A14 "^error" $T/again.txt | head -60; RED="$RED build-again"; }
export EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/again.txt | tail -1)
fails linked-file 'by_a_file' one native/test_record_links.py
echo "== every failed test"; grep -ahE '^(FAILED|ERROR)' $T/line-*.txt | cut -c1-260 | sort -u | head -80
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: the last commit"
