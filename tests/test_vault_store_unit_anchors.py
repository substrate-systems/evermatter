"""An admitted reference save can offer a deferred unit anchor to the store."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from exomem import served_context
from exomem.collection_store import runtime
from exomem.governance import principal
from exomem.vault_store import unit_anchors


def test_the_saved_context_hands_off_only_its_unit_references(stored, writer, monkeypatch):  # noqa: F811
    inbox = unit_anchors.AnchorInbox()
    monkeypatch.setitem(runtime._SERVERS, stored, SimpleNamespace(
        _anchor_inbox=inbox, _condition=threading.Condition(),
    ))
    parent = "exomem://memory/e3d623a8-3adb-4d12-a634-dd20aa171a01"
    saved_ref = f"{parent}#unit-{'1' * 64}"
    prose = f"{parent}#unit-{'2' * 64}"
    packet = {"positions": {
        "state": "present", "reason": prose, "items": [{"ref": saved_ref}, {"ref": f"{parent}#owned"}],
        "overflow_refs": [saved_ref],
    }}
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        assert served_context.append(stored, packet, purpose="catalogue") is not None
    assert writer.connection.execute("SELECT unit_ref FROM store_unit_anchor_requests").fetchall() == []

    assert unit_anchors.persist(inbox, writer)
    [row] = writer.connection.execute("""
        SELECT unit_ref, principal_json, expires_at - requested_at
        FROM store_unit_anchor_requests
    """).fetchall()
    ref, saved_principal, age_limit = row
    assert ref == saved_ref
    assert json.loads(saved_principal)["purpose"] == "catalogue"
    assert age_limit == served_context.SERVED_CONTEXT_RETENTION_DAYS * 86400
    assert not unit_anchors.persist(inbox, writer)
