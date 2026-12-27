export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 5900 ))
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
lines final <<'PARTS'
native/test_served_saves.py -k 'add_observation and root'
native/test_save_histories.py
native/test_served_saves.py -k 'create_note and nested'
native/test_served_saves.py -k 'create_note and root'
native/test_served_saves.py -k 'edit_note and root'
native/test_served_saves.py -k 'supersede_note and root'
native/test_served_saves.py -k 'manage_memory_file and nested'
native/test_served_saves.py -k 'add_observation and nested'
native/test_served_saves.py -k 'save_episode and nested'
native/test_served_saves.py -k 'change_records and root'
native/test_served_saves.py -k 'add_plan_item and nested'
PARTS
echo "== every failed test"; grep -ahE '^(FAILED|ERROR)' $T/line-*.txt | cut -c1-260 | sort -u | head -80
EVERMATTER_READ_ENGINE_BINARY=$DEBUG one native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them > $T/timed.txt 2>&1; said timed $?
python - "$T" <<'PY'
import json, sys
from pathlib import Path
from write_conformance import report
for path in sorted(Path(sys.argv[1]).glob("*.d/**/conformance.json")):
    if path.is_symlink(): continue
    a = json.loads(path.read_text())
    if not isinstance(a, dict) or "broken" not in a: continue
    name = path.relative_to(sys.argv[1]).parts[0].replace("line-native_test_", "").strip("_.d")
    print("SERVED", name, "steps/matched/different/uncompared/broken", *(a[k] for k in ("steps", "matched", "different", "uncompared")), len(a["broken"]))
    print("  BY", {k: v for each in a["layouts"].values() for k, v in each["commits"].items()})
    for line in a["broken"][:6]: print("  BROKEN", line[:330])
    for cls, found in list(a["classes"].items())[:4]: print("  CLASS", cls[:110], found["steps"][:3], found["example"][:150])
    for fixture, audit in a["audits"].items():
        print("  AUDIT", fixture, audit["state"], audit["saves_unread"], audit["python"]["rows"]["different"], [line[:110] for line in report.unseen(audit)][:3])
PY
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: the final commit"
