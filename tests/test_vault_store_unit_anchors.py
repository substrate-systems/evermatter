"""An admitted reference save can offer a deferred unit anchor to the store."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import BETA, vault  # noqa: F401
from test_vault_store_read_write import rows, stored, stored_body, writer  # noqa: F401
from test_vault_store_served import call, store_thread

from exomem import commands, semantic_index, served_context
from exomem import vault as vault_files
from exomem.collection_store import connection, runtime
from exomem.collection_store.writer import CollectionWriter
from exomem.governance import principal
from exomem.vault_store import batch, projector, unit_anchors, write


def test_the_saved_context_hands_off_only_its_unit_references(stored, writer, monkeypatch):  # noqa: F811
    inbox = unit_anchors.AnchorInbox()
    monkeypatch.setitem(runtime._SERVERS, stored, SimpleNamespace(
        _anchor_inbox=inbox, _anchor_wake=threading.Event(), _condition=threading.Condition(),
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


@pytest.mark.parametrize("allowed", [True, False], ids=["local-writer", "unbound-reader"])
def test_a_saved_reference_uses_its_savers_current_authority(stored, monkeypatch, allowed):  # noqa: F811
    path = "Knowledge Base/Notes/Observations/Tide.md"
    original = (
        b"---\r\ntitle: Tide\r\ntype: insight\r\nstatus: active\r\n---\r\n\r\n# Tide\r\n\r\n"
        b"- [rule] Check the tide.\r\n- [rule] Check the tide.\r\n"
        b"\r\n## Claim\r\n- category: rule\r\n- id: dock-old\r\n\r\nUse the west dock.\r\n"
        b"\r\n## Claim\r\n- category: rule\r\n- id: dock-current\r\n- relations: supersedes: [[#^dock-old]]\r\n"
        b"\r\nUse the east dock.\r\n"
    )
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        seed_writer = CollectionWriter(stored, handle)
        write.commit(seed_writer, write.StoreChange(
            write.Origin.GOVERNED, "Save two observations.", puts=(write.PagePut(path, original),),
        ))
        assert projector.Projector(stored, run=lambda work: work(seed_writer)).run_pass().projected == 1
    with principal.library_scope():
        first, second, *_ = semantic_index.selected_parent_index_state(stored, path).document.units
    assert first.unit_ref != second.unit_ref
    assert first.anchor is None
    paused, resume = threading.Event(), threading.Event()
    real_check = unit_anchors.origin_authority

    def confirm(request):
        paused.set()
        assert resume.wait(10)
        return real_check(request)

    monkeypatch.setattr(unit_anchors, "origin_authority", confirm)
    who = principal.owner_principal() if allowed else principal.most_restrictive_principal(surface="mcp")
    packet = {"positions": {"state": "present", "items": [{"ref": first.unit_ref}]}}
    with store_thread(stored):
        try:
            with principal.request_scope(who):
                assert served_context.append(stored, packet) is not None
            assert paused.wait(15)
            assert rows(stored, "SELECT unit_ref FROM store_unit_anchor_requests") == [(first.unit_ref,)]
            assert stored_body(stored, path) == original
        finally:
            resume.set()
        _until(lambda: rows(stored, "SELECT unit_ref FROM store_unit_anchor_requests") == [], seconds=18)
        if not allowed:
            assert stored_body(stored, path) == original
            assert rows(stored, "SELECT old_ref FROM store_unit_aliases") == []
            return

        [(saved, anchored_path, anchor)] = rows(stored, """
            SELECT a.old_ref, u.parent_path, u.anchor
            FROM store_unit_aliases AS a JOIN store_unit_ids AS u ON a.unit_id = u.id
        """)
        assert (saved, anchored_path) == (first.unit_ref, path)
        assert stored_body(stored, path) == original.replace(
            b"Check the tide.\r\n", f"Check the tide. ^{anchor}\r\n".encode(), 1,
        )
        with principal.library_scope():
            state = semantic_index.selected_parent_index_state(stored, path)
            assert state.document.resolve_unit(first.unit_ref).unit.anchor is None
            found = commands.read_memory_stored(stored, path=path, unit_ref=first.unit_ref)
            assert found["status"] == "found", found
            assert found["unit"]["anchor"] == anchor

        call(
            stored, "observe_memory", path=path, operation="update", unit_ref=first.unit_ref,
            expected_hash=found["parent"]["content_hash"], expected_fingerprint=found["unit"]["fingerprint"],
            category="rule", content="Check the spring tide.", reason="Correct the tide rule.",
        )
        with principal.library_scope():
            found = commands.read_memory_stored(stored, path=path, unit_ref=first.unit_ref)
        assert found["status"] == "found"
        assert found["unit"]["content"] == "Check the spring tide."
        assert found["unit"]["anchor"] == anchor


def test_governed_markdown_hands_off_durable_references_outside_literal_examples(stored, writer, monkeypatch):  # noqa: F811
    inbox = unit_anchors.AnchorInbox()
    monkeypatch.setitem(runtime._SERVERS, stored, SimpleNamespace(
        _anchor_inbox=inbox, _anchor_wake=threading.Event(), _condition=threading.Condition(),
    ))
    parent = "exomem://memory/e3d623a8-3adb-4d12-a634-dd20aa171a01"
    reference = f"{parent}#unit-{'4' * 64}"
    example = f"{parent}#unit-{'5' * 64}"
    comment = f"{parent}#unit-{'6' * 64}"
    body = f"# Tide reference\n\nSee {reference}.\n\n[[{reference}|The tide]]\n\n`{example}`\n\n<!-- {comment} -->\n"
    with principal.library_scope():
        batch.commit_batch(writer, [vault_files.PlannedWrite(stored / BETA, body)], vault_root=stored)
    assert stored_body(stored, BETA) == body.encode()

    assert unit_anchors.persist(inbox, writer)
    assert rows(stored, "SELECT unit_ref, expires_at FROM store_unit_anchor_requests") == [(reference, None)]
