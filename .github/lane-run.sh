export PYTHONPATH=src:tests:benchmarks EVERMATTER_DISABLE_EMBEDDINGS=1
export T=/tmp/ct; mkdir -p "$T"
export XDG_STATE_HOME="$T/state" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR="$T"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
# Each failed test is written down when it fails, so that a step which reaches its time limit still names them.
mkdir -p "$T/plugin"
cat > "$T/plugin/lane_failures.py" <<'PY'
import os


def pytest_runtest_logreport(report):
    if not report.failed or "PYTEST_XDIST_WORKER" in os.environ:
        return
    with open(os.environ["LANE_FAILED"], "a", encoding="utf-8") as names:
        names.write(report.nodeid + "\n")
    with open(os.environ["LANE_FAILED"] + ".text", "a", encoding="utf-8") as text:
        last = "\n".join(report.longreprtext.splitlines()[-45:])
        text.write(f"--- {report.nodeid} [{report.when}]\n{last}\n")
PY
worst=0
step() {  # step NAME SECONDS COMMAND...
    local name=$1 seconds=$2 code; shift 2
    echo "=== $name $(date +%T)"
    timeout -k 20 "$seconds" "$@"; code=$?
    echo "EXIT $name $code"
    [ "$code" = 0 ] || worst=1
}
run() {  # run NAME SECONDS PYTEST-ARGS...
    local name=$1 seconds=$2; shift 2
    export LANE_FAILED="$T/failed-$name"
    step "$name" "$seconds" env PYTHONPATH="$PYTHONPATH:$T/plugin" python -m pytest -p lane_failures -q --tb=short -rs "$@"
    [ -f "$LANE_FAILED" ] || return 0
    sed "s/^/RED $name /" "$LANE_FAILED"
    head -c 60000 "$LANE_FAILED.text"
}
again() {  # again NAME: the failed tests of the step NAME alone, one after another, then the same against the source of HEAD^
    [ -s "$T/failed-$1" ] || return 0
    local kept=$worst
    sort -u "$T/failed-$1" | head -40 > "$T/again-$1"
    mapfile -t names < "$T/again-$1"
    run "$1-alone" 900 --timeout 300 "${names[@]}"
    git checkout -q HEAD^ -- src
    run "$1-on-the-public-source" 900 --timeout 300 "${names[@]}"
    git checkout -q HEAD -- src
    worst=$kept
}
cat > "$T/change.patch" <<'PATCH_END'
diff --git a/src/evermatter/collection_store/connection.py b/src/evermatter/collection_store/connection.py
index 623edfcd14..938a853e1f 100644
--- a/src/evermatter/collection_store/connection.py
+++ b/src/evermatter/collection_store/connection.py
@@ -18,6 +18,7 @@ timeout.
 from __future__ import annotations
 
 import json
+import logging
 import os
 import sqlite3
 import sys
@@ -39,6 +40,8 @@ if TYPE_CHECKING:
     from .derived_rows import ReleasePosition
     from .ownership import Proof
 
+log = logging.getLogger(__name__)
+
 STORE_FILENAME = "collections.sqlite"
 MINIMUM_SQLITE_VERSION = (3, 38, 0)
 BUSY_TIMEOUT_MS = 5000
@@ -377,6 +380,33 @@ def staging_store(path: Path, *, check: Callable[[], None] | None = None) -> Ite
         engine.dispose()
 
 
+def _finish_committed(cache) -> None:
+    """Bring the release cache past a COMMIT, or empty it: the rows are durable whichever happens."""
+    try:
+        cache.finish(True)
+    except Exception:  # noqa: BLE001 - the caller must hear of its commit, and an empty cache is read again
+        log.warning("the release cache was emptied after a commit", exc_info=True)
+        cache.history_before = None  # what stood before the commit is not what stands now
+        cache.finish(False)
+
+
+def _supersede(conn: sqlite3.Connection, error: Exception) -> None:
+    """Commit once more after a COMMIT that failed while it wrote, so that its rows cannot appear later.
+
+    Its frames can be whole in the log although their sync failed, and the next process to open the
+    store would read them as committed. The next commit writes over them, so this one writes the first
+    page as it is. When that fails too, nobody can tell which it will be.
+    """
+    from ..writer_lease import CommitUnconfirmed
+
+    try:
+        version = conn.execute("PRAGMA user_version").fetchone()[0]
+        conn.execute(f"PRAGMA user_version = {version:d}")
+    except sqlite3.Error:
+        log.error("a COMMIT and the one that writes over it both failed, so the outcome is not known", exc_info=error)
+        raise CommitUnconfirmed() from error
+
+
 def rollback(conn: Connection) -> None:
     """Clear both transaction states after an unsuccessful mutation."""
     conn.rollback()
@@ -512,10 +542,17 @@ class WriterConnection:
     @contextmanager
     def transaction(
         self, *, resolve_divergence: bool = False, before_commit: Callable[[], None] | None = None,
-        collection_free: bool = False, lineage_only: bool = False,
+        collection_free: bool = False, lineage_only: bool = False, committed: Callable[[], None] | None = None,
     ) -> Iterator[sqlite3.Connection]:
         """One ``BEGIN IMMEDIATE`` transaction: commit on success, else roll back.
 
+        ``committed`` runs directly after the COMMIT, before any other step. An error of the release
+        cache after the COMMIT empties that cache and is not raised. An error that raises after
+        ``committed`` ran leaves the rows durable, and ``CommitUnconfirmed`` says that nobody can tell.
+        After any other error the rows are not there and cannot appear later (``_supersede``). The
+        exception is a body that hid an error with which the store had ended the transaction: its later
+        statements were saved alone, and another error from that body cannot take them back.
+
         ``collection_free`` declares that the body writes only the vault store's own tables, never a row
         that a collection's release reads, so the release cache keeps what it holds across the commit
         (``ReleaseCache.begin``).
@@ -524,6 +561,8 @@ class WriterConnection:
         """
         from sqlalchemy.exc import DBAPIError
 
+        from ..writer_lease import CommitUnconfirmed
+
         self.require_write_authority(allow_diverged=resolve_divergence)
         owner = _transaction_owner()
         from .. import write_intake
@@ -544,8 +583,21 @@ class WriterConnection:
             if before_commit is not None:
                 before_commit()
             cache.committing()
-            self.core.commit()
-            cache.finish(True)
+            if not self.connection.in_transaction:
+                # The store ended the transaction with an earlier error, so later statements were saved alone.
+                raise CommitUnconfirmed()
+            try:
+                self.core.commit()
+            except DBAPIError as error:
+                # A COMMIT that was refused leaves its transaction open. This one had begun to write. A full disk
+                # cut the write of the rows short, so no start can find them. Any other failure may have come later.
+                if (not self.connection.in_transaction
+                        and getattr(error.orig, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL):
+                    _supersede(self.connection, error)
+                raise
+            if committed is not None:
+                committed()
+            _finish_committed(cache)
         except BaseException as error:
             # A failure after COMMIT (including in finish) has no transaction to roll back.
             if not self.connection.in_transaction:
diff --git a/src/evermatter/collection_store/views.py b/src/evermatter/collection_store/views.py
index e8833a099f..6a082ba71d 100644
--- a/src/evermatter/collection_store/views.py
+++ b/src/evermatter/collection_store/views.py
@@ -220,6 +220,9 @@ class PublicationBatch:
         self.pending = False
         self.cut = False
         self.committed = False
+        #: Whether the COMMIT marks the caller's save (`mark_active_mutation_committed`), and whether as the save it
+        #: asked for. None marks nothing, as for a held row, a recovered view or a maintenance step.
+        self.marks = None
         self.contexts = {}
         self.history_contexts = {}
         self.precommits = {}
@@ -885,6 +888,10 @@ class PublicationBatch:
                         self._install(publication)
                     except (held_fs.HeldFsError, OSError):
                         self.pending = True
+        self.tell_pending()
+
+    def tell_pending(self):
+        """Name in each answer the view work that this commit leaves to a later pass."""
         if self.pending:
             for response in self.responses:
                 warnings = response.setdefault("warnings", [])
diff --git a/src/evermatter/collection_store/writer.py b/src/evermatter/collection_store/writer.py
index 95bc20963a..fa5b503528 100644
--- a/src/evermatter/collection_store/writer.py
+++ b/src/evermatter/collection_store/writer.py
@@ -10,6 +10,7 @@ from __future__ import annotations
 import datetime as dt
 import hashlib
 import json
+import logging
 import os
 import sqlite3
 import uuid
@@ -83,6 +84,8 @@ from . import (
 )
 from .reader import row_source
 
+log = logging.getLogger(__name__)
+
 BULK_UPSERT_MAX_ROWS = 500
 #: Keys per lookup statement of a batch; far under SQLite's variable limit.
 _LOOKUP_KEYS = 500
@@ -101,6 +104,24 @@ class _RecoveryOnly(Exception):
     """Unwind business work while allowing authorized foreign-input recovery to commit."""
 
 
+@contextmanager
+def _after_commit(batch, reconcile):
+    """Run a step after a mutation's COMMIT, whose error cannot take back the saved rows.
+
+    The save keeps its answer, which names the view work that waits for a later pass. The error of a reconcile
+    pass reaches its caller: the loop that runs it, which waits before the next pass, or an owner's command,
+    whose rows are saved all the same.
+    """
+    try:
+        yield
+    except (Exception, request_budget.ReadBudgetExhausted):
+        if reconcile or not batch.committed:
+            raise
+        log.warning("view work after a collection commit waits for a later pass", exc_info=True)
+        batch.pending = True
+        batch.tell_pending()
+
+
 def _json(value: Any) -> str:
     return json.dumps(
         value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
@@ -316,11 +337,17 @@ class CollectionWriter:
         batch = None
         recovery_only = False
         preparation = {}
+
+        def durable():
+            batch.committed = True
+            if batch.marks is not None:
+                writer_lease.mark_active_mutation_committed(requested=batch.marks)
+
         try:
             # Direct preparation lends its authorization only until this mutation ends, before advisory reads.
             authorization, recheck = self._record_authorization or (nullcontext(), None)
             self._record_authorization = None
-            with self.handle.transaction(before_commit=recheck), authorization, self._authorization():
+            with self.handle.transaction(before_commit=recheck, committed=durable), authorization, self._authorization():
                 if not reconcile and self.connection.execute(
                     "SELECT 1 FROM store_meta WHERE key=? AND value='1'", (schema.META_VIEW_DIVERGED,)
                 ).fetchone():
@@ -376,8 +403,8 @@ class CollectionWriter:
                     raise collections.CollectionError(
                         "RECORD_PREPARE_INCOMPLETE", "preparation must stop before the transaction commits"
                     )
-            batch.committed = True
-            batch.publish()
+            with _after_commit(batch, reconcile):
+                batch.publish()
             if recovery_only:
                 raise connection.CollectionStoreError(
                     "COLLECTION_STORE_DIVERGED", "foreign view input was preserved; business mutation was refused"
@@ -391,9 +418,14 @@ class CollectionWriter:
         finally:
             self._publication = None
             if batch is not None:
-                batch.close()
-                if batch.committed and batch.plans_moved:
-                    self._follow_plans()
+                with _after_commit(batch, reconcile):
+                    batch.close()
+                    if batch.committed and batch.plans_moved:
+                        self._follow_plans()
+
+    def _marks_save(self, *, requested=False):
+        """Have the COMMIT of this mutation mark the caller's save, before any step that can stop after it."""
+        self._publication.marks = requested
 
     def _follow_plans(self):
         """Have the request that made a Planning commit ask for the pass that brings recall's index to it.
@@ -2749,8 +2781,8 @@ class CollectionWriter:
             if first is not None:
                 # A second chained transaction in this commit, so the row shares the collection's fate (design D11).
                 appended = self._append(preparation, manifest.path, first.arguments, first.request_id, first=True)
-        # The first row is the call's own write, though its create runs as an earlier step of the call.
-        writer_lease.mark_active_mutation_committed(requested=appended is not None and appended.replay is None)
+            # The first row is the call's own write, though its create runs as an earlier step of the call.
+            self._marks_save(requested=appended is not None and appended.replay is None)
         records._refresh_manifest_due_state(self.root, manifest)
         if appended is not None:
             first.reply = self._append_reply(appended)
@@ -3481,7 +3513,7 @@ class CollectionWriter:
             self._insert_txn(txn, result)
             if _import is not None:
                 _import(self, result)
-        writer_lease.mark_active_mutation_committed()
+            self._marks_save()
         advisory = None
         recurring = records.RecurrenceCarrier(self.root, manifest)
         # Reuse placement within this synchronous batch; each carrier still reads live state.
@@ -3504,7 +3536,6 @@ class CollectionWriter:
         """Refresh derived state only after a new item write has committed."""
         if result["outcome"] != "committed":
             return result
-        writer_lease.mark_active_mutation_committed()
         advisory = records._due_state_carrier(
             self.root, manifest, path=path, key=key, values=values, previous=previous,
         )
@@ -3724,6 +3755,7 @@ class CollectionWriter:
                 for guard in source_guards:
                     self._recheck_guard(guard)
                 self._insert_txn(txn, result)
+                self._marks_save()
         return _Appended(result=result, manifest=manifest, key=key, values=values, candidate=candidate)
 
     def _append_reply(self, appended):
@@ -3909,6 +3941,7 @@ class CollectionWriter:
                 for guard in source_guards:
                     self._recheck_guard(guard)
                 self._insert_txn(txn, result)
+                self._marks_save()
         if isinstance(result, collections.CollectionError):
             raise result
         self._refresh_declared(manifest)
@@ -3972,7 +4005,7 @@ class CollectionWriter:
                 payload_hash=None, outcome="committed", audit_correlation=txn["transition_id"])
             self._precommit(manifest)
             self._insert_txn(txn, result)
-        writer_lease.mark_active_mutation_committed()
+            self._marks_save()
         advisory = records._due_state_carrier(
             self.root, manifest, path=row_source(manifest, before), key=key, values=None,
             previous=json.loads(before["values_json"]))
@@ -4025,6 +4058,7 @@ class CollectionWriter:
                 gap_fingerprint=gap, checkpoint_snapshot_hash=checkpoint, affected_paths=(manifest.path,))
             self._precommit(manifest)
             self._insert_txn(txn, receipt)
+            self._marks_save()
         return receipt
 
     def _revise_layout_manifest(self, before, after, text, *, why, managed):
@@ -4323,9 +4357,9 @@ class CollectionWriter:
             )
             self._precommit(proposed)
             self._insert_txn(txn, receipt)
-        if _joined:
-            return receipt
-        writer_lease.mark_active_mutation_committed()
+            if _joined:
+                return receipt
+            self._marks_save()
         records._refresh_manifest_due_state(self.root, proposed)
         return receipt
 
@@ -4415,7 +4449,7 @@ class CollectionWriter:
             before_commit()
             self._precommit(proposed)
             self._insert_txn(txn, receipt)
-        writer_lease.mark_active_mutation_committed()
+            self._marks_save()
         records._refresh_manifest_due_state(self.root, proposed)
         return receipt
 
@@ -4440,7 +4474,7 @@ class CollectionWriter:
                 "outcome": "discarded",
                 "audit_correlation": None,
             }
-        writer_lease.mark_active_mutation_committed()
+            self._marks_save()
         return receipt
 
     def _filename_plan(self, row, manifest):
@@ -4592,7 +4626,7 @@ class CollectionWriter:
             self._precommit(manifest)
             # Legacy history events name each item by its current view, so every page renders again.
             self._history_reselection(cid)
-        writer_lease.mark_active_mutation_committed()
+            self._marks_save()
         return self._filename_receipt(manifest, plan_id, source_snapshot, why, receipts, "committed")
 
     def _filename_commit(self, txn, row, manifest, key, before_item, after_item, paths):
diff --git a/src/evermatter/due_state.py b/src/evermatter/due_state.py
index 70aff6c445..a015344f5c 100644
--- a/src/evermatter/due_state.py
+++ b/src/evermatter/due_state.py
@@ -100,6 +100,7 @@ from . import (
     call_spans,
     collection_profiles,
     context_refs,
+    lifecycle_statuses,
     owner_relation_review,
     page_ids,
     published_admission,
@@ -2519,8 +2520,8 @@ class PageWrite:
     """One committed page write, as a projection delta reads it.
 
     `prior_markdown` is the page as it stood before an edit or delete, and
-    `related_pages` are other pages the same operation changed. Both only widen
-    which cited Sources are refreshed.
+    `related_pages` are other pages the same operation changed. Here both only widen
+    which cited Sources are refreshed; `apply_write_delta` also refreshes the related pages.
     """
 
     path: str
@@ -2619,12 +2620,16 @@ def apply_write_delta(
     Returns the updated projection, or None when there is nothing to delta against
     — a missing or unreadable projection is recovered by a read surface, never by
     turning this write into a vault-wide scan it would then have to pay for.
-    `prior_markdown` and `related_pages` are as `PageWrite` describes them.
+    `prior_markdown` and `related_pages` are as `PageWrite` describes them. The entries of the
+    related pages are recomputed too: a superseded page owes nothing more. They are the same save.
     """
+    page = str(rel_path).replace("\\", "/").lstrip("/")
+    related = tuple(related_pages)
     return apply_write_deltas(
         vault_root,
-        [PageWrite(str(rel_path), prior_markdown, tuple(related_pages))],
+        [PageWrite(page, prior_markdown, related), *(PageWrite(other) for other in related)],
         today=today,
+        governed=(page,),
     )
 
 
@@ -2837,6 +2842,16 @@ def _drop_deferred_source(vault_root: Path, key: str) -> None:
         )
 
 
+def _is_retired(basis: lifecycle_statuses.Basis, page: Any) -> bool:
+    """Whether a page was read and its status is known not to be live."""
+    if page is None:
+        return False
+    status = basis.classify(
+        page.frontmatter.get("status"), path=page.rel_path, frontmatter=page.frontmatter
+    )
+    return status.lifecycle_class not in (None, "live")
+
+
 @_queued
 @_owner_local
 def apply_write_deltas(
@@ -2844,6 +2859,7 @@ def apply_write_deltas(
     writes: Iterable[PageWrite],
     *,
     today: dt.date | None = None,
+    governed: Sequence[str] | None = None,
 ) -> dict[str, Any] | None:
     """Recompute the entries of a batch of written pages with one load and one save.
 
@@ -2852,6 +2868,11 @@ def apply_write_deltas(
     wikilink snapshot, one review-ref lookup and one save of the projection, so a
     bulk import pays for the projection once per batch rather than once per page.
 
+    ``governed`` names the page of each governed write, for a caller whose pages are not one
+    write each. Any other page is refreshed, but it is no write, and it leaves the artifact
+    roles alone: each delta there has a time limit, and one that misses it withdraws the roles
+    of every page until a reconcile. A role is served only while its page is unchanged.
+
     The page-local half always runs here and the returned projection carries it. The
     Source half, which resolves the pages' `sources:` claims, needs the wikilink
     resolver. This thread never walks the vault to build one: a walk costs seconds on a
@@ -2876,6 +2897,7 @@ def apply_write_deltas(
         )
         for write in writes
     ]
+    counted = len(writes if governed is None else governed)
     page_of: dict[str, Any] = {}
     for write in writes:
         _track_batch_path(vault_root, write.path)
@@ -2934,6 +2956,8 @@ def apply_write_deltas(
             if enabled:
                 trial_basis = note_types.Basis(vault_root, owner_local=True)
                 for rel, page in page_of.items():
+                    if governed is not None and rel not in governed:
+                        continue
                     try:
                         artifact_role_state.apply_delta(vault_root, rel, page, families=enabled)
                         if page is not None and trial_basis.selects(
@@ -2953,6 +2977,16 @@ def apply_write_deltas(
                 else:
                     pages_map.pop(rel, None)
             categories[category] = pages_map
+        observed = categories.get(_OBSERVATION_FAMILY)
+        if governed is not None and observed and _observations_at_write_time():
+            # The observation delta covers the written page alone. A page that the same save
+            # retired owes no Records row either, as in the whole-vault check.
+            basis = lifecycle_statuses.Basis(vault_root)
+            categories[_OBSERVATION_FAMILY] = {
+                rel: bucket
+                for rel, bucket in observed.items()
+                if rel in governed or not _is_retired(basis, page_of.get(rel))
+            }
         for category, settleable in DELTA_DEFECTS.items():
             pages_map = dict(categories.get(category) or {})
             for rel in page_of:
@@ -2978,7 +3012,7 @@ def apply_write_deltas(
             # "more automatic" claim is measured against, and it has to be
             # persisted because the emission governor above it is per-process
             # memory no projector can read.
-            "emission": _bump_ledger(vault_root, current, writes=len(writes)),
+            "emission": _bump_ledger(vault_root, current, writes=counted),
             # Carried, not rebuilt. A page write learns nothing about bindings
             # and must not drop the index the structured deltas depend on --
             # losing it here would silently send every later plan write back to
diff --git a/src/evermatter/vault.py b/src/evermatter/vault.py
index d80f43a7cd..4491cec944 100644
--- a/src/evermatter/vault.py
+++ b/src/evermatter/vault.py
@@ -7086,6 +7086,7 @@ def _batch_atomic_write_locked(
     _before_first_install: Callable[[], None] | None = None,
     _graph_epoch: bool = True,
     _before_commit_point: Callable[[], None] | None = None,
+    _committed_elsewhere: Callable[[], bool] | None = None,
     _payload_custody: _BatchPayloadCustody | None = None,
     _file_commit_witness: _BatchFileWitness | None = None,
 ) -> list[Path] | DeferredGraphCompletion:
@@ -7557,6 +7558,7 @@ def _batch_atomic_write_locked(
     canonical_started_monotonic = _fast_ack_monotonic()
     additive_guard = None
     file_commit_sealed = False
+    restoring = ExitStack()
     try:
         from . import vocabulary_auxiliaries, vocabulary_gate
         from .writer_lease import (
@@ -7741,7 +7743,13 @@ def _batch_atomic_write_locked(
             # route, where nothing fans out yet live writes spent 0.3-1.8 s there.
             with call_spans.span("commit_tail.mutation_committed"):
                 mark_active_mutation_committed()
-    except Exception as commit_error:
+    except (Exception, request_budget.ReadBudgetExhausted) as commit_error:
+        # A deadline that stopped the batch must not stop the return of its files as well.
+        restoring.enter_context(request_budget.checking(None))
+        if _committed_elsewhere is not None and _committed_elsewhere():
+            # The store's rows name these files, and its owner marked the commit: the files stay.
+            _cleanup_batch_workspaces(workspace_by_parent.values())
+            raise
         if file_commit_sealed or (additive_guard is not None and additive_guard.committed):
             # A seal or a spent authority proves the canonical bytes already committed.
             # A later diagnostic failure must recover that outcome, never
@@ -7872,6 +7880,7 @@ def _batch_atomic_write_locked(
         with call_spans.span("commit_tail.workspace_cleanup"):
             cleanup_retained = _cleanup_batch_workspaces(workspace_by_parent.values())
     finally:
+        restoring.close()
         if additive_guard is not None:
             additive_guard.abort()
         if _payload_custody is not None and _payload_custody.finished is not None:
diff --git a/src/evermatter/vault_store/batch.py b/src/evermatter/vault_store/batch.py
index ef97399f4d..2345192d6a 100644
--- a/src/evermatter/vault_store/batch.py
+++ b/src/evermatter/vault_store/batch.py
@@ -6,8 +6,8 @@ batch commit with their lexical, graph and identity rows in one store transactio
 (``write.commit``). A file that the store holds as a binary, or does not hold at all (a Markdown
 file outside the managed root folder, a machine-local file), is published to disk through the
 file-mode machinery, and the store commit runs inside that batch's rollback window as its last
-step: it records the binary or derives the rows of the file, and a failure of any part restores the
-published files. Only what lives outside the store runs after the commit: the free-text census
+step: it records the binary or derives the rows of the file, and a failure up to that commit restores
+the published files. Only what lives outside the store runs after the commit: the free-text census
 note, the semantic drain's wake and the heat projection.
 """
 
@@ -477,6 +477,7 @@ def _commit(
     anchor_landings: tuple[AnchorLanding, ...] = (),
 ) -> _Plan:
     from ..writer_lease import (
+        CommitUnconfirmed,
         log_active_mutation_phase,
         mark_active_mutation_committed,
         validate_active_write_fence,
@@ -518,6 +519,14 @@ def _commit(
     if file_commit_witness is None and before_publication is not None:
         # The owner's own durable write; the commit does not undo it.
         before_publication()
+    in_store = False
+
+    def committed() -> None:
+        # Marked at the COMMIT itself: a later error can neither undo the files nor free the claim.
+        nonlocal in_store
+        in_store = True
+        if commit_point:
+            mark_active_mutation_committed()
 
     def commit_to_store() -> None:
         from .. import vocabulary_auxiliaries as auxiliaries
@@ -552,8 +561,12 @@ def _commit(
             anchor_landings=anchor_landings,
             registry_audit=audit,
         )
+        nonlocal in_store
         try:
-            store_write.commit(writer, change)
+            store_write.commit(writer, change, committed=committed)
+        except CommitUnconfirmed:
+            in_store = True  # The rows may be there, so the files stay with them.
+            raise
         except StoreConflict as conflict:
             if conflict.path not in change.expect or conflict.path in plan.lifecycle.expect:
                 raise
@@ -577,6 +590,7 @@ def _commit(
                 # A store commit derives its graph rows itself; the epoch is file-mode graph sync.
                 _graph_epoch=False,
                 _before_commit_point=commit_to_store,
+                _committed_elsewhere=lambda: in_store,
                 _before_first_install=before_publication if file_commit_witness is not None else None,
                 _file_commit_witness=file_commit_witness,
             )
@@ -592,13 +606,12 @@ def _commit(
                 before_publication()
                 commit_to_store()
             except Exception:
-                file_commit_witness.retire_rolled_back()
+                if not in_store:
+                    file_commit_witness.retire_rolled_back()
                 raise
             file_commit_witness.seal()
     log_active_mutation_phase("canonical_files_committed", affected_count=len(writes))
     call_spans.mark("canonical_files_committed")
-    if commit_point:
-        mark_active_mutation_committed()
     return plan
 
 
diff --git a/src/evermatter/vault_store/rederive.py b/src/evermatter/vault_store/rederive.py
index 118f04e868..034baa5d4a 100644
--- a/src/evermatter/vault_store/rederive.py
+++ b/src/evermatter/vault_store/rederive.py
@@ -265,6 +265,8 @@ def changes_rows(
         try:
             return not proof.apply(tx, puts.get(proof.path))
         except sqlite3.Error:
+            if not tx.in_transaction:
+                raise  # SQLite ended the commit's transaction with this error, so no later statement belongs to it
             return True
     languages = configured_overlays(root, (semantic_language_registry.CATEGORY_SPEC,))
     if languages is None:
@@ -316,6 +318,8 @@ def _registers_labels_only(tx: Connection, root: Path, rel: str, put: bytes) ->
             added = added or len(new) > len(old)
         return added
     except Exception:  # noqa: BLE001 - an overlay that cannot be compared keeps the pass: it costs time, never correctness
+        if not tx.in_transaction:
+            raise  # SQLite ended the commit's transaction with this error, so no later statement belongs to it
         return False
 
 
diff --git a/src/evermatter/vault_store/write.py b/src/evermatter/vault_store/write.py
index cf487c48ed..8a4c493a21 100644
--- a/src/evermatter/vault_store/write.py
+++ b/src/evermatter/vault_store/write.py
@@ -23,7 +23,7 @@ from enum import StrEnum
 from sqlite3 import Connection
 from typing import TYPE_CHECKING, Any
 
-from .. import epistemic_graph, lexstore, vault
+from .. import epistemic_graph, lexstore, request_budget, vault
 from ..cli_ops import OpError
 from ..collection_store import connection
 from ..kbdir import Managed
@@ -1039,7 +1039,7 @@ def derived_room(
 
 def commit(
     writer: CollectionWriter, change: StoreChange, *, before_move_commit: Callable[[], None] | None = None,
-    layout_transfer: LayoutTransfer | None = None,
+    layout_transfer: LayoutTransfer | None = None, committed: Callable[[], None] | None = None,
 ) -> CommitResult:
     """Apply ``change`` in one transaction on the store thread's writer, and return its revision.
 
@@ -1053,6 +1053,9 @@ def commit(
     The commit derives no row: each page path and each refreshed file gets a derivation intent, and
     the store thread derives the rows from it after this transaction (``derivation``). The writing
     request derives its own intents once it has released the vault mutation boundary.
+
+    ``committed`` runs directly after the COMMIT. Any later step here serves derived rows and room, so
+    the change stands whatever that step does.
     """
     _require_owned(change, layout_transfer)
     if derivation.in_scope():
@@ -1080,8 +1083,17 @@ def commit(
         if len(primary) == 1:
             proof = relation_additions.prepare(writer.connection, writer.root, primary[0].rel, primary[0].body)
     collections = layout_transfer.collections if layout_transfer is not None else None
+
+    def durable() -> None:
+        if committed is not None:
+            committed()
+        if layout_transfer is None:
+            # The intents are durable with the rows: a later step that stops must not leave them waiting for a start.
+            derivation.owe(writer.root)
+
     transaction = writer.handle.transaction(
         before_commit=before_move_commit, collection_free=not overlay and collections is None,
+        committed=durable,
     )
     with ExitStack() as allocations, transaction as tx:
         row = tx.execute("SELECT mode, revision FROM store_mode WHERE id = 1").fetchone()
@@ -1251,7 +1263,12 @@ def commit(
     # Relayout settles its queued pages after it establishes the destination layout and policy on disk.
     if layout_transfer is None:
         # A refreshed file is a page of the corpus too (the importer's non-owned Markdown).
-        derivation.committed(writer, before, after, (*change.paths, *change.refresh, *relationship_paths))
+        try:
+            derivation.committed(writer, before, after, (*change.paths, *change.refresh, *relationship_paths))
+        except (Exception, request_budget.ReadBudgetExhausted):
+            # The change and its intents are durable, so the save keeps its result and the rows follow later.
+            log.warning("a commit's derived rows wait for the next drain", exc_info=True)
+            derivation.owe(writer.root)
     return CommitResult(revision, tuple(audit.written), tuple(audit.deleted))
 
 
diff --git a/src/evermatter/writer_lease.py b/src/evermatter/writer_lease.py
index 8e5523fc19..b3c2852f02 100644
--- a/src/evermatter/writer_lease.py
+++ b/src/evermatter/writer_lease.py
@@ -1858,7 +1858,7 @@ def active_mutation_recovery_identity() -> tuple[str, str, bool] | None:
 class _PostCommitOutcomeUncertain(OpError):
     """Sanitized terminal state for an unexpected exception after canonical commit."""
 
-    committed = True
+    committed: bool | None = True
     #: Derived components this acknowledgement could not prove, when it is the
     #: acknowledgement that failed. `None` means nothing is known about them --
     #: a terminal-persistence failure, or a failure before any batch was read --
@@ -1877,6 +1877,22 @@ class _PostCommitOutcomeUncertain(OpError):
         )
 
 
+class CommitUnconfirmed(_PostCommitOutcomeUncertain):
+    """A COMMIT that stopped where nobody can tell whether its rows are there.
+
+    The save keeps its claim and its files, as a committed one does, and its answer claims neither outcome.
+    """
+
+    committed = None
+
+    def __init__(self) -> None:
+        OpError.__init__(
+            self, "MUTATION_OUTCOME_UNKNOWN",
+            "the store stopped during this mutation's commit, so whether it was saved is not known", None,
+            details={"status": "uncertain", "committed": None},
+        )
+
+
 class _CommittedResultLost(_PostCommitOutcomeUncertain):
     """A retry's answer for a claim that recorded its commit after its result was lost (`committed_uncertain`).
 
PATCH_END
without_the_change() { git apply -R "$T/change.patch" || exit 9; }
with_the_change() { git apply "$T/change.patch" || exit 9; git status --short | head; }
again() {  # again NAME: the failed tests of the step NAME alone, one after another, then the same without this change
    [ -s "$T/failed-$1" ] || return 0
    local kept=$worst
    sort -u "$T/failed-$1" | head -40 > "$T/again-$1"
    mapfile -t names < "$T/again-$1"
    run "$1-alone" 900 --timeout 300 "${names[@]}"
    without_the_change
    run "$1-without-the-change" 900 --timeout 300 "${names[@]}"
    with_the_change
    worst=$kept
}
new=tests/test_committed_save_keeps_its_answer.py
tests() {
    local name=$1 seconds=$2; shift 2
    run "$name" "$seconds" -n 4 "$@"
}
tests new 900 "$new"
kept=$worst
echo "=== the new tests without the change"
without_the_change
tests before 900 "$new"
replaced="leaves_the_due_list or owes_its_collection_no_record"
tests duebefore 300 tests/test_ownership_review.py tests/test_vault_store_served.py -k "$replaced"
with_the_change
worst=$kept
tests replaced 300 tests/test_ownership_review.py tests/test_vault_store_served.py -k "$replaced"
tests due 2400 tests/test_ownership_review.py tests/test_due_*.py tests/test_attention*.py tests/test_artifact_role_*.py \
    tests/test_collection_claims.py tests/test_source_backlog_projection.py tests/test_unreflected_outcomes.py
again due
tests guards 1200 $(grep '^tests/' tests/pr_guard_modules.txt)
version=$(sed -n 's/^ *RUFF_VERSION: *"\{0,1\}\([0-9.]*\)"\{0,1\}.*/\1/p' .github/workflows/ci.yml | head -1)
touched="src/evermatter/collection_store/connection.py src/evermatter/collection_store/views.py src/evermatter/collection_store/writer.py
    src/evermatter/vault.py src/evermatter/vault_store/batch.py src/evermatter/vault_store/rederive.py src/evermatter/vault_store/write.py
    src/evermatter/writer_lease.py $new tests/test_resumable_source_commit_witness.py tests/test_vault_store_governed_writers.py
    src/evermatter/due_state.py tests/test_ownership_review.py tests/test_vault_store_served.py"
step ruff 120 uvx --from "ruff${version:+==$version}" ruff check $touched
step gate 600 python scripts/validate-public-artifacts.py --repository
tests records 6000 \
    tests/test_collection_store_*.py tests/test_records_bulk_upsert.py tests/test_derived_batch_receipts.py \
    tests/test_structured_file_migration.py tests/test_writer_lease.py tests/test_mutation_journal.py tests/test_command_surface_retry.py
again records
exit "$worst"
