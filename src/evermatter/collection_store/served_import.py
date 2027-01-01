"""The service's import of file collections into a store-mode vault's collection store.

A store-mode vault can still hold file collections: an older collection that a first summary create
left in files, or a later arrival from a copy, a sync or a restore. The offline migration cannot take
them, because its staged store holds no pages. This module imports them on the serving store thread,
as the maintenance job ``collections-store`` with a reviewed plan, one collection per hold:

1. The job thread captures the collection and proves its import in a private staging store.
2. Hold A assembles that proved material onto the live writer, compares its digest, rechecks the
   captured sources, presentation and audit, verifies the chain from the base head, and commits the
   import with a ``served`` migration intent. Admission is withdrawn at that commit, so writes refuse as
   busy and reads go on until the finish.
3. Hold B finishes the intent through admission's own resume, which publishes the replica and installs
   the marker. A pending finish stays durable, and the store thread's tick rolls it forward.

What the finish could not import stays on disk, and a gap record in ``store_meta`` keeps that fact.
The code never deletes a gap record; an owner's acknowledgement adds a key beside it.
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import json
import logging
import os
import tempfile
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path

from .. import maintenance_jobs, records, state_migration, state_paths, vault
from . import (
    admission,
    authority,
    capability,
    chain,
    connection,
    legacy,
    legacy_import,
    migration,
    preflight,
    reference_index,
    takeover,
)
from .connection import CollectionStoreError
from .import_operation import OPERATION

logger = logging.getLogger(__name__)

MODE = "collections-store"
#: store_meta key prefixes; a full key adds ``:<collection_id>:<n>``.
GAP = "collection-import-gap"
GAP_ACK = "collection-import-gap-ack"
#: The vault state file that names a finish that did not complete, and why.
_FINISH_STATE = "collection-import-finish.json"
#: Captures a collection may take when the vault changes under its proof; then it is blocked.
CAPTURE_ATTEMPTS = 3
_ACTOR = "collections-store-import"
#: The one gap kind this module records: hold A rechecks audit and presentation on the store thread,
#: and writes refuse until the finish, so only held files written on disk can miss the import.
HELD = "held"
PENDING_IMPORT = "COLLECTION_IMPORT_PENDING"
#: The row status of a collection that a run left untried, because an earlier collection's finish went pending.
NOT_TRIED = "not_tried"
#: Why a caller waits while a served import finishes, and that the wait ends on its own: an agent's first sentence.
FINISHING_LEAD = "a collection import is finishing in the service, which ends this wait on its own"
#: What a caller hears while a served import finishes: that the service ends the wait, and where a stuck one says why.
FINISHING = (f"{FINISHING_LEAD}; retry shortly. "
             f"If it stays pending, `inspect_memory` operation `{OPERATION}` names why, and `manage_memory` with the "
             "same operation and the preview's plan_id finishes it once that cause is fixed")
IMPORT_UNAVAILABLE = "COLLECTION_IMPORT_UNAVAILABLE"


def finishing_wait():
    """``FINISHING`` for the app that called: an app without the two general doors hears only that the wait ends."""
    from .. import capabilities

    return FINISHING if capabilities.has_doors() else f"{FINISHING_LEAD}; retry shortly"


def _now():
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def is_served(intent):
    """Whether ``intent`` is a migration that this module committed, which the service finishes itself."""
    return intent is not None and intent["kind"] == authority.MIGRATE and isinstance(intent.get("served"), dict)


def finishing(intent, collection_id):
    """Whether ``intent``, the store's pending intent, is a served import that is finishing ``collection_id``."""
    return is_served(intent) and collection_id in authority.intent_collection_ids(intent)


def finishing_refusal():
    """A request for a collection whose served import is finishing: it exists, so never NOT_FOUND, and it is retryable."""
    from ..cli_ops import OpError

    return OpError(PENDING_IMPORT, finishing_wait(), "Retry shortly.")


def pending_intent(root):
    """The store's pending intent, read through the head reader, or None."""
    path = connection.store_path(Path(root))
    if not path.exists():
        return None
    with closing(connection.open_head_reader(path)) as reader:
        return authority.pending_create(reader)


def _meta_range(root, prefix):
    path = connection.store_path(Path(root))
    if not path.exists():
        return []
    with closing(connection.open_head_reader(path)) as reader:
        # ':' sorts just before ';', so this range holds exactly the keys under ``prefix:``.
        return reader.execute(
            "SELECT key,value FROM store_meta WHERE key >= ? AND key < ? ORDER BY key",
            (prefix + ":", prefix + ";"),
        ).fetchall()


def _split(key):
    """``(collection_id, n)`` of a gap or acknowledgement key."""
    head, _, number = key.rpartition(":")
    return head.split(":", 1)[1], int(number)


def gaps(root):
    """Every gap record with its acknowledgement, if any, oldest first per collection."""
    acknowledged = {_split(key): json.loads(value) for key, value in _meta_range(root, GAP_ACK)}
    found = []
    for key, value in _meta_range(root, GAP):
        cid, number = _split(key)
        record = json.loads(value)
        found.append({**record, "key": key, "collection_id": cid, "n": number,
                      "acknowledged": acknowledged.get((cid, number))})
    return sorted(found, key=lambda gap: (gap["collection_id"], gap["n"]))


def unacknowledged(root, collection_id=None):
    return [gap for gap in gaps(root) if gap["acknowledged"] is None
            and (collection_id is None or gap["collection_id"] == collection_id)]


def message(record, *, named=True):
    """The sentence a person reads for one gap record.

    A connector surface (``named=False``) names no path in the sentence: its egress decides each path in the
    record's ``paths`` list, and a sentence would carry the paths past that decision.
    """
    if named:
        return "these held files were not imported; they stay on disk at " + ", ".join(record["paths"])
    return (f"these held files were not imported; they stay on disk ({len(record['paths'])} file(s), named on the "
            "host by `evermatter store-mode status`)")


def _finish_state(root):
    return state_paths.ensure_vault_state_dir(Path(root)) / _FINISH_STATE


def stuck(root):
    """The pending served import and why its finish has not completed, or None."""
    intent = pending_intent(root)
    if not is_served(intent):
        return None
    found = {"request_id": intent["request_id"],
             "collections": [entry["manifest_path"] for entry in intent["collections"]],
             "code": PENDING_IMPORT, "reason": "the service is finishing this import"}
    try:
        recorded = json.loads(_finish_state(root).read_text("utf-8"))
    except (OSError, ValueError):
        recorded = None
    if isinstance(recorded, dict) and recorded.get("request_id") == intent["request_id"]:
        found.update(recorded)  # this intent's stuck record: why it waits, and since when
    return found


def status(root, *, named=True):
    """What every status surface shows: the pending served import and the unacknowledged gaps.

    ``named=False`` is a connector surface's form, whose gap sentences leave the paths to the ``paths`` list.
    """
    # Each gap's public fields: its store key, kind, request_id and acknowledgement stay inside the store.
    return {"pending": stuck(root),
            "gaps": [{**{name: gap[name] for name in ("collection_id", "n", "paths", "at")},
                      "message": message(gap, named=named)} for gap in unacknowledged(root)]}


def _record_stuck(root, intent, code, reason):
    from .conversion import _durable

    _durable(_finish_state(root), _json({"request_id": intent["request_id"], "code": code,
                                         "reason": reason, "at": _now()}).encode())


def _clear_stuck(root):
    try:
        _finish_state(root).unlink()
    except FileNotFoundError:
        pass


# ----------------------------------------------------------------------------- held census

def _held_census(root, directory):
    """``{name: [sha256, st_dev, st_ino]}`` of the regular files in a collection's held folder."""
    found = {}
    try:
        entries = list(os.scandir(Path(root) / directory))
    except FileNotFoundError:
        return found
    for entry in entries:
        if not entry.is_file(follow_symlinks=False):
            continue
        if vault._is_registered_internal_state_artifact(f"{directory}/{entry.name}"):
            continue
        with open(entry.path, "rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        stat = entry.stat(follow_symlinks=False)
        found[entry.name] = [digest, stat.st_dev, stat.st_ino]
    return found


def _compare(root, census):
    """The held paths that changed since hold A, and those whose inode alone changed."""
    changed, moved = [], []
    for cid, recorded in census.items():
        directory = recorded["directory"]
        for name, (digest, device, inode) in sorted(_held_census(root, directory).items()):
            before = recorded["files"].get(name)
            if before is None or before[0] != digest:
                changed.append((cid, f"{directory}/{name}"))
            elif (before[1], before[2]) != (device, inode):
                moved.append(f"{directory}/{name}")
    return changed, moved


def _record_gaps(conn, root, intent):
    """Record the held files the import missed, once per path; return the inode-only paths."""
    changed, moved = _compare(root, intent["served"]["held"])
    by_collection = {}
    for cid, path in changed:
        by_collection.setdefault(cid, []).append(path)
    for cid, paths in by_collection.items():
        prefix = f"{GAP}:{cid}:"
        rows = conn.execute("SELECT key,value FROM store_meta WHERE key >= ? AND key < ?",
                            (prefix, f"{GAP}:{cid};")).fetchall()
        known = {path for _, value in rows for path in json.loads(value)["paths"]
                 if json.loads(value).get("request_id") == intent["request_id"]}
        fresh = [path for path in paths if path not in known]
        if not fresh:
            continue
        number = max((_split(key)[1] for key, _ in rows), default=0) + 1
        conn.execute("INSERT INTO store_meta(key,value) VALUES (?,?)", (
            f"{prefix}{number}",
            _json({"kind": HELD, "paths": fresh, "request_id": intent["request_id"], "at": _now()})))
    return moved


# ----------------------------------------------------------------------------- finish

def _settled(server):
    runtime = server.runtime
    if runtime is not None:
        runtime._served_finish = None
    server.pending_create = None
    _clear_stuck(server.root)


def finish(server, *, lend=None):
    """Finish the pending served import on the store thread; its outcome, which names a pending reason.

    Hold B runs it inside a request, with that request's checkout ``lend``; the store thread's tick
    runs it between requests. A pending outcome stays durable and readable on every status surface.
    """
    from ..governance import principal

    root = server.root
    session, manager = server.session, server.manager
    intent = pending_intent(root)
    if not is_served(intent):
        if intent is None:
            _settled(server)
        return {"status": "none", "moved": []}
    moved, late = [], []

    def record_late(conn, admitted):
        # A held file written after the gaps below commit, before the marker routes the collection, is seen here.
        if admitted["request_id"] == intent["request_id"]:
            late.extend(_record_gaps(conn, root, intent))

    try:
        with principal.library_scope():
            with manager.consistency_guard(root, operation=OPERATION, holder_kind="maintenance-job"):
                # Closes the runtime's idle writer, so the gap records commit on a writer of their own.
                _taken_runtime(session)
                with manager.writer_authority_guard(vault_root=root):
                    token = manager._fencing_token
                    state_migration._require_collection_store_recovery(session, token)
                    with session.writer(token) as writer, writer.handle.transaction() as conn:
                        if authority.pending_create(conn) == intent:
                            moved = _record_gaps(conn, root, intent)
            result = admission.resume_local(session, manager, fence_client=session.fence_client,
                                            on_admit=record_late)
    except Exception as error:  # noqa: BLE001 - the intent stays durable, and its stuck record names the failure
        if lend is not None and isinstance(error, maintenance_jobs.HoldNotStarted):
            raise  # hold B wrote nothing, so its ``in_hold`` asks for it again
        logger.warning("a served collection import could not finish", exc_info=True)
        code = getattr(error, "code", None) or type(error).__name__
        result = {"status": "pending", "reason": code, "detail": str(error)}
    if result["status"] == "marker_admitted":
        _settled(server)
        return {"status": "admitted", "request_id": intent["request_id"], "moved": list(dict.fromkeys(moved + late))}
    if lend is not None:
        # The store stays the import's until the finish completes, so this request ends without a checkout.
        lend.resume = False
    reason = result.get("reason") or result["status"]
    _record_stuck(root, intent, reason, result.get("detail") or reason)
    return {"status": "pending", "request_id": intent["request_id"], "code": reason,
            "reason": result.get("detail") or reason, "moved": moved}


def _finish_in_hold(root, server):
    """Hold B: the finish as one store request."""
    def body(_boundary):
        with server.lent() as lend:
            return finish(server, lend=lend)
    return maintenance_jobs.in_hold(root, OPERATION, body)


# ----------------------------------------------------------------------------- hold A

def _taken_runtime(session):
    """The session's runtime with its idle writer closed, so that a hold's own writer can open.

    A read beside the hold borrows that writer. New borrows wait while the current ones end, within the bound
    of a takeover's settlement (`takeover.SETTLE_DRAIN_SECONDS`), so reads that never pause cannot keep it open. A borrow that
    outlasts the bound leaves the hold unwritten and another request's turn.
    """
    runtime = session.runtime(retire=False)
    if not runtime.retire_idle_handle(drain_seconds=takeover.SETTLE_DRAIN_SECONDS,
                                      drain_cause=connection.IMPORT_DRAIN):
        raise maintenance_jobs.HoldNotStarted("a read still borrows the collection store's writer")
    return runtime


def _recheck_live(root, captured, conn, check):
    """The captured sources and presentation against the store and files as the store thread sees them."""
    legacy_import._recheck_sources(captured, check=check)
    with legacy_import.presentation_context(root, conn=conn, manifests=[captured.manifest]) as operation:
        resolutions, _ = legacy_import._capture_presentation(
            root, captured.manifest, captured.snapshot, check=check, operation=operation)
    if resolutions != captured.presentation_resolutions:
        raise CollectionStoreError(legacy.SOURCE_CHANGED, "captured relationship resolution changed")


def _hold_a(root, server, captured, audit, material, digest, request_id, _boundary):
    from . import ownership

    manifest = captured.manifest
    session, manager = server.session, server.manager
    check = audit._check
    with server.lent() as lend:
        session.verify_custody()
        admission._ProducerSession.bind(session, manager)
        admission._bind_fence_client(session, session.fence_client)
        with manager.consistency_guard(root, operation=OPERATION, holder_kind="maintenance-job"):
            runtime = _taken_runtime(session)
            with manager.writer_authority_guard(vault_root=root):
                token = manager._fencing_token
                state_migration._require_collection_store_recovery(session, token)
                with session.writer(token) as writer, manager._report_lock:
                    try:
                        with writer.handle.transaction() as conn:
                            if authority.pending_create(conn) is not None:
                                raise CollectionStoreError(
                                    PENDING_IMPORT, "another collection intent is pending; finish it first")
                            if conn.execute(
                                    "SELECT 1 FROM collections WHERE collection_id=? OR manifest_path=? "
                                    "OR source_path=?", (manifest.collection_id, manifest.path,
                                                         manifest.storage.source)).fetchone():
                                raise CollectionStoreError(
                                    "COLLECTION_LEGACY_IMPORT_EXISTS", "the store already holds this collection")
                            # The commit writes this collection's rows, and reference state for every collection
                            # that has none (`reference_index.seed_missing`). It names each to the release cache,
                            # which drops the kept view decisions that those writes can move.
                            for cid in {manifest.collection_id, *(row[0] for row in reference_index.unseeded(conn))}:
                                writer.handle.release_cache.touch(cid)
                            raw = authority.read_marker(root)
                            if raw is None:
                                raise CollectionStoreError(
                                    "COLLECTION_STORE_MARKER_CONFLICT", "this store-mode vault has no marker")
                            old = authority.parse_marker(root, raw)
                            proof = ownership.current(root, conn=conn)
                            if proof.marker is not None:
                                old = {**proof.marker, "authority_epoch": old["authority_epoch"]}
                            base = chain.recorded_head(conn)
                            result = legacy_import.assemble(conn, material, check)
                            if result.material_digest != digest:
                                raise CollectionStoreError(
                                    legacy.SOURCE_CHANGED, "the assembled material differs from its proof")
                            # The held folder as the finish compares it, noted before the recheck: a file written
                            # after the note fails the recheck, or the finish finds it and records it as a gap.
                            directory = records._held_directory(manifest)
                            held_files = _held_census(root, directory)
                            _recheck_live(root, captured, conn, check)
                            with closing(audit.iter_reachable(captured.audit_proof)) as iterator:
                                next(iterator, None)
                            head = chain.verify_store_chain_range(conn, *base, check=check)
                            sid = conn.execute("SELECT value FROM store_meta WHERE key='store_id'").fetchone()[0]
                            recorded = {manifest.collection_id: {
                                "manifest_path": manifest.path, "source_path": manifest.storage.source,
                                "layout": manifest.storage.strategy, "semantic_profile": manifest.semantic_profile,
                                "txn_id": result.checkpoint_txn_id, "basis": captured.collection_basis}}
                            intent = migration._intent(
                                root, old, raw, sid, recorded, fence=None, request_id=request_id,
                                base_head={"commit_seq": base[0], "head_hash": base[1]})
                            intent["served"] = {"held": {manifest.collection_id: {
                                "directory": directory, "files": held_files}}}
                            authority.parse_pending_create(_json(intent))
                            conn.execute("INSERT INTO store_meta(key,value) VALUES (?,?)",
                                         (authority.PENDING_CREATE, _json(intent)))
                    finally:
                        pending = authority.pending_create(writer.connection)
                        if pending is not None and pending["request_id"] == request_id:
                            # From this import's intent's commit, admission belongs to its finish (`finish`).
                            runtime.withdraw_admission()
                            runtime._served_finish = request_id
                            server.pending_create = [{"collection_id": manifest.collection_id,
                                                      "manifest_path": manifest.path}]
                            lend.resume = False
    return {"rows": result.item_count, "legacy_events": result.legacy_event_count,
            "head": {"commit_seq": head[0], "head_hash": head[1]}}


# ----------------------------------------------------------------------------- staging proof

def _staged(scratch, captured, audit):
    """Import ``captured`` into an empty private store; the proved material and its digest."""
    with connection.staging_store(Path(scratch) / f"staging-{uuid.uuid4().hex}.sqlite") as staging:
        staging.execute("BEGIN IMMEDIATE")
        try:
            with legacy_import.checked_sql(staging, audit._check):
                result = legacy_import.import_legacy_collection(
                    staging, captured, audit=audit, context=preflight.import_context(_ACTOR))
                material = legacy_import.require_retained(staging, captured, result, check=audit._check)
        finally:
            if staging.in_transaction:
                staging.execute("ROLLBACK")
    return material, result.material_digest


def _import_one(root, server, manifest):
    """Prove, commit and finish one collection; its report row."""
    state = state_paths.ensure_vault_state_dir(Path(root))
    with tempfile.TemporaryDirectory(prefix="collections-import-", dir=state) as scratch, \
            preflight.scanned(root, scratch, [manifest]) as (audit, blocked):
        if audit is None:
            return blocked[0], []
        for attempt in range(1, CAPTURE_ATTEMPTS + 1):
            try:
                with legacy_import.presentation_context(root, manifests=[manifest]) as presentation:
                    captured = preflight.capture_collection(
                        root, manifest.path, audit=audit, presentation_operation=presentation)
                    material, digest = _staged(scratch, captured, audit)
                committed = maintenance_jobs.in_hold(root, OPERATION, functools.partial(
                    _hold_a, root, server, captured, audit, material, digest, "migrate:" + uuid.uuid4().hex))
                break
            except preflight._REFUSALS as error:
                if getattr(error, "code", None) != legacy.SOURCE_CHANGED or attempt == CAPTURE_ATTEMPTS:
                    return preflight._row(manifest.path, manifest, status="blocked",
                                          blocker=preflight._blocker(error)), []
                audit.refresh(root)
    try:
        finished = _finish_in_hold(root, server)
    except Exception as error:  # noqa: BLE001 - hold A committed, so the intent is durable and the store thread finishes it
        # Hold B was refused before its finish ran, by a fenced writer lease, say: the import is pending, not failed.
        intent = pending_intent(root)
        if not is_served(intent):
            raise
        logger.warning("a served collection import's finish could not start", exc_info=True)
        code = getattr(error, "code", None) or type(error).__name__
        _record_stuck(root, intent, code, str(error))
        finished = {"status": "pending", "request_id": intent["request_id"], "code": code, "reason": str(error),
                    "moved": []}
    row = preflight._row(manifest.path, manifest, status=finished["status"], rows=committed["rows"],
                         legacy_events=committed["legacy_events"], request_id=finished["request_id"])
    if finished["status"] == "pending":
        row["blocker"] = {"code": finished["code"], "reason": finished["reason"]}
    return row, finished["moved"]


# ----------------------------------------------------------------------------- plan, preview, apply

def _require_served(root):
    from ..vault_store import mode
    from . import runtime

    admission.require_owner(root, OPERATION)
    capability.require_collections_migrate()
    if not mode.store_mode_active(root):
        raise CollectionStoreError(
            IMPORT_UNAVAILABLE, f"{OPERATION} imports into a store-mode vault; this vault keeps its collections "
            "in files, so run `evermatter collections migrate --apply` on the host instead")
    server = runtime._server(Path(root).resolve())
    if server is None or server.session is None:
        raise CollectionStoreError(
            IMPORT_UNAVAILABLE, f"{OPERATION} runs in the service that serves this vault; start it, then retry")
    return server


def _plan(root):
    """The pending file collections, the pending served intent, and the plan_id that names both."""
    _, manifests, _ = preflight.candidates(Path(root).resolve())
    intent = pending_intent(root)
    entries = [(manifest.path, manifest.collection_id) for manifest in manifests]
    if is_served(intent):
        entries.append(("pending", intent["request_id"]))
    return manifests, intent, maintenance_jobs.plan_identity(MODE, {}, entries)


def _acknowledge_plan(root, collection_id):
    keys = [(gap["key"],) for gap in unacknowledged(root, collection_id)]
    flags = {"acknowledge_skipped": True, "collection": collection_id}
    return keys, maintenance_jobs.plan_identity(MODE, flags, keys)


def preview(root, found):
    """Add the served import's plan, pending finish and gap records to the preflight ``found``."""
    from ..vault_store import mode

    if not mode.store_mode_active(root):
        return found
    manifests, intent, plan_id = _plan(root)
    current = status(root, named=False)
    found = {**found, "plan_id": plan_id if manifests or is_served(intent) else None,
             "pending_import": current["pending"], "import_gaps": current["gaps"]}
    hints = []
    if found["plan_id"] is not None:
        hints.append({"tool": "maintain_memory", "args": {"mode": MODE, "dry_run": False, "plan_id": plan_id,
                                                          "why": "<reason>"}})
    for cid in dict.fromkeys(gap["collection_id"] for gap in current["gaps"]):
        hints.append({"tool": "maintain_memory", "args": {
            "mode": MODE, "dry_run": False, "acknowledge_skipped": True, "collection": cid,
            "plan_id": _acknowledge_plan(root, cid)[1], "why": "<reason>"}})
    if hints:
        found["next"] = hints
    return found


def apply(root, *, plan_id, why):
    """Run the previewed plan: finish a pending served import, then import each collection in turn."""
    server = _require_served(root)
    manifests, intent, fresh = _plan(root)
    maintenance_jobs.require_current_plan(MODE, plan_id, fresh, "the vault's pending file collections")
    rows, moved = [], []
    owner = maintenance_jobs.current_run_id() or uuid.uuid4().hex
    server.served_import_owner = owner
    server.served_import_job = maintenance_jobs.current_run_id()
    try:
        if is_served(intent):
            finished = _finish_in_hold(root, server)
            moved.extend(finished["moved"])
            rows.append({"request_id": intent["request_id"], "status": finished["status"],
                         "collections": [entry["manifest_path"] for entry in intent["collections"]],
                         **({"blocker": {"code": finished["code"], "reason": finished["reason"]}}
                            if finished["status"] == "pending" else {})})
            pending = {entry["collection_id"] for entry in intent["collections"]}
            manifests = [manifest for manifest in manifests if manifest.collection_id not in pending]
        for done, manifest in enumerate(manifests):
            if rows and rows[-1]["status"] == "pending":
                # The store stays the pending import's until its finish completes, so the rest wait for the next run.
                rows.extend(preflight._row(later.path, later, status=NOT_TRIED, blocker={
                    "code": PENDING_IMPORT, "reason": "not tried in this run, because an earlier collection's import "
                    "is still finishing; preview and apply the import again once it finishes"})
                    for later in manifests[done:])
                break
            maintenance_jobs.checkpoint("import", done, len(manifests))
            found, inode_only = _import_one(root, server, manifest)
            moved.extend(inode_only)
            rows.append(found)
    finally:
        server.served_import_owner = None
    counts = Counter(row["status"] for row in rows)
    outcome = (f"Imported {counts['admitted']} file collection(s) into the store; {counts['pending']} pending "
               f"finish, {counts['blocked']} blocked.")
    if counts[NOT_TRIED]:
        outcome += (f" {counts[NOT_TRIED]} not tried in this run, because a finish is pending: preview and apply the "
                    "import again once it finishes.")
    result = {"outcome": outcome, "mode": MODE, "plan_id": plan_id, "collections": rows,
              **status(root, named=False)}
    if moved:
        # Not content: the held file kept its bytes, so the import missed nothing.
        result["inode_only_changes"] = [f"held files whose inode alone changed, with the same bytes: {', '.join(moved)}"]
    maintenance_jobs.note(collections_import=dict(counts))
    return result


def acknowledge(root, *, collection_id, plan_id, why):
    """Add an acknowledgement beside each unacknowledged gap record of one collection."""
    from ..governance.principal import effective_principal
    from .preview import bound_writer

    _require_served(root)
    keys, fresh = _acknowledge_plan(root, collection_id)
    maintenance_jobs.require_current_plan(MODE, plan_id, fresh, f"the import gaps of collection {collection_id}")
    if not keys:
        return {"outcome": f"Collection {collection_id} has no unacknowledged import gap.", "acknowledged": []}
    actor = effective_principal().principal_kind

    def body(_boundary):
        writer = bound_writer(Path(root).resolve())
        with writer.handle.transaction() as conn:
            for (key,) in keys:
                cid, number = _split(key)
                conn.execute("INSERT OR IGNORE INTO store_meta(key,value) VALUES (?,?)", (
                    f"{GAP_ACK}:{cid}:{number}",
                    _json({"actor": actor, "why": why, "at": _now(), "plan_id": plan_id})))

    maintenance_jobs.in_hold(root, OPERATION, body)
    return {"outcome": f"Acknowledged {len(keys)} import gap(s) of collection {collection_id}.",
            "acknowledged": [key for (key,) in keys]}


def owns_finish(server):
    """Whether a live import still owns its finish, so the store thread leaves the finish alone.

    A job keeps that claim until it saves its terminal. A finish that started while the job's result is still
    read would hold the store under that read, and the job would end without its receipt.
    """
    return server.served_import_owner is not None or maintenance_jobs.is_live(server.served_import_job)


def tick_finish(server):
    """The store thread's roll-forward of a served import that no live job owns; seconds to the next tick."""
    found = finish(server)
    if found["moved"]:
        logger.info("held files whose inode alone changed, with the same bytes: %s", ", ".join(found["moved"]))
    return found

