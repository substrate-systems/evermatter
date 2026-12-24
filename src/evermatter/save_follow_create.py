"""Finish a collection that the save core made, with its first row or from its caller's manifest, as
`admission.create_new` does after its commit.

The core commits the create, its row if it has one, and the intent that names the marker to come. This process then
publishes the store and cuts the marker over, on the store thread and under the guards of a create of its own.
"""

from __future__ import annotations

import logging
from contextlib import closing
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def follow(root: Path, terminal: dict[str, Any], manifest_path: str, collection_id: str | None) -> dict[str, Any]:
    """The terminal of the save, once the new collection is served or its create is left to the store thread.

    A create from a manifest has no row, and its answer has no advice. ``collection_id`` is None for a call that named a
    collection which was there. Python logs no write of a call with ``new_collection`` or with a manifest, so this logs
    none either.
    """
    from . import save_door, structured_collections
    from .collection_store import runtime

    is_declared = collection_id is not None and "created_collection" not in terminal["leaf_result"]
    if collection_id is not None:
        terminal = _finished(root, terminal, manifest_path, collection_id)
    runtime.wake_store_thread(root)
    if is_declared:
        return terminal
    leaf = terminal["leaf_result"]
    advice = save_door._Advice(  # noqa: SLF001
        root, structured_collections.record_ref(leaf["collection_id"], leaf["item_key"]))
    return {**terminal, "leaf_result": {**leaf, **save_door._defer(root, advice)}}  # noqa: SLF001


def _finished(root: Path, terminal: dict[str, Any], manifest_path: str, collection_id: str) -> dict[str, Any]:
    from .collection_store import preview, runtime
    from .vault_store import projector

    def work() -> tuple[dict[str, Any], list[str]]:
        return _finish(root, manifest_path, collection_id)

    if preview.bound_writer(root) is not None:
        result, warnings = work()
    elif (server := runtime._server(root)) is not None:  # noqa: SLF001
        result, warnings = server.call(work, wake_maintenance=False)
    else:
        raise projector.StoreNotServed("no running service serves this vault's store")
    if result["status"] == "marker_admitted":
        return terminal
    leaf = dict(terminal["leaf_result"])
    own = leaf.pop("warnings", ())
    if "created_collection" in leaf:
        leaf["created_collection"] = {**leaf["created_collection"], "status": "pending"}
        warnings = [*warnings, *own]
    else:
        # The answer of `runtime.served_create`, where the warnings of the create itself lead.
        leaf, warnings = {**leaf, **result}, [*own, *warnings]
    if warnings:
        leaf["warnings"] = warnings
    return {**terminal, "leaf_result": leaf, "warnings_count": len(warnings)}


def _refresh_due_state(root: Path, server: Any, manifest_path: str, collection_id: str) -> None:
    """The claims of a manifest without a row. A row that came with its collection brings them itself."""
    from . import due_state, due_state_queue, structured_collections
    from .collection_store import connection
    from .structured_collections import RECORDS_PROFILE

    try:
        with closing(connection.open_reader(server.session.path, governed=False)) as reader:
            found = reader.execute(
                "SELECT m.manifest_text FROM collections AS c JOIN collection_manifests AS m USING (collection_id) "
                "WHERE collection_id=?1 AND c.type_name=?2 AND m.manifest_version=1 "
                "AND NOT EXISTS (SELECT 1 FROM item_rows WHERE collection_id=?1)",
                (collection_id, RECORDS_PROFILE.name)).fetchone()
        if found is None:
            return
        manifest = structured_collections.parse_manifest_bytes(root, manifest_path, found[0].encode("utf-8"))
        # The queue takes an item with its place among the commits only once it has those of the core before it.
        server._follow_core()  # noqa: SLF001
        points = due_state_queue._snapshot_points(root, offered=True)  # noqa: SLF001
        row = due_state._claim_projection_row(manifest, None)  # noqa: SLF001
        due_state._apply_manifest_row(root, str(manifest.path), row, retain=True, points=points)  # noqa: SLF001
    except Exception:  # noqa: BLE001 - the create is saved, and its claims are only advice
        logger.warning("a committed create could not state its claims", exc_info=True)


def _finish(root: Path, manifest_path: str, collection_id: str) -> tuple[dict[str, Any], list[str]]:
    """What `admission` says of the publication, ``marker_admitted`` once the marker names the collection, and what the
    answer says of the wait of its requests otherwise."""
    from . import state_migration
    from .collection_store import admission, authority, connection, runtime

    server = runtime._SERVERS[root]  # noqa: SLF001
    session, manager, owed = server.session, server.manager, None
    fence_client = session.fence_client
    _refresh_due_state(root, server, manifest_path, collection_id)
    with server.lent():
        session.verify_custody()
        admission._ProducerSession.bind(session, manager)  # noqa: SLF001
        admission._bind_fence_client(session, fence_client)  # noqa: SLF001
        try:
            with manager.consistency_guard(root, operation="collection_store_create"):
                with closing(connection.open_head_reader(session.path)) as reader:
                    intent = authority.pending_create(reader)
                    if intent is None or intent["collection_id"] != collection_id:
                        return {"status": "marker_admitted"}, []  # the store thread was first, and the marker names the collection
                    owed = admission.created_binding(reader, intent)
                admission._retire_for_create(session, manager)  # noqa: SLF001
                with manager.writer_authority_guard(vault_root=root):
                    token = manager._fencing_token  # noqa: SLF001
                    state_migration._require_collection_store_recovery(session, token)  # noqa: SLF001
                    fence = fence_client.collection_store_fence()
                    # A cutover failure recorded earlier belongs to an earlier create.
                    manager._collection_store.create_failure = None  # noqa: SLF001
                    manager.request_store_renewal()
                result = admission._finish_routine(session, fence_client, fence, token)  # noqa: SLF001
        finally:
            if owed is not None:
                admission.confirm_pending_create(manager._collection_store, owed, renew=True)  # noqa: SLF001
        if result["status"] == "marker_admitted":
            server.pending_create, server._create_held = None, False  # noqa: SLF001
            return result, []
        # nosemgrep: ep-word-membership -- the closed statuses of a create that the store thread finishes
        if result["status"] not in ("pending", "unavailable"):
            return result, []
        server.pending_create = [{"collection_id": collection_id, "manifest_path": manifest_path}]
        try:
            with connection.head_reader(server.runtime.path, server.runtime.reader_pool()) as reader:
                refusal = admission.create_refusal(root, reader, server.runtime)
        except Exception:  # noqa: BLE001 - the create is saved, so its answer must still say so
            logger.warning("a committed create could not read its collection's refusal", exc_info=True)
            refusal = connection.busy("this collection's create is still publishing",
                                      lead="This collection is still being set up")
        return result, [runtime.publication_warning(refusal)]
