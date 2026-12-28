cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() {
  echo "=== $1"; shift
  rm -rf "$T/bt"
  python -m pytest -q -rA -n 4 --durations 6 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1
  grep -E "^(PASSED|FAILED|ERROR) tests|^[0-9]+ (passed|failed)|s call " "$T/out" | grep -vE "^PASSED tests/test_(vault_store_[a-q]|cell_store(_[b-h][a-z_]*)?\.py|managed|agent|collection|mem|ci|epi|log)" | cut -c1-260
  grep -E "^E   +(Asser|assert|KeyE|Attr|sqlite|Fail)" "$T/out" | cut -c1-300 | head -30
}
ROUND="tests/test_vault_store_rollback_stops.py tests/test_cell_store_interrupted.py"
LATER="tests/test_cell_store_collections.py::test_a_cell_does_not_compact_its_store_again_after_its_rollback"
python - <<'PY'
import sqlite3
print("sqlite", sqlite3.sqlite_version, "secure_delete", sqlite3.connect(":memory:").execute("PRAGMA secure_delete").fetchone())
PY
cat > "$T/round.patch" <<'ROUND_END'
diff --git a/src/evermatter/vault_store/marker.py b/src/evermatter/vault_store/marker.py
index 78e36f2c64..e119d9a064 100644
--- a/src/evermatter/vault_store/marker.py
+++ b/src/evermatter/vault_store/marker.py
@@ -52,6 +52,10 @@ ACTIVE = "store"
 DECISION_KEY = "vault_store_decision"
 CLAIM_KEY = "vault_store_claim"
 _KEYS = (KEY, DECISION_KEY, CLAIM_KEY)
+#: What this store file still owes after a rollback: the clean-up that takes the text of the dropped pages out of it.
+#: The rollback writes it in the commit that leaves store mode, and it goes once the clean-up succeeded. It is about
+#: one file, so no takeover carries it. A copy of the table in a replica or an export has no mode row and owes nothing.
+CLEAN_UP_KEY = "vault_store_clean_up"
 
 #: A decision's ``mode``: the two values of ``store_mode.mode``, which schema 15 fixes. This module
 #: defines no vocabulary of its own for them.
@@ -448,18 +452,24 @@ CLEAN_UP_OWED = "clean_up_owed"
 def rollback_owes(vault_root: Path) -> str | None:
     """``HAND_BACK_OWED`` or ``CLEAN_UP_OWED`` for a vault in file mode, or None. An unreadable store raises.
 
-    A rollback compacts the store, so free pages show that the compaction failed. They are the only memory of it:
-    nothing else has to be written on a disk that may be full. Later changes to the collections free pages too, and
-    compacting those takes the text that left them out of the file as well. While the replica does not say file,
-    another state root may hold the pages, so no clean-up is owed here.
+    While the replica does not say file, another state root may hold the pages, so no clean-up is owed here.
     """
     if hand_back_owed(vault_root):
         return HAND_BACK_OWED
-    if read_replica(vault_root).state == CLEAR and mode.file_store_has_free_pages(vault_root):
+    if read_replica(vault_root).state == CLEAR and mode.file_store_records(vault_root, CLEAN_UP_KEY):
         return CLEAN_UP_OWED
     return None
 
 
+def owe_clean_up(tx: sqlite3.Connection) -> None:
+    """Record ``CLEAN_UP_KEY``. A store that has it already is not written, because its disk may be full."""
+    tx.execute("INSERT OR IGNORE INTO store_meta(key, value) VALUES (?, 'owed')", (CLEAN_UP_KEY,))
+
+
+def clean_up_done(tx: sqlite3.Connection) -> None:
+    _put(tx, CLEAN_UP_KEY, None)
+
+
 @dataclass(frozen=True, slots=True)
 class View:
     """A read-only look at this root's store and the replica, merged as a takeover would."""
diff --git a/src/evermatter/vault_store/mode.py b/src/evermatter/vault_store/mode.py
index c267147d73..026e4734d5 100644
--- a/src/evermatter/vault_store/mode.py
+++ b/src/evermatter/vault_store/mode.py
@@ -174,13 +174,13 @@ def _stored_mode(vault_root: Path) -> str | None:
     return None if row is None else row[0]
 
 
-def file_store_has_free_pages(vault_root: Path) -> bool:
-    """Whether a store that a rollback set back to ``file`` has free pages, which can hold text that left it."""
-    row = _stored_row(
+def file_store_records(vault_root: Path, key: str) -> bool:
+    """Whether a store that a rollback set back to ``file`` has ``key`` in its ``store_meta``."""
+    return _stored_row(
         vault_root,
-        "SELECT freelist_count FROM store_mode, pragma_freelist_count WHERE id = 1 AND mode = 'file'",
-    )
-    return row is not None and row[0] > 0
+        "SELECT 1 FROM store_mode, store_meta WHERE store_mode.id = 1 AND store_mode.mode = 'file' AND key = ?",
+        (key,),
+    ) is not None
 
 
 def rolled_back(vault_root: Path) -> bool:
@@ -221,7 +221,7 @@ def projections_queued(vault_root: Path) -> bool:
     return row is not None and row[0] == STORE_MODE
 
 
-def _stored_row(vault_root: Path, statement: str) -> tuple | None:
+def _stored_row(vault_root: Path, statement: str, values: tuple = ()) -> tuple | None:
     """The statement's first row, or None when the store, its schema 15 or the row is absent."""
     path = connection.store_path(vault_root)
     if not path.is_file():
@@ -230,7 +230,7 @@ def _stored_row(vault_root: Path, statement: str) -> tuple | None:
         # A cold mode read must use the same deadline as the store read it guards.
         try:
             with connection.store_reader(path, oldest=schema.VAULT_STORE_SCHEMA_VERSION) as reader:
-                return reader.execute(statement).fetchone()
+                return reader.execute(statement, values).fetchone()
         except connection.CollectionStoreError as error:
             if error.code == "COLLECTION_STORE_SCHEMA_PENDING":
                 return None
@@ -246,7 +246,7 @@ def _stored_row(vault_root: Path, statement: str) -> tuple | None:
     with closing(reader):
         if found < schema.VAULT_STORE_SCHEMA_VERSION:
             return None
-        return reader.execute(statement).fetchone()
+        return reader.execute(statement, values).fetchone()
 
 
 #: The projector acts on a queued intent only while no hold sits on its path or on a move's old
diff --git a/src/evermatter/vault_store/rollback.py b/src/evermatter/vault_store/rollback.py
index 878b6d162a..8084cff35c 100644
--- a/src/evermatter/vault_store/rollback.py
+++ b/src/evermatter/vault_store/rollback.py
@@ -350,8 +350,8 @@ def dry_run(vault_root: Path) -> dict:
 #: What the apply step does about each debt of ``marker.rollback_owes``.
 _OWED_NOTES = {
     marker.HAND_BACK_OWED: "the store is already in file mode; the apply step publishes that to the vault's replica",
-    marker.CLEAN_UP_OWED: "the vault is in file mode, but the store file has free pages, and text that left the "
-                          "store can still be in them; the apply step compacts the file",
+    marker.CLEAN_UP_OWED: "the vault is in file mode, but an earlier rollback did not finish its clean-up, so the "
+                          "text of the dropped pages can still be in the store file; the apply step compacts it",
 }
 
 
@@ -421,7 +421,7 @@ def apply_route(
     admission.require_owner(root, "store-mode rollback")
     unfinished = None
     if mode.state(root) == mode.FILE_MODE:
-        # An earlier run dropped the id, but its hand-back did not end or its compaction failed.
+        # An earlier run dropped the id, but its hand-back did not end or its clean-up failed.
         unfinished = _owed(root)
         if unfinished is None:
             raise _not_active(root)
@@ -566,6 +566,8 @@ def _rerun(root: Path, writer, authority_check, *, committed: bool, unfinished:
         raise _not_active(root)
     with writer.handle.transaction() as tx:
         marker.clear(tx, root)
+        if committed:  # a release that records no debt may have made that commit
+            marker.owe_clean_up(tx)
     if committed:
         return {"status": "rolled-back", **_finish(root, writer, authority_check, {}, rebuild=rebuild)}
     _drop_id(root, authority_check)
@@ -1193,6 +1195,7 @@ def _drop_store_mode(tx: sqlite3.Connection, root: Path, *, revision: int, why:
         (mode.FILE_MODE, revision, now),
     )
     marker.clear(tx, root)
+    marker.owe_clean_up(tx)
     rederive.clear(tx)
 
 
@@ -1200,31 +1203,32 @@ def _compact(writer) -> dict[str, str]:
     """Return the freed pages to the disk, so that no dropped text stays in the store file or in its log.
 
     VACUUM commits the compacted store to the log. The file keeps the old pages until all of the log is copied over
-    them, which is why a checkpoint follows.
+    them, which is why a checkpoint follows. ``marker.CLEAN_UP_KEY`` goes after both. A stop before it goes costs one
+    more compaction.
     """
     try:
         writer.connection.execute("VACUUM")
+        if writer.handle.checkpoint():
+            with writer.handle.transaction() as tx:
+                marker.clean_up_done(tx)
+            return {"vacuum": "done"}
+        code = "LOG_IN_USE"
+        report = {
+            "vacuum": "done",
+            "clean_up": "The store is compacted, but another program reads it, so its log could not be emptied and "
+                        "the text of the dropped pages can still be in its files. Stop every program that reads the "
+                        "store, then run this command again.",
+        }
     except sqlite3.Error as error:
-        name = type(error).__name__
-        log_events.log_event(log, logging.WARNING, "vault_store_compaction_failed", fields={"code": name})
-        return {
-            "vacuum": f"failed: {name}",
-            "clean_up": "The vault serves its files, but the store file could not be compacted, so the text of the "
-                        "dropped pages can still be in it. Make room on the disk of the state root and in the "
+        code = type(error).__name__
+        report = {
+            "vacuum": f"failed: {code}",
+            "clean_up": "The vault serves its files, but the clean-up of the store file did not finish, so the text "
+                        "of the dropped pages can still be in it. Make room on the disk of the state root and in the "
                         "directory for temporary files, then run this command again.",
         }
-    try:
-        emptied = writer.handle.checkpoint()
-    except sqlite3.Error:
-        emptied = False
-    if emptied:
-        return {"vacuum": "done"}
-    return {
-        "vacuum": "done",
-        "clean_up": "The store is compacted, but its log could not be emptied, so the text of the dropped pages can "
-                    "still be in its files. Stop every other program that reads the store, then start the service, "
-                    "which empties the log.",
-    }
+    log_events.log_event(log, logging.WARNING, "vault_store_compaction_failed", fields={"code": code})
+    return report
 
 
 def _finish(
@@ -1234,8 +1238,8 @@ def _finish(
 
     The id goes last of the first two. A run that stops before or inside the compaction then leaves
     ``mode.INTERRUPTED_ROLLBACK``, which this command and a cell's next start finish. A compaction that fails does
-    not keep the id, because an earlier release refuses the vault while it stays: ``marker.rollback_owes`` finds
-    that debt in the store itself.
+    not keep the id, because an earlier release refuses the vault while it stays: ``marker.CLEAN_UP_KEY`` keeps
+    that debt.
 
     Each step's outcome is reported. A failure does not undo the rollback, which already committed; a rerun
     repeats the compaction, the id and the rebuilds.
ROUND_END
cat > "$T/plant.py" <<'PY'
"""Plant one fault in the rollback's recorded debt."""
import pathlib
import sys

ROLLBACK = "src/evermatter/vault_store/rollback.py"
VACUUM = '        writer.connection.execute("VACUUM")\n'
DONE = '            with writer.handle.transaction() as tx:\n                marker.clean_up_done(tx)\n'
FAULTS = {
    "debt-stays": (ROLLBACK, "                marker.clean_up_done(tx)\n", "                pass\n"),
    "debt-not-recorded": (ROLLBACK, "    marker.clear(tx, root)\n    marker.owe_clean_up(tx)\n",
                          "    marker.clear(tx, root)\n"),
    "debt-gone-before-the-compaction": (ROLLBACK, VACUUM, DONE.replace("\n    ", "\n")[4:] + VACUUM),
    "log-not-checked": (ROLLBACK, "if writer.handle.checkpoint():", "if writer.handle.checkpoint() or True:"),
}
path, old, new = FAULTS[sys.argv[1]]
source = pathlib.Path(path).read_text()
assert source.count(old) == 1, sys.argv[1]
source = source.replace(old, new)
compile(source, path, "exec")
pathlib.Path(path).write_text(source)
PY
git apply -R "$T/round.patch" || exit 9
git diff --stat HEAD -- src
run before -o timeout=180 -k "not durable_step" $ROUND $LATER
git checkout -q HEAD -- src || exit 9
for fault in debt-stays debt-not-recorded debt-gone-before-the-compaction log-not-checked; do
  python "$T/plant.py" $fault || exit 9
  run "$fault" -o timeout=180 -k "not durable_step" $ROUND $LATER
  git checkout -q HEAD -- src || exit 9
done
git status --short | head -5
run after $ROUND
run neighbours -o timeout=180 tests/test_vault_store_move_files.py tests/test_cell_store_backup.py tests/test_vault_store_migration.py tests/test_cell_store.py tests/test_cell_store_collections.py tests/test_vault_store_default_migration.py tests/test_vault_store_marker.py tests/test_managed_collections_migration.py tests/test_vault_store_availability.py tests/test_vault_store_mode.py tests/test_cell_store_protocol.py tests/test_log_events.py
run guards -o timeout=180 $(grep -v '^#' tests/pr_guard_modules.txt)
echo "=== spec gate"
source infra/tool-versions.env; export OPENSPEC_VERSION
node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@$OPENSPEC_VERSION -- 2>&1 | tail -5
