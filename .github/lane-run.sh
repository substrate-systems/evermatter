export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 4500 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || { echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; RED="$RED $1-skipped"; }; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=3000 -n 4 --dist worksteal "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); one "$@" > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
EVERMATTER_SAVE_TEST_BINARY=$(realpath "$EVERMATTER_SAVE_TEST_BINARY")  # a test starts it in another folder
one -n 4 --dist worksteal native/test_review_SA1.py native/test_review_state_races.py native/test_review_state_generated.py native/test_review_state_writers.py > $T/rows2.txt 2>&1; said rows2 $? 100
plain tests/test_write_conformance.py > $T/conformance.txt 2>&1; said conformance $? 100; grep -E "^FAILED|^ERROR|rror:" $T/conformance.txt | cut -c1-300 | head -8
cat > $T/watch.py <<'WATCH'
"""Print each role update that was undone, and each differing row of the role state in full."""
import sys
from pathlib import Path


def swap(name, old, new):
    path = Path(name)
    text = path.read_text()
    assert text.count(old) == 1, (name, old, text.count(old))
    path.write_text(text.replace(old, new))


swap("src/evermatter/artifact_role_state.py", '            log.debug("keyed artifact role delta unavailable", exc_info=True)\n',
     '            with open("/tmp/role.txt", "a") as told:\n'
     '                told.write(f"UNDONE {root} {path} {sys.exc_info()[1]!r}\\n")\n')
swap("src/evermatter/artifact_role_state.py", "from __future__ import annotations\n", "from __future__ import annotations\n\nimport sys\n")
swap("benchmarks/write_conformance/compare.py",
     "    row_diffs(python, candidate, address, verdict, address.sink if address.table == FILE else place)\n",
     "    count = len(verdict.diffs)\n"
     "    row_diffs(python, candidate, address, verdict, address.sink if address.table == FILE else place)\n"
     "    if len(verdict.diffs) > count and 'role' in address.sink:\n"
     "        with open('/tmp/rows.txt', 'a') as told:\n"
     "            for name, twin in (('python', python), ('candidate', candidate)):\n"
     "                told.write(f'ROW {name} {address.table} {address.key} {twin.rows.get(address)!r}\\n')\n")
WATCH
python $T/watch.py; cp benchmarks/write_conformance/child.py $T/child.py
short() {  # NAME LAYOUT: the shortest history that differed, while eight other processes want the machine
  local busy=; for _ in 1 2 3 4 5 6 7 8; do python -c 'while True: pass' & busy="$busy $!"; done
  within python -m write_conformance --history 1 --steps 32 --candidate served --layout "$2" --out "$T/$1" > "$T/$1.txt" 2>&1; local rc=$?
  kill $busy; wait $busy 2> /dev/null
  echo "$1 exit $rc, at ${SECONDS} s, updates undone $(cat /tmp/role.txt 2> /dev/null | wc -l)"
  grep -E '^\| `|that differ:' "$T/$1.txt" | cut -c1-200
  sed "s#$T/##" /tmp/role.txt 2> /dev/null | cut -c1-330 | sort | uniq -c | head -12
  grep -v " meta " /tmp/rows.txt 2> /dev/null | grep -oE '^ROW [a-z]+|"generation": ?\[[^]]*\]' | paste -sd' ' | cut -c1-700; grep " meta " /tmp/rows.txt 2> /dev/null | cut -c1-160 | head -4
  rm -f /tmp/role.txt /tmp/rows.txt
}
sed -i '/artifact_role_state.DELTA_SECONDS = OPENING_SECONDS/d' benchmarks/write_conformance/child.py
short before-1 nested; short before-2 root
cp $T/child.py benchmarks/write_conformance/child.py
short after-1 nested; short after-2 root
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
    for k,v in a["by_save"].items():
        if "twins-" in str(path): print("ROUTE",path.parent.name,k,v,flush=True)
        else:d[k].update(v)
for cmd,c in sorted(d.items()):print("TOTAL",cmd,dict(c),flush=True)
for path in Path(sys.argv[1]).rglob("histories.json"):
    print("HISTORY",path.relative_to(sys.argv[1]),path.read_text().replace("\n"," ")[:1700])
PY
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: rows2"
