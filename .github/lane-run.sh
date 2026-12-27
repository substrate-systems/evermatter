export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 3300 ))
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
lines rules <<'PARTS'
native/test_served_saves.py -k 'manage_memory_file and root'
native/test_record_links.py
native/test_save_route.py -k 'what_decides_of_a_row or what_changes_beside or kept_in_files or policy_that_changes'
native/test_race_S2b.py
native/test_derive_rows.py native/test_record_fields.py
native/test_served_saves.py -k 'edit_record and root'
native/test_served_saves.py -k 'add_record and nested'
native/test_served_saves.py -k 'add_record and root'
native/test_served_saves.py -k 'edit_record and nested'
native/test_served_saves.py -k 'save_episode and root'
PARTS
S=native/read-engine/src
swap $S/record/links.rs 'if held.is_none() && Path::new(name).extension().is_some() {' 'if held.is_none() && name.is_empty() && Path::new(name).extension().is_some() {' || RED="$RED swap-31"
cargo test --no-run --locked --manifest-path $M > $T/again.txt 2>&1 || { grep -aE -A14 "^error" $T/again.txt | head -60; RED="$RED build-again"; }
export EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/again.txt | tail -1)
fails linked-file 'by_a_file' one native/test_record_links.py
python - "$T" <<'PY'
import json, sys
from pathlib import Path
from write_conformance import report
for path in sorted(Path(sys.argv[1]).glob("*.d/**/conformance.json")):
    if path.is_symlink(): continue
    a = json.loads(path.read_text())
    if not isinstance(a, dict) or "broken" not in a: continue
    name = path.relative_to(sys.argv[1]).parts[0].replace("line-native_test_served_saves_py__k_", "").strip("_.d")
    print("SERVED", name, "steps/matched/different/uncompared/broken", *(a[k] for k in ("steps", "matched", "different", "uncompared")), len(a["broken"]))
    print("  BY", {k: v for each in a["layouts"].values() for k, v in each["commits"].items()})
    for line in a["broken"][:6]: print("  BROKEN", line[:330])
    for cls, found in list(a["classes"].items())[:4]: print("  CLASS", cls[:110], found["steps"][:3], found["example"][:150])
    for fixture, audit in a["audits"].items():
        print("  AUDIT", fixture, audit["state"], audit["saves_unread"], audit["python"]["rows"]["different"], [line[:110] for line in report.unseen(audit)][:3])
PY
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: rules"
