export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 5400 ))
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
cat > $T/judge.py <<'PY'
"""The verdict of one comparison by what differs. A plan that leaves commands out has `idle` lines, and the oracle's planted
faults that the daily audit does not find say something of the audit: both are told, and neither is a difference of a save."""
import json, sys
from pathlib import Path
board = json.loads((Path(sys.argv[1]) / "conformance.json").read_text())
audited = [name for name, audit in board["audits"].items() if audit["state"] == "different"]
unseen = [f"{name} {command} {fault} {count['found']}/{count['planted']}" for name, audit in board["audits"].items() for command, faults in audit["planted"].items()
          for fault, count in faults.items() if count["found"] != count["planted"]]
broken = [line for line in board["broken"] if "made none of these saves" not in line]
print("JUDGED different", board["different"], "matched", board["matched"], "audited different", audited, "broken", broken, "idle", [line for line in board["broken"] if line not in broken], "unseen by the audit", unseen)
raise SystemExit(bool(board["different"] or audited or broken or not board["matched"]))
PY
# Another writer saves while the core waits for its turn: with the debug engine, which makes each page's rows twice and compares.
MEAN=$(python -c 'from write_conformance.cases import CASES; print(" ".join("--case " + case.id for case in CASES if "/meanwhile" in case.id))'); echo "MEANWHILE CASES $(echo $MEAN | wc -w)"
EVERMATTER_READ_ENGINE_BINARY=$DEBUG within python -m write_conformance --candidate served $MEAN --out $T/meanwhile > $T/meanwhile.txt 2>&1; rc=$?; echo "MEANWHILE WITH THE DEBUG ENGINE exit $rc, at ${SECONDS} s"; grep -vE "^$" $T/meanwhile.txt | tail -n 40 | cut -c1-600; grep -rhaE "panicked|made before the turn" $T --include=engine.log | sort | uniq -c | head; python $T/judge.py $T/meanwhile || RED="$RED meanwhile"
EVERMATTER_READ_ENGINE_BINARY=$DEBUG within python -m write_conformance --candidate served --case create_note/meanwhile_cited_page --out $T/cited > $T/cited.txt 2>&1; rc=$?; echo "THE CITED PAGE ALONE exit $rc, at ${SECONDS} s"; grep -E "^- Layout|^\| create_note" $T/cited.txt | cut -c1-300; python $T/judge.py $T/cited || RED="$RED cited"
lines planned <<'PARTS'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_record and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and edit_record and nested'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_record and root'
native/test_served_saves.py -k 'a_save_of_the_engine_stor and add_record and nested'
native/test_record_links.py native/test_record_create.py
native/test_save_route.py
native/test_save_route.py -k repeated_call
native/test_save_route.py -k repeated_call --maxfail=1
native/test_save_withdrawal.py
tests/test_save_state.py
native/test_race_S2b.py
tests/test_save_route.py
tests/test_write_conformance.py
tests/test_vault_store_case_fold.py
tests/test_vault_store_resident_corpus.py tests/test_vault_store_save_warm.py tests/test_vault_store_relation_additions.py tests/test_wide_change_page_saves.py
tests/test_collection_claims.py tests/test_collection_store_mixed_routing.py tests/test_save_advice_scale.py tests/test_incident_records_routing.py
tests/test_save_route_opening.py tests/test_instant_start.py
native/test_note_routing.py native/test_save_chain.py native/test_save_commit_hostile.py
native/test_evidence_file_saves.py native/test_save_targets.py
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
    for line in a["broken"]: print("BROKEN",path.parent.parent.name,line[:600],flush=True)
    for name,found in list(a["classes"].items())[:12]: print("CLASS",path.parent.parent.name,name,json.dumps(found,default=str)[:1500],flush=True)
    for k,v in a["by_save"].items():
        if "twins-" in str(path): print("ROUTE",path.parent.name,k,v,flush=True)
        else:d[k].update(v)
for cmd,c in sorted(d.items()):print("TOTAL",cmd,dict(c),flush=True)
for path in Path(sys.argv[1]).rglob("histories.json"):
    print("HISTORY",path.relative_to(sys.argv[1]),path.read_text().replace("\n"," ")[:1700])
PY
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: saves-speed-join-e"
