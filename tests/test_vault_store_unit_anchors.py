"""An admitted reference save can offer a deferred unit anchor to the store."""

from __future__ import annotations

import json
import threading
import time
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

from exomem import (
    activation_manifest,
    commands,
    context_refs,
    epistemic_graph,
    lexstore,
    reconcile,
    relation_review,
    semantic_index,
    semantic_writes,
    served_context,
)
from exomem import vault as vault_files
from exomem.cli_ops import OpError
from exomem.collection_store import connection, runtime
from exomem.collection_store.writer import CollectionWriter
from exomem.governance import principal
from exomem.vault_store import batch, mode, projector, relationships, unit_anchors, write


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
    monkeypatch.setenv("EXOMEM_ACTIVATION_PACKET", "maps")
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
            WHERE a.old_ref = ?
        """, first.unit_ref)
        assert (saved, anchored_path) == (first.unit_ref, path)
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
    from exomem.collection_store import edit_back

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
    """, old.unit_ref)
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
    from exomem.governance import egress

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
    from exomem import attention, audit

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
        b"---\ntitle: Compass\ntype: insight\nstatus: active\n---\n\n# Compass\n\n"
        b"- [rule] Check the compass.\n"
    )
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record the navigation rule.", puts=(write.PagePut(home, source),),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected == 1
    monkeypatch.setenv("EXOMEM_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        page = _tool(mcp, "read_page", {"page": home, "part": "units"})
        assert "units" in page, page
        [before] = page["units"]
        result = _tool(mcp, "manage_memory", {
            "operation": "observations.embed",
            "arguments": {"path": BETA, "unit_ref": before["unit_ref"], "reason": "Show the navigation rule."},
        })
        assert "unit_ref" in result, result
        [after] = _tool(mcp, "read_page", {"page": home, "part": "units"})["units"]
        embedded = _tool(mcp, "read_page", {"page": BETA, "options": {"expand_embeds": True}})["embeds"]
        stale = _tool(mcp, "edit_note", {
            "action": "edit_observation", "note": home, "observation": before["unit_ref"],
            "category": before["category"], "text": "Check the compass and map.",
            "why": "Update the checklist.", "expected_revision": 0,
        })
        anchor = after["unit_ref"].partition("#")[2]
        removal = {
            "action": "replace_text", "note": home, "old_text": f" ^{anchor}", "new_text": "",
            "why": "Remove the block name.", "preview": True,
        }
        refused = _tool(mcp, "edit_note", removal)
        allowed = _tool(mcp, "edit_note", {**removal, "retire_units": [after["unit_ref"]]})
    assert result["unit_ref"] == after["unit_ref"] != before["unit_ref"]
    assert embedded["items"][0]["unit_ref"] == after["unit_ref"]
    assert stale["error"]["code"] == "STALE_PAGE_REVISION"
    assert refused["error"]["code"] == "REFERENCED_UNIT_CHANGED"
    assert "error" not in allowed, allowed
    assert unit_anchors.lookup(stored, before["unit_ref"]).anchor == anchor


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

    from exomem.governance import egress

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


def test_page_edit_requires_explicit_retirement_to_drop_an_embedded_block_name(served, writer, monkeypatch):  # noqa: F811
    from exomem import attention, audit
    from exomem.governance import egress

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
    from exomem import attention, audit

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
    from exomem import attention, audit, unit_moves
    from exomem.governance import lifecycle
    from exomem.move_file import MoverView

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
            scoped.setenv("EXOMEM_UNIT_MOVE_MAX_REFERRERS", "1")
            with pytest.raises(OpError, match="UNIT_MOVE_TOO_WIDE") as refused:
                commands.op_observe_memory(
                    served, destination, operation="move", unit_ref=old, reason="Keep workshop rules together.",
                )
            assert refused.value.details["referring_pages"] == 2
            assert stored_body(served, BETA) == source
            scoped.setenv("EXOMEM_UNIT_MOVE_MAX_REFERRERS", "2")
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
    from exomem import attention, audit
    from exomem.governance import egress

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
    from exomem import attention, audit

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
    from exomem import attention, audit, memory_refs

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
    from exomem import attention, audit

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

    from exomem import curation, memory_refs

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
    from exomem.collection_store import edit_back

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
    from exomem.governance import connector_boundary, egress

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
    from exomem import vocabulary_auxiliaries
    from exomem.governance import connector_boundary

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


@pytest.mark.parametrize("operation", ["anchor", "observation", "edit", "append", "overwrite", "attach"])
def test_denied_lifecycle_history_is_scanned_away_from_the_writer(stored, monkeypatch, operation):  # noqa: F811
    from exomem import access, attention, audit, mutation_lock, relation_review
    from exomem.collection_store import edit_back, preview
    from exomem.kbdir import managed_split
    from exomem.vault_store import read

    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        token = preview._BOUND.set((stored.resolve(), writer, False))
        try:
            _page_with_a_lifecycle_record(stored, writer, related=True)
            if operation == "attach":
                # A link that reached a unit before an editor removed it leaves a review item to repair.
                current = stored_body(stored, LIFECYCLE_PAGE)
                charted = current.replace(b"- [rule] Check the tide.\n", b"- [rule] Bring the chart. ^chart\n- [rule] Check the tide.\n")
                assert charted != current
                write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Post the chart rule.", puts=(
                    write.PagePut("Knowledge Base/Notes/Harbour.md", b"# Harbour\n\n![[Tide#^chart]]\n"),
                    write.PagePut(LIFECYCLE_PAGE, charted),
                )))
                projector.Projector(stored, run=lambda work: work(writer)).run_pass()
                write.commit(writer, write.StoreChange(
                    write.Origin.OUTSIDE_EDITOR, "Remove the chart rule in the editor.",
                    puts=(write.PagePut(LIFECYCLE_PAGE, current),),
                ))
            slot = relation_review.load_lifecycle_prepared(stored, LIFECYCLE_PAGE_ID)
            directory = slot.reference.removesuffix("/prepared.json")
            projector.Projector(stored, run=lambda work: work(writer)).run_pass()
            denied = tuple(f"{directory}/withheld-{index:04d}.json" for index in range(read.KEYS_PER_QUERY + 1))
            access.access_config_path(stored).write_text(
                "excluded:\n" + "".join(f"  - {managed_split(path)}\n" for path in denied), encoding="utf-8",
            )
            assert not access.is_indexable(stored, denied[0])
            write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "Restore several pages of withheld history names.",
                puts=tuple(write.PagePut(path, b"{}\n") for path in denied),
            ))
        finally:
            preview._BOUND.reset(token)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    census = relation_review._stored_slot_names
    scan_threads = []
    scanning, resume = threading.Event(), threading.Event()

    def scan(view, relative, admission):
        if relative == directory:
            # The census must hold neither the store thread nor the vault's mutation boundary.
            scan_threads.append(runtime.on_store_thread(stored) or mutation_lock.current_thread_holds_boundary())
            if operation != "anchor":
                scanning.set()
                assert resume.wait(10)
        return census(view, relative, admission)

    monkeypatch.setattr(relation_review, "_stored_slot_names", scan)
    with principal.library_scope():
        units = semantic_index.selected_parent_index_state(stored, LIFECYCLE_PAGE).document.units
        refs = tuple(unit.unit_ref for unit in units if unit.anchor is None)
    assert refs

    with store_thread(stored):
        if operation == "anchor":
            unit_anchors.hand_off(stored, refs, principal.owner_principal())
            _until(lambda: all(unit_anchors.lookup(stored, ref) for ref in refs), seconds=18)
        else:
            from concurrent.futures import ThreadPoolExecutor

            from test_vault_store_served import call, commit

            other_page = "Knowledge Base/Notes/Independent.md"
            arguments = {"path": LIFECYCLE_PAGE, "idempotency_key": "tide-table"}
            if operation == "observation":
                tool = "observe_memory"
                changed = "Log the tide table."
                arguments.update(category="rule", content=changed)
            elif operation == "edit":
                tool = "edit_memory"
                changed = "Read about the dock in"
                arguments.update(why="Clarify the dock reference.", operation={
                    "kind": "replace_string", "old_string": "The dock is described in", "new_string": changed,
                })
            elif operation == "append":
                tool = "manage_memory_file"
                changed = "The channel is clear."
                arguments.update(operation="append", content=f"\n{changed}\n")
            elif operation == "attach":
                tool = "maintain_memory"
                changed = "Check the tide. ^chart"
                with principal.library_scope():
                    report = attention.attention(stored, categories=[audit.RELATIONSHIP_ORPHAN], record_surfacing=False)
                    [item] = [item for item in report.items if item.path == LIFECYCLE_PAGE]
                [target] = [unit for unit in units if unit.content.startswith("Check the tide")]
                arguments = {
                    "idempotency_key": "tide-table", "mode": "unit-reference-resolve", "review_ref": item.ref,
                    "item_version": item.fingerprint, "choice": "attach", "target_unit_ref": target.unit_ref,
                    "why": "The tide rule owns the chart reference.",
                }
            else:
                tool = "manage_memory_file"
                changed = "Read about the dock in"
                source = stored_body(stored, LIFECYCLE_PAGE).decode().replace("The dock is described in", changed)
                arguments.update(operation="create", content=source, overwrite=True, allow_curated=True)
            with ThreadPoolExecutor(max_workers=2) as work:
                save = work.submit(call, stored, tool, **arguments)
                second = None
                try:
                    assert scanning.wait(8)
                    if operation == "observation":
                        server = runtime._server(stored)
                        wait_for_slot = server._condition.wait
                        waiting = threading.Event()
                        second_thread = []

                        def wait(seconds=None):
                            if threading.current_thread() in second_thread:
                                waiting.set()
                            return wait_for_slot(seconds)

                        def second_observation():
                            second_thread.append(threading.current_thread())
                            return call(stored, tool, **{
                                **arguments, "idempotency_key": "tide-log", "content": "Keep the next tide log.",
                            })

                        monkeypatch.setattr(server._condition, "wait", wait)
                        second = work.submit(second_observation)
                        assert waiting.wait(5)
                    commit(stored, puts=(write.PagePut(other_page, b"# Independent\n"),))
                    assert not save.done()
                finally:
                    resume.set()
                save.result(timeout=12)
                if second is not None:
                    second.result(timeout=12)
            bodies_after_first = stored_body(stored, LIFECYCLE_PAGE)
            scans_after_first = len(scan_threads)
            assert call(stored, tool, **arguments)["replayed"] is True
            assert len(scan_threads) == scans_after_first
            assert stored_body(stored, LIFECYCLE_PAGE) == bodies_after_first
            assert changed.encode() in bodies_after_first
            if operation == "observation":
                assert bodies_after_first.count(b"Keep the next tide log.") == 1
            assert stored_body(stored, other_page) == b"# Independent\n"

    assert scan_threads and not any(scan_threads)
    assert stored_body(stored, denied[0]) == b"{}\n"


def _served_page_with_a_lifecycle_record(stored):  # noqa: F811
    """The lifecycle page on a store-mode vault; returns the page identity's history directory."""
    from exomem.collection_store import preview

    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        token = preview._BOUND.set((stored.resolve(), writer, False))
        try:
            _page_with_a_lifecycle_record(stored, writer, related=True)
            projector.Projector(stored, run=lambda work: work(writer)).run_pass()
        finally:
            preview._BOUND.reset(token)
    slot = relation_review.load_lifecycle_prepared(stored, LIFECYCLE_PAGE_ID)
    return slot.reference.removesuffix("/prepared.json")


@pytest.mark.parametrize("operation", ["edit", "overwrite"])
def test_an_edit_lands_when_its_history_census_outlasts_the_second_it_stamped(
    stored, monkeypatch, operation,  # noqa: F811
):
    """Defect: each run of an untokened edit stamps the current second, and the census was keyed by
    the edit's bytes. A census that crossed a second made the next run ask for another census, and
    the third run refused the edit as stale although its history never changed."""
    import datetime as dt

    import yaml

    from exomem import temporal
    from exomem.collection_store import edit_back

    directory = _served_page_with_a_lifecycle_record(stored)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    real_now, elapsed = temporal.now, []

    def clock():
        # Each census of the page's history takes two seconds on this clock.
        return real_now() + dt.timedelta(seconds=2 * len(elapsed))

    monkeypatch.setattr(temporal, "now", clock)
    census = relation_review._stored_slot_names

    def slow_census(view, relative, admission):
        if relative == directory:
            elapsed.append(relative)
        return census(view, relative, admission)

    monkeypatch.setattr(relation_review, "_stored_slot_names", slow_census)
    changed = "Read about the dock in"
    if operation == "edit":
        tool, arguments = "edit_memory", {
            "path": LIFECYCLE_PAGE, "why": "Clarify the dock reference.", "operation": {
                "kind": "replace_string", "old_string": "The dock is described in",
                "new_string": changed,
            },
        }
    else:
        # Frontmatter passed apart from the body gets its `updated:` stamp on each run.
        _, frontmatter, body = stored_body(stored, LIFECYCLE_PAGE).decode().split("---\n", 2)
        fields = yaml.safe_load(frontmatter)
        del fields["updated"]
        tool, arguments = "manage_memory_file", {
            "operation": "create", "path": LIFECYCLE_PAGE, "frontmatter": fields, "overwrite": True,
            "allow_curated": True, "content": body.replace("The dock is described in", changed),
        }

    with store_thread(stored):
        call(stored, tool, idempotency_key="tide-table", **arguments)

    assert changed.encode() in stored_body(stored, LIFECYCLE_PAGE)


def test_history_that_changes_during_an_edits_census_is_not_published_over(
    stored, monkeypatch,  # noqa: F811
):
    """The census reads the history away from the writer, so the history can change before the edit
    publishes. Publication must see the change: an alias saved after the census refuses the edit."""
    from concurrent.futures import ThreadPoolExecutor

    from test_vault_store_served import commit

    from exomem.collection_store import edit_back

    directory = _served_page_with_a_lifecycle_record(stored)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    before = stored_body(stored, LIFECYCLE_PAGE)
    census = relation_review._stored_slot_names
    counted, resume = threading.Event(), threading.Event()

    def census_then_wait(view, relative, admission):
        names = census(view, relative, admission)
        if relative == directory and not counted.is_set():
            counted.set()
            assert resume.wait(10)
        return names

    monkeypatch.setattr(relation_review, "_stored_slot_names", census_then_wait)
    with store_thread(stored), ThreadPoolExecutor(max_workers=1) as work:
        edit = work.submit(
            call, stored, "edit_memory", path=LIFECYCLE_PAGE, idempotency_key="tide-table",
            why="Clarify the dock reference.", operation={
                "kind": "replace_string", "old_string": "The dock is described in",
                "new_string": "Read about the dock in",
            },
        )
        try:
            assert counted.wait(8)
            commit(stored, puts=(write.PagePut(f"{directory}/not-a-decision.json", b"{}\n"),))
        finally:
            resume.set()
        with pytest.raises(ValueError, match="RELATION_REVIEW_ALIAS"):
            edit.result(timeout=12)

    assert stored_body(stored, LIFECYCLE_PAGE) == before


def test_unrelated_commits_after_its_census_do_not_send_an_observation_back(
    stored, monkeypatch,  # noqa: F811
):
    """Defect: publication proved the census only while at most 64 audit rows were written anywhere
    since it ran. On a busy vault the observation went back for another census each run, and the
    third run refused it as stale although its history never changed."""
    from test_vault_store_served import commit

    from exomem.collection_store import edit_back

    directory = _served_page_with_a_lifecycle_record(stored)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    census, counted = relation_review._stored_slot_names, []

    def census_then_unrelated_commits(view, relative, admission):
        names = census(view, relative, admission)
        if relative == directory:
            counted.append(relative)
            if not runtime.on_store_thread(stored):
                ferries = (f"Knowledge Base/Notes/Ferry {len(counted)}-{n}.md" for n in range(65))
                commit(stored, puts=tuple(write.PagePut(path, b"# Ferry\n") for path in ferries))
        return names

    monkeypatch.setattr(relation_review, "_stored_slot_names", census_then_unrelated_commits)
    with store_thread(stored):
        call(stored, "observe_memory", path=LIFECYCLE_PAGE, idempotency_key="tide-log",
             category="rule", content="Log the tide table.")

    assert b"Log the tide table." in stored_body(stored, LIFECYCLE_PAGE)
    # Commits elsewhere in the vault leave the census proven: the history is counted once.
    assert len(counted) == 1


def test_history_that_changes_after_its_census_is_counted_again_inside_the_commit(
    stored, monkeypatch,  # noqa: F811
):
    """Defect: a change to the page's own history after its census sent the observation back for
    another census. A history that kept changing between runs made the third run refuse it as
    stale."""
    from test_vault_store_served import commit

    from exomem.collection_store import edit_back

    directory = _served_page_with_a_lifecycle_record(stored)
    slot = f"{directory}/prepared.json"
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    census, writer_side = relation_review._stored_slot_names, []

    def census_then_history_change(view, relative, admission):
        names = census(view, relative, admission)
        if relative == directory:
            writer_side.append(runtime.on_store_thread(stored))
            if not writer_side[-1]:
                # The same bytes again: the history's trail changes, its content does not.
                commit(stored, puts=(write.PagePut(slot, stored_body(stored, slot)),))
        return names

    monkeypatch.setattr(relation_review, "_stored_slot_names", census_then_history_change)
    with store_thread(stored):
        call(stored, "observe_memory", path=LIFECYCLE_PAGE, idempotency_key="tide-log",
             category="rule", content="Log the tide table.")

    assert b"Log the tide table." in stored_body(stored, LIFECYCLE_PAGE)
    # One census away from the writer, then one recount inside the commit, within its allowance.
    assert writer_side == [False, True]


def test_a_save_that_reads_its_history_first_records_one_successful_commit(
    stored, monkeypatch,  # noqa: F811
):
    """Defect: the yield that sends a save to read its history away from the writer was raised
    inside the commit metric, so each such save also recorded a failed commit."""
    from exomem.collection_store import edit_back

    _served_page_with_a_lifecycle_record(stored)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    outcomes, observe = [], semantic_writes._observe_write_ms

    def record(name, value_ms, labels):
        if name == "exomem_write_commit_ms":
            outcomes.append(labels["outcome"])
        observe(name, value_ms, labels)

    monkeypatch.setattr(semantic_writes, "_observe_write_ms", record)
    with store_thread(stored):
        call(stored, "observe_memory", path=LIFECYCLE_PAGE, idempotency_key="tide-log",
             category="rule", content="Log the tide table.")

    assert b"Log the tide table." in stored_body(stored, LIFECYCLE_PAGE)
    assert outcomes == ["ok"]


def test_a_page_with_no_lifecycle_history_saves_without_a_history_census(
    stored, monkeypatch,  # noqa: F811
):
    """Defect: every stable save in store mode went back once to count its history away from the
    writer, even when the page had no history to count, so its leaf ran twice."""
    from exomem.collection_store import edit_back

    page = (
        f"---\ntitle: Tide\ntype: insight\nstatus: active\nexomem_id: {LIFECYCLE_PAGE_ID}\n"
        "updated: 2026-07-15\nproject: public-project\n---\n\n# Tide\n\n"
        "The dock is described in [[Dock]].\n\n## Observations\n\n- [rule] Check the tide.\n"
    )
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        activation_manifest.ensure_manifest(stored)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Save the tide page.", puts=(
            write.PagePut(LIFECYCLE_PAGE, page.encode()),
            write.PagePut(
                "Knowledge Base/Notes/Insights/Dock.md",
                b"---\ntitle: Dock\ntype: insight\nstatus: active\n"
                b"exomem_id: 00000000-0000-4000-8000-000000000322\n"
                b"updated: 2026-07-15\n---\n\n# Dock\n",
            ),
        )))
        projector.Projector(stored, run=lambda work: work(writer)).run_pass()
    assert relation_review.load_lifecycle_prepared(stored, LIFECYCLE_PAGE_ID) is None
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
    collected, collect = [], semantic_writes._StoredHistoryRequest.collect

    def counted_collect(request):
        collected.append(request.key)
        return collect(request)

    monkeypatch.setattr(semantic_writes._StoredHistoryRequest, "collect", counted_collect)
    with store_thread(stored):
        call(stored, "observe_memory", path=LIFECYCLE_PAGE, idempotency_key="tide-log",
             category="rule", content="Log the tide table.")

    assert b"Log the tide table." in stored_body(stored, LIFECYCLE_PAGE)
    assert relation_review.load_lifecycle_prepared(stored, LIFECYCLE_PAGE_ID) is not None
    assert collected == []


@pytest.mark.parametrize("withheld_history", [False, True])
def test_withheld_history_does_not_change_a_scoped_writers_decision_limit(
    served, writer, public_matter_writer, withheld_history,  # noqa: F811
):
    from exomem.vault_store import read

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

    from exomem.collection_store import edit_back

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
    from exomem.collection_store import edit_back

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

    from exomem import note_types, semantic_contract
    from exomem.governance import connector_boundary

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


@pytest.mark.parametrize("related", [True, False], ids=["a linked page", "a page with a standing review"])
def test_reconcile_settles_a_page_that_the_anchor_writer_left_with_a_stale_record(served, writer, monkeypatch, related):  # noqa: F811
    """The anchor writer once rewrote a page without its lifecycle record. Reconcile is the governed route that
    settles such a page: it must clear the record, and the page must then take the caller's write."""
    _page_with_a_lifecycle_record(served, writer, related=related)
    # The writer as it was before it carried the record (the name is absent on a tree before that change).
    monkeypatch.setattr(semantic_writes, "plan_anchor_lifecycle", lambda *_args, **_kwargs: ((), (), None), raising=False)
    _anchor_every_unit(served, writer, monkeypatch)
    # The projector writes the anchored page's file, as it does in the service, where reconcile reads it.
    assert projector.Projector(served, run=lambda work: work(writer)).run_pass().projected == 1
    with pytest.raises(ValueError, match="LIFECYCLE_TRANSITION_STALE"):
        _observe_with_its_review(served, "Log the tide table.", related=related)

    settled = reconcile.reconcile(served).as_dict()

    slot = relation_review.lifecycle_prepared_path(served, LIFECYCLE_PAGE_ID).relative_to(served).as_posix()
    assert settled["lifecycle_prepared_cleaned"] == [slot]
    _observe_with_its_review(served, "Log the tide table.", related=related)
    assert b"Log the tide table." in stored_body(served, LIFECYCLE_PAGE)
