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
diff --git a/src/evermatter/vault_store/marker.py b/src/evermatter/vault_store/marker.py
index e119d9a064..5bcb9a9780 100644
--- a/src/evermatter/vault_store/marker.py
+++ b/src/evermatter/vault_store/marker.py
@@ -54,7 +54,8 @@ CLAIM_KEY = "vault_store_claim"
 _KEYS = (KEY, DECISION_KEY, CLAIM_KEY)
 #: What this store file still owes after a rollback: the clean-up that takes the text of the dropped pages out of it.
 #: The rollback writes it in the commit that leaves store mode, and it goes once the clean-up succeeded. It is about
-#: one file, so no takeover carries it. A copy of the table in a replica or an export has no mode row and owes nothing.
+#: one file. A copy of the table, in a replica, an export or a store that took one over, can keep the row. It says
+#: nothing there: only a store whose mode row says ``file`` owes a clean-up, and a copy has no mode row.
 CLEAN_UP_KEY = "vault_store_clean_up"
 
 #: A decision's ``mode``: the two values of ``store_mode.mode``, which schema 15 fixes. This module
diff --git a/src/evermatter/vault_store/rollback.py b/src/evermatter/vault_store/rollback.py
index 8084cff35c..b5ffc3570f 100644
--- a/src/evermatter/vault_store/rollback.py
+++ b/src/evermatter/vault_store/rollback.py
@@ -355,22 +355,35 @@ _OWED_NOTES = {
 }
 
 
+#: What SQLite answers when the content of a file is broken. No other error shows that.
+_DAMAGE = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})
+
+
 def _owed(root: Path) -> str | None:
-    """``marker.rollback_owes``, or a refusal that says why the store of this state root cannot tell."""
+    """``marker.rollback_owes``, or a refusal that says why the store of this state root cannot tell.
+
+    It names a restore only when SQLite says that the file is damaged: a sound store that this account or this
+    release cannot open holds the only current rows of the collections, and a restore would replace them.
+    """
     try:
         return marker.rollback_owes(root)
     except (connection.CollectionStoreError, sqlite3.Error, OSError) as error:
         code, _ = admission.failure_reason(error)
-        remedy = (
-            "Run this command with the Evermatter release that wrote the store, or with a later one. The store is not "
-            "damaged, so do not replace it with a backup."
-            if code == "COLLECTION_STORE_SCHEMA_NEWER" else
-            "Stop every program that uses the store and run this command again. If the store stays unreadable, "
-            "restore the state root from your backup."
-        )
+        cause = ", ".join(filter(None, (mode._reason(error), getattr(error, "sqlite_errorname", None))))
+        if code == "COLLECTION_STORE_SCHEMA_NEWER":
+            remedy = ("Run this command with the Evermatter release that wrote the store, or with a later one. The "
+                      "store is not damaged, so do not replace it with a backup.")
+        elif getattr(error, "sqlite_errorcode", 0) & 0xFF in _DAMAGE:
+            remedy = ("SQLite says that the store file is damaged. Stop every program that uses the store and keep a "
+                      "copy of its files: they can hold the only current Records and Planning rows. Then restore the "
+                      "state root from your backup.")
+        else:
+            remedy = ("Run this command as the account that runs the service, with the service's environment. "
+                      "SQLite does not say that the store is damaged, so do not replace it: it can hold the only "
+                      "current Records and Planning rows.")
         raise OpError(
             code,
-            f"the store of this state root cannot be read ({mode._reason(error)}), so this command cannot tell "
+            f"the store of this state root cannot be read ({cause}), so this command cannot tell "
             "whether an earlier rollback is unfinished",
             f"Nothing was changed. {remedy}",
         ) from error
@@ -1227,6 +1240,15 @@ def _compact(writer) -> dict[str, str]:
                         "of the dropped pages can still be in it. Make room on the disk of the state root and in the "
                         "directory for temporary files, then run this command again.",
         }
+    except (connection.CollectionStoreError, OpError) as error:  # the lease check, before the checkpoint or the key
+        code = error.code
+        report = {
+            "vacuum": f"failed: {code}",
+            "clean_up": "The vault serves its files, but this command lost its right to write to the store before the "
+                        "clean-up ended, so the text of the dropped pages can still be in the store's files. Stop the "
+                        "service and every other program that writes to the vault, then run this command again before "
+                        "you start an earlier release.",
+        }
     log_events.log_event(log, logging.WARNING, "vault_store_compaction_failed", fields={"code": code})
     return report
 
@@ -1239,7 +1261,8 @@ def _finish(
     The id goes last of the first two. A run that stops before or inside the compaction then leaves
     ``mode.INTERRUPTED_ROLLBACK``, which this command and a cell's next start finish. A compaction that fails does
     not keep the id, because an earlier release refuses the vault while it stays: ``marker.CLEAN_UP_KEY`` keeps
-    that debt.
+    that debt. A lost writer lease does keep it: only the lease's holder may change the vault state that records
+    the id. The vault then serves its files in ``mode.INTERRUPTED_ROLLBACK`` as well.
 
     Each step's outcome is reported. A failure does not undo the rollback, which already committed; a rerun
     repeats the compaction, the id and the rebuilds.
ROUND_END
git apply -R "$T/round.patch" || exit 9
git diff --stat HEAD -- src
run before -o timeout=180 -k "damaged or cannot_write or loses_its_lease or cannot_be_read_is" tests/test_vault_store_rollback_stops.py
git checkout -q HEAD -- src || exit 9
git status --short | head -5
run after $ROUND
run neighbours -o timeout=180 tests/test_vault_store_migration.py tests/test_vault_store_marker.py tests/test_cell_store.py tests/test_cell_store_collections.py
run guards -o timeout=180 $(grep -v '^#' tests/pr_guard_modules.txt)
echo "=== spec gate"
source infra/tool-versions.env; export OPENSPEC_VERSION
node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@$OPENSPEC_VERSION -- 2>&1 | tail -5
