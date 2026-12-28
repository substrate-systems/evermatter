cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() {
  echo "=== $1"; shift
  rm -rf "$T/bt"
  python -m pytest -q -rA -n 4 --durations 6 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1
  grep -E "^(PASSED|FAILED|ERROR) tests|^SKIPPED|^[0-9]+ (passed|failed)|s call " "$T/out" | grep -vE "^PASSED tests/test_(vault_store_[a-q]|cell_store(_[b-h][a-z_]*)?\.py|managed|agent|collection|mem|ci|epi|log)" | cut -c1-260
  grep -E "^E   +(Asser|assert|KeyE|Attr|sqlite|Fail)" "$T/out" | cut -c1-300 | head -30
}
ROUND="tests/test_vault_store_rollback_stops.py tests/test_cell_store_interrupted.py"
LATER="tests/test_cell_store_collections.py::test_a_cell_does_not_compact_its_store_again_after_its_rollback"
python - <<'PY'
import sqlite3
print("sqlite", sqlite3.sqlite_version, "secure_delete", sqlite3.connect(":memory:").execute("PRAGMA secure_delete").fetchone())
PY
cat > "$T/round.patch" <<'ROUND_END'
diff --git a/src/evermatter/vault_store/rollback.py b/src/evermatter/vault_store/rollback.py
index b5ffc3570f..734f82e556 100644
--- a/src/evermatter/vault_store/rollback.py
+++ b/src/evermatter/vault_store/rollback.py
@@ -358,6 +358,19 @@ _OWED_NOTES = {
 #: What SQLite answers when the content of a file is broken. No other error shows that.
 _DAMAGE = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})
 
+#: What to do about a damaged store of a vault that is in file mode. The newest backup is often one from the time
+#: in store mode: with it the vault is in store mode again, and the next rollback writes its old pages.
+_DAMAGED_STORE = (
+    "SQLite says that the store file is damaged. The pages are in the vault's files and need no restore. Stop every "
+    "program that uses the store and keep a copy of the store's files: they can hold the only current Records and "
+    "Planning rows. Restore the state root only from a backup that was made after this vault went back to files. An "
+    "older backup holds older pages and would put them over the files."
+)
+
+
+def _damaged(error: BaseException) -> bool:
+    return getattr(error, "sqlite_errorcode", 0) & 0xFF in _DAMAGE
+
 
 def _owed(root: Path) -> str | None:
     """``marker.rollback_owes``, or a refusal that says why the store of this state root cannot tell.
@@ -373,10 +386,8 @@ def _owed(root: Path) -> str | None:
         if code == "COLLECTION_STORE_SCHEMA_NEWER":
             remedy = ("Run this command with the Evermatter release that wrote the store, or with a later one. The "
                       "store is not damaged, so do not replace it with a backup.")
-        elif getattr(error, "sqlite_errorcode", 0) & 0xFF in _DAMAGE:
-            remedy = ("SQLite says that the store file is damaged. Stop every program that uses the store and keep a "
-                      "copy of its files: they can hold the only current Records and Planning rows. Then restore the "
-                      "state root from your backup.")
+        elif _damaged(error):
+            remedy = _DAMAGED_STORE
         else:
             remedy = ("Run this command as the account that runs the service, with the service's environment. "
                       "SQLite does not say that the store is damaged, so do not replace it: it can hold the only "
@@ -401,13 +412,23 @@ def _not_active(root: Path) -> OpError:
         )
     right_root = ("If the vault should be in store mode, set EVERMATTER_STATE_ROOT to the directory that holds its "
                   "store.")
-    if marker.read_replica(root).state == marker.UNREADABLE:
+    found = marker.read_replica(root).state
+    if found == marker.UNREADABLE:
         return OpError(
             "VAULT_STORE_NOT_ACTIVE",
             "this state root is not in store mode, so it has nothing to roll back; the vault's replica cannot be "
             "read, so this command cannot tell whether another state root holds the pages",
             f"Let the program that syncs the vault finish, then run this command again. {right_root}",
         )
+    if found == marker.ABSENT and mode.file_store_records(root, marker.CLEAN_UP_KEY):
+        return OpError(
+            "VAULT_STORE_NOT_ACTIVE",
+            "this state root is not in store mode, but an earlier rollback still owes its clean-up, so the text of "
+            "the dropped pages can still be in the store file; the vault has no replica, so this command cannot "
+            "tell whether another state root holds the pages",
+            f"Start the service and stop it again, which gives the vault its replica. Then run this command again. "
+            f"{right_root}",
+        )
     return OpError(
         "VAULT_STORE_NOT_ACTIVE",
         "this state root is not in store mode, so it has nothing to roll back",
@@ -596,7 +617,7 @@ def _drop_id(root: Path, authority_check) -> None:
         raise OpError(
             "VAULT_STORE_ID_RETAINED",
             f"the vault state still records vault-store-v1: {error}",
-            "Run this command again; an earlier release refuses the vault while the id stays.",
+            "Run this command again; a release up to 0.164.1 refuses the vault while the id stays.",
         ) from error
 
 
@@ -1212,45 +1233,51 @@ def _drop_store_mode(tx: sqlite3.Connection, root: Path, *, revision: int, why:
     rederive.clear(tx)
 
 
+#: `collections export` and an adoption give the store file another name, and no command compacts it there.
+_BEFORE_A_NEW_NAME = ("Do that before `evermatter collections export` or `evermatter collections adopt-local`: they can "
+                      "give the store file another name, and no command cleans it up there.")
+
+
 def _compact(writer) -> dict[str, str]:
     """Return the freed pages to the disk, so that no dropped text stays in the store file or in its log.
 
     VACUUM commits the compacted store to the log. The file keeps the old pages until all of the log is copied over
     them, which is why a checkpoint follows. ``marker.CLEAN_UP_KEY`` goes after both. A stop before it goes costs one
     more compaction.
+
+    A compaction that finds no room leaves the log as long as it grew. The checkpoint after it empties the log, so
+    that the vault state, which is on the same disk, can still give up the id.
     """
+    compacted = False
     try:
+        writer.handle.require_write_authority()  # a statement on the connection itself asks for no lease
         writer.connection.execute("VACUUM")
+        compacted = True
         if writer.handle.checkpoint():
             with writer.handle.transaction() as tx:
                 marker.clean_up_done(tx)
             return {"vacuum": "done"}
         code = "LOG_IN_USE"
-        report = {
-            "vacuum": "done",
-            "clean_up": "The store is compacted, but another program reads it, so its log could not be emptied and "
-                        "the text of the dropped pages can still be in its files. Stop every program that reads the "
-                        "store, then run this command again.",
-        }
+        owed = ("The store is compacted, but another program reads it, so its log could not be emptied and the text "
+                "of the dropped pages can still be in its files. Stop every program that reads the store, then run "
+                f"this command again. {_BEFORE_A_NEW_NAME}")
     except sqlite3.Error as error:
-        code = type(error).__name__
-        report = {
-            "vacuum": f"failed: {code}",
-            "clean_up": "The vault serves its files, but the clean-up of the store file did not finish, so the text "
-                        "of the dropped pages can still be in it. Make room on the disk of the state root and in the "
-                        "directory for temporary files, then run this command again.",
-        }
-    except (connection.CollectionStoreError, OpError) as error:  # the lease check, before the checkpoint or the key
+        code = getattr(error, "sqlite_errorname", None) or type(error).__name__
+        with suppress(Exception):
+            writer.handle.checkpoint()
+        owed = ("The vault serves its files, but the clean-up of the store file did not finish, so the text of the "
+                "dropped pages can still be in it. ")
+        owed += _DAMAGED_STORE if _damaged(error) else (
+            "Make room on the disk of the state root and in the directory for temporary files, then run this command "
+            f"again. {_BEFORE_A_NEW_NAME}")
+    except (connection.CollectionStoreError, OpError) as error:  # a lease check: before the compaction or after it
         code = error.code
-        report = {
-            "vacuum": f"failed: {code}",
-            "clean_up": "The vault serves its files, but this command lost its right to write to the store before the "
-                        "clean-up ended, so the text of the dropped pages can still be in the store's files. Stop the "
-                        "service and every other program that writes to the vault, then run this command again before "
-                        "you start an earlier release.",
-        }
+        owed = ("The vault serves its files, but this command lost its right to write to the store before the "
+                "clean-up ended, so the text of the dropped pages can still be in the store's files. Stop the service "
+                "and every other program that writes to the vault, then run this command again. "
+                f"{_BEFORE_A_NEW_NAME}")
     log_events.log_event(log, logging.WARNING, "vault_store_compaction_failed", fields={"code": code})
-    return report
+    return {"vacuum": "done" if compacted else f"failed: {code}", "clean_up": owed}
 
 
 def _finish(
@@ -1260,7 +1287,7 @@ def _finish(
 
     The id goes last of the first two. A run that stops before or inside the compaction then leaves
     ``mode.INTERRUPTED_ROLLBACK``, which this command and a cell's next start finish. A compaction that fails does
-    not keep the id, because an earlier release refuses the vault while it stays: ``marker.CLEAN_UP_KEY`` keeps
+    not keep the id, because a release that does not know the id refuses the vault: ``marker.CLEAN_UP_KEY`` keeps
     that debt. A lost writer lease does keep it: only the lease's holder may change the vault state that records
     the id. The vault then serves its files in ``mode.INTERRUPTED_ROLLBACK`` as well.
 
ROUND_END
git apply -R "$T/round.patch" || exit 9
git diff --stat HEAD -- src
if [[ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]]; then
  sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
fi
run before -o timeout=180 -k "damaged or loses_its_lease or lost_its_lease or cannot_be_read_is or fills_the_disk or waits_for_the_replica or could_not_compact" tests/test_vault_store_rollback_stops.py
git checkout -q HEAD -- src || exit 9
git status --short | head -5
run after $ROUND
grep -E "^(FAILED|ERROR) " "$T/out" >/dev/null && grep -vE "^PASSED" "$T/out" | tail -120 | cut -c1-400 | sed "s,^,DETAIL ,"
run neighbours -o timeout=180 tests/test_vault_store_migration.py tests/test_vault_store_marker.py tests/test_cell_store.py tests/test_cell_store_collections.py
run guards -o timeout=180 $(grep -v '^#' tests/pr_guard_modules.txt)
echo "=== spec gate"
source infra/tool-versions.env; export OPENSPEC_VERSION
node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@$OPENSPEC_VERSION -- 2>&1 | tail -5
