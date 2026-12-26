set -eu
cd "$W"
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
cargo build --locked --manifest-path native/read-engine/Cargo.toml
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/debug/evermatter-read"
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
python -m pytest -q -p conftest native/test_save_withdrawal.py > "$T/before.log" 2>&1 || rc=$?
git restore --source=HEAD -- src/evermatter/save_route.py
cat "$T/before.log"
if [ "$rc" = 1 ] && grep -q '^E .*the route granted Rust a save before recording its opening' "$T/before.log"; then
    echo 'RED before: 1 expected withdrawal failure'
else
    echo "RED before: unproved (pytest exit $rc)"
fi
rc=0
python -m pytest -q -s -p conftest native/test_save_withdrawal.py tests/test_save_rebuild.py || rc=$?
echo "GREEN after: pytest exit $rc"
EVERMATTER_MEASURE_SAVE_REBUILD=1 python -m pytest -q -s -p conftest tests/test_save_rebuild.py -k measure_page_rebuild
exit "$rc"
