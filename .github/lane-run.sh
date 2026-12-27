cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
cat > "$T/source.patch" <<'PATCH'
diff --git a/src/evermatter/vault_store/marker.py b/src/evermatter/vault_store/marker.py
index 2328cc0d00..bafb3af62d 100644
--- a/src/evermatter/vault_store/marker.py
+++ b/src/evermatter/vault_store/marker.py
@@ -414,6 +414,32 @@ def replica_stale(vault_root: Path, store: sqlite3.Connection) -> bool:
     return here.n > found.order.n
 
 
+def hand_back_owed(vault_root: Path) -> bool:
+    """Whether this store decided ``file`` and the vault's replica does not say so yet, because a step stopped
+    before its hand-back or inside it.
+
+    An absent replica alone is no debt: it may never have arrived. It is one while the store still records a
+    publication that did not finish: that one took the former replica's name. The admission of the store
+    settles both, in a service start and in ``admission.store_mode_route``.
+
+    A store that is there and cannot be read raises, because no answer would be known to be true.
+    """
+    found = read_replica(vault_root)
+    path = connection.store_path(vault_root)
+    if found.state not in (STORE, ABSENT) or not path.is_file():
+        return False
+    with closing(connection.open_head_reader(path)) as reader:
+        here = order(read_meta(reader))
+        publishing = reader.execute(
+            "SELECT 1 FROM store_meta WHERE key = ?", (schema.META_PENDING_REPLICA_PUBLICATION,)
+        ).fetchone() is not None
+    if here.decision is None or here.decision.mode != mode.FILE_MODE:
+        return False
+    if found.state == ABSENT:
+        return publishing
+    return found.order.known and here.n > found.order.n
+
+
 @dataclass(frozen=True, slots=True)
 class View:
     """A read-only look at this root's store and the replica, merged as a takeover would."""
diff --git a/src/evermatter/vault_store/rollback.py b/src/evermatter/vault_store/rollback.py
index 08daa74200..47152ad8c3 100644
--- a/src/evermatter/vault_store/rollback.py
+++ b/src/evermatter/vault_store/rollback.py
@@ -34,6 +34,7 @@ from ..collection_store import admission, connection, custody, schema
 from ..governance import trusted_views
 from . import (
     alias_portability,
+    availability,
     canonicity,
     marker,
     migrate,
@@ -305,7 +306,13 @@ def dry_run(vault_root: Path) -> dict:
     admission.require_owner(root, "store-mode rollback")
     current = mode.state(root)
     if current == mode.FILE_MODE:
-        raise _not_active()
+        if not _hand_back_owed(root):
+            raise _not_active(root)
+        return {
+            "status": "dry-run",
+            "hand_back_owed": True,
+            "note": "the store is already in file mode; the apply step publishes that to the vault's replica",
+        }
     if current == mode.INTERRUPTED_ACTIVATION:
         return {
             "status": "dry-run",
@@ -338,8 +345,37 @@ def dry_run(vault_root: Path) -> dict:
     }
 
 
-def _not_active() -> OpError:
-    return OpError("VAULT_STORE_NOT_ACTIVE", "this vault is not in store mode")
+def _hand_back_owed(root: Path) -> bool:
+    """``marker.hand_back_owed``, or a refusal that says why the store of this state root cannot tell."""
+    try:
+        return marker.hand_back_owed(root)
+    except (connection.CollectionStoreError, sqlite3.Error, OSError) as error:
+        code, reason = admission.failure_reason(error)
+        raise OpError(
+            code,
+            f"the store of this state root cannot be read, so this command cannot tell whether an earlier rollback "
+            f"is unfinished: {reason}",
+            "Nothing was changed. Stop every program that uses the store and run this command again. If the store "
+            "stays unreadable, restore the state root from your backup.",
+        ) from error
+
+
+def _not_active(root: Path) -> OpError:
+    """The refusal of a state root that has nothing to roll back. When the replica says that another state root holds
+    the pages, the files are not known to be the pages, so it names that root's way on instead."""
+    elsewhere = marker.conflict(root)
+    if elsewhere is not None:
+        return OpError(
+            "VAULT_STORE_NOT_ACTIVE",
+            "this state root is not in store mode, but the vault's replica says that another one holds the pages",
+            f"EVERMATTER_STATE_ROOT names the state root. {availability.elsewhere_remedy(elsewhere.order)}",
+        )
+    return OpError(
+        "VAULT_STORE_NOT_ACTIVE",
+        "this vault is not in store mode",
+        "Its files are its pages, so there is nothing to roll back. Start the service. If the vault should be in "
+        "store mode, set EVERMATTER_STATE_ROOT to the directory that holds its store.",
+    )
 
 
 def _named(paths: list[str]) -> dict:
@@ -359,8 +395,12 @@ def apply_route(
         raise ValueError("a store-mode rollback needs a reason")
     root = Path(vault_root).resolve()
     admission.require_owner(root, "store-mode rollback")
+    owed = False
     if mode.state(root) == mode.FILE_MODE:
-        raise _not_active()
+        # A run that stopped after it dropped the id left file mode, and a replica that does not say so yet.
+        owed = _hand_back_owed(root)
+        if not owed:
+            raise _not_active(root)
     destination = Path(export_to)
     placement = custody.verify_backup_destination(root, destination)
     if not placement.verified:
@@ -372,7 +412,7 @@ def apply_route(
         "store-mode rollback",
         lambda session, token, writer: _rollback(
             root, session, token, writer, destination=destination, why=why,
-            export_held=export_held, export_aliased=export_aliased, rebuild=rebuild,
+            export_held=export_held, export_aliased=export_aliased, rebuild=rebuild, owed=owed,
         ),
     )
     migrate.refresh_review_advice(root, result)
@@ -382,16 +422,21 @@ def apply_route(
 
 def _rollback(
     root: Path, session, token, writer, *, destination: Path, why: str, export_held: bool, export_aliased: bool = False,
-    rebuild: bool = True,
+    rebuild: bool = True, owed: bool = False,
 ) -> dict:
     conn = writer.connection
     authority_check = lambda: session.require(token)  # noqa: E731 - the one closure both id calls share
     migrate.remove_stale_staging(root)
     row = conn.execute("SELECT mode, revision, changed_at FROM store_mode WHERE id = 1").fetchone()
     if row is None or row[0] != mode.STORE_MODE:
-        return _rerun(root, writer, authority_check, committed=row is not None, rebuild=rebuild)
+        return _rerun(root, writer, authority_check, committed=row is not None, owed=owed, rebuild=rebuild)
     if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
-        raise OpError("VAULT_STORE_EXPORT_DESTINATION", "the export directory must be new or empty")
+        raise OpError(
+            "VAULT_STORE_EXPORT_DESTINATION",
+            "the export directory must be new or empty",
+            "Give --export-to a new directory and keep the earlier one: when a rollback that stopped wrote it, it "
+            "can hold the only copy of an edit that the rollback replaced.",
+        )
     timings: dict[str, float] = {}
     started = time.perf_counter()
     activation_id = _activation_id(conn, row[2])
@@ -414,7 +459,9 @@ def _rollback(
             "VAULT_STORE_HELD_ITEMS",
             f"{found.unexported} file(s) hold a person's edit or delete that the store has not taken in, e.g. "
             f"{', '.join(paths[:_PATHS_REPORTED])}",
-            "Run again with --export-held to keep those edits in the export and project the store's version.",
+            "Run again with --export-held to keep those edits in the export and project the store's version. A page "
+            "that you renamed comes back under its old name, beside your file. To keep one name, give the file its "
+            "old name, or start the service until it has taken the rename in, stop it and run this command again.",
         )
     started = time.perf_counter()
     exported, relation_digests = _export(
@@ -471,9 +518,13 @@ def _activation_id(conn: sqlite3.Connection, fallback: str) -> str:
     return decision.id if decision else fallback
 
 
-def _rerun(root: Path, writer, authority_check, *, committed: bool, rebuild: bool = True) -> dict:
+def _rerun(root: Path, writer, authority_check, *, committed: bool, owed: bool, rebuild: bool = True) -> dict:
     """Finish what an earlier run left: the id alone, or a committed rollback that stopped before its last steps.
 
+    ``owed`` says that the vault's replica did not know of the rollback when this run began, so the id is gone
+    already. The route's admission has published the replica when this step runs; the vacuum and the rebuild may
+    remain.
+
     ``committed`` says the store's mode row exists, so a rollback committed and only the id, the vacuum or the
     sidecar rebuild remain. Without a row, an activation died before its commit, the store holds nothing of
     store mode, and only the id remains. Without the id either, the vault is plainly in file mode.
@@ -482,8 +533,8 @@ def _rerun(root: Path, writer, authority_check, *, committed: bool, rebuild: boo
     """
     conn = writer.connection
     recorded = state_migration.recorded_descriptor_ids(root) or ()
-    if state_migration.VAULT_STORE_COMPATIBILITY_ID not in recorded:
-        raise _not_active()
+    if state_migration.VAULT_STORE_COMPATIBILITY_ID not in recorded and not owed:
+        raise _not_active(root)
     with writer.handle.transaction() as tx:
         marker.clear(tx, root)
     if committed:
PATCH
run() {
  echo "=== $1"; shift
  rm -rf "$T/bt"
  python -m pytest -q -rA -n 4 --durations 8 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1
  grep -E "^(PASSED|FAILED|ERROR) tests|^[0-9]+ (passed|failed)|s call " "$T/out" | grep -vE "^PASSED tests/test_(vault_store_m|managed|agent|collection)" | cut -c1-260
  grep -E "^E  " "$T/out" | cut -c1-600 | head -40
}
cat > "$T/table.py" <<'PY'
import collections, json, pathlib, sys
stops = sorted((s for p in pathlib.Path(sys.argv[1]).rglob("stops.json") for s in json.loads(p.read_text())), key=lambda s: s["step"])
rows = collections.OrderedDict()
for s in stops:
    key = (s.get("state"), s.get("replica"), s.get("same_command"), "keeps room" if s.get("keeps_room") else "", tuple(p[:90] for p in s["problems"])[:4])
    rows.setdefault(key, []).append(s["step"])
print("stops", len(stops))
for key, steps in rows.items():
    print("stop", len(steps), steps[0], steps[-1], key)
PY
git apply -R "$T/source.patch" || exit 9
run before -o timeout=180 -k "not durable_step" tests/test_vault_store_rollback_stops.py tests/test_cell_store_interrupted.py
git apply "$T/source.patch" || exit 9
run after tests/test_vault_store_rollback_stops.py tests/test_cell_store_interrupted.py
python "$T/table.py" "$T/bt"
run neighbours -o timeout=180 tests/test_vault_store_migration.py tests/test_vault_store_marker.py tests/test_vault_store_availability.py tests/test_vault_store_mode.py tests/test_cell_store.py tests/test_cell_store_collections.py tests/test_cell_store_protocol.py tests/test_managed_collections_migration.py tests/test_collection_store_migration.py
run guards -o timeout=180 $(grep -v '^#' tests/pr_guard_modules.txt)
echo "=== spec gate"
source infra/tool-versions.env; export OPENSPEC_VERSION
node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@$OPENSPEC_VERSION -- 2>&1 | tail -5
