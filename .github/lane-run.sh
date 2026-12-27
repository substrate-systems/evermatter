export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 4800 ))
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
within cargo test --locked --manifest-path $M > $T/crate.txt 2>&1; rc=$?; echo "CRATE exit $rc, at ${SECONDS} s"; [ $rc = 0 ] || RED="$RED crate"
lines served <<'PARTS'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and create_note and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and create_note and nested'
native/test_save_route.py
native/test_save_commit_hostile.py
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_record and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_record and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_record and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_record and nested'
native/test_derive_rows.py native/test_record_fields.py
PARTS
echo "RECAP"
grep -aE "^test .*FAILED|^test result|^error" $T/crate.txt | cut -c1-170 | head -14
grep -a "^== " $T/served.txt | cut -c1-140
for part in $T/line-*.txt; do echo "-- $(basename $part | cut -c6-90): $(grep -aE "[0-9]+ (passed|failed)" $part | tail -1 | cut -c1-110)"; grep -aE "^FAILED|^ERROR|^SKIPPED" $part | cut -c1-330 | head -5; done
python - "$T" <<'PY'
import json,sys
from pathlib import Path
from collections import Counter,defaultdict
d=defaultdict(Counter)
for path in sorted(Path(sys.argv[1]).rglob("conformance.json")):
    if path.is_symlink(): continue
    a=json.loads(path.read_text())
    if not isinstance(a,dict) or 'by_save' not in a:continue
    where=str(path.relative_to(sys.argv[1])).split("/")[0][-34:]
    print("REPORT",where,*(f"{k} {a[k]}" for k in ("steps","matched","different","uncompared")),"broken",len(a["broken"]))
    for line in a["broken"][:4]: print("BROKEN",where,line[:200])
    for name,found in list(a["classes"].items())[:3]: print("CLASS",where,name[-90:],str(found.get("steps"))[:90])
    for name,audit in a["audits"].items():
        lost=[(command,fault,count["found"],count["planted"]) for command,faults in audit["planted"].items() for fault,count in faults.items() if count["found"]!=count["planted"]]
        print("AUDIT",where,name,audit["state"],"unread",audit["saves_unread"],"not found",lost)
    for k,v in a["by_save"].items(): d[k].update(v)
for cmd,c in sorted(d.items()):print("TOTAL",cmd,dict(c))
PY
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: saves-speed-join-f"
