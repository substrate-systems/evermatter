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
cat > $T/watch.py <<'WATCH'
"""Print what the short report cuts off: each differing row of the state files in full, and each role update that was undone."""
import sys
from pathlib import Path


def swap(name, old, new):
    path = Path(name)
    text = path.read_text()
    assert text.count(old) == 1, (name, old, text.count(old))
    path.write_text(text.replace(old, new))


if sys.argv[1] == "watch":
    swap("src/evermatter/artifact_role_state.py", '            log.debug("keyed artifact role delta unavailable", exc_info=True)\n',
         '            with open("/tmp/role.txt", "a") as told:\n'
         '                told.write(f"UNDONE {root} {path} {sys.exc_info()[1]!r}\\n")\n')
    swap("src/evermatter/artifact_role_state.py", "from __future__ import annotations\n", "from __future__ import annotations\n\nimport sys\n")
    swap("benchmarks/write_conformance/compare.py",
         "    row_diffs(python, candidate, address, verdict, address.sink if address.table == FILE else place)\n",
         "    count = len(verdict.diffs)\n"
         "    row_diffs(python, candidate, address, verdict, address.sink if address.table == FILE else place)\n"
         "    if len(verdict.diffs) > count and address.sink.startswith('state'):\n"
         "        with open('/tmp/rows.txt', 'a') as told:\n"
         "            for name, twin in (('python', python), ('candidate', candidate)):\n"
         "                told.write(f'ROW {name} {address.table} {address.key} {twin.rows.get(address)!r}\\n')\n")
else:  # take the two repairs out
    swap("benchmarks/write_conformance/child.py",
         "        artifact_role_state.DELTA_SECONDS = OPENING_SECONDS  # nor undo in one twin only what a save tells about roles\n", "")
    swap("benchmarks/write_conformance/declared.py", "**({} if python_made else SERVED)}",
         "**({} if python_made else SERVED)} if not python_made else {\n"
         "        field: held for field, held in {**NORMALISED, **BESIDE_THE_CORE}.items() if 'unprocessed_source' not in str(field)}")
WATCH
told() { echo "== $1: updates undone $(cat /tmp/role.txt 2> /dev/null | wc -l)"; cut -c1-420 /tmp/role.txt 2> /dev/null | head -12; python - <<'ROWS'
import re
from pathlib import Path
rows = Path("/tmp/rows.txt")
for line in (rows.read_text().splitlines() if rows.exists() else [])[:24]:
    head = " ".join(line.split(" ")[:4])[:230]
    for part in (r'"generation": ?\[[^\]]*\]', r'"unprocessed_source": ?\{.{0,700}', r'"complete": ?\w+'):
        for found in re.findall(part, line)[:1]:
            print(head, found[:700])
    if "unprocessed_source" not in line and "generation" not in line:
        print(line[:400])
    print("   units", line.count('"fingerprint"'), "length", len(line))
ROWS
rm -f /tmp/role.txt /tmp/rows.txt; }
python $T/watch.py watch && cp benchmarks/write_conformance/child.py $T/child.py && cp benchmarks/write_conformance/declared.py $T/declared.py
one tests/test_write_conformance.py > $T/unit.txt 2>&1; said unit $? 30
python $T/watch.py without
one tests/test_write_conformance.py > $T/unit-before.txt 2>&1; echo "unit before the repair: exit $?"; grep -aE "^FAILED| passed| failed" $T/unit-before.txt | cut -c1-240
lines before <<'PARTS'
native/test_save_histories.py -k root
native/test_save_histories.py -k nested
native/test_saves_on_a_copy.py
PARTS
told before; RED=
find $T -name histories.json -delete; find $T -name conformance.json -delete
cp $T/child.py benchmarks/write_conformance/child.py; cp $T/declared.py benchmarks/write_conformance/declared.py
lines after <<'PARTS'
native/test_save_histories.py -k root
native/test_save_histories.py -k nested
native/test_saves_on_a_copy.py
PARTS
told after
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
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: why"
