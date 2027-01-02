"""An admitted reference save can offer a deferred unit anchor to the store."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_collection_store_s1_gate import _until
from test_connector_boundary import configured_boundary as configured_boundary
from test_connector_boundary import public_matter_writer as public_matter_writer
from test_lifecycle_admission_boundaries import _deny_paths
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import rows, stored, stored_body, writer  # noqa: F401
from test_vault_store_served import call, store_thread
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    activation_manifest,
    commands,
    context_refs,
    epistemic_graph,
    lexstore,
    reconcile,
    relation_review,
    semantic_contract,
    semantic_index,
    semantic_writes,
    served_context,
    unit_moves,
    write_intake,
)
from evermatter import vault as vault_files
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, runtime
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import egress, principal
from evermatter.vault_store import batch, mode, projector, relationships, unit_anchors, write
from evermatter.vault_store import read as store_read


def test_activation_anchors_the_exact_reference_it_served(stored, monkeypatch):  # noqa: F811
    path = "Knowledge Base/Notes/Observations/Tide.md"
    original = (
        b"---\ntitle: Tide\ntype: insight\nstatus: active\nstance: true\n---\n\n"
        b"- [rule] Check the tide.\n- [rule] Inspect the dock.\n"
    )
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        seed_writer = CollectionWriter(stored, handle)
        write.commit(seed_writer, write.StoreChange(
            write.Origin.GOVERNED, "Save an observation.", puts=(write.PagePut(path, original),),
        ))
        assert projector.Projector(stored, run=lambda work: work(seed_writer)).run_pass().projected == 1
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    with principal.library_scope():
        lexstore.ensure_fresh(stored)
        units = semantic_index.selected_parent_index_state(stored, path).document.units

    with store_thread(stored):
        packet = call(stored, "activate_context", turn="Check the tide.", max_chars=3500)
        items = packet["stance"]["items"]
        refs = [item["ref"] for item in items]
        assert len(refs) == 2
        assert set(refs) == {unit.unit_ref for unit in units}
        with principal.library_scope():
            receipt = served_context.read(stored, served_context_id=packet["served_context_id"])
        assert receipt["record"]["stance_refs"] == refs
        _until(lambda: all(unit_anchors.lookup(stored, ref) for ref in refs), seconds=18)
        with principal.library_scope():
            for item in items:
                answer = commands.read_memory_stored(stored, path=path, unit_ref=item["ref"])
                assert answer["unit"]["content"] == item["text"]


def inbox_without_store_thread(stored, monkeypatch):  # noqa: F811
    inbox = unit_anchors.AnchorInbox()
    monkeypatch.setitem(runtime._SERVERS, stored, SimpleNamespace(
        thread=threading.Thread(), _anchor_inbox=inbox, _anchor_wake=threading.Event(), _condition=threading.Condition(),
    ))
    return inbox


def test_the_saved_context_hands_off_only_its_unit_references(stored, writer, monkeypatch):  # noqa: F811
    inbox = inbox_without_store_thread(stored, monkeypatch)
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


def test_a_line_that_was_only_offered_changes_no_page(stored, monkeypatch):  # noqa: F811
    """A durable name is written into the page, so a question would change pages that its reader may never use."""
    inbox = inbox_without_store_thread(stored, monkeypatch)
    ref = f"exomem://memory/e3d623a8-3adb-4d12-a634-dd20aa171a01#unit-{'3' * 64}"
    packet = {"fitting_lines": {"state": "ready", "supersession": "checked", "items": [{"ref": ref}]}}
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        identifier = served_context.append(stored, packet)
        assert served_context.read(stored, served_context_id=identifier)["record"]["fitting_lines"]["refs"] == [ref]
    assert not inbox.pending()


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
            # The request table and the alias table key a unit ref by its stored spelling.
            saved_ref = context_refs.stored(first.unit_ref)
            assert rows(stored, "SELECT unit_ref FROM store_unit_anchor_requests") == [(saved_ref,)]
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
            WHERE a.old_ref = ?
        """, saved_ref)
        assert (saved, anchored_path) == (saved_ref, path)
        assert stored_body(stored, path) == original.replace(
            b"Check the tide.\r\n", f"Check the tide. ^{anchor}\r\n".encode(), 1,
        )
        with principal.library_scope():
            state = semantic_index.selected_parent_index_state(stored, path)
            assert state.document.resolve_unit(first.unit_ref).status == "stale"
            fresh = next(unit for unit in state.document.units if unit.anchor is None)
            assert fresh.unit_ref != first.unit_ref and not unit_anchors.lookup(stored, fresh.unit_ref)
            sibling = commands.read_memory_stored(stored, path=path, unit_ref=fresh.unit_ref)
            assert sibling["status"] == "found" and sibling["unit"]["anchor"] is None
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


@pytest.mark.parametrize("restore_bytes", [False, True], ids=["surviving-copy", "restored-bytes"])
def test_a_queued_reference_cannot_pin_a_later_page_version(stored, writer, monkeypatch, restore_bytes):  # noqa: F811
    from evermatter.collection_store import edit_back

    path = "Knowledge Base/Notes/Switches.md"
    line = b"- [rule] Check the switch.\n"
    header = b"# Switches\n\n"
    original = header + line + line
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record both instructions.", puts=(write.PagePut(path, original),),
    ))
    project = projector.Projector(stored, run=lambda work: work(writer))
    assert project.run_pass().projected == 1
    who = principal.owner_principal()
    with principal.library_scope():
        first, _ = semantic_index.selected_parent_index_state(stored, path).document.units
    inbox = unit_anchors.AnchorInbox()
    inbox.offer((unit_anchors.AnchorRequest(first.unit_ref, who, time.time(), None),))
    assert unit_anchors.persist(inbox, writer)
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Remove the first instruction.", puts=(write.PagePut(path, header + line),),
    ))
    assert project.run_pass().projected == 1
    expected = header + line
    if restore_bytes:
        expected = original
        write.commit(writer, write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "Restore both instructions.", puts=(write.PagePut(path, expected),),
        ))
        assert project.run_pass().projected == 1
    with principal.library_scope():
        fresh = semantic_index.selected_parent_index_state(stored, path).document.units[0]
    assert fresh.unit_ref != first.unit_ref
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    [request] = unit_anchors.pending(writer.connection, time.time())
    unit_anchors.run(writer, request, unit_anchors.prepare(stored, request, who, time.time()))

    assert not unit_anchors.pending(writer.connection, time.time())
    assert not unit_anchors.lookup(stored, first.unit_ref)
    assert stored_body(stored, path) == expected


def test_governed_markdown_hands_off_durable_references_outside_literal_examples(stored, writer, monkeypatch):  # noqa: F811
    inbox = inbox_without_store_thread(stored, monkeypatch)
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
    original = relationships.UnitIdentity("tide", BETA, "old")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the signal and its citation.", puts=(
            write.PagePut(ALPHA, b"# Alpha\n\nSee [[Beta#^old]].\n"),
            write.PagePut(BETA, b"# Beta\n\n- [rule] Check the tide. ^old\n"),
            write.PagePut(destination, b"# Dispatch\n\nThe duty log.\n"),
        ),
        relationship_change=relationships.Change(
            actor="owner", identities=(original,),
            added=(relationships.Relationship("signal-report", original.id, "supports", target_page_path=ALPHA),),
        ),
    ))
    projector.Projector(stored, run=lambda work: work(writer)).run_pass()
    graph = epistemic_graph.EpistemicGraphIndex(stored)
    assert graph.unit_links(ALPHA).total == 1
    revisions = dict(rows(
        stored, "SELECT path, revision FROM store_pages WHERE path IN (?, ?)", BETA, destination,
    ))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Move the signal to the duty log.", puts=(
            write.PagePut(BETA, b"# Beta\n\nThe tide table.\n"),
            write.PagePut(destination, b"# Dispatch\n\n- [rule] Check the tide. ^current\n"),
        ),
        expect={path: write.Expect(revision=revisions[path], projected=True) for path in (BETA, destination)},
        anchor_landings=(unit_anchors.AnchorLanding(
            context_refs.vault_ref(BETA) + "#old",
            relationships.UnitIdentity("tide", destination, "current"),
            previous=original,
        ),),
    ))

    assert rows(stored, "SELECT target_path, fragment, resolution FROM graph_unit_links WHERE source_path = ?", ALPHA) == [
        (destination, "^old", "unit"),
    ]
    assert graph.unit_links(destination, incoming=True).total == 1
    assert rows(stored, """
        SELECT edge.source_unit_id, unit.parent_path, unit.anchor FROM store_relationships AS edge
        JOIN store_unit_ids AS unit ON edge.source_unit_id = unit.id WHERE edge.retired_revision IS NULL
    """) == [("tide", destination, "current")]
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
        b"- [rule] Check the tide.\n- [rule] Inspect the pier.\n"
        b"\n## Claim\n- category: rule\n- id: dock-old\n\nUse the west dock.\n"
        b"\n## Claim\n- category: rule\n- id: dock-current\n- relations: supersedes: [[#^dock-old]]\n"
        b"\nUse the east dock.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the ferry rules.", puts=(write.PagePut(path, original),),
    ))
    with principal.library_scope():
        old, stale, *_ = semantic_index.selected_parent_index_state(served, path).document.units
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
        access = served / "Knowledge Base/_access.yaml"
        access.write_text("readonly:\n  - Notes/Observations/Ferry.md\n")
        with pytest.raises(ValueError, match="UNIT_PAGE_NOT_WRITABLE.*Ferry"):
            commands.op_observe_memory(served, **arguments, expected_revision=revision)
        assert stored_body(served, path) == original
        access.unlink()
        result = commands.op_observe_memory(served, **arguments, expected_revision=revision)
        found = commands.read_memory_stored(served, path=path, unit_ref=old.unit_ref)

    assert found["status"] == "found"
    assert found["unit"]["unit_ref"] == result["unit_ref"]
    assert found["unit"]["content"] == "Check the spring tide."
    assert found["parent"]["revision"] > revision
    [(anchor, unit_id)] = rows(served, """
        SELECT u.anchor, u.id FROM store_unit_aliases a JOIN store_unit_ids u ON u.id = a.unit_id
        WHERE a.old_ref = ?
    """, context_refs.stored(old.unit_ref))
    assert anchor == found["unit"]["anchor"]

    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Link the tide report.",
        relationship_change=relationships.Change(actor="owner", added=(
            relationships.Relationship("tide-table", unit_id, "supports", target_page_path=BETA),
        )),
    ))
    with principal.library_scope():
        anchored_ref = found["unit"]["unit_ref"]
        for text in ("Check the incoming tide.", "Check the spring tide before departure."):
            updated = commands.op_observe_memory(
                served, path=path, unit_ref=anchored_ref, operation="update", content=text,
                category="rule", kind="claim", reason="Clarify the tide rule.",
                relations=[{"kind": "supports", "target": "[[Beta]]"}],
            )
            assert updated["unit_ref"] == anchored_ref
        with pytest.raises(ValueError, match="STALE_UNIT_REFERENCE"):
            commands.op_observe_memory(
                served, path=path, operation="update", unit_ref=stale.unit_ref, category="rule",
                content="Inspect the old pier.", reason="Clarify the pier rule.",
            )
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Refer to the tide rule.", puts=(
                write.PagePut(BETA, stored_body(served, BETA) + f"\nSee [[Ferry#^{anchor}]].\n".encode()),
            ),
        ))
        moved = commands.op_observe_memory(
            served, ALPHA, operation="move", unit_ref=anchored_ref, reason="Keep departure rules together.",
        )
        saved = commands.read_memory_stored(served, path, unit_ref=old.unit_ref)
        assert saved["unit"]["unit_ref"] == moved["unit_ref"]
        assert saved["unit"]["content"] == "Check the spring tide before departure."
        assert f"Alpha#^{saved['unit']['anchor']}".encode() in stored_body(served, BETA)
        assert rows(served, """
            SELECT source_unit_id FROM store_relationships WHERE id = ? AND retired_revision IS NULL
        """, "tide-table") == [(unit_id,)]
        commands.op_observe_memory(
            served, path, operation="move", unit_ref=moved["unit_ref"], reason="Return the rule to its guide.",
        )
        commands.op_observe_memory(
            served, path=path, unit_ref=old.unit_ref, operation="remove", reason="Retire the tide rule.",
        )
        assert commands.read_memory_stored(served, path=path, unit_ref=old.unit_ref)["status"] == "stale"
    assert rows(served, """
        SELECT action, reason FROM store_relationship_history WHERE relationship_id = ? ORDER BY revision
    """, "tide-table") == [("add", "Link the tide report."), ("retire", "Retire the tide rule.")]


def test_embedding_a_rich_unit_changes_its_block_name_but_not_its_identity(served, writer, monkeypatch):  # noqa: F811
    home = "Knowledge Base/Notes/Observations/Bridge.md"
    initial = (
        b"---\ntitle: Bridge\ntype: insight\nstatus: active\n"
        b"exomem_id: 140fee0d-00d9-408e-9fcb-8e0136e8e85e\n---\n\n# Bridge\n\n"
        b"## Claim\n- id: bridge_note\n- category: rule\n\nCheck the bridge.\n\nUse the north gate.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the bridge rule.", puts=(write.PagePut(home, initial),),
    ))
    before = stored_body(served, BETA)
    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, home).document.units
        arguments = {"path": BETA, "operation": "embed", "unit_ref": unit.unit_ref, "reason": "Cite the bridge."}
        access = served / "Knowledge Base/_access.yaml"
        access.write_text("readonly:\n  - Notes/Observations/Bridge.md\n")
        with pytest.raises(OpError, match="UNIT_PAGE_NOT_WRITABLE"):
            commands.op_observe_memory(served, **arguments)
        assert stored_body(served, home) == initial and stored_body(served, BETA) == before
        access.unlink()
        response = commands.op_observe_memory(served, **arguments)
    assert response["unit_ref"] == unit.unit_ref
    name = response["embed"].partition("#^")[2].removesuffix("]]")
    assert name and name != unit.anchor
    assert stored_body(served, BETA).endswith((response["embed"] + "\n").encode())
    assert stored_body(served, home) == initial.replace(b"Check the bridge.", f"Check the bridge. ^{name}".encode())
    with principal.library_scope():
        [updated] = semantic_index.selected_parent_index_state(served, home).document.units
        expanded = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]
    assert updated.fingerprint == unit.fingerprint and updated.content == unit.content
    assert expanded == {"state": "ready", "stopped": None, "items": [
        {"status": "found", "unit_ref": unit.unit_ref, "markdown": updated.span.text},
    ]}
    with principal.library_scope():
        anchored_bytes = stored_body(served, home)
        with pytest.raises(OpError, match="REFERENCED_UNIT_CHANGED"):
            commands.op_observe_memory(
                served, home, operation="validate", unit_ref=unit.unit_ref, category="rule",
                content="Use the north gate.\n\nCheck both ends of the bridge.",
                reason="Reorder the bridge rule.",
            )
        assert stored_body(served, home) == anchored_bytes
        update = dict(
            path=home, unit_ref=unit.unit_ref, category="rule",
            content="Check both ends of the bridge.\n\nUse the north gate.",
            reason="Clarify the linked bridge rule.",
        )
        preview = commands.op_observe_memory(served, operation="validate", **update)["semantic"]
        changed = commands.op_observe_memory(
            served, operation="update", transition_token=preview["transition_token"],
            relation_disposition="reviewed_none", relation_review_hash=preview["relation_review_hash"],
            relation_review_reason="The bridge rule has no typed relation.", **update,
        )
        assert changed["mutated"]
        changed_embed = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]["items"][0]
    assert changed_embed["unit_ref"] == unit.unit_ref
    assert f"Check both ends of the bridge. ^{name}".encode() in stored_body(served, home)
    assert "Check both ends of the bridge." in changed_embed["markdown"]
    with principal.library_scope():
        moved_text = f"Use the north gate.\n\nCheck both bridge ends. ^{name}"
        update["content"] = moved_text
        preview = commands.op_observe_memory(served, operation="validate", **update)["semantic"]
        changed = commands.op_observe_memory(
            served, operation="update", transition_token=preview["transition_token"],
            relation_disposition="reviewed_none", relation_review_hash=preview["relation_review_hash"],
            relation_review_reason="The bridge rule has no typed relation.", **update,
        )
        assert changed["mutated"]
        reordered_embed = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]["items"][0]
    assert moved_text.encode() in stored_body(served, home)
    assert reordered_embed["unit_ref"] == unit.unit_ref
    from evermatter.governance import egress

    with monkeypatch.context() as scoped, principal.library_scope():
        scoped.setattr(egress, "restricted_release_filter", lambda _root, **_kwargs: lambda path: path != home)
        expanded = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]
    assert expanded == {"state": "ready", "stopped": None, "items": [{"status": "missing"}]}
    graph = epistemic_graph.EpistemicGraphIndex(served)
    [(_, link)] = graph.unit_links(home, incoming=True).links
    assert link.fragment == "^" + name and link.resolution == "unit"
    assert writer.connection.execute(
        "SELECT name FROM store_unit_block_names WHERE path = ? ORDER BY name", (home,),
    ).fetchall() == [(key,) for key in sorted((name, unit.anchor))]
    with principal.library_scope():
        conflicting = stored_body(served, home).decode().replace(
            "## Claim", f"- [rule] A different unit. ^{name}\n\n## Claim", 1,
        )
        with pytest.raises(semantic_writes.SemanticWriteError, match="DUPLICATE_SEMANTIC_ANCHOR"):
            semantic_writes.preflight_existing(served, path=home, after_source=conflicting, operation="edit")
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Import editor changes.", puts=(
            write.PagePut(home, conflicting.encode()),
            write.PagePut(BETA, stored_body(served, BETA) + (response["embed"] + "\n").encode() * 54),
        ),
    ))
    assert writer.connection.execute(
        "SELECT resolution FROM graph_unit_links WHERE source_path = ? AND fragment = ?", (BETA, "^" + name),
    ).fetchone() == ("ambiguous",)
    assert rows(served, "SELECT path, name, units FROM store_unit_block_conflicts") == [(home, name, 2)]
    assert graph.unit_links(BETA).total == 0
    from evermatter import attention, audit

    with principal.library_scope():
        [conflict] = [finding for finding in audit._check_relationship_orphans(served) if finding.path == home]
        report = attention.attention(served, categories=[audit.RELATIONSHIP_ORPHAN], record_surfacing=False)
        [item] = [item for item in report.items if item.path == home]
        first = conflict.meta["referring_links"]
        next_page = commands.op_review_memory(served, mode="item", ref=item.ref, continuation=first["continuation"])
        commands.op_triage_memory(
            served, ref=item.ref, action="dismiss", expected_fingerprint=item.fingerprint,
            why="Review the copied block name separately.",
        )
        reviewed = attention.attention(
            served, categories=[audit.RELATIONSHIP_ORPHAN], state="all", record_surfacing=False,
        )
        [same] = [candidate for candidate in reviewed.items if candidate.path == home]
    assert conflict.meta["block_name"] == name and first["total"] == 55
    assert len(first["items"]) == 50 and {link["path"] for link in first["items"]} == {BETA}
    remaining = next_page["referring_links"]
    assert len(remaining["items"]) == 5 and remaining["total"] == 55 and remaining["continuation"] is None
    assert same.ref == item.ref and same.fingerprint == item.fingerprint and same.state == "dismissed"
    with principal.request_scope(principal.most_restrictive_principal(surface="mcp")):
        assert attention._decided_findings(served, [conflict]) == []


def test_a_first_embed_replaces_the_colliding_marker_on_its_paragraph(served, writer):  # noqa: F811
    home = "Knowledge Base/Notes/Dispatch.md"
    original = (
        b"# Dispatch\n\n- [rule] Read the roster. ^shared\n\n"
        b"## Claim\n- id: tide_rule\n- category: rule\n\nCheck the tide. ^shared\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Import the dispatch with a copied block name.",
        puts=(write.PagePut(home, original),),
    ))
    with principal.library_scope():
        _, rich = semantic_index.selected_parent_index_state(served, home).document.units
        made = commands.op_observe_memory(
            served, BETA, operation="embed", unit_ref=rich.unit_ref, reason="Cite the tide rule.",
        )
        expanded = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]["items"]
    name = made["embed"].partition("#^")[2].removesuffix("]]")
    assert name and name != "shared"
    assert stored_body(served, home) == original.replace(
        b"Check the tide. ^shared", f"Check the tide. ^{name}".encode(),
    )
    assert expanded[0]["unit_ref"] == rich.unit_ref


def test_a_first_embed_keeps_a_referenced_marker_on_its_home_page(served, writer):  # noqa: F811
    home = "Knowledge Base/Notes/Dispatch.md"
    original = (
        b"# Dispatch\n\nRead the roster. ^shared\n\n"
        b"## Claim\n- id: tide_rule\n- category: rule\n\nCheck the tide. ^shared\n"
    )
    destination = stored_body(served, BETA)
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Import a duplicate marker and an existing link.", puts=(
            write.PagePut(home, original),
            write.PagePut(ALPHA, b"# Alpha\n\n![[Dispatch#^shared]]\n"),
        ),
    ))
    with principal.library_scope():
        [rich] = semantic_index.selected_parent_index_state(served, home).document.units
        current = commands.read_memory_stored(served, ALPHA, expand_embeds=True)["embeds"]["items"]
        assert current[0]["unit_ref"] == rich.unit_ref
        with pytest.raises(OpError, match="REFERENCED_UNIT_CHANGED"):
            commands.op_observe_memory(
                served, BETA, operation="embed", unit_ref=rich.unit_ref, reason="Cite the tide rule.",
            )
    assert stored_body(served, home) == original and stored_body(served, BETA) == destination


def test_a_rich_unit_without_a_paragraph_needs_a_link(served, writer):  # noqa: F811
    home = "Knowledge Base/Notes/Observations/Supplies.md"
    source = (
        b"---\ntitle: Supplies\ntype: insight\nstatus: active\n---\n\n# Supplies\n\n"
        b"## Claim\n- id: supplies\n- category: rule\n\n"
        b"| Item | Place |\n| --- | --- |\n| Lamp | Shelf |\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the supplies table.", puts=(write.PagePut(home, source),),
    ))
    destination = stored_body(served, BETA)
    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, home).document.units
        with pytest.raises(OpError, match="UNIT_EMBED_NO_PARAGRAPH") as refused:
            commands.op_observe_memory(
                served, BETA, operation="embed", unit_ref=unit.unit_ref, reason="Cite the supplies.",
            )
    assert "unit-level link" in refused.value.remediation
    assert stored_body(served, home) == source and stored_body(served, BETA) == destination


@pytest.mark.parametrize("second_block", [False, True], ids=["one-block", "ambiguous-blocks"])
def test_a_second_move_rewrites_an_older_embed_only_to_an_unambiguous_block(served, writer, second_block):  # noqa: F811
    home = "Knowledge Base/Notes/Bridge.md"
    middle = "Knowledge Base/Notes/Corridor.md"
    final = "Knowledge Base/Notes/Exit.md"
    source = (
        b"---\ntitle: Bridge\n---\n\n# Bridge\n\n"
        b"## Claim\n- id: bridge\n- category: rule\n\nCheck the bridge. ^bridge-render\n"
    )
    if second_block:
        source += b"\nCheck the bolts. ^bridge\n"
    original_embed = b"# Beta\n\n![[Bridge#^bridge-render]]\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the bridge and its embed.", puts=(
            write.PagePut(home, source), write.PagePut(BETA, original_embed),
            write.PagePut(middle, b"---\ntitle: Corridor\n---\n\n# Corridor\n\n- [rule] Walk. ^bridge-render\n"),
            write.PagePut(final, b"---\ntitle: Exit\n---\n\n# Exit\n\nUse the steps.\n"),
        ),
    ))
    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, home).document.units
        access = served / "Knowledge Base/_access.yaml"
        access.write_text("readonly:\n  - Notes/Beta.md\n")
        first = commands.op_observe_memory(
            served, middle, operation="move", unit_ref=unit.unit_ref, reason="Move the bridge rule.",
        )
        assert first["unchanged_referrers"] == [BETA] and stored_body(served, BETA) == original_embed
        interim = commands.read_memory_stored(served, middle, unit_ref=first["unit_ref"])
        [physical] = [name for name in interim["unit"]["block_names"] if name != "bridge"]
        assert physical != "bridge-render"
        access.unlink()
        second = commands.op_observe_memory(
            served, final, operation="move", unit_ref=first["unit_ref"], reason="Move the bridge rule again.",
        )
        embedded = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]["items"][0]
    if second_block:
        assert second["unchanged_referrers"] == [BETA]
        assert stored_body(served, BETA) == original_embed
    else:
        assert f"Exit#^{physical}]]".encode() in stored_body(served, BETA)
    assert embedded["unit_ref"] == second["unit_ref"]


def test_a_block_name_cannot_take_over_a_stale_alias(stored, writer):  # noqa: F811
    target = "Knowledge Base/Notes/Dispatch.md"
    original = relationships.UnitIdentity("tide-rule", BETA, "old")
    saved = context_refs.vault_ref(BETA) + "#old"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a tide rule and its embed.", puts=(
            write.PagePut(ALPHA, b"# Alpha\n\n![[Beta#^old]]\n"),
            write.PagePut(BETA, b"# Beta\n\n- [rule] Check the tide. ^old\n"),
            write.PagePut(target, b"# Dispatch\n\nDuty log.\n"),
        ), relationship_change=relationships.Change(actor="owner", identities=(original,)),
    ))
    revisions = dict(rows(stored, "SELECT path, revision FROM store_pages WHERE path IN (?, ?)", BETA, target))
    moved = relationships.UnitIdentity(original.id, target, "current")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Move the tide rule.", puts=(
            write.PagePut(BETA, b"# Beta\n\nTide table.\n"),
            write.PagePut(target, b"# Dispatch\n\n- [rule] Check the tide. ^current\n"),
        ), expect={path: write.Expect(revision=revision) for path, revision in revisions.items()},
        anchor_landings=(unit_anchors.AnchorLanding(saved, moved, require_projected=False, previous=original),),
    ))
    with principal.library_scope():
        attached = commands.read_memory_stored(stored, ALPHA, expand_embeds=True)["embeds"]["items"]
    assert attached[0]["unit_ref"].endswith("#current")

    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Import the replacement page.", puts=(
            write.PagePut(target, (
                b"# Dispatch\n\n## Claim\n- id: unrelated\n- category: rule\n\n"
                b"A different observation. ^current\n"
            )),
        ),
    ))
    with principal.library_scope():
        addressed = commands.read_memory_stored(stored, BETA, unit_ref=saved)
        expanded = commands.read_memory_stored(stored, ALPHA, expand_embeds=True)["embeds"]["items"]
        linked = epistemic_graph.EpistemicGraphIndex(stored).unit_links(ALPHA)
    assert addressed["status"] == "stale"
    assert expanded == [{"status": "missing"}]
    assert linked.total == 0


def test_public_mcp_embeds_an_unanchored_unit_by_reference(stored, monkeypatch):  # noqa: F811
    from test_consolidated_tools import _build, _tool

    home = "Knowledge Base/Notes/Observations/Compass.md"
    source = (
        # The id lets the page record a reviewed-none decision, which an edit of a page that links nowhere needs.
        b"---\ntitle: Compass\ntype: insight\nstatus: active\nexomem_id: 00000000-0000-4000-8000-000000000071\n---\n\n"
        b"# Compass\n\n"
        b"- [rule] Bring a map.\n"
    )
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record the navigation rule.", puts=(write.PagePut(home, source),),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected == 1
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        added = _tool(mcp, "edit_note", {
            "action": "replace_text", "note": home, "old_text": "Bring a map.",
            "new_text": "Bring a map.\n- [rule] Check the compass.",
            "why": "State the rule.", "unlinked_reason": "A checklist kept on its own.",
        })
        assert "error" not in added, added
        page = _tool(mcp, "read_page", {"page": home, "part": "units"})
        assert "units" in page, page
        [_, before] = page["units"]
        result = _tool(mcp, "manage_memory", {
            "operation": "observations.embed",
            "arguments": {"path": BETA, "unit_ref": before["unit_ref"], "reason": "Show the navigation rule."},
        })
        assert "unit_ref" in result, result
        [_, after] = _tool(mcp, "read_page", {"page": home, "part": "units"})["units"]
        embedded = _tool(mcp, "read_page", {"page": BETA, "options": {"expand_embeds": True}})["embeds"]
        stale = _tool(mcp, "edit_note", {
            "action": "edit_observation", "note": home, "observation": before["unit_ref"],
            "category": before["category"], "text": "Check the compass and map.",
            "why": "Update the checklist.", "expected_revision": 0,
        })
        anchor = after["unit_ref"].partition("#")[2]
        # The page links nowhere; the reason settles that review, so each preview judges only the anchor.
        removal = {
            "action": "replace_text", "note": home, "old_text": f" ^{anchor}", "new_text": "",
            "why": "Remove the block name.", "unlinked_reason": "A checklist kept on its own.", "preview": True,
        }
        refused = _tool(mcp, "edit_note", removal)
        allowed = _tool(mcp, "edit_note", {**removal, "retire_units": [after["unit_ref"]]})
        # Undoing the edit that added the line drops it whole, so the refusal's advice must work on a revert too.
        history = _tool(mcp, "read_page", {"page": home, "part": "history"})
        undo = {
            "action": "revert", "note": home, "revision": history["revision_history"]["revisions"][0]["version"],
            "why": "Undo the rule.", "unlinked_reason": "A checklist kept on its own.", "preview": True,
        }
        undo_refused = _tool(mcp, "edit_note", undo)
        kept = unit_anchors.lookup(stored, before["unit_ref"])
        undone = _tool(mcp, "edit_note", {**undo, "retire_units": [after["unit_ref"]], "preview": False})
        left = _tool(mcp, "read_page", {"page": home, "part": "units"})["units"]
    assert result["unit_ref"] == after["unit_ref"] != before["unit_ref"]
    assert embedded["items"][0]["unit_ref"] == after["unit_ref"]
    assert stale["error"]["code"] == "STALE_PAGE_REVISION"
    assert refused["error"]["code"] == "REFERENCED_UNIT_CHANGED"
    assert "error" not in allowed, allowed
    assert undo_refused["error"]["code"] == "REFERENCED_UNIT_CHANGED", undo_refused
    # The owner learns which page now links to nothing.
    assert undone.get("links_broken") == ["Beta"], undone
    assert len(left) == 1 and left[0]["unit_ref"] != after["unit_ref"], left
    assert kept.anchor == anchor


def test_removing_a_linked_line_names_every_page_whose_link_now_points_nowhere(stored, monkeypatch):  # noqa: F811
    # An agent that moves a line by removing it and re-adding it elsewhere broke a block link and told nobody.
    from test_consolidated_tools import _build, _tool

    home = "Knowledge Base/Notes/Observations/Compass.md"
    night = "Knowledge Base/Notes/Observations/Night route.md"
    day = "Knowledge Base/Notes/Observations/Day route.md"
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record the navigation rules.", puts=(
                write.PagePut(home, (
                    b"---\ntitle: Compass\ntype: insight\nstatus: active\n"
                    b"exomem_id: 00000000-0000-4000-8000-000000000072\n---\n\n# Compass\n\n"
                    # The page spells its own title in one link; the map line's link to itself leaves with it.
                    b"- [rule] Check the compass. ^compass\n- [rule] Carry a spare map, see [[#^map]]. ^map\n"
                    b"- [rule] Tell someone the route.\n- [rule] Recheck [[Compass#compass]] at each stop.\n"
                )),
                # Both fragment forms address the same line, as the shipped authoring guide says.
                write.PagePut(night, b"# Night route\n\n- [rule] Follow [[Compass#^compass]] after dark.\n"),
                write.PagePut(day, b"# Day route\n\n- [rule] Follow [[Compass#compass|the compass rule]].\n"),
            ),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected == 3
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    reason = {"unlinked_reason": "A checklist kept on its own."}

    def remove(position, why):
        # Each remove changes the page, so the line's reference is read again first.
        line = _tool(mcp, "read_page", {"page": home, "part": "units"})["units"][position]
        return _tool(mcp, "edit_note", {
            "action": "remove_observation", "note": home, "observation": line["unit_ref"], "why": why, **reason,
        })

    with principal.request_scope(principal.owner_principal(surface="mcp")):
        linked = remove(0, "The rule moved to another page.")
        unlinked = remove(0, "No longer needed.")

        def unreadable(*_args, **_kwargs):
            raise RuntimeError("lexical catalog is not ready: stale")

        # A link index that cannot answer, as during a parser pass, only costs the report.
        monkeypatch.setattr("evermatter.vault.find_inbound_wikilinks_many", unreadable)
        unchecked = remove(0, "Covered elsewhere.")
    assert "error" not in linked, linked
    assert linked["links_broken"] == ["Compass", "Day route", "Night route"]
    assert linked["links_broken_count"] == 3
    assert "3 pages linked to this line" in linked["user_summary"]
    assert "observations.move" in linked["next_action"]
    assert "error" not in unlinked, unlinked
    assert "links_broken" not in unlinked and "links_unchecked" not in unlinked
    assert "error" not in unchecked, unchecked
    assert unchecked["links_unchecked"] is True and "links_broken" not in unchecked
    assert "could not check which pages link" in unchecked["user_summary"]


def test_a_text_edit_that_drops_a_linked_line_names_the_pages_that_link_to_it(stored, monkeypatch):  # noqa: F811
    # An agent retired a linked line through a text edit and told the owner that no page cited it.
    from test_consolidated_tools import _build, _tool

    home = "Knowledge Base/Notes/Observations/Compass.md"
    night = "Knowledge Base/Notes/Observations/Night route.md"
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record the navigation rules.", puts=(
                write.PagePut(home, (
                    b"---\ntitle: Compass\ntype: insight\nstatus: active\n"
                    b"exomem_id: 00000000-0000-4000-8000-000000000074\n---\n\n# Compass\n\n"
                    b"- [rule] Check the compass. ^compass\n- [rule] Re-check [[#^compass]] at dusk.\n"
                    b"- [rule] Carry a spare map. ^map\n- [rule] Tell someone the route.\n"
                )),
                write.PagePut(night, b"# Night route\n\n- [rule] Follow [[Compass#compass]] with [[Compass#map|the map]].\n"),
            ),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected == 2
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    compass = {"old_text": "- [rule] Check the compass. ^compass\n", "new_text": ""}
    recheck = {"old_text": "- [rule] Re-check [[#^compass]] at dusk.\n", "new_text": ""}
    edit = {
        "action": "replace_text", "note": home, "why": "The rule moved to another page.",
        "unlinked_reason": "A checklist kept on its own.",
    }

    def line(position):
        # Each edit changes the page, so the line's reference is read again first.
        return _tool(mcp, "read_page", {"page": home, "part": "units"})["units"][position]["unit_ref"]

    with principal.request_scope(principal.owner_principal(surface="mcp")):
        refused = _tool(mcp, "edit_note", {**edit, **compass})
        # Two pairs take the multi-edit route; the page's own link leaves in the same edit.
        both = _tool(mcp, "edit_note", {**edit, "edits": [compass, recheck], "retire_units": [line(0)]})
        retire_map = {**edit, "old_text": "- [rule] Carry a spare map. ^map\n", "new_text": "", "retire_units": [line(0)]}
        planned = _tool(mcp, "edit_note", {**retire_map, "preview": True})
        single = _tool(mcp, "edit_note", retire_map)
    refusal = json.dumps(refused["error"])
    assert refused["error"]["code"] == "REFERENCED_UNIT_CHANGED", refused
    # The page's own link stays in that edit, so the refusal names the page as well.
    assert "Compass, Night route link to" in refusal and "observations.move" in refusal, refusal
    # A preview names the same page before anything is saved.
    assert planned["links_broken"] == ["Night route"], planned
    assert planned["outcome"] == "Night route links to this line, so that link will point nowhere.", planned
    for retired in (both, single):
        assert "error" not in retired, retired
        assert retired["links_broken"] == ["Night route"] and retired["links_broken_count"] == 1, retired
        assert "Night route linked to this line" in retired["user_summary"], retired
        assert "observations.move" in retired["next_action"], retired


def test_page_read_expands_only_the_first_64_embeds_and_never_recurses(served, writer, monkeypatch):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the route and its citations.", puts=(
            write.PagePut(ALPHA, b"# Alpha\n\n- [rule] Use the north gate ![[Missing#^other]]. ^route\n"),
            write.PagePut(BETA, b"# Beta\n\n" + b"![[Alpha#^route]]\n" * 100),
        ),
    ))
    with principal.library_scope():
        expanded = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]
    assert expanded["state"] == "ready" and expanded["stopped"] == "embed_limit"
    assert len(expanded["items"]) == 64
    assert all(item["status"] == "found" and "![[Missing#^other]]" in item["markdown"] for item in expanded["items"])

    larger = "# Alpha\n\n- [rule] " + "check the étiquette " * 300 + "^route\n"
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Expand the route instructions.", puts=(write.PagePut(ALPHA, larger.encode()),),
    ))
    with principal.library_scope():
        expanded = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]
    item_sizes = [len(item["markdown"].encode("utf-8")) for item in expanded["items"]]
    assert expanded["stopped"] == "byte_limit" and len(item_sizes) < 64
    assert sum(item_sizes) <= 256 * 1024 < sum(item_sizes) + item_sizes[0]

    from evermatter.governance import egress

    arrival = "Knowledge Base/Notes/Arrival.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Add a visible instruction after the other citations.", puts=(
            write.PagePut(arrival, b"# Arrival\n\n- [rule] Enter the side gate. ^gate\n"),
            write.PagePut(BETA, b"# Beta\n\n" + b"![[Alpha#^route]]\n" * 64 + b"![[Arrival#^gate]]\n"),
        ),
    ))
    with monkeypatch.context() as scoped, principal.library_scope():
        scoped.setattr(egress, "restricted_release_filter", lambda _root, **_kwargs: lambda path: path != ALPHA)
        restricted = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]
        assert len(restricted["items"]) == 64
        assert restricted["items"][:-1] == [{"status": "missing"}] * 63
        assert "Enter the side gate." in restricted["items"][-1]["markdown"]


def _pier_lines(count, *, words="Check the lamp"):
    return "# Alpha\n\n" + "".join(f"- [rule] {words} {at}. ^line-{at}\n" for at in range(count))


def test_a_stopped_expansion_names_each_embed_that_it_does_not_show(stored, monkeypatch):  # noqa: F811
    """Ninety embeds, of other pages and of the page itself: the reply showed 64 and said no more than that it stopped."""
    from test_consolidated_tools import _build, _tool

    home, folder = "Knowledge Base/Notes/Observations/Compass.md", "Notes/Observations/Compass"
    embeds = [("Alpha", at) for at in range(60)] + [("", at) for at in range(10)] + [("Compass", at) for at in range(10)] + [
        (folder, at) for at in range(10, 20)]
    own = "".join(f"- [rule] Own rule {at}. ^line-{at}\n" for at in range(10))
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record the rules and a page that embeds them.", puts=(
                write.PagePut(ALPHA, _pier_lines(60).encode()),
                write.PagePut(home, (
                    "---\ntitle: The compass\ntype: insight\nexomem_id: 00000000-0000-4000-8000-000000000074\n---\n\n"
                    + _pier_lines(18, words="Hold the course") + "\n## Claim\n\n- id: turn\n\nTurn at dusk. ^line-18\n"
                    + "\n## Claim\n\n- id: line-19\n\nTurn at dawn.\n").encode()),
                write.PagePut(BETA, ("# Beta\n\n" + own + "\n" + "".join(
                    f"![[{page}#^line-{at}]]\n" for page, at in embeds)).encode()),
            ),
        ))
        projector.Projector(stored, run=lambda work: work(writer)).run_pass()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        expanded = _tool(mcp, "read_page", {"page": BETA, "options": {"expand_embeds": True}})["embeds"]
        assert expanded["stopped"] == "embed_limit" and len(expanded["items"]) == 64
        assert expanded["not_shown"] == 26
        assert expanded["not_shown_embeds"] == [
            {"page": page or BETA, "unit_ref": f"#^line-{at}"} for page, at in embeds[64:]]
        assert "read_page(page='<page>', options={'unit_ref': '<unit_ref>'})" in expanded["rest"]
        for (page, at), entry in zip(embeds[64:], expanded["not_shown_embeds"], strict=True):
            opened = _tool(mcp, "read_page", {"page": entry["page"], "options": {"unit_ref": entry["unit_ref"]}})
            assert opened["status"] == "found", (entry, opened)
            assert opened["parent"]["path"] == (home if page else BETA)
            words = {18: "Turn at dusk.", 19: "Turn at dawn."}.get(at, f"Hold the course {at}." if page else f"Own rule {at}.")
            assert words in opened["unit"]["content"], opened["unit"]


def test_an_expansion_that_stops_at_the_bytes_names_the_rest_and_a_whole_one_says_nothing(served, writer):  # noqa: F811
    from evermatter import unit_embeds

    def expand(count, *, words):
        write.commit(writer, write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "Record the rules and a page that embeds them.", puts=(
                write.PagePut(ALPHA, _pier_lines(count, words=words).encode()),
                write.PagePut(BETA, ("# Beta\n\n" + "".join(f"![[Alpha#^line-{at}]]\n" for at in range(count))).encode()),
            ),
        ))
        with principal.library_scope():
            return commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]

    whole = expand(64, words="Check the lamp")
    assert list(whole) == ["state", "items", "stopped"] and (len(whole["items"]), whole["stopped"]) == (64, None)
    cut = expand(60, words="check the étiquette " * 300)
    assert cut["stopped"] == "byte_limit" and 0 < len(cut["items"]) < 60
    assert cut["not_shown"] == 60 - len(cut["items"])
    assert [entry["unit_ref"] for entry in cut["not_shown_embeds"]] == [
        f"#^line-{at}" for at in range(len(cut["items"]), 60)]

    # Targets that are not there spend no place, until the most that one read looks up has been looked up.
    count = store_read.KEYS_PER_QUERY + 300
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Embed what is not there.", puts=(
            write.PagePut(BETA, ("# Beta\n\n" + "".join(f"![[Nowhere#^line-{at}]]\n" for at in range(count))).encode()),),
    ))
    with principal.library_scope():
        scanned = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]
    assert scanned["stopped"] == "scan_limit" and scanned["items"] == [{"status": "missing"}] * 64
    assert scanned["not_shown"] == count - 64
    assert [entry["unit_ref"] for entry in scanned["not_shown_embeds"]] == [
        f"#^line-{at}" for at in range(64, 64 + unit_embeds.NAMED_LIMIT)]
    assert f"names the first {unit_embeds.NAMED_LIMIT}" in scanned["rest"]


def test_an_embed_that_is_not_shown_looks_alike_when_its_page_is_withheld_or_missing(served, writer, monkeypatch):  # noqa: F811
    from evermatter.governance import egress

    sealed, absent = "Knowledge Base/Notes/Sealed.md", "Knowledge Base/Notes/Absent.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the rules and a page that embeds them.", puts=(
            write.PagePut(ALPHA, _pier_lines(70).encode()),
            write.PagePut(sealed, b"# Sealed\n\n- [rule] Keep this shut. ^shut\n"),
            write.PagePut(BETA, ("# Beta\n\n" + "".join(f"![[Alpha#^line-{at}]]\n" for at in range(64))
                                 + "![[Sealed#^shut]]\n![[Absent#^shut]]\n![[Alpha#^line-64]]\n").encode()),
        ),
    ))

    def expanded():
        with principal.library_scope():
            return commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]

    full = expanded()
    with monkeypatch.context() as scoped:
        scoped.setattr(egress, "restricted_release_filter", lambda _root, **_kwargs: lambda path: path != sealed)
        withheld = expanded()
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Delete the page.", deletes=(write.PageDelete(sealed),)))
    missing = expanded()
    assert json.dumps(withheld) == json.dumps(missing) == json.dumps(full)
    assert withheld["not_shown_embeds"] == [
        {"page": "Sealed", "unit_ref": "#^shut"}, {"page": "Absent", "unit_ref": "#^shut"}, {"page": "Alpha", "unit_ref": "#^line-64"}]
    assert sealed not in json.dumps(withheld) and absent not in json.dumps(withheld)


def test_a_block_that_moved_opens_by_the_name_that_a_page_still_writes(served, writer):  # noqa: F811
    destination = "Knowledge Base/Notes/Workshop.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the workshop rule.", puts=(
            write.PagePut(BETA, b"---\ntitle: Beta\n---\n\n# Beta\n\n- [rule] Keep the tools dry. ^shelf\n"),
            write.PagePut(destination, b"---\ntitle: Workshop\n---\n\n# Workshop\n\n- [rule] Label boxes. ^box\n"),
        ),
    ))
    with principal.library_scope():
        commands.op_observe_memory(
            served, destination, operation="move", unit_ref=context_refs.vault_ref(BETA) + "#shelf", reason="Keep them together.")
        opened = commands.read_memory_stored(served, "Beta", unit_ref="#^shelf")
        nothing = commands.read_memory_stored(served, "Beta", unit_ref="#^never")
    assert opened["parent"]["path"] == destination and opened["unit"]["content"] == "Keep the tools dry."
    assert nothing["status"] == "missing"


def test_page_edit_requires_explicit_retirement_to_drop_an_embedded_block_name(served, writer, monkeypatch):  # noqa: F811
    from evermatter import attention, audit
    from evermatter.governance import egress

    home = "Knowledge Base/Notes/Observations/Buoy.md"
    source = (
        b"---\ntitle: Buoy\ntype: insight\nstatus: active\n"
        b"exomem_id: b2a9b94e-902d-4720-877b-d5dd0f7862fa\n---\n\n# Buoy\n\n"
        b"## Claim\n- id: tide-marker\n- category: rule\n\nKeep the buoy clear. ^marked\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the buoy and its citation.", puts=(
            write.PagePut(home, source),
            write.PagePut(ALPHA, b"# Alpha\n\n[[Buoy#^marked]]\n"),
            write.PagePut(BETA, b"# Beta\n\n![[Buoy#^marked]]\n"),
        ),
    ))
    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, home).document.units
        edit = {"kind": "replace_string", "old_string": " ^marked", "new_string": ""}
        with pytest.raises(OpError, match="REFERENCED_UNIT_CHANGED") as refused:
            commands.op_edit_memory(served, home, "Remove the marker.", operation=edit)
        assert unit.unit_ref in str(refused.value)
        assert stored_body(served, home) == source
        preview = commands.op_edit_memory(
            served, home, "Remove the marker.", operation=edit, retire_units=[unit.unit_ref], validate_only=True,
        )["semantic"]
        reviewed = {
            **edit, "transition_token": preview["transition_token"],
            "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
            "relation_review_reason": "The marker has no independent semantic relation.",
        }
        commands.op_edit_memory(served, home, "Remove the marker.", operation=reviewed, retire_units=[unit.unit_ref])
        expanded = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]
        [finding] = list(audit._unit_referrer_findings(served, owner=True))
        with monkeypatch.context() as scoped:
            scoped.setattr(egress, "full_release_among", lambda _root, paths: frozenset(paths) - {BETA})
            [visible] = list(audit._unit_referrer_findings(served, owner=False))
            assert visible.meta["referring_pages"] == {"paths": [ALPHA], "total": 1, "continuation": None}
            scoped.setattr(egress, "full_release_among", lambda _root, paths: frozenset(paths) - {ALPHA, BETA})
            assert not list(audit._unit_referrer_findings(served, owner=False))
        assert b" ^marked" not in stored_body(served, home)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Remove a referring page.", deletes=(write.PageDelete(ALPHA),),
        ))
        [remaining] = audit._unit_referrer_findings(served, owner=True)
        assert remaining.paths == [BETA]
        report = attention.attention(served, categories=[audit.RELATIONSHIP_ORPHAN], record_surfacing=False)
        [item] = [item for item in report.items if item.path == home]
        repaired = commands.op_maintain_memory(
            served, mode="unit-reference-resolve", review_ref=item.ref, item_version=item.fingerprint,
            choice="restore", target_unit_ref=unit.unit_ref, why="Restore the buoy marker.",
        )
        restored = commands.read_memory_stored(served, BETA, expand_embeds=True)["embeds"]
        assert not list(audit._unit_referrer_findings(served, owner=True))
    assert expanded["items"] == [{"status": "missing"}]
    assert finding.path == home and finding.meta["unit_fragment"] == "^marked"
    assert finding.meta["referring_pages"]["paths"] == [ALPHA, BETA]
    assert repaired["resolved"] and restored["items"][0]["unit_ref"] == unit.unit_ref
    with monkeypatch.context() as scoped, principal.library_scope():
        scoped.setattr(egress, "restricted_release_filter", lambda _root, **_kwargs: lambda path: path != BETA)
        preview = commands.op_edit_memory(
            served, home, "Remove the marker.", operation=edit, validate_only=True,
        )["semantic"]
        committed = commands.op_edit_memory(
            served, home, "Remove the marker.",
            operation={
                **edit, "transition_token": preview["transition_token"],
                "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
                "relation_review_reason": "The marker has no independent semantic relation.",
            },
        )
    with principal.library_scope():
        [owner_item] = audit._unit_referrer_findings(served, owner=True)
    assert BETA not in json.dumps(committed)
    assert owner_item.paths == [BETA]


def test_same_page_supersession_is_a_hard_reference_but_a_saved_locator_is_soft(served, writer):  # noqa: F811
    home = "Knowledge Base/Notes/Observations/Lamp.md"
    original = (
        b"---\ntitle: Lamp\ntype: insight\nstatus: active\n"
        b"exomem_id: 71a986c7-7569-471d-a01f-cb1505ca3b4e\n---\n\n# Lamp\n\n"
        b"- [rule] Use the old lamp. ^lamp-old\n- [rule] Check the lens.\n"
        b"\n## Claim\n- id: lamp-current\n- category: rule\n- relations: supersedes: [[#^lamp-old]]\n"
        b"\nUse the new lamp.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the lamp rules.", puts=(write.PagePut(home, original),),
    ))
    with principal.library_scope():
        old, soft, _ = semantic_index.selected_parent_index_state(served, home).document.units
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Save a separate reference.", puts=(
                write.PagePut(ALPHA, f"# Alpha\n\nSaved locator: {soft.unit_ref}\n".encode()),
            ),
        ))
        edit = {"kind": "replace_string", "old_string": "- [rule] Use the old lamp. ^lamp-old\n", "new_string": ""}
        with pytest.raises(OpError, match="REFERENCED_UNIT_CHANGED"):
            commands.op_edit_memory(served, home, "Remove the old rule.", operation=edit)
        assert stored_body(served, home) == original

        # The exact retirement allows the referenced removal. The soft locator needs no retirement.
        for text, retirement in ((edit["old_string"], [old.unit_ref]), ("- [rule] Check the lens.\n", None)):
            change = {**edit, "old_string": text}
            preview = commands.op_edit_memory(
                served, home, "Remove an old observation.", operation=change, retire_units=retirement,
                validate_only=True,
            )["semantic"]
            reviewed = {
                **change, "transition_token": preview["transition_token"],
                "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
                "relation_review_reason": "Removing an old observation adds no relation.",
            }
            commands.op_edit_memory(served, home, "Remove an old observation.", operation=reviewed,
                                    retire_units=retirement)
        assert b"[[#^lamp-old]]" in stored_body(served, home)
        assert b"Use the old lamp." not in stored_body(served, home)
        assert b"Check the lens." not in stored_body(served, home)
        assert soft.unit_ref.encode() in stored_body(served, ALPHA)


@pytest.mark.parametrize("page_target", [False, True])
def test_page_edit_requires_retire_units_to_drop_a_stored_relationship_source(served, writer, page_target):  # noqa: F811
    from evermatter import attention, audit

    home = "Knowledge Base/Notes/Observations/Lantern.md"
    line = "- [rule] Keep the lantern dry. ^lantern\n"
    raw = f"# Lantern\n\n{line}".encode()
    source = relationships.UnitIdentity("lantern-unit", home, "lantern")
    target = relationships.UnitIdentity("route-unit", BETA, "route")
    edge = relationships.Relationship(
        "lantern-edge", source.id, "supports", target_page_path=BETA if page_target else None,
        target_unit_id=None if page_target else target.id,
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the lantern rule and its relationship.", puts=(
            write.PagePut(home, raw), write.PagePut(BETA, b"# Beta\n\n- [rule] Check the route. ^route\n"),
        ), relationship_change=relationships.Change(actor="owner", identities=(source, target), added=(edge,)),
    ))
    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, home).document.units
        edit = {"kind": "replace_string", "old_string": line, "new_string": "The lantern is in storage.\n"}
        with pytest.raises(OpError, match="REFERENCED_UNIT_CHANGED"):
            commands.op_edit_memory(served, home, "Remove the old rule.", operation=edit)
        assert stored_body(served, home) == raw
        preview = commands.op_edit_memory(
            served, home, "Retire the old rule.", operation=edit, retire_units=[unit.unit_ref], validate_only=True,
        )["semantic"]
        commands.op_edit_memory(
            served, home, "Retire the old rule.", operation={
                **edit, "transition_token": preview["transition_token"],
                "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
                "relation_review_reason": "The replacement adds no relationship.",
            }, retire_units=[unit.unit_ref],
        )
        assert line.encode() not in stored_body(served, home)
        assert rows(served, "SELECT id FROM store_relationships WHERE retired_revision IS NULL") == [(edge.id,)]
        report = attention.attention(served, categories=[audit.RELATIONSHIP_ORPHAN], record_surfacing=False)
        [item] = [item for item in report.items if item.path == home]
        commands.op_maintain_memory(
            served, mode="unit-reference-resolve", review_ref=item.ref, item_version=item.fingerprint,
            choice="retire", why="The lantern rule no longer applies.",
        )
    assert rows(served, "SELECT id FROM store_relationships WHERE retired_revision IS NULL") == []


def test_observe_move_rewrites_visible_referrers_and_preserves_relationship_identity(served, writer, monkeypatch):  # noqa: F811
    from evermatter import attention, audit, unit_moves
    from evermatter.governance import lifecycle
    from evermatter.move_file import MoverView

    destination = "Knowledge Base/Notes/Workshop.md"
    read_only = "Knowledge Base/Notes/Guide.md"
    hidden = "Knowledge Base/Notes/Private route.md"
    stable = relationships.UnitIdentity("shelf-unit", BETA, "shelf")
    source = b"---\ntitle: Beta\n---\n\n# Beta\n\n- [rule] Keep the tools dry. ^shelf\n"
    referrer = b"# Guide\n\n![[Beta#^shelf]]\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the workshop rule and references.", puts=(
            write.PagePut(BETA, source),
            write.PagePut(ALPHA, b"# Alpha\n\nSee [[Beta#^shelf|the shelf rule]].\n"),
            write.PagePut(read_only, referrer),
            write.PagePut(hidden, referrer),
            write.PagePut(destination, b"---\ntitle: Workshop\n---\n\n# Workshop\n\n- [rule] Label boxes. ^shelf\n"),
        ), relationship_change=relationships.Change(
            actor="owner", identities=(stable,),
            added=(relationships.Relationship("shelf-link", stable.id, "supports", target_page_path=ALPHA),),
        ),
    ))
    (served / "Knowledge Base/_access.yaml").write_text("readonly:\n  - Notes/Guide.md\n")
    with principal.library_scope():
        old = context_refs.vault_ref(BETA) + "#shelf"
        with monkeypatch.context() as scoped:
            scoped.setattr(unit_moves, "mover_view", lambda _root: MoverView(
                visible=lambda path: path != hidden, restricted=True, limited=False,
            ))
            scoped.setenv("EVERMATTER_UNIT_MOVE_MAX_REFERRERS", "1")
            with pytest.raises(OpError, match="UNIT_MOVE_TOO_WIDE") as refused:
                commands.op_observe_memory(
                    served, destination, operation="move", unit_ref=old, reason="Keep workshop rules together.",
                )
            assert refused.value.details["referring_pages"] == 2
            assert stored_body(served, BETA) == source
            scoped.setenv("EVERMATTER_UNIT_MOVE_MAX_REFERRERS", "2")
            result = commands.op_observe_memory(
                served, destination, operation="move", unit_ref=old, reason="Keep workshop rules together.",
            )
        unit = commands.read_memory_stored(served, BETA, unit_ref=old)
        embedded = commands.read_memory_stored(served, read_only, expand_embeds=True)["embeds"]
        hidden_embed = commands.read_memory_stored(served, hidden, expand_embeds=True)["embeds"]
        [finding] = list(audit._unit_referrer_findings(served, owner=True))
    assert result["unchanged_referrers"] == [read_only]
    anchor = result["unit_ref"].split("#", 1)[1]
    assert anchor != "shelf"
    assert unit["parent"]["path"] == destination and unit["unit"]["content"] == "Keep the tools dry."
    assert b"Keep the tools dry." not in stored_body(served, BETA)
    assert f"Workshop#^{anchor}|the shelf rule".encode() in stored_body(served, ALPHA)
    assert stored_body(served, read_only) == referrer and embedded["items"][0]["unit_ref"] == result["unit_ref"]
    assert stored_body(served, hidden) == referrer and hidden_embed["items"][0]["unit_ref"] == result["unit_ref"]
    assert finding.path == BETA and finding.meta["referrer_kind"] == "alias"
    assert finding.meta["referring_pages"]["paths"] == [read_only, hidden]
    with principal.library_scope():
        report = attention.attention(served, categories=[audit.RELATIONSHIP_ORPHAN], record_surfacing=False)
        [item] = [item for item in report.items if item.path == BETA]
        continuation = json.dumps(["alias", BETA, "^shelf", read_only])
        args = {"mode": "item", "ref": item.ref, "continuation": continuation}
        assert commands.op_review_memory(served, **args)["referring_pages"]["paths"] == [hidden]
        with monkeypatch.context() as deletion:
            deletion.setattr(lifecycle, "tombstoned_paths", lambda _root: frozenset({destination}))
            assert not list(audit._unit_referrer_findings(served, owner=True))
            with pytest.raises(OpError, match="REVIEW_ITEM_NOT_FOUND"):
                commands.op_review_memory(served, **args)
        retained = stored_body(served, BETA)
        conflicting = retained + b"\n- [rule] Use the upper shelf. ^shelf\n"
        with pytest.raises(OpError, match="DUPLICATE_SEMANTIC_ANCHOR"):
            semantic_writes.preflight_existing(served, path=BETA, after_source=conflicting.decode(), operation="edit")
        assert stored_body(served, BETA) == retained
        write.commit(writer, write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "Import an outside block name.", puts=(write.PagePut(BETA, conflicting),),
        ))
        [conflict] = audit._unit_referrer_findings(served, owner=True)
        assert conflict.meta["referrer_kind"] == "alias-conflict"
        fresh_page = commands.read_memory_stored(served, BETA, units=True)
        assert "Use the upper shelf." in fresh_page["body"]
        assert old not in {item["unit_ref"] for item in fresh_page["units"]}
        saved = commands.read_memory_stored(served, BETA, unit_ref=old)
        assert saved["parent"]["path"] == destination
        assert saved["unit"]["content"] == "Keep the tools dry."
        assert commands.read_memory_stored(
            served, read_only, expand_embeds=True,
        )["embeds"]["items"][0]["unit_ref"] == result["unit_ref"]
        parse = semantic_index.current_parent_index_state
        changed = False

        def parse_before_another_save(root, path, **kwargs):
            nonlocal changed
            state = parse(root, path, **kwargs)
            if state.path == BETA and not changed:
                changed = True
                write.commit(writer, write.StoreChange(
                    write.Origin.OUTSIDE_EDITOR, "Save another line.", puts=(
                        write.PagePut(BETA, conflicting + b"\nKeep the door clear.\n"),
                    ),
                ))
            return state

        with monkeypatch.context() as racing:
            racing.setattr(semantic_index, "current_parent_index_state", parse_before_another_save)
            racing_read = commands.read_memory_stored(served, BETA, units=True)
        assert changed and old not in {item["unit_ref"] for item in racing_read["units"]}
    assert rows(served, """
        SELECT edge.source_unit_id, unit.parent_path, unit.anchor FROM store_relationships AS edge
        JOIN store_unit_ids AS unit ON edge.source_unit_id = unit.id WHERE edge.retired_revision IS NULL
    """) == [(stable.id, destination, anchor)]


def test_a_new_unit_skips_the_saved_name_of_an_identical_moved_unit(served, writer):  # noqa: F811
    home = "Knowledge Base/Notes/Observations/Dispatch.md"
    source = (
        b"---\ntitle: Dispatch\ntype: insight\nstatus: active\n"
        b"exomem_id: 8d451d20-4363-428a-be40-6091b57d90f4\n---\n\n# Dispatch\n\n"
        b"- [rule] Read the shift log. ^shift-log\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the dispatch pages.", puts=(
            write.PagePut(home, source),
            write.PagePut(BETA, b"---\ntitle: Beta\n---\n\n# Beta\n\n- [rule] Check the dispatch light. ^earlier\n"),
        ),
    ))
    arguments = dict(
        path=home, category="rule", content="Check the dispatch light.", reason="Record a dispatch rule.",
    )
    with principal.library_scope():
        first = commands.op_observe_memory(served, operation="validate", **arguments)
        [(revision, digest)] = rows(served, "SELECT revision, sha256 FROM store_pages WHERE path = ?", BETA)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Retain the address of the earlier identical rule.",
            puts=(write.PagePut(BETA, stored_body(served, BETA)),),
            expect={BETA: write.Expect(revision=revision, sha256=digest)},
            anchor_landings=(unit_anchors.AnchorLanding.proposed(
                first["unit_ref"], BETA, "earlier", None, require_projected=False,
            ),),
        ))
        preview = commands.op_observe_memory(served, operation="validate", **arguments)
        new = commands.op_observe_memory(
            served, operation="add", transition_token=preview["semantic"]["transition_token"],
            relation_disposition="reviewed_none", relation_review_hash=preview["semantic"]["relation_review_hash"],
            relation_review_reason="The dispatch rule introduces no typed relation.", **arguments,
        )
        first_read = commands.read_memory_stored(served, home, unit_ref=first["unit_ref"])
        new_read = commands.read_memory_stored(served, home, unit_ref=new["unit_ref"])
    assert new["unit_ref"] == preview["unit_ref"] and new["unit_ref"] != first["unit_ref"]
    assert first_read["parent"]["path"] == BETA and first_read["unit"]["anchor"] == "earlier"
    assert new_read["parent"]["path"] == home


def test_insert_after_an_unanchored_unit_keeps_the_placement_reference(served, writer):  # noqa: F811
    home = "Knowledge Base/Notes/Observations/Route.md"
    source = (
        b"---\ntitle: Route\ntype: insight\nstatus: active\n---\n\n# Route\n\n"
        b"- [rule] Check the gate.\n- [rule] Open the route.\n"
        b"\n## Claim\n- category: rule\n- id: west-path\n\nTake the west path.\n"
        b"\n## Claim\n- category: rule\n- id: east-path\n- relations: supersedes: [[#^west-path]]\n"
        b"\nTake the east path.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the route.", puts=(write.PagePut(home, source),),
    ))
    with principal.library_scope():
        before, *_ = semantic_index.selected_parent_index_state(served, home).document.units
        inserted = commands.op_observe_memory(
            served, home, operation="insert", unit_ref=before.unit_ref, category="rule",
            content="Check the hinges.", reason="Keep the steps in order.",
        )
        kept = commands.read_memory_stored(served, home, unit_ref=before.unit_ref)
        first, second, third, *_ = semantic_index.selected_parent_index_state(served, home).document.units
    assert [first.content, second.content, third.content] == [
        "Check the gate.", "Check the hinges.", "Open the route.",
    ]
    assert second.unit_ref == inserted["unit_ref"]
    assert first.unit_ref != before.unit_ref and kept["unit"]["content"] == first.content


def test_a_referrer_continuation_recounts_current_visible_paths(served, writer, monkeypatch):  # noqa: F811
    from evermatter import attention, audit
    from evermatter.governance import egress

    paths = [f"Knowledge Base/Notes/Tide Reference {index:02d}.md" for index in range(55)]
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a referenced tide rule.", puts=(
            write.PagePut(BETA, b"# Beta\n\n- [rule] Check the tide. ^tide\n"),
            *(write.PagePut(path, b"# Tide reference\n\n![[Beta#^tide]]\n") for path in paths),
        ),
    ))
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Import an editor removal.",
        puts=(write.PagePut(BETA, b"# Beta\n\nThe tide table is current.\n"),),
    ))
    with principal.library_scope():
        report = attention.attention(served, categories=[audit.RELATIONSHIP_ORPHAN], record_surfacing=False)
        [item] = [item for item in report.items if item.path == BETA]
        first = item.reasons[0]["meta"]["referring_pages"]
        assert first["paths"] == paths[:50] and first["total"] == 55
        args = {"mode": "item", "ref": item.ref, "continuation": first["continuation"]}
        second = commands.op_review_memory(served, **args)["referring_pages"]
        assert second == {"paths": paths[50:], "total": 55, "continuation": None}

    withheld = {paths[0], paths[-1]}
    monkeypatch.setattr(egress, "full_release_among", lambda _root, paths: frozenset(paths) - withheld)
    with principal.request_scope(principal.most_restrictive_principal(surface="mcp")):
        second = commands.op_review_memory(served, **args)["referring_pages"]
        assert second == {"paths": paths[50:-1], "total": 53, "continuation": None}
        withheld.add(BETA)
        with pytest.raises(OpError, match="REVIEW_ITEM_NOT_FOUND"):
            commands.op_review_memory(served, **args)


@pytest.mark.parametrize("binding", ["unanchored", "current", "detached", "both", "authored-link"])
def test_attach_a_detached_embed_to_another_unit_without_losing_its_reference(served, writer, binding):  # noqa: F811
    from evermatter import attention, audit

    referrer = b"# Alpha\n\n![[Beta#^chart]]\n"
    if binding == "authored-link":
        referrer += b"\n[[Beta#^route]]\n"
    target_anchor = b"" if binding == "unanchored" else b" ^route"
    before = b"---\ntitle: Beta\n---\n\n# Beta\n\n- [rule] Bring the chart. ^chart\n- [rule] Check the route." + target_anchor + b"\n"
    current = relationships.UnitIdentity("route-unit", BETA, "route")
    detached = relationships.UnitIdentity("chart-unit", BETA, "chart")
    identities = ()
    edges = ()
    if binding in ("current", "both", "authored-link"):
        identities = (current,)
        edges = (relationships.Relationship("route-edge", current.id, "supports", target_page_path=ALPHA),)
    if binding in ("detached", "both"):
        identities += (detached,)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the route.", puts=(
            write.PagePut(ALPHA, referrer), write.PagePut(BETA, before),
        ), relationship_change=relationships.Change(actor="owner", identities=identities, added=edges),
    ))
    remaining = before.replace(b"- [rule] Bring the chart. ^chart\n", b"")
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Remove the first rule in the editor.",
        puts=(write.PagePut(BETA, remaining),),
    ))
    with principal.library_scope():
        report = attention.attention(served, categories=[audit.RELATIONSHIP_ORPHAN], record_surfacing=False)
        [item] = [item for item in report.items if item.path == BETA]
        [target] = semantic_index.selected_parent_index_state(served, BETA).document.units
        repair = dict(mode="unit-reference-resolve", review_ref=item.ref, item_version=item.fingerprint,
            choice="attach", target_unit_ref=target.unit_ref, why="The route rule owns this reference.",
        )
        if binding in ("both", "authored-link"):
            refusal = "UNIT_REPAIR_TARGET_NAMED" if binding == "both" else "REFERENCED_UNIT_CHANGED"
            with pytest.raises(OpError, match=refusal):
                commands.op_maintain_memory(served, **repair)
            assert stored_body(served, BETA) == remaining
            return
        commands.op_maintain_memory(served, **repair)
        result = commands.read_memory_stored(served, ALPHA, expand_embeds=True)["embeds"]
        retained = commands.read_memory_stored(served, BETA, unit_ref=target.unit_ref)
    assert stored_body(served, ALPHA) == referrer
    assert result["items"][0]["unit_ref"].endswith("#chart")
    assert result["items"][0]["unit_ref"] == retained["unit"]["unit_ref"]
    if binding == "current":
        assert unit_anchors.lookup(served, target.unit_ref) == relationships.UnitIdentity(current.id, BETA, "chart")
        assert rows(served, "SELECT source_unit_id FROM store_relationships WHERE retired_revision IS NULL") == [(current.id,)]
    if binding == "detached":
        assert unit_anchors.lookup(served, target.unit_ref) == detached


def test_attach_after_page_id_backfill_keeps_the_saved_unit_address(served, writer):  # noqa: F811
    from evermatter import attention, audit, memory_refs

    source = relationships.UnitIdentity("guide-unit", ALPHA, "guide")
    detached = relationships.UnitIdentity("chart-unit", BETA, "chart")
    original = b"---\ntitle: Beta\n---\n\n# Beta\n\n- [rule] Bring the chart. ^chart\n- [rule] Check the route. ^route\n"
    referrer = b"# Alpha\n\n- [rule] Read the guide. ^guide\n\n![[Beta#^chart]]\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the route and guide.", puts=(
            write.PagePut(ALPHA, referrer), write.PagePut(BETA, original),
        ), relationship_change=relationships.Change(
            actor="owner", identities=(source, detached),
            added=(relationships.Relationship("guide-to-chart", source.id, "supports", detached.id),),
        ),
    ))
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Remove the chart rule in the editor.",
        puts=(write.PagePut(BETA, original.replace(b"- [rule] Bring the chart. ^chart\n", b"")),),
    ))
    with principal.library_scope():
        parent = memory_refs.backfill_ids(served, dry_run=False)["assigned_refs"][BETA]
        report = attention.attention(served, categories=[audit.RELATIONSHIP_ORPHAN], record_surfacing=False)
        [item] = [item for item in report.items if item.path == BETA]
        saved = parent + "#route"
        commands.op_maintain_memory(
            served, mode="unit-reference-resolve", review_ref=item.ref, item_version=item.fingerprint,
            choice="attach", target_unit_ref=saved, why="The route rule owns this reference.",
        )
        retained = commands.read_memory_stored(served, BETA, unit_ref=saved)
        [embed] = commands.read_memory_stored(served, ALPHA, expand_embeds=True)["embeds"]["items"]
    assert retained["unit"]["unit_ref"] == embed["unit_ref"] == parent + "#chart"
    assert unit_anchors.lookup(served, saved) == relationships.UnitIdentity(detached.id, BETA, "chart", parent)
    assert rows(served, "SELECT target_unit_id FROM store_relationships WHERE retired_revision IS NULL") == [(detached.id,)]


def test_retire_a_detached_reference_keeps_authored_embed_and_records_edge_retirement(served, writer):  # noqa: F811
    from evermatter import attention, audit

    source = relationships.UnitIdentity("road-rule", ALPHA, "road")
    target = relationships.UnitIdentity("lamp-rule", BETA, "lamp")
    referring_text = b"# Alpha\n\n- [rule] Check the road. ^road\n\n![[Beta#^lamp]]\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the lamp rule.",
        puts=(write.PagePut(ALPHA, referring_text), write.PagePut(BETA, b"# Beta\n\n- [rule] Light the lamp. ^lamp\n")),
        relationship_change=relationships.Change(
            actor="owner", identities=(source, target),
            added=(relationships.Relationship("link-to-lamp", source.id, "supports", target.id),),
        ),
    ))
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Remove the lamp rule.", puts=(write.PagePut(BETA, b"# Beta\n\nUse a lantern.\n"),),
    ))
    with principal.library_scope():
        # The embed and the stored edge share a display item. Rollback must still see the stored id.
        [endpoint] = audit._check_relationship_orphans(served, stored_only=True)
        assert endpoint.meta["unit_id"] == target.id
        report = attention.attention(served, categories=[audit.RELATIONSHIP_ORPHAN], record_surfacing=False)
        [item] = [item for item in report.items if item.path == BETA]
        commands.op_maintain_memory(
            served, mode="unit-reference-resolve", review_ref=item.ref, item_version=item.fingerprint,
            choice="retire", why="The lamp rule no longer applies.",
        )
        result = commands.read_memory_stored(served, ALPHA, expand_embeds=True)["embeds"]
    assert stored_body(served, ALPHA) == referring_text and result["items"] == [{"status": "missing"}]
    assert rows(served, "SELECT reason FROM store_relationship_history WHERE action = 'retire' AND relationship_id = ?",
                "link-to-lamp") == [("The lamp rule no longer applies.",)]


def test_duplicate_fold_moves_unit_edges_and_aliases_and_compensation_restores_them(served, writer):  # noqa: F811
    from test_curation_execution import _apply, _propose

    from evermatter import curation, memory_refs

    kept = "Knowledge Base/Sources/Session/Original.md"
    copy = "Knowledge Base/Sources/Session/Copy.md"
    kept_id = "2cb24272-84a2-4593-8474-79d84b411bc1"
    copy_id = "082e59a7-bfb4-4738-b324-fd32b8f5511c"
    content = "## Capture\n\n- [rule] Check the lamp. ^lamp\n"
    sources = {
        path: (
            f"---\ntype: source\nexomem_id: {identity}\ntitle: {title}\nsource_type: session\n"
            f"captured: 2026-01-01\ningested_into: []\ntags: []\n---\n\n# {title}\n\n{content}"
        ).encode() for path, identity, title in ((kept, kept_id, "Original"), (copy, copy_id, "Copy"))
    }
    copy_ref = memory_refs.memory_ref(copy_id)
    old = relationships.UnitIdentity("duplicate-lamp", copy, "lamp", copy_ref)
    saved_ref = f"{copy_ref}#unit-{'1' * 64}"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record two Source filings.",
        puts=tuple(write.PagePut(path, body) for path, body in sources.items()),
        relationship_change=relationships.Change(
            actor="owner", identities=(old,),
            added=(relationships.Relationship("original-lamp-edge", old.id, "supports", target_page_path=ALPHA),),
            aliases=(unit_anchors.AliasRebinding(saved_ref, None, old.id),),
        ),
    ))
    with principal.library_scope():
        proposed = _propose(served, {
            "step_id": "same-filing", "kind": "fold-duplicate", "args": {
                "canonical": {"path": kept, "expected_hash": vault_files.content_hash(sources[kept].decode())},
                "copy": {"path": copy, "expected_hash": vault_files.content_hash(sources[copy].decode())},
                "why": "The Source filings contain the same capture.",
            },
        })
        completed = _apply(served, proposed)
        assert completed["phase"] == "completed"
        current = unit_anchors.lookup(served, saved_ref)
        assert current.parent_path == kept and current.anchor == "lamp"
        assert unit_anchors.lookup(served, copy_ref + "#lamp") == current
        assert rows(served, "SELECT source_unit_id FROM store_relationships WHERE retired_revision IS NULL") == [(current.id,)]

        compensation = curation.propose_compensation(served, run_id=proposed["run_id"])
        undone = curation.apply_compensation(
            served, run_id=proposed["run_id"], plan_id=compensation["plan_id"],
            expected_plan_fingerprint=compensation["plan_fingerprint"], why="Keep the separate filing.",
        )
    assert undone["phase"] == "compensated"
    assert unit_anchors.lookup(served, saved_ref) == old and unit_anchors.lookup(served, copy_ref + "#lamp") is None
    assert rows(served, "SELECT source_unit_id FROM store_relationships WHERE retired_revision IS NULL") == [(old.id,)]
    assert {path: stored_body(served, path) for path in sources} == sources


def test_promoting_an_embedded_compact_unit_keeps_the_obsidian_name(served, writer):  # noqa: F811
    home = "Knowledge Base/Notes/Observations/Signal.md"
    original = (
        b"---\ntitle: Signal\ntype: insight\nstatus: active\n---\n\n# Signal\n\n"
        b"- [rule] Check the tide. ^signal\n"
        b"\n## Claim\n- category: rule\n- id: dock-old\n\nUse the west dock.\n"
        b"\n## Claim\n- category: rule\n- id: dock-current\n- relations: supersedes: [[#^dock-old]]\n"
        b"\nUse the east dock.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the signal.", puts=(write.PagePut(home, original),),
    ))
    with principal.library_scope():
        old = semantic_index.selected_parent_index_state(served, home).document.units[0]
        commands.op_observe_memory(served, path=BETA, operation="embed", unit_ref=old.unit_ref)
        referrer = stored_body(served, BETA)
        result = commands.op_observe_memory(
            served, path=home, operation="update", unit_ref=old.unit_ref, category="rule",
            kind="claim", content="Check the spring tide.", reason="Make the tide rule explicit.",
        )
        updated = commands.read_memory_stored(served, path=home, unit_ref=old.unit_ref)
    assert result["unit_ref"] == old.unit_ref
    assert updated["unit"]["block_names"] == ["signal"]
    assert b"Check the spring tide. ^signal\n" in stored_body(served, home)
    assert stored_body(served, BETA) == referrer
    links = epistemic_graph.EpistemicGraphIndex(served).unit_links(home, incoming=True).links
    assert [(link.fragment, link.resolution) for path, link in links if path == BETA and link.embed] == [
        ("^signal", "unit"),
    ]


LIFECYCLE_PAGE = "Knowledge Base/Notes/Insights/Tide.md"
LIFECYCLE_PAGE_ID = "00000000-0000-4000-8000-000000000321"


def _page_with_a_lifecycle_record(served, writer, *, related, path=LIFECYCLE_PAGE, note_type="insight"):  # noqa: F811
    """A page past the activation boundary whose observations left its lifecycle record.

    A page with a link needs no relation review; one without records a reviewed-none decision.
    """
    activation_manifest.ensure_manifest(served)
    page = (
        f"---\ntitle: Tide\ntype: {note_type}\nstatus: active\nexomem_id: {LIFECYCLE_PAGE_ID}\n"
        "updated: 2026-07-15\nproject: public-project\n---\n\n# Tide\n\n"
        + ("The dock is described in [[Dock]].\n\n" if related else "")
        + "## Observations\n\n- [rule] Check the tide.\n- [rule] Inspect the dock.\n"
    )
    puts = [write.PagePut(path, page.encode())]
    if related:
        puts.append(write.PagePut(
            "Knowledge Base/Notes/Insights/Dock.md",
            b"---\ntitle: Dock\ntype: insight\nstatus: active\n"
            b"exomem_id: 00000000-0000-4000-8000-000000000322\nupdated: 2026-07-15\n---\n\n# Dock\n",
        ))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Save a page with a lifecycle record.", puts=tuple(puts),
    ))
    _observe_with_its_review(served, "Moor the boat.", related=related, path=path)
    reviewed = stored_body(served, path)
    with principal.library_scope():
        commands.op_observe_memory(served, path=path, category="rule", content="Wash the deck.")
    assert relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID) is not None
    return reviewed


def _observe_with_its_review(served, content, *, related, path=LIFECYCLE_PAGE):  # noqa: F811
    """An observation as a caller makes it: validated first, with the review that an unlinked page needs."""
    proposal = {"path": path, "category": "rule", "content": content}
    with principal.library_scope():
        preview = commands.op_observe_memory(served, **proposal, operation="validate")["semantic"]
        review = {} if related else {
            "relation_disposition": "reviewed_none", "relation_review_hash": preview["transition_hash"],
            "relation_review_reason": "No honest relation exists for this observation",
        }
        return commands.op_observe_memory(
            served, **proposal, operation="add", transition_token=preview["transition_token"], **review,
        )


def _anchor_every_unit(served, writer, monkeypatch, *, who=None, path=LIFECYCLE_PAGE):  # noqa: F811
    """Run the background anchor writer over the page's units, as the store thread does for a served page."""
    from evermatter.collection_store import edit_back

    project = projector.Projector(served, run=lambda work: work(writer))
    assert project.run_pass().held == 0
    with principal.library_scope():
        units = [unit for unit in semantic_index.selected_parent_index_state(
            served, path).document.units if unit.anchor is None]
    assert len(units) == 2, "the two seeded observations are the unanchored ones"
    who = who or principal.owner_principal()
    inbox = unit_anchors.AnchorInbox()
    inbox.offer(tuple(unit_anchors.AnchorRequest(unit.unit_ref, who, time.time(), None) for unit in units))
    assert unit_anchors.persist(inbox, writer)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    for request in unit_anchors.pending(writer.connection, time.time()):
        unit_anchors.run(writer, request, unit_anchors.prepare(served, request, who, time.time()))
    return units


@pytest.mark.parametrize("related", [True, False], ids=["a linked page", "a page with a standing review"])
def test_an_observation_commits_on_a_page_whose_anchors_the_background_writer_added(served, writer, monkeypatch, related):  # noqa: F811
    """Defect: the anchor writer rewrote the page without its lifecycle record, so every later observation
    on that page was refused inside the commit."""
    _page_with_a_lifecycle_record(served, writer, related=related)

    units = _anchor_every_unit(served, writer, monkeypatch)

    assert all(unit_anchors.lookup(served, unit.unit_ref) for unit in units)
    with principal.library_scope():
        commands.op_observe_memory(served, path=LIFECYCLE_PAGE, category="rule", content="Log the tide table.")
    assert b"Log the tide table." in stored_body(served, LIFECYCLE_PAGE)


@pytest.mark.parametrize("denied_artifact", ["slot", "carried decision"])
def test_an_anchor_preserves_lifecycle_state_denied_to_its_original_saver(
    served, writer, monkeypatch, public_matter_writer, denied_artifact,  # noqa: F811
):
    from evermatter.governance import connector_boundary, egress

    _, authenticate = public_matter_writer
    _page_with_a_lifecycle_record(served, writer, related=denied_artifact == "slot")
    slot = relation_review.lifecycle_prepared_path(served, LIFECYCLE_PAGE_ID)
    page_before = stored_body(served, LIFECYCLE_PAGE)
    prepared_before, _ = vault_files.read_guarded_bytes(served, slot)
    prior = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    if denied_artifact == "carried decision":
        assert prior.decision_reference is None and prior.carried_from is not None
        relative = prior.carried_from
    else:
        relative = prior.reference
    scope = served / "Knowledge Base/_Governance/scopes/private.yaml"
    policy_before = scope.read_text(encoding="utf-8")
    _deny_paths(served, relative)
    who = authenticate("limited")
    with principal.request_scope(who):
        assert egress.quick_page_visible(served, LIFECYCLE_PAGE)
        connector_boundary.require_write(served, LIFECYCLE_PAGE, content=page_before)

    units = _anchor_every_unit(served, writer, monkeypatch, who=who)

    assert all(unit_anchors.lookup(served, unit.unit_ref) is None for unit in units)
    assert stored_body(served, LIFECYCLE_PAGE) == page_before
    assert vault_files.read_guarded_bytes(served, slot)[0] == prepared_before

    # The same client can anchor and carry the admitted record once its scope allows the slot.
    scope.write_text(policy_before, encoding="utf-8")
    _anchor_every_unit(served, writer, monkeypatch, who=who)
    assert all(unit_anchors.lookup(served, unit.unit_ref) for unit in units)
    after = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    assert after.after_source_hash != prior.after_source_hash
    assert after.carried_from == prior.carried_from


def test_anchoring_carries_an_exact_review_whose_lifecycle_slot_was_removed(served, writer, monkeypatch):  # noqa: F811
    reviewed = _page_with_a_lifecycle_record(served, writer, related=False)
    prior = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    assert prior.carried_from is not None
    # A previous reconcile can leave immutable decisions after removing their stale slot.
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Preserve the review for restored bytes.",
        puts=(write.PagePut(LIFECYCLE_PAGE, reviewed),), deletes=(write.PageDelete(prior.reference),),
    ))
    assert relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID) is None

    units = _anchor_every_unit(served, writer, monkeypatch)

    assert all(unit_anchors.lookup(served, unit.unit_ref) for unit in units)
    anchored = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    assert anchored is not None and anchored.carried_from == prior.carried_from


def test_anchoring_rejects_an_admitted_history_alias_but_ignores_the_same_denied_alias(
    served, writer, monkeypatch, public_matter_writer,  # noqa: F811
):
    _, authenticate = public_matter_writer
    _page_with_a_lifecycle_record(served, writer, related=True)
    before = stored_body(served, LIFECYCLE_PAGE)
    slot = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    alias = slot.reference.removesuffix("prepared.json") + "not-a-decision.json"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Restore an unsafe review artifact.", puts=(write.PagePut(alias, b"{}\n"),),
    ))

    units = _anchor_every_unit(served, writer, monkeypatch)

    assert all(unit_anchors.lookup(served, unit.unit_ref) is None for unit in units)
    assert stored_body(served, LIFECYCLE_PAGE) == before
    assert relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID) == slot

    _deny_paths(served, alias)
    who = authenticate("limited")
    units = _anchor_every_unit(served, writer, monkeypatch, who=who)
    assert all(unit_anchors.lookup(served, unit.unit_ref) for unit in units)
    assert stored_body(served, alias) == b"{}\n"


def test_stored_lifecycle_primary_authorization_does_not_grow_with_denied_history(
    served, writer, monkeypatch, public_matter_writer,  # noqa: F811
):
    from evermatter import vocabulary_auxiliaries
    from evermatter.governance import connector_boundary

    _, authenticate = public_matter_writer
    _page_with_a_lifecycle_record(served, writer, related=True)
    slot = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    directory = slot.reference.removesuffix("/prepared.json")
    _deny_paths(served, f"{directory}/0*.json")
    who = authenticate("limited")
    checks = 0
    real_require_write = connector_boundary.require_write

    def count_primary(root, path, **kwargs):
        nonlocal checks
        if path == LIFECYCLE_PAGE:
            checks += 1
        return real_require_write(root, path, **kwargs)

    monkeypatch.setattr(connector_boundary, "require_write", count_primary)
    with principal.request_scope(who):
        source, guard = vault_files.read_guarded_text(served, served / LIFECYCLE_PAGE)
        admission = vocabulary_auxiliaries.lifecycle_admission(
            served, primary_path=LIFECYCLE_PAGE, current_source=source, proposed_source=source,
            primary_guard=guard,
        )
        before = checks
        _, small_history, _ = relation_review._inspect_lifecycle_identity(served, LIFECYCLE_PAGE_ID, admission=admission)
        small_checks = checks - before

    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Restore withheld review history.",
        puts=tuple(write.PagePut(f"{directory}/{index:064x}.json", b"{}\n") for index in range(64)),
    ))
    with principal.request_scope(who):
        before = checks
        _, large_history, _ = relation_review._inspect_lifecycle_identity(served, LIFECYCLE_PAGE_ID, admission=admission)
        large_checks = checks - before

    assert small_history == large_history == ("prepared.json",)
    assert small_checks > 0
    assert large_checks == small_checks


@pytest.mark.parametrize("withheld_history", [False, True])
def test_withheld_history_does_not_change_a_scoped_writers_decision_limit(
    served, writer, public_matter_writer, withheld_history,  # noqa: F811
):
    from evermatter.vault_store import read

    _, authenticate = public_matter_writer
    _page_with_a_lifecycle_record(served, writer, related=True)
    slot = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    directory = slot.reference.removesuffix("/prepared.json")
    if withheld_history:
        with read.snapshot(served) as view:
            existing, _ = relation_review._stored_slot_names(view, directory, None)
        missing = relation_review._LIFECYCLE_MAX_DECISIONS - sum(name != "prepared.json" for name in existing)
        withheld = tuple(f"{directory}/{index:064x}.json" for index in range(missing))
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Restore older review history.",
            puts=tuple(write.PagePut(path, b"{}\n") for path in withheld),
        ))
    _deny_paths(served, f"{directory}/00000000*.json")
    who = authenticate("limited")
    before = stored_body(served, LIFECYCLE_PAGE)
    source = before.decode().replace("[[Dock]]", "the harbour guide")
    with principal.request_scope(who):
        preview = semantic_writes.preflight_existing(
            served, path=LIFECYCLE_PAGE, after_source=source, operation="edit", validate_only=True,
        )
        planned = semantic_writes.preflight_existing(
            served, path=LIFECYCLE_PAGE, after_source=source, operation="edit",
            transition_token=preview.transition_token, relation_disposition="reviewed_none",
            relation_review_hash=preview.transition_hash, relation_review_reason="The tide note names no subject.",
        )
        assert planned.requested_decision is not None
        semantic_writes.commit_existing(served, preflight=planned)
    assert b"the harbour guide" in stored_body(served, LIFECYCLE_PAGE)
    assert relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID) != slot


def test_anchor_rechecks_expiry_inside_publication(served, writer, monkeypatch):  # noqa: F811
    from contextlib import contextmanager
    from types import SimpleNamespace

    from evermatter.collection_store import edit_back

    _page_with_a_lifecycle_record(served, writer, related=True)
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    before = stored_body(served, LIFECYCLE_PAGE)
    with principal.library_scope():
        unit = next(unit for unit in semantic_index.selected_parent_index_state(
            served, LIFECYCLE_PAGE,
        ).document.units if unit.anchor is None)
    who = principal.owner_principal()
    now = time.time()
    expires = now + 30
    inbox = unit_anchors.AnchorInbox()
    inbox.offer((unit_anchors.AnchorRequest(unit.unit_ref, who, now, expires),))
    assert unit_anchors.persist(inbox, writer)
    (request,) = unit_anchors.pending(writer.connection, now + 1)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    prepared = unit_anchors.prepare(served, request, who, now + 1)
    assert isinstance(prepared, unit_anchors.PreparedAnchor)

    at = [now + 1]
    real_boundary = projector._holding_boundary

    @contextmanager
    def reaching_publication(root, operation, **kwargs):
        with real_boundary(root, operation, **kwargs) as boundary:
            if operation == "unit-anchor":
                at[0] = expires + 1
            yield boundary

    monkeypatch.setattr(projector, "_holding_boundary", reaching_publication)
    monkeypatch.setattr(unit_anchors, "time", SimpleNamespace(time=lambda: at[0], monotonic=time.monotonic))
    assert unit_anchors.run(writer, request, prepared) is None
    assert stored_body(served, LIFECYCLE_PAGE) == before
    assert unit_anchors.lookup(served, unit.unit_ref) is None


def _prepared_first_anchor(served, writer, monkeypatch):  # noqa: F811
    """Queue the page's first unanchored unit and prepare its anchor, as the detached reader does."""
    from evermatter.collection_store import edit_back

    _page_with_a_lifecycle_record(served, writer, related=True)
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    with principal.library_scope():
        units = [unit for unit in semantic_index.selected_parent_index_state(
            served, LIFECYCLE_PAGE).document.units if unit.anchor is None]
    who = principal.owner_principal()
    inbox = unit_anchors.AnchorInbox()
    inbox.offer((unit_anchors.AnchorRequest(units[0].unit_ref, who, time.time(), None),))
    assert unit_anchors.persist(inbox, writer)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    (request,) = unit_anchors.pending(writer.connection, time.time())
    prepared = unit_anchors.prepare(served, request, who, time.time())
    assert isinstance(prepared, unit_anchors.PreparedAnchor)
    return units, who, request, prepared


@pytest.mark.parametrize(("answer", "outcome"), [("UNAVAILABLE", "RETRY"), ("HIDDEN", "ENDED")])
def test_an_anchor_waits_out_a_visibility_check_that_could_not_read_its_store(
    served, writer, monkeypatch, answer, outcome,  # noqa: F811
):
    """Defect: a visibility check that could not read its store answered "not visible", and the anchor
    ended for good during a store outage. Only a page that is withheld ends it; an outage retries."""
    from evermatter.collection_store import edit_back
    from evermatter.governance import egress

    _page_with_a_lifecycle_record(served, writer, related=True)
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    with principal.library_scope():
        unit = next(unit for unit in semantic_index.selected_parent_index_state(
            served, LIFECYCLE_PAGE).document.units if unit.anchor is None)
    who = principal.owner_principal()
    inbox = unit_anchors.AnchorInbox()
    inbox.offer((unit_anchors.AnchorRequest(unit.unit_ref, who, time.time(), None),))
    assert unit_anchors.persist(inbox, writer)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    (request,) = unit_anchors.pending(writer.connection, time.time())
    monkeypatch.setattr(egress, "page_visibility", lambda *_args, **_kwargs: egress.PageVisibility[answer])

    assert unit_anchors.prepare(served, request, who, time.time()) is unit_anchors.Outcome[outcome]


def test_an_anchor_does_not_advance_history_while_another_page_holds_its_page_id(served, writer, monkeypatch):  # noqa: F811
    """Defect: a copy of the page took its page ID after the anchor writer read the page, and the anchor
    still carried the page's lifecycle history forward under an ID that two pages held."""
    units, _, request, prepared = _prepared_first_anchor(served, writer, monkeypatch)
    slot = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    page_before, slot_before = stored_body(served, LIFECYCLE_PAGE), stored_body(served, slot.reference)
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Copy the page in the editor.",
        puts=(write.PagePut("Knowledge Base/Notes/Insights/Tide copy.md", page_before),),
    ))

    assert unit_anchors.run(writer, request, prepared) is None

    assert stored_body(served, LIFECYCLE_PAGE) == page_before
    assert stored_body(served, slot.reference) == slot_before
    assert unit_anchors.lookup(served, units[0].unit_ref) is None
    assert rows(served, "SELECT attempts FROM store_unit_anchor_requests WHERE unit_ref = ?", request.unit_ref) == [(1,)]


def test_an_anchor_prepares_again_when_the_saver_queues_another_unit_of_the_page(served, writer, monkeypatch):  # noqa: F811
    """Defect: publication used the sibling requests it read at preparation, so a unit queued in between
    lost its address when the published anchors changed the page, and never got its anchor."""
    units, who, request, prepared = _prepared_first_anchor(served, writer, monkeypatch)
    page_before = stored_body(served, LIFECYCLE_PAGE)
    inbox = unit_anchors.AnchorInbox()
    inbox.offer((unit_anchors.AnchorRequest(units[1].unit_ref, who, time.time(), None),))
    assert unit_anchors.persist(inbox, writer)

    assert unit_anchors.run(writer, request, prepared) is None
    assert stored_body(served, LIFECYCLE_PAGE) == page_before
    for due in unit_anchors.pending(writer.connection, time.time()):
        unit_anchors.run(writer, due, unit_anchors.prepare(served, due, who, time.time()))

    assert all(unit_anchors.lookup(served, unit.unit_ref) for unit in units[:2])


def test_a_pending_anchor_ends_with_an_encoding_failure(
    served, writer, monkeypatch,  # noqa: F811
):
    """An anchor with no expiry must leave the retry queue when the page cannot be decoded."""
    from evermatter.collection_store import edit_back

    path = "Knowledge Base/Notes/Insights/Tide.md"
    original = (
        b"---\ntitle: Tide\ntype: insight\n---\n\n"
        b"## Observations\n\n- [rule] Check the tide.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Save an observation.", puts=(write.PagePut(path, original),),
    ))
    project = projector.Projector(served, run=lambda work: work(writer))
    project.run_pass()
    with principal.library_scope():
        (unit,) = semantic_index.selected_parent_index_state(served, path).document.units
    who = principal.owner_principal()
    inbox = unit_anchors.AnchorInbox()
    inbox.offer((unit_anchors.AnchorRequest(unit.unit_ref, who, time.time(), None),))
    assert unit_anchors.persist(inbox, writer)
    (request,) = unit_anchors.pending(writer.connection, now=time.time())
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    assert isinstance(
        unit_anchors.prepare(served, request, who, time.time()), unit_anchors.PreparedAnchor,
    )
    malformed = original + b"\xff"
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Save malformed page bytes.",
        puts=(write.PagePut(path, malformed),),
    ))
    project.run_pass()

    prepared = unit_anchors.prepare(served, request, who, time.time())
    unit_anchors.run(writer, request, prepared)

    assert unit_anchors.pending(writer.connection, now=time.time() + 301) == ()
    assert unit_anchors.figures(served, writer.connection)["invalid_encoding"] == 1
    assert stored_body(served, path) == malformed


@pytest.mark.parametrize("failure", [
    ValueError("WRITE_REFUSED: target is unavailable"),
    relation_review.RelationReviewError("RELATION_REVIEW_IO", "review artifact cannot be opened"),
], ids=["admission refused", "history unreadable"])
def test_only_an_admission_refusal_ends_an_anchor_request_in_preparation(
    served, writer, monkeypatch, failure,  # noqa: F811
):
    """Defect: preparation ended the request on any ValueError, so a passing failure to read the
    page's review history dropped the anchor for good, as if admission had refused the saver."""
    units, who, request, _ = _prepared_first_anchor(served, writer, monkeypatch)
    plan = semantic_writes.plan_anchor_lifecycle

    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(semantic_writes, "plan_anchor_lifecycle", fail)
    unit_anchors.run(writer, request, unit_anchors.prepare(served, request, who, time.time()))
    monkeypatch.setattr(semantic_writes, "plan_anchor_lifecycle", plan)

    attempts = rows(
        served, "SELECT attempts FROM store_unit_anchor_requests WHERE unit_ref = ?", request.unit_ref,
    )
    if isinstance(failure, relation_review.RelationReviewError):
        assert attempts == [(1,)]
        (due,) = unit_anchors.pending(writer.connection, time.time())
        unit_anchors.run(writer, due, unit_anchors.prepare(served, due, who, time.time()))
        assert unit_anchors.lookup(served, units[0].unit_ref)
    else:
        assert attempts == []
        assert unit_anchors.lookup(served, units[0].unit_ref) is None


@pytest.mark.parametrize("publication_check", [1, 2], ids=["entry", "completion"])
@pytest.mark.parametrize("operation", ["anchor", "observation"])
def test_publication_refuses_a_lifecycle_alias_admitted_after_planning(
    served, writer, monkeypatch, public_matter_writer, publication_check, operation,  # noqa: F811
):
    _, authenticate = public_matter_writer
    _page_with_a_lifecycle_record(served, writer, related=True)
    slot = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    page_before = stored_body(served, LIFECYCLE_PAGE)
    slot_before = stored_body(served, slot.reference)
    alias = slot.reference.removesuffix("prepared.json") + "not-a-decision.json"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Restore an unsafe review artifact.", puts=(write.PagePut(alias, b"{}\n"),),
    ))
    scope = served / "Knowledge Base/_Governance/scopes/private.yaml"
    policy_before = scope.read_text(encoding="utf-8")
    _deny_paths(served, alias)
    who = authenticate("limited")
    real_commit = batch.commit_batch
    checked = 0

    def admit_alias_during_publication(*args, **kwargs):
        validate = kwargs.get("validate_prepared_bindings")
        if validate is None:
            return real_commit(*args, **kwargs)

        def recheck():
            nonlocal checked
            checked += 1
            if checked == publication_check:
                scope.write_text(policy_before, encoding="utf-8")
            validate()

        kwargs["validate_prepared_bindings"] = recheck
        return real_commit(*args, **kwargs)

    monkeypatch.setattr(batch, "commit_batch", admit_alias_during_publication)
    if operation == "anchor":
        units = _anchor_every_unit(served, writer, monkeypatch, who=who)
        assert all(unit_anchors.lookup(served, unit.unit_ref) is None for unit in units)
    else:
        with principal.request_scope(who), pytest.raises(ValueError, match="^STALE_SEMANTIC_WRITE:"):
            commands.op_observe_memory(served, path=LIFECYCLE_PAGE, category="rule", content="Log the tide table.")

    assert checked == publication_check
    assert stored_body(served, LIFECYCLE_PAGE) == page_before
    assert stored_body(served, slot.reference) == slot_before


def test_a_withheld_note_type_does_not_bypass_anchor_admission(
    served, writer, monkeypatch, public_matter_writer,  # noqa: F811
):
    from test_note_type_registry import MEETING_TYPE

    from evermatter import note_types, semantic_contract
    from evermatter.governance import connector_boundary

    _, authenticate = public_matter_writer
    path = "Knowledge Base/Notes/Meetings/Tide.md"
    with principal.library_scope():
        inspected = commands.op_schema_memory(served, subject="note-types", operation="inspect")
        saved = commands.op_schema_memory(
            served, subject="note-types", operation="save", proposal={"upsert": {"meeting-note": MEETING_TYPE}},
            expected_hash=inspected["content_hash"], why="compile meeting outcomes",
        )
        assert saved["saved"]
    _page_with_a_lifecycle_record(served, writer, related=True, path=path, note_type="meeting-note")
    before = stored_body(served, path)
    slot = relation_review.lifecycle_prepared_path(served, LIFECYCLE_PAGE_ID)
    prior = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    _deny_paths(served, slot.relative_to(served).as_posix(), note_types.overlay_path(served).relative_to(served).as_posix())
    who = authenticate("limited")
    with principal.request_scope(who):
        connector_boundary.require_write(served, path, content=before)
        assert not semantic_contract.build_page_state(served, path, before.decode()).eligible_compiled

    units = _anchor_every_unit(served, writer, monkeypatch, who=who, path=path)

    assert all(unit_anchors.lookup(served, unit.unit_ref) is None for unit in units)
    assert stored_body(served, path) == before
    assert relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID) == prior


def test_reconcile_cleans_the_stale_record_that_the_anchor_writer_left(served, writer, monkeypatch):  # noqa: F811
    """A stale record on a page no later write touches is reconcile's to clean end to end."""
    _page_with_a_lifecycle_record(served, writer, related=False)
    # The writer as it was before it carried the record (the name is absent on a tree before that change).
    monkeypatch.setattr(semantic_writes, "plan_anchor_lifecycle", lambda *_args, **_kwargs: ((), (), None), raising=False)
    _anchor_every_unit(served, writer, monkeypatch)
    # The projector writes the anchored page's file, as it does in the service, where reconcile reads it.
    assert projector.Projector(served, run=lambda work: work(writer)).run_pass().projected == 1

    settled = reconcile.reconcile(served).as_dict()

    slot = relation_review.lifecycle_prepared_path(served, LIFECYCLE_PAGE_ID).relative_to(served).as_posix()
    assert settled["lifecycle_prepared_cleaned"] == [slot]


@pytest.mark.parametrize("related", [True, False], ids=["a linked page", "a page with a standing review"])
def test_a_write_replaces_the_stale_record_that_the_anchor_writer_left(served, writer, monkeypatch, related):  # noqa: F811
    """The anchor writer once rewrote a page without its lifecycle record. The page's next write replaces the
    record that matches neither side, so it takes the caller's write without a reconcile and leaves none behind."""
    _page_with_a_lifecycle_record(served, writer, related=related)
    # The writer as it was before it carried the record (the name is absent on a tree before that change).
    monkeypatch.setattr(semantic_writes, "plan_anchor_lifecycle", lambda *_args, **_kwargs: ((), (), None), raising=False)
    _anchor_every_unit(served, writer, monkeypatch)
    # The projector writes the anchored page's file, as it does in the service.
    assert projector.Projector(served, run=lambda work: work(writer)).run_pass().projected == 1

    _observe_with_its_review(served, "Log the tide table.", related=related)

    assert b"Log the tide table." in stored_body(served, LIFECYCLE_PAGE)
    assert projector.Projector(served, run=lambda work: work(writer)).run_pass().held == 0
    stored_text = stored_body(served, LIFECYCLE_PAGE).decode()
    slot = relation_review.load_lifecycle_prepared(served, LIFECYCLE_PAGE_ID)
    assert slot is not None
    assert slot.after_path == LIFECYCLE_PAGE
    assert slot.after_source_hash == vault_files.content_hash(stored_text)
    assert slot.after_fingerprint == semantic_contract.review_content_fingerprint(LIFECYCLE_PAGE_ID, stored_text)


_GAMES_LOG = "Knowledge Base/Notes/Games log.md"
_RULES_PAGE = "Knowledge Base/Notes/Profiles/Games.md"


def _games_pages(writer, *, rule_on_profile: bool):  # noqa: F811
    rule = "- [rule] Tactical cooperative play only. ^coop\n"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record the games pages.", puts=(
        write.PagePut(_GAMES_LOG, f"---\ntitle: Games log\n---\n\n# Games log\n\n{'' if rule_on_profile else rule}".encode()),
        write.PagePut(_RULES_PAGE, (
            f"---\ntitle: Games\ntype: profile\nstatus: draft\n---\n\n# Games\n\nShort sessions.\n\n{rule if rule_on_profile else ''}"
        ).encode()),
        write.PagePut(ALPHA, b"# Alpha\n\nSee [[Games#^coop|the co-op rule]] and [[Games log#^coop]].\n"),
    )))


def test_a_move_into_a_profile_commits_only_the_lines_its_preview_showed(served, writer):  # noqa: F811
    _games_pages(writer, rule_on_profile=False)
    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, _GAMES_LOG).document.units
        move = {"operation": "move", "unit_ref": unit.unit_ref, "reason": "Keep the rule with the profile."}
        with pytest.raises(Exception, match="PROFILE_PREVIEW_REQUIRED") as refused:
            commands.op_observe_memory(served, _RULES_PAGE, **move)
        assert "validate_only=true" in str(refused.value) and "edit_memory" not in str(refused.value)
        assert "next_action" in str(refused.value)
        before = stored_body(served, _RULES_PAGE)
        with pytest.raises(Exception, match="LIFECYCLE_TRANSITION_INVALID_TOKEN"):
            commands.op_observe_memory(served, _RULES_PAGE, **move, transition_token="")
        preview = commands.op_observe_memory(served, _RULES_PAGE, **move, validate_only=True)
        assert stored_body(served, _RULES_PAGE) == before
        added = {page["path"]: page["added"] for page in preview["pages"]}
        assert any("Tactical cooperative play only." in line for line in added[_RULES_PAGE])
        token = preview["transition_token"]
        unsigned = token.rsplit(".", 1)[0]
        with pytest.raises(OpError, match="LIFECYCLE_TRANSITION_INVALID_TOKEN"):
            commands.op_observe_memory(served, _RULES_PAGE, **move, transition_token=unsigned)
        assert stored_body(served, _RULES_PAGE) == before
        result = commands.op_observe_memory(served, _RULES_PAGE, **move, transition_token=token)
    assert b"Tactical cooperative play only." in stored_body(served, _RULES_PAGE)
    assert b"Tactical cooperative play only." not in stored_body(served, _GAMES_LOG)
    assert result["unit_ref"] == preview["unit_ref"]


def test_a_move_preview_that_adds_a_weak_relation_names_the_token_that_commits_it(served, writer):  # noqa: F811
    home, destination = "Knowledge Base/Notes/Insights/Co-op log.md", "Knowledge Base/Notes/Insights/Co-op rules.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record the pages.", puts=(
        write.PagePut(home, (
            b"---\ntitle: Co-op log\ntype: insight\nstatus: active\n---\n\n# Co-op log\n\n## Observations\n\n"
            b"- [rule] Tactical play only. ^coop\n- [fact] Keep one unit behind.\n\n"
            b"## Relations\n\n- mentions [[Co-op log#^coop]]\n"
        )),
        write.PagePut(destination, (
            b"---\ntitle: Co-op rules\ntype: insight\nstatus: active\n---\n\n# Co-op rules\n\n"
            b"## Observations\n\n- [fact] Two players at most.\n"
        )),
    )))
    move = {"operation": "move", "unit_ref": context_refs.vault_ref(home) + "#coop", "reason": "Keep the rule with the rules."}
    with principal.library_scope():
        preview = commands.op_observe_memory(served, destination, **move, validate_only=True)
        step = preview["semantic"]["next_action"]
        assert preview["semantic"]["weak_relations"]
        assert "`transition_token`" in step and "`review_token`" not in step
        result = commands.op_observe_memory(served, destination, **move, transition_token=preview["transition_token"])
    assert result["mutated"] is True


def test_profile_embed_preview_binds_the_authenticated_owner_client(served, writer):  # noqa: F811
    _games_pages(writer, rule_on_profile=False)
    owner = principal.owner_principal(surface="mcp")
    reader = replace(owner, client_binding=principal.ClientBinding("local", "reader"))
    other_client = replace(owner, client_binding=principal.ClientBinding("local", "other-client"))
    arguments = {
        "operation": "embed", "unit_ref": context_refs.vault_ref(_GAMES_LOG) + "#coop",
        "reason": "Quote the rule in the profile.",
    }
    before = stored_body(served, _RULES_PAGE)
    with principal.request_scope(reader):
        preview = commands.op_observe_memory(served, _RULES_PAGE, validate_only=True, **arguments)
    with principal.request_scope(other_client), pytest.raises(OpError, match="LIFECYCLE_TRANSITION_INVALID_TOKEN"):
        commands.op_observe_memory(served, _RULES_PAGE, transition_token=preview["transition_token"], **arguments)
    assert stored_body(served, _RULES_PAGE) == before
    record = write_intake.principal_record(reader)
    assert record is not None
    with write_intake.replay_scope(record) as replayed, principal.request_scope(replayed):
        result = commands.op_observe_memory(served, _RULES_PAGE, transition_token=preview["transition_token"], **arguments)
    assert result["mutated"] is True


def test_a_move_out_of_a_profile_keeps_the_unit_and_refuses_a_preview_its_pages_outdated(served, writer):  # noqa: F811
    _games_pages(writer, rule_on_profile=True)
    with principal.library_scope():
        old = context_refs.vault_ref(_RULES_PAGE) + "#coop"
        move = {"operation": "move", "unit_ref": old, "reason": "Keep rules in the log."}
        preview = commands.op_observe_memory(served, _GAMES_LOG, **move, validate_only=True)
        assert ALPHA in {page["path"] for page in preview["pages"]}
        # The added space changes the removed line even though the rewritten link stays identical.
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Edit the referrer.", puts=(
            write.PagePut(ALPHA, b"# Alpha\n\nSee [[ Games#^coop|the co-op rule]] and [[Games log#^coop]].\n"),
        )))
        with pytest.raises(Exception, match="LIFECYCLE_TRANSITION_MISMATCH"):
            commands.op_observe_memory(served, _GAMES_LOG, **move, transition_token=preview["transition_token"])
        preview = commands.op_observe_memory(served, _GAMES_LOG, **move, validate_only=True)
        commands.op_observe_memory(served, _GAMES_LOG, **move, transition_token=preview["transition_token"])
        moved = commands.read_memory_stored(served, _RULES_PAGE, unit_ref=old)
    assert b"Tactical cooperative play only." in stored_body(served, _GAMES_LOG)
    assert b"Tactical cooperative play only." not in stored_body(served, _RULES_PAGE)
    assert moved["parent"]["path"] == _GAMES_LOG


def test_an_embed_into_a_profile_follows_the_step_its_refusal_names(served, writer):  # noqa: F811
    _games_pages(writer, rule_on_profile=False)
    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, _GAMES_LOG).document.units
        embed = {"operation": "embed", "unit_ref": unit.unit_ref, "reason": "Cite it."}
        with pytest.raises(Exception, match="PROFILE_PREVIEW_REQUIRED") as refused:
            commands.op_observe_memory(served, _RULES_PAGE, **embed)
        assert "validate_only=true" in str(refused.value)
        preview = commands.op_observe_memory(served, _RULES_PAGE, **embed, validate_only=True)
        commands.op_observe_memory(served, _RULES_PAGE, **embed, transition_token=preview["transition_token"])
    assert preview["embed"].encode() in stored_body(served, _RULES_PAGE)


@pytest.mark.parametrize("operation", ["move", "embed"])
def test_a_relocation_cannot_offer_a_token_for_a_readonly_destination(served, writer, operation):  # noqa: F811
    _games_pages(writer, rule_on_profile=False)
    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, _GAMES_LOG).document.units
        access = served / "Knowledge Base/_access.yaml"
        access.write_text("readonly:\n  - Notes/Profiles/Games.md\n")
        with pytest.raises(OpError, match="UNIT_PAGE_NOT_WRITABLE"):
            commands.op_observe_memory(
                served, _RULES_PAGE, operation=operation, unit_ref=unit.unit_ref,
                reason="Keep the rule with the profile.", validate_only=True,
            )


def test_a_move_refuses_colliding_referrers_before_issuing_a_token(served, writer):  # noqa: F811
    _games_pages(writer, rule_on_profile=True)
    twins = ("Knowledge Base/Notes/Journal.md", "Knowledge Base/Notes/journal.md")
    incoming = b"# Journal\n\nSee [[Games#^coop]].\n"
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Import the journal files.",
        puts=tuple(write.PagePut(path, incoming) for path in twins),
    ))
    with principal.library_scope(), pytest.raises(OpError, match="batch destinations collide"):
        commands.op_observe_memory(
            served, _GAMES_LOG, operation="move", unit_ref=context_refs.vault_ref(_RULES_PAGE) + "#coop",
            reason="Keep rules in the log.", validate_only=True,
        )
    assert all(stored_body(served, path) == incoming for path in twins)


@pytest.mark.parametrize(("eol", "tail", "fits"), [
    (b"\n", b"", True), (b"\r\n", b"\r\n\r\n\r\n", True), (b"\n", b"\n", False),
], ids=["no-final-newline", "crlf-blank-tail", "over-budget"])
def test_same_page_profile_embed_previews_both_edits_when_they_fit(served, writer, monkeypatch, eol, tail, fits):  # noqa: F811
    source = b"---\ntitle: Games\ntype: profile\nstatus: draft\n---\n\n# Games\n\n"
    source += b"- [rule] Use a timer.\n\nTake a break between matches."
    source = source.replace(b"\n", eol) + tail
    if not fits:
        monkeypatch.setattr(unit_moves, "_PREVIEW_INPUT_CHARS", len(source))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Save the game rules.", puts=(write.PagePut(_RULES_PAGE, source),),
    ))
    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, _RULES_PAGE).document.units
        preview = commands.op_observe_memory(
            served, _RULES_PAGE, operation="embed", unit_ref=unit.unit_ref,
            reason="Quote the rule at the end of the page.", validate_only=True,
        )
    assert preview["pages_complete"] is fits
    if fits:
        [page] = preview["pages"]
        assert page["removed"][0] == "- [rule] Use a timer."
        assert page["added"][0].startswith("- [rule] Use a timer. ^")
        assert page["added"][-1] == preview["embed"]
        assert "Take a break between matches." not in (*page["removed"], *page["added"])
        if not tail:
            assert page["added"][1:] == ["", preview["embed"]]
    else:
        assert preview["pages"] == []
    guidance = preview["semantic"]["next_action"]
    assert "When `pages_complete` is false, say that some changes are missing" in guidance
    assert "only when the owner's latest message explicitly requests this exact change" in guidance
    assert "the owner confirms the resulting lines from a complete preview" in guidance
    assert preview["transition_token"] and stored_body(served, _RULES_PAGE) == source


def test_an_embed_commits_its_anchor_through_a_detached_projection(served, writer, tmp_path):  # noqa: F811
    home = "Knowledge Base/Notes/Weather.md"
    original = (
        b"---\ntitle: Weather\ntype: insight\nstatus: active\n"
        b"exomem_id: 00000000-0000-4000-8000-000000000082\n---\n\n"
        b"# Weather\n\n- [rule] Wait for clear skies.\n"
    )
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record the weather rule.", puts=(
        write.PagePut(home, original),
        write.PagePut(_RULES_PAGE, b"---\ntitle: Games\ntype: profile\nstatus: draft\n---\n\n# Games\n"),
    )))
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"Unrelated file.")
    (served / home).parent.mkdir(parents=True, exist_ok=True)
    (served / home).symlink_to(outside)

    with principal.library_scope():
        [unit] = semantic_index.selected_parent_index_state(served, home).document.units
        embed = {"operation": "embed", "unit_ref": unit.unit_ref, "reason": "Cite the weather rule."}
        preview = commands.op_observe_memory(served, _RULES_PAGE, **embed, validate_only=True)
        assert stored_body(served, home) == original
        commands.op_observe_memory(served, _RULES_PAGE, **embed, transition_token=preview["transition_token"])

    anchor = preview["embed"].partition("#^")[2].removesuffix("]]")
    assert anchor and f" ^{anchor}".encode() in stored_body(served, home)
    assert preview["embed"].encode() in stored_body(served, _RULES_PAGE)
    assert outside.read_bytes() == b"Unrelated file."


def test_a_relation_that_anchors_a_profile_line_commits_without_a_preview(served, writer):  # noqa: F811
    """Defect: the profile guard read every page a write plans, so a relation whose target needs an anchor on a
    profile was refused and sent to a preview that cannot write the anchor."""
    _games_pages(writer, rule_on_profile=True)
    insight = "Knowledge Base/Notes/Observations/Lamp report.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Add an unanchored rule and a report.", puts=(
        write.PagePut(_RULES_PAGE, stored_body(served, _RULES_PAGE) + b"\n- [rule] Light the lamp.\n"),
        write.PagePut(insight, (
            b"---\ntitle: Lamp report\ntype: insight\nstatus: active\n"
            b"exomem_id: 00000000-0000-4000-8000-000000000072\n---\n\n# Lamp report\n\n- [rule] Check the wick.\n"
        )),
    )))
    with principal.library_scope():
        units = semantic_index.selected_parent_index_state(served, _RULES_PAGE).document.units
        [lamp] = [unit for unit in units if unit.anchor is None]
        commands.op_observe_memory(
            served, insight, operation="add", category="rule", content="Keep the lamp lit at dusk.",
            relations=[{"kind": "supports", "target": f"[[Games#{lamp.unit_ref.partition('#')[2]}]]"}],
            reason="Link it.", relation_disposition="reviewed_none", relation_review_reason="A report kept on its own.",
        )
    assert b"Keep the lamp lit at dusk." in stored_body(served, insight)
    assert b"Light the lamp. ^" in stored_body(served, _RULES_PAGE)


@pytest.mark.parametrize("ceiling", [None, egress.LEVEL_NONE, egress.LEVEL_EXCERPT],
                         ids=["all-visible", "withheld-referrer", "excerpt-only-referrer"])
def test_public_mcp_moves_a_unit_out_of_a_profile_through_the_step_its_refusal_names(
    stored, monkeypatch, ceiling,  # noqa: F811
):
    from test_consolidated_tools import _build, _tool
    from test_governance_egress import write_rule, write_scope
    from test_vault_store_served import held_elsewhere

    unchanged = "Knowledge Base/Sources/Trail notes.md"
    unchanged_body = b"# Trail notes\n\nSee [[Games#^coop]].\n"
    final_phrase = b"faint orange trail marker"
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        _games_pages(writer, rule_on_profile=True)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Save an original referrer.", puts=(write.PagePut(unchanged, unchanged_body),),
        ))
        if ceiling == egress.LEVEL_EXCERPT:
            alpha = b"# Alpha\n\n" + b"An entry in the route diary. " * 200 + b"\n\n"
            alpha += b"See [[Games#^coop|the co-op rule]] near the " + final_phrase + b".\n"
            write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "Record a long referrer.", puts=(write.PagePut(ALPHA, alpha),),
            ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected
    if ceiling is not None:
        write_scope(stored, paths=ALPHA.removeprefix("Knowledge Base/"))
        write_rule(stored, audience="owner", ceiling=ceiling)
    before = {path: stored_body(stored, path) for path in (_RULES_PAGE, _GAMES_LOG, ALPHA, unchanged)}
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        if ceiling == egress.LEVEL_EXCERPT:
            excerpt = _tool(mcp, "read_page", {"page": ALPHA})
            assert excerpt["release_level"] == ceiling
            assert final_phrase.decode() not in json.dumps(excerpt)
        [unit] = _tool(mcp, "read_page", {"page": _RULES_PAGE, "part": "units"})["units"]
        call = {"operation": "observations.move",
                "arguments": {"path": _GAMES_LOG, "unit_ref": unit["unit_ref"], "reason": "Keep rules in the log."}}
        refused = _tool(mcp, "manage_memory", call)
        preview = _tool(mcp, "inspect_memory", call)
        assert preview["mutated"] is False
        assert {path: stored_body(stored, path) for path in before} == before
        shown = {_RULES_PAGE, _GAMES_LOG} if ceiling is not None else {_RULES_PAGE, _GAMES_LOG, ALPHA}
        assert {page["path"] for page in preview["pages"]} == shown
        assert preview["unchanged_referrers"] == [unchanged]
        assert preview["pages_complete"] is (ceiling is None)
        assert "transition_token" not in preview["semantic"]
        token = preview["transition_token"]
        if ceiling is None:
            with held_elsewhere(stored):
                while_busy = _tool(mcp, "inspect_memory", call)
            assert while_busy["pages"] == preview["pages"]
            token = while_busy["transition_token"]
        moved = _tool(mcp, "manage_memory", {**call, "arguments": {**call["arguments"], "transition_token": token}})
        [landed] = _tool(mcp, "read_page", {"page": _GAMES_LOG, "part": "units"})["units"]
    assert refused["error"]["code"] == "PROFILE_PREVIEW_REQUIRED" and "inspect_memory" in str(refused), refused
    assert "next_action" in str(refused)
    # The preview came from the read door, so its next step names the door that commits.
    assert "manage_memory" in preview["semantic"]["next_action"], preview
    assert "error" not in moved, moved
    if ceiling == egress.LEVEL_NONE:
        assert "Alpha" not in json.dumps(preview)
        assert "Alpha" not in json.dumps(moved)
    assert final_phrase.decode() not in json.dumps(preview)
    links = vault_files.find_body_wikilinks(stored_body(stored, ALPHA).decode())
    targets = [vault_files.split_wikilink_target(link.group()) for link in links]
    assert targets and all(page.rsplit("/", 1)[-1] == "Games log" and anchor == "#^coop" for page, anchor in targets)
    assert stored_body(stored, unchanged) == unchanged_body
    assert moved["unit_ref"] == landed["unit_ref"]
    assert unit_anchors.lookup(stored, unit["unit_ref"]).parent_path == _GAMES_LOG


def test_public_move_does_not_disclose_a_withheld_referrers_profile_type(stored, monkeypatch):  # noqa: F811
    from test_consolidated_tools import _build, _tool
    from test_governance_egress import write_rule, write_scope

    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        _games_pages(writer, rule_on_profile=False)
        source = stored_body(stored, _RULES_PAGE) + b"\nSee [[Games log#^coop]].\n"
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Save a profile link.", puts=(write.PagePut(_RULES_PAGE, source),),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected
    write_scope(stored, paths=_RULES_PAGE.removeprefix("Knowledge Base/"))
    write_rule(stored, audience="owner", ceiling=egress.LEVEL_NONE)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        [unit] = _tool(mcp, "read_page", {"page": _GAMES_LOG, "part": "units"})["units"]
        request = {"operation": "observations.move", "arguments": {
            "path": BETA, "unit_ref": unit["unit_ref"], "reason": "Move the rule to its new note.",
        }}
        preview = _tool(mcp, "inspect_memory", request)
        assert preview["pages_complete"] is False
        assert _RULES_PAGE not in json.dumps(preview)
        assert "This changes a profile page" not in json.dumps(preview)
        assert stored_body(stored, _RULES_PAGE) == source
        moved = _tool(mcp, "manage_memory", request)
    assert "error" not in moved, moved
    assert _RULES_PAGE not in json.dumps(moved)
    [link] = vault_files.find_body_wikilinks(stored_body(stored, _RULES_PAGE).decode())
    path, anchor = vault_files.split_wikilink_target(link.group())
    assert path.rsplit("/", 1)[-1] == "Beta" and anchor == "#^coop"


@pytest.mark.parametrize("primary", [None, "source", "destination"],
                         ids=["scrubbed-line", "source-revoked", "destination-revoked"])
def test_public_embed_preview_releases_only_admitted_changes(stored, monkeypatch, primary):  # noqa: F811
    from test_consolidated_tools import _build, _tool
    from test_governance_egress import write_rule, write_scope

    home = "Knowledge Base/Notes/Weather.md"
    sample = b"Authorization: Bearer " + b"sk-proj-9dQm2XvKpLzR4wTnBcYeF8aHgJ1sVuNiO0rEyMdA"
    before = (
        b"---\ntitle: Weather\ntype: insight\nstatus: active\n"
        b"exomem_id: 00000000-0000-4000-8000-000000000082\n---\n\n"
        b"# Weather\n\n- [rule] Wait for clear skies. " + sample + b"\n"
    )
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        _games_pages(writer, rule_on_profile=False)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record the weather rule.", puts=(write.PagePut(home, before),),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        [unit] = _tool(mcp, "read_page", {"page": home, "part": "units"})["units"]
        if primary:
            policy_path = home if primary == "source" else _RULES_PAGE
            cross_check = egress._withheld_cross_check

            def restrict_at_release(command, root, result, **kwargs):
                if command == "observe_memory" and "pages" in result:
                    write_scope(stored, paths=policy_path.removeprefix("Knowledge Base/"))
                    write_rule(stored, audience="owner", ceiling=egress.LEVEL_EXCERPT)
                return cross_check(command, root, result, **kwargs)

            monkeypatch.setattr(egress, "_withheld_cross_check", restrict_at_release)
        preview = _tool(mcp, "inspect_memory", {"operation": "observations.embed", "arguments": {
            "path": _RULES_PAGE, "unit_ref": unit["unit_ref"], "reason": "Cite the weather rule.",
        }})
    assert preview["mutated"] is False and stored_body(stored, home) == before
    assert preview["pages_complete"] is False
    assert sample.decode() not in json.dumps(preview)
    if primary:
        assert preview["pages"] == []
        assert not {"transition_token", "semantic", "unit_ref", "embed"}.intersection(preview)
        # The profile refusal sends the agent to this step, so a preview without one is a dead end.
        assert "can't be previewed here" in preview["next_action"]
    else:
        assert home in {page["path"] for page in preview["pages"]}
        assert "When `pages_complete` is false, say that some changes are missing" in preview["semantic"]["next_action"]
        assert "transition_token" not in preview["semantic"]
        assert preview["transition_token"]


def test_relocation_preview_keeps_the_whole_markdown_line_with_a_unicode_separator():
    path = "Knowledge Base/Notes/Route.md"
    before = "Bring a light.\u2028See [[Old#^route]]."
    after = "Bring a light.\u2028See [[New#^route]]."

    referrer, complete = unit_moves.changed_lines([(path, before + "\r\n", after + "\r\n")], referrers=(path,))
    assert complete and referrer == [{"path": path, "removed": [before], "added": [after]}]

    anchored = before + " ^route"
    embed = "![[Route#^route]]"
    same_page, complete = unit_moves.changed_lines(
        [(path, before, anchored + "\n\n" + embed + "\n")], same_page_append_at=len(anchored),
    )
    assert complete and same_page == [{"path": path, "removed": [before], "added": [anchored, "", embed]}]


def test_relocation_diff_omits_only_unprovable_rows(monkeypatch):
    repeated = [f"Line {index % 17}" for index in range(500)]
    amended = repeated[:]
    amended[0], amended[-1] = "First new link", "Last new link"
    old, new = "\n".join(repeated), "\n".join(amended)
    managed = "<!-- exomem-origin: hidden carrier -->"
    monkeypatch.setattr(unit_moves, "_PREVIEW_OUTPUT_CHARS", 128)
    rows, complete = unit_moves.changed_lines((
        ("Ambiguous.md", old, new),
        ("Origin.md", managed, managed + "\nNew line"),
        ("Malformed origin.md", "Before", "<!-- exomem-originX: hidden carrier -->"),
        ("Large.md", "Before", "A" * 256),
        ("Referrer.md", old, new),
    ), referrers={"Referrer.md"})
    assert complete is False
    assert rows == [{"path": "Referrer.md", "removed": [repeated[0], repeated[-1]],
                     "added": ["First new link", "Last new link"]}]
