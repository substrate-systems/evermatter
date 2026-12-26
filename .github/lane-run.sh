set -eu
cd "$W"
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
cargo build --locked --manifest-path native/read-engine/Cargo.toml
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/debug/evermatter-read"
sqlite_check='import sqlite3; from evermatter.collection_store import connection; print("Runner SQLite", sqlite3.sqlite_version); connection.check_second_writer_sqlite()'
if ! python -c "$sqlite_check"; then
    sqlite_source=$(find "${CARGO_HOME:-$HOME/.cargo}/registry/src" -path '*/libsqlite3-sys-0.41.0/sqlite3/sqlite3.c' -print -quit)
    test -f "$sqlite_source"
    cc -O2 -fPIC -shared -Wl,-soname,libsqlite3.so.0 \
        -DSQLITE_ENABLE_FTS5 -DSQLITE_ENABLE_RTREE -DSQLITE_ENABLE_COLUMN_METADATA \
        -DSQLITE_ENABLE_MATH_FUNCTIONS -DSQLITE_ENABLE_DBSTAT_VTAB -DSQLITE_ENABLE_UNLOCK_NOTIFY \
        "$sqlite_source" -lm -ldl -lpthread -o "$T/libsqlite3.so.0"
    export LD_PRELOAD="$T/libsqlite3.so.0"
    python -c "$sqlite_check"
fi
git apply --reverse <<'BASELINE'
diff --git a/src/evermatter/save_route.py b/src/evermatter/save_route.py
index 87d9358774..0e23f72f13 100644
--- a/src/evermatter/save_route.py
+++ b/src/evermatter/save_route.py
@@ -39,6 +39,7 @@ from . import (
     save_door,
     save_place,
     save_protocol,
+    save_rebuild,
     save_settle,
 )
 from .cli_ops import OpError
@@ -177,8 +178,7 @@ def switch(chosen: Iterable[str], value: str) -> Path:
     if value == "on":
         connection.check_second_writer_sqlite()
     config = mode.read_config()
-    switches = config.get(CONFIG_KEY)
-    config[CONFIG_KEY] = {**(switches if isinstance(switches, dict) else {}), **dict.fromkeys(chosen, value)}
+    save_rebuild.change_switch(config, chosen, value, key=CONFIG_KEY)
     return mode.write_config(config)
 
 
@@ -552,6 +552,8 @@ def _request(
         raise _Passed("wide_boundary")
     route = _route(root)
     store = route.grant(manager)
+    if (opening := save_rebuild.activation(public)) is None or not save_rebuild.admit(root, public, opening):
+        raise _Passed("opening_unavailable")
     if refusal := _python_refuses(root, _PORTED[public]):
         raise _Passed(refusal)
     if access.indexable_filter(root)[1] is not None:
@@ -561,7 +563,7 @@ def _request(
     # Read before the state, so that a policy that changes while the state is read is another one at the commit.
     digests = {"governance": read_engine_client.governance_digest(root)}
     try:
-        stands = save_state_records.watch(root) if "record" in _PORTED[public] else None  # and before the state too
+        row_stands = save_state_records.watch(root) if "record" in _PORTED[public] else None
         state = _state(route, public, call=wire)
     except save_state_rows.Unstated:
         raise _Passed("unstated") from None
@@ -582,6 +584,9 @@ def _request(
     except Exception:
         manager.idempotency.core_refused(key)
         raise
+    def stands() -> bool:
+        return save_rebuild.activation(public) == opening and (row_stands is None or row_stands())
+
     return route, {"principal": who_frame, "given": given, "store": store, "digests": digests, "state": state}, stands
 
 
BASELINE
rc=0
python -m pytest -q tests/test_save_rebuild.py -k switch_cycle > "$T/before.log" 2>&1 || rc=$?
git restore --source=HEAD -- src/evermatter/save_route.py
cat "$T/before.log"
proof=0
if [ "$rc" = 1 ] && grep -q '^E .*the owner switch left no opening identity' "$T/before.log"; then
    echo 'RED before: 1 expected opening failure'
else
    echo "RED before: unproved (pytest exit $rc)"
    proof=1
fi
python -m pytest -q -s tests/test_save_rebuild.py tests/test_save_route.py || proof=1
python -m pytest -q -s -p conftest native/test_save_withdrawal.py native/test_save_once.py || proof=1
EVERMATTER_MEASURE_SAVE_REBUILD=1 python -m pytest -q -s tests/test_save_rebuild.py -k measure_page_rebuild || proof=1
exit "$proof"
