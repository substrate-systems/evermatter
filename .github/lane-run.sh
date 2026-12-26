export T="${T:-$(mktemp -d)}" CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 4500 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1 | xargs -r realpath)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR="$T/ct" timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || { echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; RED="$RED $1-skipped"; }; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=3000 -n 4 --dist worksteal "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); one "$@" > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
cat > "$T/shared_store_sqlite.sh" <<'SH'
#!/usr/bin/env bash
# shared_store_sqlite.sh FOLDER: the library to preload so that this Python may share a store with the save core.
#
# The service sends no save to the core while its SQLite has the WAL-reset bug, and a hosted runner's system SQLite has it.
# This builds the SQLite source that the engine itself is built from. It prints nothing where Python's own library is fixed.
set -euo pipefail
folder=${1:?a folder for the library}
check='from evermatter.collection_store import connection; connection.check_second_writer_sqlite()'
if python -c "$check" 2> /dev/null; then
    exit 0
fi
manifest=native/read-engine/Cargo.toml
cargo fetch --locked --manifest-path "$manifest" >&2
version=$(sed -n '/^name = "libsqlite3-sys"$/{n;s/^version = "\(.*\)"$/\1/p}' "$(dirname "$manifest")/Cargo.lock")
source=$(find "${CARGO_HOME:-$HOME/.cargo}/registry/src" -path "*/libsqlite3-sys-$version/sqlite3/sqlite3.c" -print -quit)
library=$folder/libsqlite3.so.0
cc -O2 -fPIC -shared -Wl,-soname,libsqlite3.so.0 \
    -DSQLITE_ENABLE_FTS5 -DSQLITE_ENABLE_RTREE -DSQLITE_ENABLE_COLUMN_METADATA -DSQLITE_ENABLE_MATH_FUNCTIONS \
    -DSQLITE_ENABLE_DBSTAT_VTAB -DSQLITE_ENABLE_UNLOCK_NOTIFY "${source:?no SQLite source in the registry}" \
    -lm -ldl -lpthread -o "$library"
LD_PRELOAD=$library python -c "$check" >&2
echo "$library"
SH
python -c 'import sqlite3; print("SQLITE OF THE RUNNER", sqlite3.sqlite_version)'
LD_PRELOAD=$(bash "$T/shared_store_sqlite.sh" "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; exit 1; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
( cd native/read-engine && timeout 900 "$EVERMATTER_SAVE_TEST_BINARY" -q ) > $T/crate.txt 2>&1; rc=$?; echo "crate exit $rc, at $SECONDS s"; [ $rc = 0 ] || RED="$RED crate"; grep -aE "^test result|panicked|^    [a-z_:]+$|left:|right:" $T/crate.txt | cut -c1-300 | head -40
cat > "$T/asks.py" <<'PY'
import os, subprocess, sys
from read_door_service import Service
from pathlib import Path
asked = "import sqlite3; from evermatter.collection_store import connection; print('SQLITE OF A SERVICE', sqlite3.sqlite_version, connection.wal_reset_fixed())"
given = Service(Path(os.environ["T"]), Path(sys.executable), {}).environment
subprocess.run([sys.executable, "-c", asked], env={**given, "PYTHONPATH": "src"}, check=True)
PY
export T; PYTHONPATH=src:tests:benchmarks:native python "$T/asks.py" 2>&1 | tail -3
one -n 4 --dist worksteal -rfEs native/test_record_child_tables.py native/test_record_control_rows.py native/test_record_create.py native/test_record_documents.py native/test_record_fields.py native/test_record_links.py native/test_record_long_history.py native/test_record_overtaken.py native/test_record_review.py native/test_record_save_calls.py native/test_record_save_history.py native/test_record_saves.py native/test_record_shape_history.py native/test_record_total_calls.py native/test_record_totals.py native/test_save_histories.py native/test_save_chain.py native/test_save_commit.py native/test_save_commit_hostile.py native/test_save_route.py native/test_save_once.py native/test_read_after_a_save.py native/test_read_engine.py > $T/rows.txt 2>&1; rc=$?; echo "rows exit $rc, at ${SECONDS} s"; [ $rc = 0 ] || RED="$RED rows"
# The names first: the logs of a failed service are long.
grep -aE "^FAILED|^ERROR |^SKIPPED|^CUT" "$T/rows.txt" | grep -av "event=" | cut -c1-260
tail -1 "$T/rows.txt" | cut -c1-300
echo "BY WRITER"; grep -aoE "The saves of this worker by writer: .*" "$T/rows.txt" | sort | uniq -c | sort -rn | cut -c1-400 | head -20
# Then where each one failed, with the first lines of what it said.
grep -aE -A1 "^_+ .* _+$|^(native|tests|src)/[^ ]*: in |^E  " "$T/rows.txt" | grep -avE '"logger"|INFO|[╭╰│]|^--$|with transport|stateless|^E *$' | cut -c1-300 | awk '/^_+ .* _+$/ {n = 0} n++ < 26' | head -700
[ -z "$RED" ] || { echo "RED:$RED"; exit 1; }
echo "ALL GREEN"
