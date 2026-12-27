export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 6000 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$DEBUG" ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || { echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; RED="$RED $1-skipped"; }; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=3000 -n 4 --dist worksteal "$@"; }
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local base=$T/base-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90) out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own --basetemp=$base "$@";; *) one --basetemp=$base "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
lines served <<'PARTS'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and create_note and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and create_note and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_note and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_note and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_observation and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_observation and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and supersede_note and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and supersede_note and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_record and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_record and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and save_episode and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and save_episode and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_record and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_record and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and change_records and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and change_records and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_plan_item and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_plan_item and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_plan_item and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_plan_item and nested'
PARTS
python - "$T" <<'PY'
import json,sys
from pathlib import Path
from collections import Counter,defaultdict
d=defaultdict(Counter)
for path in sorted(Path(sys.argv[1]).rglob("conformance.json")):
    if path.is_symlink(): continue
    a=json.loads(path.read_text())
    if not isinstance(a,dict) or 'by_save' not in a:continue
    print("REPORT",path.relative_to(sys.argv[1]),a["source"]["candidate"],"steps/matched/diff/uncompared/broken",*(a[k] for k in ("steps","matched","different","uncompared")),len(a["broken"]),list(a["classes"])[:5],flush=True)
    for name,found in list(a["classes"].items())[:12]: print("CLASS",path.parent.parent.name,name,json.dumps(found,default=str)[:1500],flush=True)
    for k,v in a["by_save"].items():
        if "twins-" in str(path): print("ROUTE",path.parent.name,k,v,flush=True)
        else:d[k].update(v)
for cmd,c in sorted(d.items()):print("TOTAL",cmd,dict(c),flush=True)
for path in Path(sys.argv[1]).rglob("histories.json"):
    print("HISTORY",path.relative_to(sys.argv[1]),path.read_text().replace("\n"," ")[:1700])
PY
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: saves-speed-join-b"
