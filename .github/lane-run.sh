export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 2700 ))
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
python - <<'PY'
from pathlib import Path
path = Path("tests/second_writer_process.py")
text = path.read_text()
old = '    return [state for (state,) in intake(vault, "SELECT state FROM intake ORDER BY seq")]\n'
assert text.count(old) == 1
look = """    import os
    with open("/tmp/intake-trace.txt", "a") as out:
        for row in intake(vault, "SELECT seq, state, command, attempts, commit_reached, error_code, outcome, kept_custody, "
                                 "resend_claim IS NOT NULL, superseded_at IS NOT NULL FROM intake ORDER BY seq"):
            print(os.environ.get("PYTEST_CURRENT_TEST"), row, file=out)
"""
path.write_text(text.replace(old, look + old))
PY
lines served <<'PARTS'
native/test_save_chain.py -k 'recap'
native/test_save_chain.py -k 'note'
native/test_save_chain.py -k 'edit'
native/test_save_chain.py -k 'remark'
native/test_save_chain.py -k 'plan'
native/test_save_chain.py -k 'row'
native/test_note_routing.py
native/test_save_route.py -k 'costs_the_caller_only_time and lost'
native/test_save_route.py -k 'costs_the_caller_only_time and lost' --maxfail=1
native/test_save_route.py -k 'costs_the_caller_only_time and lost' --maxfail=2
native/test_save_route.py -k 'costs_the_caller_only_time and lost' --maxfail=3
PARTS
echo "RECAP"
grep -a "^== " $T/served.txt | cut -c1-140
for part in $T/line-*.txt; do echo "-- $(basename $part | cut -c6-90): $(grep -aE "[0-9]+ (passed|failed)" $part | tail -1 | cut -c1-110)"; grep -aE "^FAILED|^ERROR" $part | cut -c1-260 | head -12; done
echo "ROWS THAT FAILED"; grep -a "'failed'" /tmp/intake-trace.txt | sort | uniq -c | cut -c1-420 | head -24
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: the chain of two crashes"
