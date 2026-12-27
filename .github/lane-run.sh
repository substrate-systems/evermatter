export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 3300 ))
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
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local base=$T/base-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90) out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own --basetemp=$base "$@";; *) one --basetemp=$base "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
cat > $T/bench.py <<'PY'
"""A save's own time against the size of the activity log: an invented vault, whose log grows with every save."""
import json, os, statistics, sys
from pathlib import Path
from write_conformance import cli
top = Path(sys.argv[1]); top.mkdir()
cli._child(["--work", str(top / "copy"), "--build", "open", "--layout", "nested"], top / "build.log", "0")
alone = "An invented page that stands by itself."
why = "An invented reason for a small change of the harbor page, told at length. " * 14
def edit(number):
    old, new = ("Tides were logged", "Tides were measured")[:: 1 if number % 2 == 0 else -1]
    return "edit_note", {"note": "Harbor tide log", "action": "replace_text", "why": f"{number}. {why}", "unlinked_reason": alone, "old_text": old, "new_text": new}
def create(number):
    body = "\n\n".join(f"Paragraph {part} of invented page {number}: the pilot of [[Harbor tide log]] took {part + 3} boats in." for part in range(12))
    return "create_note", {"title": f"Invented pilot page {number}", "type": "insight", "content": body, "unlinked_reason": alone}
def observe(number):
    return "add_observation", {"note": "Harbor tide log", "category": "finding", "text": f"Invented finding {number} of the pilot", "unlinked_reason": alone}
steps = [edit(n) for n in range(76)] + [create(n) for n in range(8)] + [observe(n) for n in range(8)]
file = top / "saves.jsonl"
file.write_text("".join(json.dumps({"id": f"{tool}/{n}", "steps": [{"tool": tool, "arguments": given, "expect": "saved"}]}) + "\n" for n, (tool, given) in enumerate(steps)))
code = cli.main(["--saves", str(file), "--candidate", "served", "--vault", str(top / "copy/vault"), "--state-root", str(top / "copy/state"), "--out", str(top / "out")])
print("BENCH exit", code)
said = {role: [json.loads(line) for line in Path(f"{top}/out/copy-{role}.pickle.clock.jsonl").read_text().splitlines()] for role in ("reference", "candidate")}
for n, line in enumerate(said["candidate"]):
    if n % 12 == 11 or n >= 74 and n % 3 == 0: print("LINE", json.dumps(line)[:1800])
def middle(lines, read): 
    found = [value for value in map(read, lines) if value is not None]
    return round(statistics.median(found), 2) if found else None
for kind in ("edit_note", "create_note", "add_observation"):
    for role, lines in said.items():
        lines = [line for line in lines if line["command"] == kind][-24:]
        names = sorted({name for line in lines for name, value in line.items() if isinstance(value, list) and name != "engine"})
        parts = sorted({name for line in lines for ask in line["engine"] for name in ask if name not in ("reason",)})
        print("MEDIAN", kind, role, len(lines), "save s", middle(lines, lambda line: line["save"]), {name: middle(lines, lambda line: sum(line.get(name, [0]))) for name in names},
              {name: middle(lines, lambda line: line["engine"][-1].get(name) if line["engine"] else None) for name in parts}, "asks", [len(line["engine"]) for line in lines])
PY
within python $T/bench.py $T/bench > $T/bench.txt 2>&1; rc=$?; grep -aE "^BENCH|^LINE|^MEDIAN|^cases|equal,|Error|error" $T/bench.txt | cut -c1-2600 | head -90; [ $rc = 0 ] || { tail -n 15 $T/bench.txt; RED="$RED bench"; }
within cargo test --locked --manifest-path $M > $T/crate.txt 2>&1; rc=$?; grep -aE "^test .*FAILED|^test result|panicked" $T/crate.txt | head -60; [ $rc = 0 ] || RED="$RED crate"
within cargo clippy --locked --tests --manifest-path $M > $T/clippy.txt 2>&1; rc=$?; echo "CLIPPY exit $rc"; grep -aE -A6 "^(error|warning)" $T/clippy.txt | head -90
lines planned <<'PARTS'
native/test_race_S2b.py
native/test_save_commit_hostile.py
native/test_save_chain.py
native/test_save_commit.py
native/test_save_once.py
native/test_save_protocol.py
native/test_save_route.py
native/test_save_withdrawal.py
tests/test_save_state.py
tests/test_save_route.py
native/test_review_SA1.py
native/test_record_create.py
native/test_note_plans.py -k 'nested and edit_note'
native/test_note_plans.py -k 'not nested and edit_note'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_note'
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
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: saves-speed-clock"
