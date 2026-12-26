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
manifest=$(dirname "$0")/read-engine/Cargo.toml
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
