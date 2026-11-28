"""An admitted reference save can offer a deferred unit anchor to the store."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import rows, stored, stored_body, writer  # noqa: F401
from test_vault_store_served import call, store_thread
from test_vault_store_write_path import served  # noqa: F401

from exomem import commands, context_refs, epistemic_graph, semantic_index, served_context
from exomem import vault as vault_files
from exomem.collection_store import connection, runtime
from exomem.collection_store.writer import CollectionWriter
from exomem.governance import principal
from exomem.vault_store import batch, mode, projector, relationships, unit_anchors, write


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


@pytest.mark.parametrize("saver", ["local-writer", "read-only-page", "unbound-reader"])
def test_a_saved_reference_uses_its_savers_current_authority(stored, monkeypatch, saver):  # noqa: F811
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
    who = (
        principal.most_restrictive_principal(surface="mcp")
        if saver == "unbound-reader" else principal.owner_principal()
    )
    target = stored / path
    unimported = original.replace(b"Check", b"Watch", 1)
    packet = {"positions": {"state": "present", "items": [{"ref": first.unit_ref}]}}
    with store_thread(stored):
        try:
            with principal.request_scope(who):
                assert served_context.append(stored, packet) is not None
            assert paused.wait(15)
            assert rows(stored, "SELECT unit_ref FROM store_unit_anchor_requests") == [(first.unit_ref,)]
            assert stored_body(stored, path) == original
            if saver == "local-writer":
                target.write_bytes(unimported)
            if saver == "read-only-page":
                (stored / "Knowledge Base/_access.yaml").write_text(
                    "readonly:\n  - Notes/Observations/Tide.md\n",
                )
        finally:
            resume.set()
        if saver == "local-writer":
            _until(lambda: rows(stored, "SELECT attempts FROM store_unit_anchor_requests") == [(1,)], seconds=18)
            assert stored_body(stored, path) == original
            assert target.read_bytes() == unimported
            target.write_bytes(original)
        _until(lambda: rows(stored, "SELECT unit_ref FROM store_unit_anchor_requests") == [], seconds=18)
        if saver != "local-writer":
            assert stored_body(stored, path) == original
            assert rows(stored, "SELECT old_ref FROM store_unit_aliases") == []
            assert mode.status(stored)["unit_anchors"]["ended"] == 1
            unit_anchors.hand_off(stored, [second.unit_ref], who, expires_after=0.0)
            _until(lambda: mode.status(stored)["unit_anchors"]["expired"] == 1)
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
        call(
            stored, "observe_memory", path=path, operation="remove", unit_ref=first.unit_ref,
            expected_hash=found["parent"]["content_hash"], expected_fingerprint=found["unit"]["fingerprint"],
            reason="Retire the corrected tide rule.",
        )
        with principal.library_scope():
            assert commands.read_memory_stored(stored, path=path, unit_ref=first.unit_ref)["status"] == "stale"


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
    monkeypatch.delitem(runtime._SERVERS, stored)
    owner = principal.owner_principal()
    unit_anchors.hand_off(stored, [reference], owner)
    with principal.request_scope(owner):
        anchors = mode.status(stored)["unit_anchors"]
    assert anchors["pending"] == 1 and anchors["oldest_age_seconds"] >= 0
    assert anchors["dropped"] == 1 and anchors["dropped_source"] == "process"
    assert anchors["pages"] == [{"ref": parent, "path": None}]
    with principal.request_scope(principal.most_restrictive_principal(surface="mcp")):
        assert "pages" not in mode.status(stored)["unit_anchors"]


def test_a_link_follows_a_replaced_anchor_only_when_the_destination_is_visible(stored, writer):  # noqa: F811
    destination = "Knowledge Base/Notes/Dispatch.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the signal and its citation.", puts=(
            write.PagePut(ALPHA, b"# Alpha\n\nSee [[Beta#^old]].\n"),
            write.PagePut(BETA, b"# Beta\n\n- [rule] Check the tide. ^old\n"),
            write.PagePut(destination, b"# Dispatch\n\nThe duty log.\n"),
        ),
    ))
    projector.Projector(stored, run=lambda work: work(writer)).run_pass()
    graph = epistemic_graph.EpistemicGraphIndex(stored)
    assert graph.unit_links(ALPHA).total == 1
    [(revision,)] = rows(stored, "SELECT revision FROM store_pages WHERE path = ?", destination)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Move the signal to the duty log.", puts=(
            write.PagePut(BETA, b"# Beta\n\nThe tide table.\n"),
            write.PagePut(destination, b"# Dispatch\n\n- [rule] Check the tide. ^current\n"),
        ),
        expect={destination: write.Expect(revision=revision, projected=True)},
        anchor_landings=(unit_anchors.AnchorLanding(
            context_refs.vault_ref(BETA) + "#old",
            relationships.UnitIdentity("tide", destination, "current"),
        ),),
    ))

    assert rows(stored, "SELECT target_path, fragment, resolution FROM graph_unit_links WHERE source_path = ?", ALPHA) == [
        (destination, "^old", "unit"),
    ]
    assert graph.unit_links(destination, incoming=True).total == 1
    assert graph.unit_links(ALPHA, keep=lambda path: path != destination).total == 0
    old_ref = context_refs.vault_ref(BETA) + "#old"
    assert epistemic_graph.indexed_unit_parent_paths(stored, old_ref) == [destination]
    assert epistemic_graph.indexed_unit_parent_path_resolution(
        stored, old_ref, keep=lambda path: path != destination,
    ) == ([], False)


def test_update_pins_an_unanchored_reference_in_the_page_commit(served, writer):  # noqa: F811
    path = "Knowledge Base/Notes/Observations/Ferry.md"
    original = (
        b"---\ntitle: Ferry\ntype: insight\nstatus: active\n---\n\n# Ferry\n\n"
        b"- [rule] Check the tide.\n"
        b"\n## Claim\n- category: rule\n- id: dock-old\n\nUse the west dock.\n"
        b"\n## Claim\n- category: rule\n- id: dock-current\n- relations: supersedes: [[#^dock-old]]\n"
        b"\nUse the east dock.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the ferry rules.", puts=(write.PagePut(path, original),),
    ))
    with principal.library_scope():
        old = semantic_index.selected_parent_index_state(served, path).document.units[0]
        before = commands.read_memory_stored(served, path=path, unit_ref=old.unit_ref)
        assert before["unit"]["anchor"] is None
        revision = before["parent"]["revision"]
        arguments = {
            "path": path, "unit_ref": old.unit_ref, "operation": "update",
            "content": "Check the spring tide.", "category": "rule", "reason": "Clarify the tide rule.",
            "kind": "claim",
        }
        with pytest.raises(ValueError, match="STALE_PAGE_REVISION"):
            commands.op_observe_memory(served, **arguments, expected_revision=revision - 1)
        assert stored_body(served, path) == original
        result = commands.op_observe_memory(served, **arguments, expected_revision=revision)
        found = commands.read_memory_stored(served, path=path, unit_ref=old.unit_ref)

    assert found["status"] == "found"
    assert found["unit"]["unit_ref"] == result["unit_ref"]
    assert found["unit"]["content"] == "Check the spring tide."
    assert found["parent"]["revision"] > revision
    [(anchor, unit_id)] = rows(served, """
        SELECT u.anchor, u.id FROM store_unit_aliases a JOIN store_unit_ids u ON u.id = a.unit_id
        WHERE a.old_ref = ?
    """, old.unit_ref)
    assert anchor == found["unit"]["anchor"]

    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Link the tide report.",
        relationship_change=relationships.Change(actor="owner", added=(
            relationships.Relationship("tide-table", unit_id, "supports", target_page_path=BETA),
        )),
    ))
    with principal.library_scope():
        commands.op_observe_memory(
            served, path=path, unit_ref=old.unit_ref, operation="remove", reason="Retire the tide rule.",
        )
        assert commands.read_memory_stored(served, path=path, unit_ref=old.unit_ref)["status"] == "stale"
    assert rows(served, """
        SELECT action, reason FROM store_relationship_history WHERE relationship_id = ? ORDER BY revision
    """, "tide-table") == [("add", "Link the tide report."), ("retire", "Retire the tide rule.")]
