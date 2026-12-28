"""The store commits relationship history and projection work with its page changes."""

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import replace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import rows, stored, stored_body, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    commands,
    context_refs,
    context_views,
    curation,
    entity_types,
    epistemic_graph,
    find,
    held_operation,
    memory_refs,
    observe_memory,
    read_engine_unit_state,
    request_budget,
    reserved_paths,
    semantic_index,
    semantic_writes,
    session_units,
    unit_corrections,
    unit_edges,
    vault_portability,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.governance.principal import (
    ClientBinding,
    OriginSessionBinding,
    library_scope,
    request_scope,
)
from evermatter.vault_store import (
    derivation,
    held,
    importer,
    projector,
    relationship_files,
    relationships,
    write,
)
from evermatter.vault_store import read as store_read
from evermatter.vocabulary import registry as vocabulary_registry


def test_relationship_only_commit_queues_both_pages_without_changing_their_bytes(
    served, writer,  # noqa: F811
):
    first = b"# Alpha\n\n- [rule] Check the tide. ^tide\n"
    second = b"# Beta\n\n- [rule] Light the lamp. ^lamp\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the rules.",
        puts=(write.PagePut(ALPHA, first), write.PagePut(BETA, second)),
    ))
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    assert rows(served, "SELECT path FROM store_projection_queue") == []

    vault_module.batch_atomic_write(
        (), vault_root=served,
        _relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                        relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("edge-id", "tide-id", "supports", "lamp-id"),),
            reason="Link the two rules.",
        ),
    )

    assert stored_body(served, ALPHA) == first
    assert stored_body(served, BETA) == second
    [(source, target, revision)] = rows(
        served, "SELECT source_unit_id, target_unit_id, created_revision FROM store_relationships",
    )
    assert (source, target) == ("tide-id", "lamp-id")
    assert rows(served, "SELECT path, revision FROM store_projection_queue ORDER BY path") == [
        (ALPHA, revision), (BETA, revision),
    ]
    assert rows(served, "SELECT action, actor, reason FROM store_relationship_history") == [
        ("add", "owner", "Link the two rules."),
    ]
    projected = projector.Projector(served, run=lambda work: work(writer)).run_pass()
    assert not projected.deferred
    assert rows(served, "SELECT path FROM store_projection_queue") == []
    for path, source in ((ALPHA, first), (BETA, second)):
        raw = (served / path).read_bytes()
        assert relationship_files.strip_block(raw) == source
        assert b"Stored relationships" in raw
    artifact = served / relationship_files.path_for(ALPHA)
    with artifact.open("rb") as encoded:
        recovered = relationship_files.parse(encoded)
    assert recovered.relationships[0].id == "edge-id"
    assert recovered.target_units[0].anchor == "lamp"
    with library_scope(), pytest.raises(OpError, match="REFERENCED_UNIT_CHANGED.*#lamp"):
        semantic_writes.preflight_existing(
            served, path=BETA, after_source=second.decode().replace(" ^lamp", ""), operation="edit",
        )
    assert stored_body(served, BETA) == second


def test_a_stored_relationship_carries_its_unit_dates_and_is_history_once_the_unit_ended(
    served, writer,  # noqa: F811
):
    first = (
        b"# Alpha\n\n## Claim\n- category: rule\n- id: tide\n- until: 2020-06-30\n- until_precision: month\n\n"
        b"Check the tide.\n\n## Claim\n- category: rule\n- id: ebb\n- as_of: 2019-01-01\n"
        b"- as_of_precision: year\n\nCheck the ebb.\n"
    )
    second = b"# Beta\n\n- [rule] Light the lamp. ^lamp\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the rules.",
        puts=(write.PagePut(ALPHA, first), write.PagePut(BETA, second)),
    ))
    vault_module.batch_atomic_write(
        (), vault_root=served,
        _relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                        relationships.UnitIdentity("ebb-id", ALPHA, "ebb"),
                        relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("tide-edge", "tide-id", "supports", "lamp-id"),
                   relationships.Relationship("ebb-edge", "ebb-id", "supports", "lamp-id")),
            reason="Link the rules.",
        ),
    )

    with library_scope():
        ended = unit_edges.relationship_page(served, ALPHA, "tide").as_dict()["items"]
        current = unit_edges.relationship_page(served, ALPHA, "ebb").as_dict()["items"]

    assert [(item["id"], item["until"], item["until_precision"], item["history"]) for item in ended] == [
        ("tide-edge", "2020-06-30", "month", True),
    ]
    assert [(item["id"], item["as_of"], item["as_of_precision"], "history" in item) for item in current] == [
        ("ebb-edge", "2019-01-01", "year", False),
    ]


def test_a_relationship_commit_with_a_missing_end_leaves_page_and_identity_unchanged(
    stored, writer,  # noqa: F811
):
    original = stored_body(stored, ALPHA)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Link the tide rule.",
            puts=(write.PagePut(ALPHA, original + b"\n- [rule] Check the tide. ^tide\n"),),
            relationship_change=relationships.Change(
                actor="owner",
                identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),),
                added=(relationships.Relationship("edge-id", "tide-id", "supports", "missing"),),
            ),
        ))
    assert stored_body(stored, ALPHA) == original
    assert rows(stored, "SELECT id FROM store_unit_ids") == []
    assert rows(stored, "SELECT relationship_id FROM store_relationship_history") == []
    assert rows(stored, "SELECT path FROM store_projection_queue") == []


def test_assess_anchors_the_far_end_and_later_changes_only_relationships(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    source_path = "Knowledge Base/Notes/Observations/Alpha Report.md"
    target_path = "Knowledge Base/Notes/Observations/Beta Report.md"
    alpha = (
        "---\ntitle: Alpha Report\ntype: insight\nstatus: active\n"
        "exomem_id: e8f840b6-3cf8-44cf-ab95-12d05683a194\nupdated: 2026-07-15\n---\n\n"
        "# Alpha\n\n## Claim\n- category: rule\n- id: tide\n\nCheck the tide.\n"
    ).replace("\n", "\r\n").encode()
    beta = (
        "---\ntitle: Beta Report\ntype: insight\nstatus: active\n"
        "exomem_id: 04e56772-21a9-44ff-b0df-0a51ed0e166b\ntags: [secret]\n---\n\n"
        "# Beta\n\n- [rule] Light the lamp.\n"
    ).replace("\n", "\r\n").encode()
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the observations.",
        puts=(write.PagePut(source_path, alpha), write.PagePut(target_path, beta)),
    ))
    old = semantic_index.selected_parent_index_state(served, target_path).document.units[0]
    fragment = old.unit_ref.partition("#")[2]
    assert fragment and old.anchor is None
    claim = semantic_index.selected_parent_index_state(served, source_path).document.units[0]
    claim_id = observe_memory.unit_id(claim)

    update = dict(
        path=source_path, operation="assess", unit=claim_id,
        relations=[{"kind": "supports", "target": f"[[Beta Report#{fragment}]]"}],
        reason="Record the support.",
    )
    restrict_external(served, 'tags: ["secret"]')
    scopes = served / "Knowledge Base/_Governance/scopes"
    source_scope = "01ARZ3NDEKTSV4RRFFQ69G5FBE"
    residual = "01ARZ3NDEKTSV4RRFFQ69G5FBF"
    withheld = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    (scopes / "source.yaml").write_text(
        f'governance_version: 1\nid: {source_scope}\npaths: ["Notes/Observations/Alpha Report.md"]\n',
    )
    (scopes / "residual.yaml").write_text(f"governance_version: 1\nid: {residual}\nresidual: true\n")
    client = ClientBinding("https://memory.example.test", "external-editor")
    external_editor = replace(
        EXTERNAL, client_binding=client, origin_session=OriginSessionBinding("fixture", "1", EXTERNAL.audience_id),
    )
    config = tmp_path / "host-boundary.json"
    profile = {
        "version": 1,
        "default_denied_scope_ids": [source_scope, withheld, residual],
        "clients": [{"issuer": client.issuer, "client_id": client.client_id,
                     "denied_scope_ids": [withheld, residual], "writable_scope_ids": [source_scope]}],
    }
    with monkeypatch.context() as host, request_scope(external_editor):
        host.setenv("EVERMATTER_CONNECTOR_BOUNDARY_CONFIG", str(config))
        target_update = {key: value for key, value in update.items() if key != "unit"}
        target_update.update(unit_ref=claim.unit_ref, expected_fingerprint=claim.fingerprint)
        rule = scopes.parent / "rules/secret-external.yaml"
        original = rule.read_text()
        for ceiling in (0, 5):
            rule.write_text(original.replace("ceiling: 0", f"ceiling: {ceiling}"))
            profile["clients"][0]["denied_scope_ids"] = [residual] if ceiling == 5 else [withheld, residual]
            config.write_text(json.dumps(profile))
            if ceiling == 5:
                from evermatter.governance import egress

                assert egress.release_level_for(served, target_path, record=False) == 5
            with pytest.raises(ValueError, match="RELATIONSHIP_END_NOT_FOUND") as hidden:
                commands.op_observe_memory(served, **target_update)
            with pytest.raises(ValueError, match="RELATIONSHIP_END_NOT_FOUND") as missing:
                commands.op_observe_memory(served, **(target_update | {
                    "relations": [{"kind": "supports", "target": "[[Beta Report#missing]]"}],
                }))
            assert str(hidden.value) == str(missing.value)
        rule.write_text(original)
    (scopes / "source.yaml").unlink()
    (scopes / "residual.yaml").unlink()
    policy = served / "Knowledge Base/_access.yaml"
    policy.write_text("readonly:\n  - Notes/Observations/Beta Report.md\n")
    with pytest.raises(ValueError, match="RELATIONSHIP_END_NOT_WRITABLE"):
        commands.op_observe_memory(served, **update)
    policy.unlink()
    assert stored_body(served, source_path) == alpha and stored_body(served, target_path) == beta
    assert not rows(served, "SELECT id FROM store_relationships")
    preview = commands.op_observe_memory(served, **update, validate_only=True)
    assert not preview["mutated"] and stored_body(served, target_path) == beta
    commands.op_observe_memory(served, **update, transition_token=preview["semantic"]["transition_token"])

    assert stored_body(served, source_path) == alpha
    [(anchor,)] = rows(served, "SELECT anchor FROM store_unit_ids WHERE parent_path = ?", target_path)
    assert stored_body(served, target_path) == beta.replace(b"Light the lamp.", f"Light the lamp. ^{anchor}".encode())
    assert set(rows(served, """
        SELECT alias.old_ref FROM store_unit_aliases AS alias
        JOIN store_relationships AS edge ON alias.unit_id = edge.target_unit_id
    """)) == {
        (context_refs.stored(old.unit_ref),),
        (context_refs.stored(f"{old.parent_ref}#unit-{old.fingerprint}"),),
    }
    assert rows(served, "SELECT reason FROM store_relationship_history") == [("Record the support.",)]
    page_revisions = "SELECT path,revision,sha256 FROM store_pages WHERE path IN (?,?) ORDER BY path"
    before = rows(served, page_revisions, source_path, target_path)
    contradiction = dict(
        path=source_path, operation="assess", unit=claim_id,
        relations=[{"kind": "contradicts", "target": f"[[Beta Report#{fragment}]]"}],
        reason="Record the conflicting observation.",
    )
    checked = commands.op_observe_memory(served, **contradiction, validate_only=True)
    token = checked["semantic"]["transition_token"]
    assert commands.op_observe_memory(served, **contradiction, transition_token=token)["mutated"]
    revision = rows(served, "SELECT revision FROM store_mode")
    assert not commands.op_observe_memory(served, **contradiction, transition_token=token)["mutated"]
    assert rows(served, "SELECT revision FROM store_mode") == revision
    after = rows(served, page_revisions, source_path, target_path)
    assert before == after
    assert rows(served, "SELECT relation_type FROM store_relationships ORDER BY relation_type") == [
        ("contradicts",), ("supports",),
    ]

    with library_scope():
        page = unit_edges.relationship_page(served, source_path, "tide", limit=1)
        remaining = unit_edges.relationship_page(served, source_path, "tide", limit=1, after=page.next_after)
        public = commands.op_read_memory(
            served, path=source_path, unit_ref=claim.unit_ref, relationship_limit=1,
        )["stored_relationships"]
    assert page.total == remaining.total == 2
    assert page.next_after is not None and remaining.next_after is None
    assert [edge.relationship.relation_type for edge in (*page.edges, *remaining.edges)] == [
        "contradicts", "supports",
    ]
    assert public == page.as_dict()
    with request_scope(EXTERNAL):
        private = commands.op_read_memory(
            served, path=source_path, unit_ref=claim.unit_ref, relationship_limit=1,
        )["stored_relationships"]
    assert private["total"] == 0 and private["items"] == []
    assert rows(
        served, "SELECT COUNT(*) FROM graph_edges WHERE edge_key LIKE 'stored:%' AND source_path=?", source_path,
    ) == [(2,)]
    commands.op_observe_memory(
        served, path=source_path, operation="update", unit=claim_id, category="rule", kind="claim",
        content="Check the tide.", relations=[
            {"kind": "supports", "target": f"[[Beta Report#{anchor}]]"},
        ], reason="Remove the conflicting relationship.",
    )
    assert rows(served, page_revisions, source_path, target_path) == before
    with pytest.raises(ValueError, match="LIFECYCLE_TRANSITION_MISMATCH"):
        commands.op_observe_memory(served, **contradiction, transition_token=token)
    assert rows(served, "SELECT relation_type FROM store_relationships WHERE retired_revision IS NULL") == [
        ("supports",),
    ]
    commands.op_observe_memory(
        served, path=source_path, operation="update", unit=claim_id, category="rule",
        kind="claim", content="Check the incoming tide.", reason="Clarify the observation.",
    )
    assert rows(served, "SELECT relation_type FROM store_relationships WHERE retired_revision IS NULL") == [
        ("supports",),
    ]
    [(source_id,)] = rows(served, "SELECT id FROM store_unit_ids WHERE parent_path=?", source_path)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Link to the excerpt as a page.",
        relationship_change=relationships.Change(
            actor="owner",
            added=(relationships.Relationship(
                "page-link", source_id, "supports", None, target_path,
                "exomem://memory/04e56772-21a9-44ff-b0df-0a51ed0e166b",
            ),),
        ),
    ))
    rule = served / "Knowledge Base/_Governance/rules/secret-external.yaml"
    rule.write_text(rule.read_text().replace("ceiling: 0", "ceiling: 5"))
    with request_scope(EXTERNAL):
        excerpt_view = unit_edges.relationship_page(served, source_path, "tide")
    assert excerpt_view.total == 1
    assert [(edge.target_path, edge.target) for edge in excerpt_view.edges] == [(target_path, None)]


def test_assess_keeps_an_exact_anonymous_end_on_its_edited_page(served, writer):  # noqa: F811
    path = "Knowledge Base/Notes/Observations/Lantern.md"
    source = (
        b"---\ntitle: Lantern\ntype: insight\nstatus: active\n"
        b"exomem_id: 1e553224-341b-48d3-99a5-037ce6db7798\n---\n\n# Lantern\n\n"
        b"- [rule] Keep the spare lamp handy.\n\n"
        b"## Claim\n- category: rule\n- id: lantern\n\nUse the lantern after dusk.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record both lamp rules.", puts=(write.PagePut(path, source),),
    ))
    with library_scope():
        target, subject = semantic_index.selected_parent_index_state(served, path).document.units
        fragment = target.unit_ref.rpartition("#")[2]
        change = dict(
            path=path, operation="assess", unit_ref=subject.unit_ref, check_by="2026-12-09",
            relations=[{"kind": "supports", "target": f"[[#{fragment}]]"}],
            reason="Add the supporting rule and a review date.",
        )
        preview = commands.op_observe_memory(served, **change, validate_only=True)
        commands.op_observe_memory(served, **change, transition_token=preview["semantic"]["transition_token"])
        target_read = commands.read_memory_stored(served, path, unit_ref=target.unit_ref)
    assert target_read["unit"]["content"] == "Keep the spare lamp handy."
    assert target_read["unit"]["anchor"] is not None
    assert b"- check_by: 2026-12-09" in stored_body(served, path)
    assert rows(served, """
        SELECT target.anchor FROM store_relationships AS edge
        JOIN store_unit_ids AS target ON target.id = edge.target_unit_id
        WHERE edge.relation_type = 'supports' AND edge.retired_revision IS NULL
    """) == [(target_read["unit"]["anchor"],)]


def test_same_page_relationship_does_not_rebind_a_legacy_duplicate(served, writer):  # noqa: F811
    path = "Knowledge Base/Notes/Observations/Lamp.md"
    source = (
        b"---\ntitle: Lamp\ntype: insight\nstatus: active\n"
        b"exomem_id: 1e553224-341b-48d3-99a5-037ce6db7798\n---\n\n# Lamp\n\n"
        b"- [rule] Keep the spare lamp handy.\n- [rule]  Keep the spare lamp handy.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record both copies of the lamp rule.", puts=(write.PagePut(path, source),),
    ))
    with library_scope():
        first, second = semantic_index.selected_parent_index_state(served, path).document.units
        assert first.content == second.content and first.fingerprint != second.fingerprint
        assert first.source_hash != second.source_hash
        fragment = second.unit_ref.rpartition("#")[2]
        arguments = dict(
            path=path, unit_ref=first.unit_ref, expected_fingerprint=first.fingerprint,
            kind="claim", category="rule", content="Use the lantern after dusk.",
            relations=[{"kind": "supports", "target": f"[[#{fragment}]]"}],
            reason="Clarify the first rule and retain the supporting rule.",
        )
        preview = commands.op_observe_memory(served, operation="validate", **arguments)
        commands.op_observe_memory(
            served, operation="update", transition_token=preview["semantic"]["transition_token"], **arguments,
        )
        original_first = f"{first.parent_ref}#unit-{first.fingerprint}"
        original_second = f"{second.parent_ref}#unit-{second.fingerprint}"
        for reference in (first.unit_ref, original_first):
            assert commands.read_memory_stored(served, path, unit_ref=reference)["unit"]["content"] == (
                "Use the lantern after dusk."
            )
        for reference in (second.unit_ref, original_second):
            assert commands.read_memory_stored(served, path, unit_ref=reference)["unit"]["content"] == (
                "Keep the spare lamp handy."
            )

def test_relation_file_carries_locators_and_keeps_managed_block_out_of_page_bytes():
    page = b"\xef\xbb\xbf---\r\ntitle: Tide\r\n---\r\n\r\n# Tide\r\n\r\nThe tide is high."
    projected = relationship_files.splice_block(page, ["### Stored relationships", "- Outgoing: 1"])
    assert relationship_files.strip_block(projected) == page
    bare_cr = b"# Tide\r"
    assert relationship_files.strip_block(relationship_files.splice_block(bare_cr, ["Tide"])) == bare_cr
    altered = projected.replace(b"Outgoing: 1", b"Outgoing: 7")
    with pytest.raises(OpError, match="managed relations block was edited"):
        relationship_files.strip_block(altered)
    assert relationship_files.strip_block(altered, keep_mine=True) == page
    with pytest.raises(OpError, match="markers are damaged"):
        relationship_files.strip_block(
            altered.replace(b"evermatter:relations-end", b"evermatter:relations-broken"),
            keep_mine=True,
        )
    source = relationships.UnitIdentity("tide-id", ALPHA, "tide", "exomem://memory/first")
    target = relationships.UnitIdentity("lamp-id", BETA, "lamp", "exomem://memory/second")
    link = relationships.Relationship("edge-id", source.id, "supports", target.id)
    encoded = relationship_files.lines(
        ALPHA, 12, (source,), (relationships.BoundRelationship(link, source, target),),
    )
    decoded = relationship_files.parse(encoded)
    assert decoded == relationship_files.PortableRelations(ALPHA, 12, (source,), (link,), (target,))
    with pytest.raises(OpError, match="invalid canonical page digest"):
        relationship_files.parse(relationship_files.lines(ALPHA, 12, (), (), canonical_sha256="z" * 64))
    path = relationship_files.path_for(ALPHA)
    assert reserved_paths.classify_logical(path).blocked
    assert vault_portability.classify_artifact(path).artifact_class is vault_portability.ArtifactClass.CANONICAL


def test_supersession_is_stored_once_and_updates_current_history(served, writer):  # noqa: F811
    page = "Knowledge Base/Notes/Observations/Tide.md"
    original = (
        b"---\ntitle: Tide\ntype: insight\nstatus: active\n"
        b"exomem_id: 03b68654-8da6-433f-82fa-b8239668e43a\n---\n\n# Tide\n\n"
        b"## Claim\n- category: rule\n- id: tide\n\nThe ferry arrives at nine.\n\n"
        b"## Claim\n- category: rule\n- id: dock-old\n\nThe ferry uses the west dock.\n\n"
        b"## Claim\n- category: rule\n- id: dock-current\n- relations: supersedes: [[#^dock-old]]\n\n"
        b"The ferry uses the east dock.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the timetable.", puts=(write.PagePut(page, original),),
    ))
    prior = semantic_index.selected_parent_index_state(served, page).document.units[0]
    with library_scope():
        result = commands.op_observe_memory(
            served, path=page, operation="supersede", unit=observe_memory.unit_id(prior),
            content="The ferry arrives at ten.", reason="The ferry timetable changed.",
        )
        read = commands.op_read_memory(served, path=page, include_history=True)
        units = observe_memory.page_units(served, read)
        with store_read.request_snapshot(served):
            find.recall_resolver_snapshot(served)
            corrections = unit_corrections.discover(served, [prior.unit_ref], accept=lambda _row: True)
    assert result["mutated"]
    assert original.split(b"# Tide")[1] in stored_body(served, page)
    assert stored_body(served, page).count(b"- relations: supersedes:") == 1
    [(relationship_id,)] = rows(served, "SELECT id FROM store_relationships WHERE retired_revision IS NULL")
    assert rows(served, "SELECT relationship_id,action,reason FROM store_relationship_history") == [
        (relationship_id, "add", "The ferry timetable changed."),
    ]
    previous, dock_old, dock_current, successor = units
    assert previous["superseded_by"] == [successor["id"]]
    assert successor["supersedes"] == [previous["id"]]
    assert dock_old["superseded_by"] == [dock_current["id"]]
    assert dock_current["supersedes"] == [dock_old["id"]]
    assert corrections["status"] == "available"
    assert [item["unit_ref"] for item in corrections["units"]] == [result["unit_ref"]]
    revision = read["revision_history"]["revisions"][0]
    assert revision["reason"] == "The ferry timetable changed."
    assert {item["unit_ref"] for item in revision["affected_units"]} == {
        prior.unit_ref, result["unit_ref"],
    }
    with library_scope():
        updated = commands.op_observe_memory(
            served, path=page, operation="update", unit=successor["id"], category="rule",
            kind="claim", content="The morning ferry arrives at ten.", relations=[],
            reason="Clarify which ferry.",
        )
        updated_units = commands.op_read_memory(served, path=page, units=True)["units"]
    assert updated["unit_ref"] == result["unit_ref"]
    assert next(item for item in updated_units if item["id"] == previous["id"])["superseded_by"] == [
        updated["unit_id"],
    ]
    assert rows(served, "SELECT relationship_id,action FROM store_relationship_history") == [
        (relationship_id, "add"),
    ]
    with pytest.raises(ValueError, match="ALREADY_SUPERSEDED"):
        commands.op_observe_memory(
            served, path=page, operation="supersede", unit=previous["id"],
            content="The ferry arrives at eleven.", reason="Correct the timetable again.",
        )


def test_linking_a_compact_unit_in_store_mode_requires_a_rich_kind(served, writer):  # noqa: F811
    page = "Knowledge Base/Notes/Observations/Tide.md"
    original = (
        b"---\ntitle: Tide\ntype: insight\nstatus: active\n"
        b"exomem_id: 03b68654-8da6-433f-82fa-b8239668e43a\n---\n\n# Tide\n\n"
        b"- [rule] Check the tide. ^tide\n\n- [rule] Read the schedule. ^schedule\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record two observations.", puts=(write.PagePut(page, original),),
    ))
    link = dict(
        path=page, operation="assess", unit="tide", reason="Record the supporting observation.",
        relations=[{"kind": "supports", "target": "[[#^schedule]]"}],
    )
    with library_scope():
        with pytest.raises(ValueError, match="COMPACT_METADATA_REQUIRES_RICH_KIND"):
            commands.op_observe_memory(served, **link)
        assert stored_body(served, page) == original
        assert rows(served, "SELECT id FROM store_relationships") == []
        promoted = commands.op_observe_memory(served, **link, kind="claim")
    assert promoted["unit"]["anchor"] == "tide"
    assert promoted["unit"]["kind"] == "claim"
    assert rows(served, "SELECT relation_type FROM store_relationships") == [("supports",)]


def test_reclassifying_a_claim_preserves_authored_and_stored_links(served, writer):  # noqa: F811
    page = "Knowledge Base/Notes/Observations/Tide.md"
    original = (
        b"---\ntitle: Tide\ntype: insight\nstatus: active\n"
        b"exomem_id: 03b68654-8da6-433f-82fa-b8239668e43a\n---\n\n# Tide\n\n"
        b"## Claim\n- id: tide\n- category: rule\n- relations: evidenced_by: [[Knowledge Base/Notes/Alpha]]\n\nCheck the tide.\n\n"
        b"## Claim\n- id: schedule\n\nRead the schedule.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the schedule.", puts=(write.PagePut(page, original),),
    ))
    with library_scope():
        commands.op_observe_memory(
            served, path=page, operation="assess", unit="tide", reason="Record support.",
            relations=[{"kind": "supports", "target": "[[#^schedule]]"}],
        )
        claim = commands.op_read_memory(served, path=page, units=True)["units"][0]
        result = commands.op_observe_memory(
            served, path=page, operation="update", unit=claim["id"], content="Check the tide.",
            category=["rule", "constraint"], reason="Classify the constraint.",
        )
    assert "relations_dropped" not in result
    assert result["unit"]["categories"] == ["rule", "constraint"]
    assert b"evidenced_by: [[Knowledge Base/Notes/Alpha]]" in stored_body(served, page)
    assert rows(served, "SELECT relation_type FROM store_relationships WHERE retired_revision IS NULL") == [("supports",)]


def test_relation_suggestions_find_a_question_filed_second_in_the_store(served, writer):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a shared question.",
        puts=(
            write.PagePut(ALPHA, b"# Alpha\n\n- [requirement, question] When does the ferry sail? ^trip\n"),
            write.PagePut(BETA, b"# Beta\n\n- [question] When does the ferry sail? ^time\n"),
        ),
    ))
    with library_scope(), store_read.request_snapshot(served):
        result = epistemic_graph.suggest_relations(served, path=ALPHA)
    assert any(item["method"] == "shared_open_question" and item["to"] == BETA for item in result["candidates"]), result


def test_a_rule_that_replaced_a_unit_of_another_category_keeps_its_pair(served, writer):  # noqa: F811
    """The store keeps the replacement only as an edge, so the page's text names neither end. Without the pair,
    recall shows a changed rule as if it had always held."""
    page = "Knowledge Base/Notes/Observations/Tide.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record the timetable.", puts=(write.PagePut(page, (
        b"---\ntitle: Tide\ntype: insight\nstatus: active\nupdated: 2026-07-15\n"
        b"exomem_id: 03b68654-8da6-433f-82fa-b8239668e43a\n---\n\n# Tide\n\n"
        b"## Claim\n- category: requirement\n- id: tide\n\nThe ferry arrives at nine.\n"
    )),)))
    with library_scope():
        commands.op_observe_memory(
            served, path=page, operation="supersede", unit="tide", category="decision",
            content="The ferry arrives at eleven.", reason="The timetable changed.",
        )
        admitted = session_units.admit(
            served, context_views.CallerView.current(served), {page}, lambda _page: True,
            units=lambda unit: unit.category == "decision", with_pairs=True,
        )

    assert rows(served, "SELECT relation_type FROM store_relationships") == [("supersedes",)]
    assert [item.text for item in admitted.items] == ["The ferry arrives at eleven."]
    assert [(successor, earlier.text) for _path, successor, earlier in admitted.pairs] == [
        (admitted.items[0].ref, "The ferry arrives at nine."),
    ]


def test_supersede_refuses_a_relationship_that_lands_after_preflight(
    served, writer, monkeypatch,  # noqa: F811
):
    page = "Knowledge Base/Notes/Observations/Tide.md"
    original = (
        b"---\ntitle: Tide\ntype: insight\nstatus: active\nupdated: 2026-07-15\n"
        b"exomem_id: 03b68654-8da6-433f-82fa-b8239668e43a\n---\n\n# Tide\n\n"
        b"## Claim\n- category: rule\n- id: tide\n\nThe ferry arrives at nine.\n\n"
        b"## Claim\n- category: rule\n- id: candidate\n\nThe ferry arrives at ten.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the timetable.", puts=(write.PagePut(page, original),),
    ))
    assessment = dict(path=page, operation="assess", unit="candidate", reason="Record the corrected time.")
    commands.op_observe_memory(
        served, **assessment, relations=[{"kind": "supports", "target": "[[#tide]]"}],
    )
    correction = dict(path=page, operation="supersede", unit="tide", content="The ferry arrives at eleven.")
    checked = commands.op_observe_memory(served, **correction, validate_only=True)
    preflight = semantic_writes.preflight_existing
    landed = False

    def let_assessment_land(*args, **kwargs):
        nonlocal landed
        prepared = preflight(*args, **kwargs)
        if not landed:
            landed = True
            commands.op_observe_memory(
                served, **assessment, relations=[{"kind": "supersedes", "target": "[[#tide]]"}],
            )
        return prepared

    monkeypatch.setattr(semantic_writes, "preflight_existing", let_assessment_land)
    candidate = semantic_index.selected_parent_index_state(served, page).document.resolve_fragment("candidate").unit
    expected = observe_memory.unit_id(candidate)
    with pytest.raises(ValueError, match="SUPERSEDE_TARGET_ALREADY_SUPERSEDED") as error:
        commands.op_observe_memory(served, **correction, transition_token=checked["semantic"]["transition_token"])
    assert expected in str(error.value)
    assert landed and stored_body(served, page) == original
    assert rows(served, "SELECT relation_type FROM store_relationships ORDER BY relation_type") == [
        ("supersedes",), ("supports",),
    ]


def test_a_save_whose_call_deadline_the_preparation_spent_still_proves_its_relationships(
    served, writer,  # noqa: F811
):
    """A corpus build can outlast the call's deadline before the relationship proof begins.

    The proof then keeps its own window. Cut to the spent deadline it refused at once, after the
    preparation, and nothing saved.
    """
    page = "Knowledge Base/Notes/Observations/Tide.md"
    original = (
        b"---\ntitle: Tide\ntype: insight\nstatus: active\nupdated: 2026-07-15\n"
        b"exomem_id: 03b68654-8da6-433f-82fa-b8239668e43a\n---\n\n# Tide\n\n"
        b"## Claim\n- category: rule\n- id: tide\n\nThe ferry arrives at nine.\n\n"
        b"## Claim\n- category: rule\n- id: candidate\n\nThe ferry arrives at ten.\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the timetable.", puts=(write.PagePut(page, original),),
    ))
    spent = request_budget.RequestBudget(seconds=50.0, entry=time.monotonic() - 600.0)
    token = request_budget.set_current(spent)
    try:
        commands.op_observe_memory(
            served, path=page, operation="assess", unit="candidate", reason="Record the corrected time.",
            relations=[{"kind": "supports", "target": "[[#tide]]"}],
        )
    finally:
        request_budget.reset_current(token)
    assert rows(served, "SELECT relation_type FROM store_relationships") == [("supports",)]


def test_personal_recall_omits_a_claim_replaced_by_a_stored_link(served, writer, monkeypatch):  # noqa: F811
    from test_context_catalogue import _built

    from evermatter import lexstore
    from evermatter.collection_store.preview import unbound
    from evermatter.writer_lease import invoke_command

    predecessor = "Knowledge Base/Notes/Observations/Beacon.md"
    successor = "Knowledge Base/Notes/Observations/Inspection.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the inspections.",
        puts=(
            write.PagePut(predecessor, (
                b"---\ntype: insight\nstatus: active\nstance: true\n"
                b"exomem_id: 81111111-1111-4111-8111-111111111111\n---\n\n"
                b"## Claim\n- category: rule\n- id: earlier\n\nThe beacon flashes every eight seconds.\n"
                b"## Claim\n- category: rule\n- id: relay\n\nThe relay stays at four seconds.\n"
            )),
            write.PagePut(successor, (
                b"---\ntype: insight\nstatus: active\n"
                b"exomem_id: 82222222-2222-4222-8222-222222222222\n---\n\n"
                b"## Claim\n- category: rule\n- id: later\n\nThe beacon flashes every five seconds.\n"
            )),
        ),
    ))
    prior = semantic_index.selected_parent_index_state(served, predecessor).document.units[0]
    updated = semantic_index.selected_parent_index_state(served, successor).document.units[0]
    with library_scope():
        receipt = commands.op_observe_memory(
            served, path=successor, operation="assess", unit=observe_memory.unit_id(updated),
            relations=[{"kind": "supersedes", "target": f"[[{predecessor}#earlier]]"}],
            reason="The second inspection observed the changed interval.",
            target_fingerprints={prior.unit_ref: prior.fingerprint},
        )
        assert receipt["mutated"]
        assert b"supersedes" not in stored_body(served, successor)
        with unbound():
            monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
            lexstore.ensure_fresh(served)
            _built(served).close()
            recall = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
            packet = invoke_command(recall, served, turn="Which interval is current?")

    assert packet["stance"]["state"] == "ready"
    assert [item["text"] for item in packet["stance"]["items"]] == [
        "The relay stays at four seconds.",
    ]


def test_a_relations_file_edit_keeps_history_and_an_edited_block_is_held(served, writer):  # noqa: F811
    first = b"# Alpha\n\n- [rule] Check the tide. ^tide\n"
    second = b"# Beta\n\n- [rule] Light the lamp. ^lamp\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the rules.",
        puts=(write.PagePut(ALPHA, first), write.PagePut(BETA, second)),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                        relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("old-id", "tide-id", "supports", "lamp-id"),),
        ),
    ))
    projection = projector.Projector(served, run=lambda work: work(writer))
    assert not projection.run_pass().deferred
    artifact = relationship_files.path_for(ALPHA)
    rel_file = served / artifact
    original = rel_file.read_bytes()
    rel_file.write_bytes(original.replace(b'"supports"', b'"contradicts"'))
    watcher = importer.Importer(served, run=lambda work: work(writer))
    result = watcher.import_paths([artifact])
    assert result.imported == [artifact]
    [(updated,)] = rows(served, "SELECT id FROM store_relationships WHERE retired_revision IS NULL")
    assert updated != "old-id"
    assert rows(
        served, "SELECT relationship_id,successor_id FROM store_relationship_history WHERE action='supersede'",
    ) == [("old-id", updated)]
    assert stored_body(served, ALPHA) == first
    assert stored_body(served, BETA) == second
    assert not projection.run_pass().deferred
    # An edit based on the previous projection cannot overwrite the new rows.
    rel_file.write_bytes(original)
    assert watcher.import_paths([artifact]).held == [artifact]
    alpha = served / ALPHA
    changed = alpha.read_bytes().replace(b"Stored relationships", b"Changed relationships")
    alpha.write_bytes(changed.replace(b"Check the tide.", b"Check the evening tide."))
    assert watcher.import_paths([ALPHA]).held == [ALPHA]
    assert stored_body(served, ALPHA) == first
    with request_scope(EXTERNAL):
        assert held_operation.listing(served)["items"] == []
    with library_scope():
        items = {item.path: item for item in held.list_held(served)}
        held.resolve_held(served, artifact, "keep-store", why="Keep the newer relationship.",
                          seen=items[artifact].item_version, writer=writer)
        held.resolve_held(served, ALPHA, "keep-mine", why="Keep the edited observation.",
                          seen=items[ALPHA].item_version, writer=writer)
    assert stored_body(served, ALPHA) == first.replace(b"Check the tide.", b"Check the evening tide.")
    assert not projection.run_pass().deferred
    assert rows(served, "SELECT path FROM store_held") == []


def test_a_relationship_hub_has_bounded_reads_and_a_complete_portable_file(served, writer, monkeypatch):  # noqa: F811
    count = 550
    source_id = "e8f840b6-3cf8-44cf-ab95-12d05683a194"
    target_id = "04e56772-21a9-44ff-b0df-0a51ed0e166b"
    source = (f"---\nexomem_id: {source_id}\n---\n# Alpha\n\n- [rule] Check the tide. ^tide\n").encode()
    anchors = [f"lamp-{number:03d}" for number in range(count)]
    target = (f"---\nexomem_id: {target_id}\n---\n# Beta\n\n"
              + "".join(f"- [rule] Light lamp {anchor}. ^{anchor}\n" for anchor in anchors)).encode()
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Connect related rules.",
        puts=(write.PagePut(ALPHA, source), write.PagePut(BETA, target)),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide", f"exomem://memory/{source_id}"),
                        *(relationships.UnitIdentity(anchor, BETA, anchor, f"exomem://memory/{target_id}")
                          for anchor in anchors)),
            added=tuple(relationships.Relationship(f"edge-{anchor}", "tide-id", "supports", anchor)
                        for anchor in anchors),
        ),
    ))
    assert rows(
        served, "SELECT edge_key FROM graph_edges WHERE source_path=? AND edge_key LIKE 'stored:%' ORDER BY edge_key",
        ALPHA,
    ) == [(f"stored:edge-{anchor}",) for anchor in anchors]
    with library_scope(), monkeypatch.context() as patch:
        # Give the pagination checks time on a loaded runner.
        patch.setattr(derivation, "READ_WAIT_SECONDS", 10.0)
        first = unit_edges.relationship_page(served, ALPHA, "tide", limit=50)
        second = unit_edges.relationship_page(served, ALPHA, "tide", limit=50, after=first.next_after)
        tail = unit_edges.relationship_page(
            served, ALPHA, "tide", after=("supports", f"edge-{anchors[-2]}"),
        )
    assert first.total == second.total == tail.total == count
    assert [edge.relationship.id for edge in first.edges + second.edges] == [
        f"edge-{anchor}" for anchor in anchors[:100]
    ]
    assert first.next_after is not None and second.next_after is not None
    assert [edge.relationship.id for edge in tail.edges] == [f"edge-{anchors[-1]}"]
    assert tail.next_after is None
    assert not projector.Projector(served, run=lambda work: work(writer)).run_pass().deferred
    projected = (served / ALPHA).read_bytes()
    assert relationship_files.strip_block(projected) == source
    assert str(count).encode() in projected
    assert len(projected) - len(source) < relationship_files.MAX_BLOCK_BYTES
    assert sum(anchor.encode() in projected for anchor in anchors) <= 12
    with (served / relationship_files.path_for(ALPHA)).open("rb") as encoded:
        portable = relationship_files.parse(encoded)
    assert {edge.id for edge in portable.relationships} == {f"edge-{anchor}" for anchor in anchors}
    other_paths = [f"Knowledge Base/Notes/Related {number}.md" for number in range(24)]
    related_anchors = tuple(f"tide-{number:02d}" for number in range(len(other_paths)))
    page_edges = tuple(
        relationships.Relationship(f"page-edge-{anchor}", anchor, "supports", None, path)
        for anchor, path in zip(related_anchors, other_paths, strict=True)
    )
    extra_units = "".join(f"- [rule] Check a tide station. ^{anchor}\n" for anchor in related_anchors).encode()
    graph_queries = []
    writer.connection.set_trace_callback(
        lambda sql: graph_queries.append(sql) if
        "FROM store_relationships r LEFT JOIN store_unit_ids t ON t.id=r.target_unit_id" in sql else None
    )
    try:
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Populate related pages.",
            puts=(write.PagePut(ALPHA, source + extra_units),
                  *(write.PagePut(path, b"# Related") for path in other_paths)),
            relationship_change=relationships.Change(
                actor="owner", added=page_edges,
                identities=tuple(relationships.UnitIdentity(
                    anchor, ALPHA, anchor, f"exomem://memory/{source_id}",
                ) for anchor in related_anchors),
            ),
        ))
    finally:
        writer.connection.set_trace_callback(None)
    # There are more than 500 edges but fewer than 500 sources. Reads follow edges by window.
    assert 0 < len(graph_queries) <= 3
    assert not projector.Projector(served, run=lambda work: work(writer)).run_pass().deferred
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Move the related pages.",
        moves=tuple(write.PageMove(path, path.replace("Related ", "Moved ")) for path in other_paths),
    ))
    assert rows(served, "SELECT COUNT(*) FROM store_projection_queue WHERE operation='move'") == [
        (len(other_paths),),
    ]
    edge_ids = [*(edge.id for edge in page_edges), *(f"edge-{anchor}" for anchor in anchors)]
    retirement_queries = []
    for to_retire in (edge_ids[:1], edge_ids[1:]):
        statements: list[str] = []
        writer.connection.set_trace_callback(statements.append)
        try:
            write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "Retire the old links.",
                relationship_change=relationships.Change(
                    actor="owner",
                    retired=tuple(relationships.Retirement(edge_id) for edge_id in to_retire),
                ),
            ))
        finally:
            writer.connection.set_trace_callback(None)
        begin = statements.index("BEGIN IMMEDIATE")
        retirement_queries.append(statements.index("COMMIT", begin) - begin)
    assert retirement_queries[0] == retirement_queries[1] > 0
    assert rows(served, "SELECT COUNT(*) FROM store_relationship_history WHERE action='retire'") == [(len(edge_ids),)]


def test_a_refused_relations_file_keeps_the_identity_inventory_warm(served, writer, monkeypatch):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the rule.",
        puts=(write.PagePut(ALPHA, b"# Alpha\n\n- [rule] Check the tide. ^tide\n"),
              write.PagePut(BETA, b"# Beta\n\n- [rule] Light the lamp. ^lamp\n")),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                        relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("link-id", "tide-id", "supports", "lamp-id"),),
        ),
    ))
    relations = {relationship_files.path_for(ALPHA), relationship_files.path_for(BETA)}
    publish = projector._publish

    def locked(filesystem, rel, *args, **kwargs):
        if rel in relations:
            raise PermissionError("another program holds the relations file")
        return publish(filesystem, rel, *args, **kwargs)

    monkeypatch.setattr(projector, "_publish", locked)
    projection = projector.Projector(served, run=lambda work: work(writer))
    for _ in range(3):
        reserved_paths._baseline_identity_catalogue(served, background=True)
        assert projection.run_pass().deferred
        # The refusal changed no name, so the inventory stays warm and the next pass walks nothing.
        assert reserved_paths.identity_catalogue_ready(served)
    assert not any((served / rel).exists() for rel in relations)


def test_a_relations_file_projected_after_a_standby_walk_keeps_the_carried_inventory(served, writer):  # noqa: F811
    """The outgoing worker projects a relationship after the standby's walk, which advances the token.

    The change log names the new relations files, so the promotion check brings the standby's
    inventory forward over them instead of discarding it for a new walk.
    """
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the rules.",
        puts=(write.PagePut(ALPHA, b"# Alpha\n\n- [rule] Check the tide. ^tide\n"),
              write.PagePut(BETA, b"# Beta\n\n- [rule] Light the lamp. ^lamp\n")),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                        relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("link-id", "tide-id", "supports", "lamp-id"),),
        ),
    ))
    reserved_paths.invalidate_identity_catalogue(served)
    standby = reserved_paths._baseline_identity_catalogue(served)
    assert not projector.Projector(served, run=lambda work: work(writer)).run_pass().deferred
    projected = reserved_paths._lstat_identity(served / relationship_files.path_for(ALPHA))
    assert standby.descriptor_for(projected) is None

    assert reserved_paths.identity_catalogue_refusal(served) is None

    carried = reserved_paths._baseline_identity_catalogue(served)
    assert carried.generation != standby.generation
    assert carried.descriptor_for(projected) == reserved_paths.RELATIONS_FILE_DESCRIPTOR_ID


def test_moving_a_target_refreshes_other_pages_relations_files(served, writer):  # noqa: F811
    first = b"# Alpha\n\n- [rule] Check the tide. ^tide\n"
    second = b"# Beta\n\n- [rule] Light the lamp. ^lamp\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the rules.",
        puts=(write.PagePut(ALPHA, first), write.PagePut(BETA, second)),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                        relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("link-id", "tide-id", "supports", "lamp-id"),
                   relationships.Relationship("page-target", "tide-id", "supports", target_page_path=BETA)),
        ),
    ))
    projection = projector.Projector(served, run=lambda work: work(writer))
    assert not projection.run_pass().deferred
    alpha = served / relationship_files.path_for(ALPHA)
    beta = served / relationship_files.path_for(BETA)
    assert beta.exists()
    old_identity = reserved_paths._lstat_identity(beta)
    assert reserved_paths._published_identity_catalogue(served).descriptor_for(old_identity) == (
        reserved_paths.RELATIONS_FILE_DESCRIPTOR_ID
    )
    with alpha.open("rb") as encoded:
        assert relationship_files.parse(encoded).target_units[0].parent_path == BETA

    graph_rows = "SELECT dst_key FROM graph_edges WHERE edge_key='stored:link-id'"
    landings = rows(served, graph_rows)
    assert len(landings) == 1
    for body, expected in ((second.replace(b" ^lamp", b""), []), (second, landings)):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Edit the target observation.", puts=(write.PagePut(BETA, body),),
        ))
        assert rows(served, graph_rows) == expected

    moved = "Knowledge Base/Notes/Lantern.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Move the observation.", moves=(write.PageMove(BETA, moved),),
    ))
    assert not projection.run_pass().deferred
    with alpha.open("rb") as encoded:
        relations = relationship_files.parse(encoded)
    assert relations.target_units[0].parent_path == moved
    assert relations.target_units[0].id == "lamp-id" and relations.relationships[0].id == "link-id"
    moved_artifact = served / relationship_files.path_for(moved)
    assert not beta.exists() and moved_artifact.exists()
    catalogue = reserved_paths._published_identity_catalogue(served)
    # A new relations file can reuse the deleted file's inode. Compare with the names on disk.
    disk = reserved_paths.IdentityCatalogue.from_vault(served)
    assert catalogue.descriptor_for(old_identity) == disk.descriptor_for(old_identity)
    assert catalogue.descriptor_for(reserved_paths._lstat_identity(moved_artifact)) == (
        reserved_paths.RELATIONS_FILE_DESCRIPTOR_ID
    )
    assert rows(served, "SELECT dst_page_key FROM graph_edges WHERE edge_key='stored:page-target'") == [
        (f"file:{moved}",),
    ]


def test_moving_a_page_only_target_before_projection_keeps_its_witness_until_retirement(
    served, writer,  # noqa: F811
):
    target = stored_body(served, BETA)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Connect the pages.",
        puts=(write.PagePut(ALPHA, b"# Alpha\n\n- [rule] Check the tide. ^tide\n"),),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),),
            added=(relationships.Relationship("page-edge", "tide-id", "supports", target_page_path=BETA),),
        ),
    ))
    assert not (served / relationship_files.path_for(BETA)).exists()
    moved = "Knowledge Base/Notes/Lantern.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Move the target page.", moves=(write.PageMove(BETA, moved),),
    ))
    projection = projector.Projector(served, run=lambda work: work(writer))
    assert not projection.run_pass().deferred
    moved_page = served / moved
    artifact = served / relationship_files.path_for(moved)
    assert b"Incoming supports for page: 1" in moved_page.read_bytes()
    assert relationship_files.strip_block(moved_page.read_bytes()) == target
    with artifact.open("rb") as encoded:
        witness = relationship_files.parse(encoded)
    assert witness.canonical_sha256 == hashlib.sha256(target).hexdigest()
    assert witness.units == () and witness.relationships == ()

    edited = target + b"\nCheck the notebook tomorrow.\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Edit the target page.", puts=(write.PagePut(moved, edited),),
    ))
    assert not projection.run_pass().deferred
    with artifact.open("rb") as encoded:
        assert relationship_files.parse(encoded).canonical_sha256 == hashlib.sha256(edited).hexdigest()

    relation_path = relationship_files.path_for(moved)
    artifact.unlink()
    watcher = importer.Importer(served, run=lambda work: work(writer))
    assert watcher.import_paths([relation_path]).held == [relation_path]
    with library_scope():
        [item] = held.list_held(served)
        held.resolve_held(served, relation_path, "keep-store", why="Restore the relation witness.",
                          seen=item.item_version, writer=writer)
    assert not projection.run_pass().deferred
    assert not projection.run_pass().deferred
    with artifact.open("rb") as encoded:
        assert relationship_files.parse(encoded).canonical_sha256 == hashlib.sha256(edited).hexdigest()

    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Retire the relationship.",
        relationship_change=relationships.Change(actor="owner", retired=(relationships.Retirement("page-edge"),)),
    ))
    assert not projection.run_pass().deferred
    assert not projection.run_pass().deferred
    assert moved_page.read_bytes() == edited
    assert not artifact.exists()
    with (served / relationship_files.path_for(ALPHA)).open("rb") as encoded:
        inactive = relationship_files.parse(encoded)
    assert inactive.canonical_sha256 is None
    assert [unit.id for unit in inactive.units] == ["tide-id"]


def test_a_rename_into_a_vacant_path_preserves_both_old_and_current_targets(served, writer):  # noqa: F811
    from evermatter import audit, memory_refs

    other = "Knowledge Base/Notes/Lantern.md"
    alpha_id = "e8f840b6-3cf8-44cf-ab95-12d05683a194"
    beta_id = "04e56772-21a9-44ff-b0df-0a51ed0e166b"
    other_id = "05e56772-21a9-44ff-b0df-0a51ed0e166b"
    source = f"---\nexomem_id: {alpha_id}\n---\n\n- [rule] Check the tide. ^tide\n".encode()
    original = f"---\nexomem_id: {beta_id}\n---\n\n- [rule] Light the lamp. ^lamp\n".encode()
    replacement = original.replace(beta_id.encode(), other_id.encode())
    alpha_ref, beta_ref, other_ref = map(memory_refs.memory_ref, (alpha_id, beta_id, other_id))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record two different lamps.",
        puts=(write.PagePut(ALPHA, source), write.PagePut(BETA, original),
              write.PagePut(other, replacement)),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(
                relationships.UnitIdentity("source", ALPHA, "tide", alpha_ref),
                relationships.UnitIdentity("old-lamp", BETA, "lamp", beta_ref),
                relationships.UnitIdentity("new-lamp", other, "lamp", other_ref),
            ),
            added=(
                relationships.Relationship("old-page", "source", "supports", None, BETA, beta_ref),
                relationships.Relationship("new-page", "source", "supports", None, other, other_ref),
                relationships.Relationship("old-unit", "source", "supports", "old-lamp"),
                relationships.Relationship("new-unit", "source", "supports", "new-lamp"),
            ),
        ),
    ))
    projection = projector.Projector(served, run=lambda work: work(writer))
    assert not projection.run_pass().deferred
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Remove the obsolete page.", deletes=(write.PageDelete(BETA),),
    ))
    assert not projection.run_pass().deferred
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Move the remaining page.", moves=(write.PageMove(other, BETA),),
    ))
    assert not projection.run_pass().deferred
    assert stored_body(served, BETA) == replacement
    with library_scope():
        page = unit_edges.relationship_page(served, ALPHA, "tide")
        orphaned = audit.audit(served, categories=[audit.RELATIONSHIP_ORPHAN]).findings
    assert page.total == 2
    assert {edge.relationship.id for edge in page.edges} == {"new-unit", "new-page"}
    assert {(item.path, item.meta.get("unit_id"), item.meta.get("page_ref"))
            for item in orphaned} == {
        (BETA, "old-lamp", None),
        (BETA, None, context_refs.stored(beta_ref)),
    }
    with (served / relationship_files.path_for(ALPHA)).open("rb") as encoded:
        portable = relationship_files.parse(encoded)
    assert {(end.parent_path, end.anchor, end.parent_ref) for end in portable.target_units} == {
        (BETA, "lamp", context_refs.stored(beta_ref)),
        (BETA, "lamp", context_refs.stored(other_ref)),
    }


def test_an_observation_links_a_page_named_by_its_memory_ref_and_a_hidden_ref_reads_as_missing(
    served, writer,  # noqa: F811
):
    """Defect (2026-12-06): an observation that linked a page by the memory ref read_page returns was
    refused RELATIONSHIP_END_NOT_FOUND although the page existed; the same page named by path saved."""
    source_path = "Knowledge Base/Notes/Observations/Tide.md"
    photo_path = "Knowledge Base/Sources/Photograph/Harbour/2026-12-06 tide table.jpg.md"
    hidden_path = "Knowledge Base/Archive/Chart.md"
    photo_id = "5f0c6a52-9d3e-4c1b-8a7f-2e6d4b9c1a30"
    hidden_id = "7a1e2b3c-4d5e-4f60-8a9b-0c1d2e3f4a5b"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the pages.",
        puts=(
            write.PagePut(source_path, b"---\ntitle: Tide\ntype: insight\nstatus: active\n---\n\n# Tide\n"),
            write.PagePut(photo_path, f"---\ntype: source\ntitle: Tide table\nexomem_id: {photo_id}\n---\n\n# Tide table\n".encode()),
            write.PagePut(hidden_path, f"---\ntype: source\ntitle: Chart\nexomem_id: {hidden_id}\n---\n\n# Chart\n".encode()),
        ),
    ))
    (served / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Archive\n")
    observe = dict(path=source_path, operation="add", category="finding", content="The table lists two high tides.")

    saved = commands.op_observe_memory(
        served, **observe, relations=[{"kind": "evidenced_by", "target": f"exomem://memory/{photo_id}"}],
    )

    assert saved["mutated"]
    with library_scope():
        linked = unit_edges.relationship_page(served, source_path, saved["unit"]["anchor"])
    assert [edge.target_path for edge in linked.edges] == [photo_path]
    with pytest.raises(ValueError, match="RELATIONSHIP_END_NOT_FOUND") as hidden:
        commands.op_observe_memory(
            served, **observe, relations=[{"kind": "evidenced_by", "target": f"exomem://memory/{hidden_id}"}],
        )
    with pytest.raises(ValueError, match="RELATIONSHIP_END_NOT_FOUND") as missing:
        commands.op_observe_memory(served, **observe, relations=[
            {"kind": "evidenced_by", "target": "exomem://memory/00000000-0000-4000-8000-000000000000"},
        ])
    assert str(hidden.value) == str(missing.value)


def test_a_one_line_observation_that_cites_a_source_lifts_it_to_the_page_in_store_mode(stored, monkeypatch):  # noqa: F811
    """Defect (2026-12-24): in a store-mode vault, a one-line observation whose only link cited a Source answered
    Saved, but the page's `sources` stayed empty, the reply named no Source, the Source gained no back-reference and
    its inbound links counted nothing, so an agent that checked its save believed the link was lost. A file-mode
    vault lifts the citation to the page, and so must the store."""
    from test_consolidated_tools import _build, _tool

    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance import principal

    note = "Knowledge Base/Notes/Observations/Tide.md"
    source = "Knowledge Base/Sources/tide-export.md"
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record the pages.", puts=(
                write.PagePut(note, (
                    b"---\ntitle: Tide\ntype: insight\nstatus: active\n"
                    b"exomem_id: 00000000-0000-4000-8000-000000000091\n---\n\n# Tide\n\nExisting prose.\n"
                )),
                write.PagePut(source, (
                    # A saved Source starts with an empty back-reference list, which a citing page appends to.
                    b"---\ntype: source\ntitle: Tide export\ningested_into: []\n"
                    b"exomem_id: 00000000-0000-4000-8000-000000000092\n---\n\n# Tide export\n\nTwo high tides.\n"
                )),
            ),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected == 2
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        saved = _tool(mcp, "add_observation", {
            "note": note, "category": "finding", "text": "The export lists two high tides.",
            "links": [{"relation": "derived_from", "page": "tide-export"}],
            # A cited Source is no link to another note, so a page without one still states why, as in a file vault.
            "unlinked_reason": "A standalone reading of the export.",
        })
    assert "error" not in saved, saved
    frontmatter, _, _ = vault_module.parse_frontmatter(stored_body(stored, note).decode())
    assert frontmatter.get("sources") == ["[[Knowledge Base/Sources/tide-export]]"], frontmatter
    assert "tide-export" in saved["user_summary"], saved
    source_frontmatter, _, _ = vault_module.parse_frontmatter(stored_body(stored, source).decode())
    assert source_frontmatter.get("ingested_into") == ["[[Knowledge Base/Notes/Observations/Tide]]"], source_frontmatter
    # The citation sits on the page, so it is no stored row of the line as well.
    assert rows(stored, "SELECT relation_type FROM store_relationships") == []
    with library_scope():
        inbound = commands.op_list_inbound_links(stored, source)
    assert inbound["count"] >= 1 and note in {item["path"] for item in inbound["inbound"]}, inbound


def test_linking_an_observation_to_a_link_it_already_holds_leads_with_one_outcome_line(stored, monkeypatch):  # noqa: F811
    """Defect (2026-12-24): a link call whose link the observation already held changed nothing and answered with
    the writer's raw record, without a line the agent could repeat."""
    from test_consolidated_tools import _build, _tool

    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance import principal

    note = "Knowledge Base/Notes/Observations/Tide.md"
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record the pages.", puts=(
                write.PagePut(note, (
                    b"---\ntitle: Tide\ntype: insight\nstatus: active\n"
                    b"exomem_id: 00000000-0000-4000-8000-000000000093\n---\n\n# Tide\n\n"
                    b"## Claim\n- id: tide\n- category: rule\n\nCheck the tide.\n"
                )),
                write.PagePut("Knowledge Base/Notes/Observations/Harbour.md", (
                    b"---\ntitle: Harbour\ntype: insight\nstatus: active\n"
                    b"exomem_id: 00000000-0000-4000-8000-000000000094\n---\n\n# Harbour\n\nThe pier floods at spring tide.\n"
                )),
            ),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected == 2
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    link = {"note": note, "action": "link_observation", "unit": "tide", "why": "Record the support.",
            "links": [{"relation": "supports", "page": "Harbour"}]}
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        first = _tool(mcp, "edit_note", link)
        again = _tool(mcp, "edit_note", link)
    assert "error" not in first and first["user_summary"].startswith("Updated"), first
    assert again["user_summary"] == "The link is already recorded; nothing changed.", again
    assert again["mutated"] is False and again["title"] == "Tide"
    assert "semantic" not in again and "semantic" in again["diagnostics"], again
    assert rows(stored, "SELECT relation_type FROM store_relationships WHERE retired_revision IS NULL") == [
        ("supports",),
    ]


_TIDE = "Knowledge Base/Notes/Observations/Tide.md"
_PIER = "Knowledge Base/Entities/Concepts/Old pier.md"
_TIDE_PAGES = {
    _TIDE: (
        "---\ntitle: Tide\ntype: insight\nstatus: active\nexomem_id: 00000000-0000-4000-8000-000000000101\n"
        'updated: 2026-07-15\nsources: ["[[Knowledge Base/Sources/tide-export]]"]\n---\n\n# Tide\n\n'
        "## Observations\n\n- [rule] Check the tide. ^check\n\n- [rule] Read the log. ^log\n\n"
        "## Claim\n- category: rule\n- id: pier\n\nThe pier floods.\n"
    ),
    "Knowledge Base/Notes/Observations/Harbour.md": (
        "---\ntitle: Harbour\ntype: insight\nstatus: active\n"
        "exomem_id: 00000000-0000-4000-8000-000000000102\n---\n\n# Harbour\n\nThe pier floods at spring tide.\n"
    ),
    "Knowledge Base/Sources/tide-export.md": (
        "---\ntype: source\ntitle: Tide export\ningested_into: []\n"
        "exomem_id: 00000000-0000-4000-8000-000000000103\n---\n\n# Tide export\n\nTwo high tides.\n"
    ),
    _PIER: (
        "---\ntitle: Old pier\ntype: entity\nentity_type: concept\nstatus: active\n"
        "exomem_id: 00000000-0000-4000-8000-000000000104\n"
        'sources: ["[[Knowledge Base/Sources/tide-export]]"]\n---\n\n# Old pier\n\n'
        "## Observations\n\n- [rule] Close it at spring tide. ^close\n"
    ),
}
_SOURCE_LINK = {"relation": "derived_from", "page": "Tide export"}
_PAGE_LINK = {"relation": "supports", "page": "Harbour"}


@pytest.fixture(params=["file", "store"])
def tide(request, monkeypatch):
    """A page that cites a source and holds three observations, in each mode: `(root, edit, state)`.

    `edit` sends one edit_note call; `state` is all that a write would change: every page and history file of the
    vault, or the store's pages and relationship history. The Records database is no part of it: every call may touch it.
    """
    from test_consolidated_tools import _build, _tool

    from evermatter.governance import principal

    if request.param == "file":
        root = request.getfixturevalue("vault")
        for rel, text in _TIDE_PAGES.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(text.encode())

        def state():
            return {path.relative_to(root).as_posix(): path.read_bytes()
                    for path in (root / "Knowledge Base").rglob("*")
                    if path.is_file() and ".sqlite" not in path.name}
    else:
        from evermatter.collection_store import connection
        from evermatter.collection_store.writer import CollectionWriter

        root = request.getfixturevalue("stored")
        with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
            writer = CollectionWriter(root, handle)
            write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "Record the pages.",
                puts=tuple(write.PagePut(rel, text.encode()) for rel, text in _TIDE_PAGES.items()),
            ))
            projector.Projector(root, run=lambda work: work(writer)).run_pass()

        def state():
            return (rows(root, "SELECT path, revision, sha256 FROM store_pages ORDER BY path"),
                    rows(root, "SELECT action, relationship_id FROM store_relationship_history ORDER BY 2, 1"))
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    mcp = _build(monkeypatch)

    def edit(action, **fields):
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            return _tool(mcp, "edit_note", {"note": _TIDE, "action": action, "why": "Record the link.", **fields})

    return root, edit, state


def _assert_already_linked(reply, summary="The link is already recorded; nothing changed."):
    assert "error" not in reply and reply["user_summary"] == summary, reply
    assert reply["mutated"] is False
    assert {"unit_ref", "unit_id"} <= reply.keys()
    assert not {"semantic", "operation", "unit", "before_hash"} & reply.keys()
    assert {"semantic", "operation", "unit"} <= reply["diagnostics"].keys()
    assert reply["diagnostics"]["before_hash"] == reply["after_hash"]


def test_a_repeated_link_changes_nothing_and_a_new_one_beside_it_is_written(tide):
    """Defect: in file mode a link the observation already held answered "Not saved", because the write's before and
    after state were equal."""
    _, edit, state = tide
    first = edit("link_observation", unit="pier", links=[_SOURCE_LINK], unlinked_reason="No note fits yet.")
    assert "error" not in first and first["user_summary"].startswith("Updated"), first
    held = state()
    _assert_already_linked(edit("link_observation", unit="pier", links=[_SOURCE_LINK]))
    _assert_already_linked(edit("link_observation", unit="pier", links=[_SOURCE_LINK], unlinked_reason="None fits."))
    assert state() == held

    both = edit("link_observation", unit="pier", links=[_SOURCE_LINK, _PAGE_LINK])
    assert "error" not in both and both["user_summary"].startswith("Updated"), both
    held_both = state()
    assert held_both != held
    _assert_already_linked(edit("link_observation", unit="pier", links=[_PAGE_LINK, _SOURCE_LINK]),
                           "The links are already recorded; nothing changed.")
    assert state() == held_both


def test_an_update_whose_source_the_page_already_cites_says_so_without_asking_for_a_reason(tide):
    """Defect: an unchanged one-line observation sent again with a source the page cites asked why the page stands
    alone, and answered "Not saved" when it got the reason."""
    root, edit, state = tide
    held = state()
    [unit] = [unit for unit in semantic_index.selected_parent_index_state(root, _TIDE).document.units
              if unit.anchor == "log"]
    call = dict(observation=observe_memory.unit_id(unit), links=[_SOURCE_LINK])
    _assert_already_linked(edit("edit_observation", **call, text="Read the log."))
    _assert_already_linked(edit("edit_observation", **call, text="Read the log.", unlinked_reason="No note fits."))
    assert state() == held

    # Changed text is a real write: the page still links to no other note, so it asks once and the retry saves.
    asked = edit("edit_observation", **call, text="Read the tide log.")
    assert "leads to a page that exists" in asked["error"]["message"], asked
    assert state() == held
    saved = edit("edit_observation", **call, text="Read the tide log.", unlinked_reason="No note fits.")
    assert "error" not in saved and saved["user_summary"].startswith("Updated"), saved
    assert state() != held


def _unit_id(root, anchor, path=_TIDE):
    units = semantic_index.selected_parent_index_state(root, path).document.units
    [unit] = [unit for unit in units if unit.anchor == anchor]
    return observe_memory.unit_id(unit)


@pytest.mark.parametrize("links", [[_SOURCE_LINK], None], ids=["repeated link", "no link"])
def test_an_origin_sent_with_an_unchanged_observation_is_saved(tide, links, request):
    """Defect: the call answered that nothing changed, and the origin in its text was lost."""
    from evermatter import provenance

    root, edit, state = tide
    source = _TIDE_PAGES["Knowledge Base/Sources/tide-export.md"]
    block = provenance.encode_origin({
        "inputs": {"original": {"reference": memory_refs.ref_from_markdown(source),
                                "version": provenance.evidence_version(source)}},
        "assessments": [],
        "bindings": [{"inputs": ["original"], "scope": {"kind": "unit", "unit_ref": "#log"}}],
    }, authoring=True)
    held = state()
    saved = edit("edit_observation", observation=_unit_id(root, "log"), text="Read the log.\n\n" + block,
                 unlinked_reason="No note fits.", **({"links": links} if links else {}))
    assert "error" not in saved and saved["user_summary"].startswith("Updated"), saved
    assert state() != held
    stored_mode = request.node.callspec.params["tide"] == "store"
    page = stored_body(root, _TIDE).decode() if stored_mode else (root / _TIDE).read_text(encoding="utf-8")
    bound = provenance.parse_origin(page, managed=True, strict=True).payload
    assert [binding["scope"]["unit_ref"] for binding in bound["bindings"]], page


@pytest.mark.parametrize("path, anchor, text", [
    (_PIER, "close", "Close it at spring tide."), (_TIDE, "log", "Read the log."),
], ids=["entity page", "compiled page without a decision"])
def test_a_reason_that_an_unchanged_observation_cannot_record_is_named(tide, path, anchor, text):
    """Defect: the reply said only that the link was there, so the caller took the reason as recorded."""
    root, edit, state = tide
    # The file vault's fixture can only stop its writer after a write.
    assert "error" not in edit("replace_text", note=_PIER, old_text="# Old pier", new_text="# The old pier")
    held = state()
    reply = edit("edit_observation", note=path, observation=_unit_id(root, anchor, path), text=text,
                 links=[_SOURCE_LINK], unlinked_reason="No note fits.")
    _assert_already_linked(reply)
    assert len([line for line in reply.get("warnings", []) if "reason was not recorded" in line]) == 1, reply
    assert state() == held


def test_a_call_that_repeats_what_an_observation_says_changes_nothing(tide):
    """Defect: the same verdict or the same text sent twice answered "Not saved"."""
    root, edit, state = tide
    verdict = dict(unit="pier", verdict="confirmed")
    first = edit("assess_observation", **verdict, unlinked_reason="No note fits.")
    assert "error" not in first and first["user_summary"].startswith("Updated"), first
    held = state()
    said = "The observation already says this; nothing changed."
    _assert_already_linked(edit("assess_observation", **verdict), said)
    _assert_already_linked(edit("edit_observation", observation=_unit_id(root, "log"), text="Read the log."), said)
    assert state() == held
    changed = edit("assess_observation", unit="pier", verdict="refuted")
    assert "error" not in changed and changed["user_summary"].startswith("Updated"), changed


def test_a_fenced_connector_gets_the_answer_for_a_repeated_link(tide, tmp_path, monkeypatch):
    """The release gate finds the page of a unit reference by the page's hash in the reply."""
    root, edit, state = tide
    link = dict(unit="pier", links=[_SOURCE_LINK])
    assert "error" not in edit("link_observation", **link, unlinked_reason="No note fits yet.")
    from evermatter.governance import policy

    # Everything outside the notes and sources is withheld, so a reference that no page explains is too.
    restrict_external(root, "residual: true")
    (policy.governance_root(root) / "scopes" / "open.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAX\npaths: ["Notes/**", "Sources/**"]\n', encoding="utf-8")
    held = state()
    config = tmp_path / "host-boundary.json"
    config.write_text(json.dumps({
        "version": 1, "default_denied_scope_ids": ["01ARZ3NDEKTSV4RRFFQ69G5FAV"], "clients": [],
    }), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_CONNECTOR_BOUNDARY_CONFIG", str(config))
    _assert_already_linked(edit("link_observation", **link))
    assert state() == held


def _correction(root, anchor="log", content="Read the log."):
    """A curation plan with one correction of an observation on the page."""
    [unit] = [unit for unit in semantic_index.selected_parent_index_state(root, _TIDE).document.units
              if unit.anchor == anchor]
    _, guard = vault_module.read_guarded_text(root, root / _TIDE)
    return {"version": 1, "title": "Correct the log", "steps": [{
        "step_id": "correct", "kind": "observe-unit", "args": {"path": _TIDE, "why": "Check the log.", "observation": {
            "unit_ref": unit.unit_ref, "expected_fingerprint": unit.fingerprint,
            "expected_hash": guard.expected_content_hash, "kind": unit.kind, "category": unit.category,
            "content": content}}}]}


def _apply(root, sealed):
    return curation.apply(root, run_id=sealed["run_id"], plan_id=sealed["plan_id"],
                          expected_plan_fingerprint=sealed["plan_fingerprint"], why="Approved.")


@pytest.fixture(params=["file", "store"])
def owner_tide(request):
    """The page for direct calls by its owner, on the store's thread in store mode: `(root, page bytes)`."""
    from evermatter.governance import principal

    store = request.param == "store"
    root = request.getfixturevalue("served" if store else "vault")
    pages = {**_TIDE_PAGES, _TIDE: _TIDE_PAGES[_TIDE].replace(
        "# Tide\n\n", "# Tide\n\nIt follows [[Knowledge Base/Notes/Observations/Harbour]].\n\n")}
    if store:
        write.commit(request.getfixturevalue("writer"), write.StoreChange(
            write.Origin.GOVERNED, "Record the pages.",
            puts=tuple(write.PagePut(rel, text.encode()) for rel, text in pages.items()),
        ))
    else:
        for rel, text in pages.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(text.encode())
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        # In file mode a repeated text changes nothing only on a page that an observation call already dated today.
        dated = _correction(root, "check", "Check the high tide.")["steps"][0]["args"]
        commands.op_observe_memory(root, path=_TIDE, operation="update", reason="Date it.", **dated["observation"])
        yield root, lambda: stored_body(root, _TIDE) if store else (root / _TIDE).read_bytes()


def test_a_curation_step_that_changes_nothing_is_refused_when_it_is_prepared(owner_tide):
    """Defect: the plan was sealed, and its run then ended blocked with an uncertain outcome."""
    root, state = owner_tide
    held = state()
    with pytest.raises(curation.CurationError, match="CURATION_NOTHING_TO_CHANGE") as refused:
        curation.propose(root, _correction(root), allow_records=True)
    for part in ("step 'correct'", _TIDE, "Nothing of this plan was saved", "Leave this step out"):
        assert part in str(refused.value), refused.value
    assert state() == held


@pytest.mark.parametrize("owner_tide", ["file"], indirect=True)
def test_a_step_on_a_withheld_page_is_refused_alike_whether_or_not_its_text_is_new(owner_tide):
    """A restricted caller must not learn from the refusal that a page it cannot see says a text."""
    from evermatter.governance import egress, membership, policy, principal

    root, _ = owner_tide
    plans = [_correction(root), _correction(root, content="Read the tide log.")]
    governance = root / "Knowledge Base" / "_Governance"
    for folder, text in (
        ("scopes", f'name: Withheld\npaths: ["{_TIDE}"]\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAE\n'),
        ("rules", 'id: 01ARZ3NDEKTSV4RRFFQ69G5FAF\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAE"]\naudience: client-a\nceiling: 0\n'),
    ):
        (governance / folder).mkdir(parents=True, exist_ok=True)
        (governance / folder / "withheld.yaml").write_text(f"governance_version: 1\n{text}", encoding="utf-8")
    egress.clear_decision_memo()
    membership.clear_memo()
    policy._CACHE.clear()
    said = []
    with principal.request_scope(principal.RequestPrincipal(audience_id="client-a", surface="mcp")):
        for plan in plans:
            with pytest.raises(ValueError) as refused:
                curation.propose(root, plan, allow_records=True)
            said.append(str(refused.value))
    assert said[0] == said[1], said
    # It names the path that the caller sent, as it does for a page that does not exist.
    assert "unavailable" in said[0] and "NOTHING_TO_CHANGE" not in said[0], said


def test_a_sealed_curation_step_with_nothing_left_to_change_fails_and_does_not_block(owner_tide, monkeypatch):
    root, state = owner_tide
    with monkeypatch.context() as earlier:
        earlier.setattr(curation, "_require_change", lambda *_: None)
        sealed = curation.propose(root, _correction(root), allow_records=True)
    held = state()
    for attempt in (lambda: _apply(root, sealed),
                    lambda: curation.resume(root, run_id=sealed["run_id"], plan_id=sealed["plan_id"])):
        with pytest.raises(curation.CurationError, match="CURATION_NOTHING_TO_CHANGE") as refused:
            attempt()
        said = str(refused.value)
        assert "step 'correct'" in said and "Nothing of this plan was saved" not in said, said
        now = curation.CurationStore(root).reconstruct(sealed["run_id"])
        assert now["committed_steps"] == [] and now["receipts"][0]["outcome"] == "failed", now
        assert now["receipts"][0]["error_code"] == "CURATION_NOTHING_TO_CHANGE"
    assert state() == held


def test_a_curation_step_whose_change_landed_before_a_stop_is_done_on_resume(owner_tide, monkeypatch):
    """The page already holds the new text then, which must not read as a step with nothing to change."""
    root, state = owner_tide
    sealed = curation.propose(root, _correction(root, content="Read the tide log."), allow_records=True)

    def stop(name):
        if name == "after-leaf-witness":
            raise curation.CurationFault(name)

    with monkeypatch.context() as crash:
        crash.setattr(curation, "_fault_barrier", stop)
        with pytest.raises(curation.CurationFault, match="after-leaf-witness"):
            _apply(root, sealed)
    held = state()
    monkeypatch.setattr(curation, "_dispatch_step", lambda *_, **__: pytest.fail("ran the step twice"))
    curation.resume(root, run_id=sealed["run_id"], plan_id=sealed["plan_id"])
    assert curation.CurationStore(root).reconstruct(sealed["run_id"])["committed_steps"] == ["correct"]
    assert state() == held


@pytest.mark.parametrize("tide", ["store"], indirect=True)
@pytest.mark.parametrize("text", ["Close it at every tide.", "Close it at each tide."], ids=["same text", "new text"])
def test_an_edit_that_names_no_links_says_which_supersession_stays(tide, text):
    """Defect: the caller asked for no links, and heard only that the observation already says this."""
    root, edit, _ = tide
    first = edit("supersede_observation", unit="pier", text="Close it at every tide.", unlinked_reason="No note fits.")
    assert "error" not in first, first
    [successor] = [unit for unit in semantic_index.selected_parent_index_state(root, _TIDE).document.units
                   if unit.content == "Close it at every tide."]
    reply = edit("edit_observation", observation=observe_memory.unit_id(successor), text=text, links=[],
                 kind=successor.kind, unlinked_reason="No note fits.")
    assert "error" not in reply, reply
    assert reply["user_summary"].startswith("Updated") is (text != "Close it at every tide."), reply
    said = " ".join([reply["user_summary"], *reply.get("warnings", [])])
    assert said.count("supersedes") == 1 and "#pier" in said and "stays" in said, reply
    assert rows(root, "SELECT relation_type FROM store_relationships") == [("supersedes",)]


def test_a_previewed_repeated_link_is_refused_when_the_page_changed_in_between(tide):
    """The answer for a repeated link must not hide a page that someone else changed after the preview."""
    _, edit, state = tide
    link = dict(unit="pier", links=[_SOURCE_LINK])
    assert "error" not in edit("link_observation", **link, unlinked_reason="No note fits yet.")
    preview = edit("link_observation", **link, preview=True)
    token = preview["semantic"].get("transition_token")
    assert token, preview
    _assert_already_linked(edit("link_observation", **link, review=token))
    other = edit("replace_text", old_text="Check the tide.", new_text="Check the spring tide.")
    assert "error" not in other, other
    held = state()
    refused = edit("link_observation", **link, review=token)
    assert "error" in refused and "transition token does not match" in json.dumps(refused).lower(), refused
    assert state() == held


def test_a_one_line_observation_that_mixes_a_source_citation_with_another_link_keeps_each_in_one_place(
    served, writer,  # noqa: F811
):
    """A one-line observation lifts its links to the page only when every one is a source citation. A call that
    mixes one with another link keeps both as stored rows of the line, so no target lands in the page's `sources`
    and in a stored row at once."""
    note = "Knowledge Base/Notes/Observations/Tide.md"
    source = "Knowledge Base/Sources/tide-export.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the pages.", puts=(
            write.PagePut(note, (
                b"---\ntitle: Tide\ntype: insight\nstatus: active\n"
                b"exomem_id: 00000000-0000-4000-8000-000000000095\n---\n\n# Tide\n\nExisting prose.\n"
            )),
            write.PagePut(source, (
                b"---\ntype: source\ntitle: Tide export\ningested_into: []\n"
                b"exomem_id: 00000000-0000-4000-8000-000000000096\n---\n\n# Tide export\n\nTwo high tides.\n"
            )),
            write.PagePut("Knowledge Base/Notes/Observations/Harbour.md", (
                b"---\ntitle: Harbour\ntype: insight\nstatus: active\n"
                b"exomem_id: 00000000-0000-4000-8000-000000000097\n---\n\n# Harbour\n\nThe pier floods at spring tide.\n"
            )),
        ),
    ))
    with library_scope():
        saved = commands.op_observe_memory(
            served, path=note, operation="add", category="finding", content="The export lists two high tides.",
            relations=[
                {"kind": "derived_from", "target": "[[Knowledge Base/Sources/tide-export]]"},
                {"kind": "supports", "target": "[[Knowledge Base/Notes/Observations/Harbour]]"},
            ],
        )
    assert saved["mutated"], saved
    frontmatter, _, _ = vault_module.parse_frontmatter(stored_body(served, note).decode())
    assert "sources" not in frontmatter, frontmatter
    source_frontmatter, _, _ = vault_module.parse_frontmatter(stored_body(served, source).decode())
    assert source_frontmatter.get("ingested_into") == [], source_frontmatter
    assert rows(served, """
        SELECT relation_type, target_page_path FROM store_relationships
        WHERE retired_revision IS NULL ORDER BY relation_type
    """) == [
        ("derived_from", source),
        ("supports", "Knowledge Base/Notes/Observations/Harbour.md"),
    ]


SIGNAL = "Knowledge Base/Notes/Observations/Signal.md"


def _claim_with_stored_links(served, writer, count, *, secret=()):  # noqa: F811
    """The unit ref of a claim whose `count` stored `supports` links each name a page of their own; the pages
    numbered in `secret` carry the tag the external caller's policy withholds."""
    targets = [f"Knowledge Base/Notes/Observations/Pier {number:02d}.md" for number in range(count)]
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the pages.", puts=(
            write.PagePut(SIGNAL, (
                b"---\ntitle: Signal\ntype: insight\nstatus: active\n"
                b"exomem_id: 00000000-0000-4000-8000-000000000098\n---\n\n# Signal\n\n"
                b"## Claim\n- id: lamp\n- category: rule\n\nLight the lamp at dusk.\n"
            )),
            *(write.PagePut(target, (
                f"---\ntitle: Pier {number:02d}\ntype: insight\nstatus: active\n"
                f"{'tags: [secret]' if number in secret else 'tags: [pier]'}\n"
                f"exomem_id: 00000000-0000-4000-8000-{number + 200:012d}\n---\n\n# Pier\n\nThe pier floods.\n"
            ).encode()) for number, target in enumerate(targets)),
        ),
    ))
    with library_scope():
        if targets:
            commands.op_observe_memory(
                served, path=SIGNAL, operation="assess", unit="lamp", reason="Record the support.",
                relations=[{"kind": "supports", "target": f"[[{target.removesuffix('.md')}]]"} for target in targets],
            )
        return commands.op_read_memory(served, path=SIGNAL, units=True)["units"][0]["unit_ref"]


def _unit_read(served, unit_ref, **options):  # noqa: F811
    return commands.op_read_memory(served, path=SIGNAL, unit_ref=unit_ref, **options)


def test_an_exact_unit_read_lists_its_stored_links_unasked(served, writer):  # noqa: F811
    """Defect (2026-12-24): a link stored on a one-line observation was kept, but an exact read of the line showed
    nothing of it unless the agent knew to ask, so an agent that checked its save believed the link was lost."""
    unit_ref = _claim_with_stored_links(served, writer, 1)
    with library_scope():
        unit = _unit_read(served, unit_ref)
    assert unit["stored_relationships"] == {
        "status": "available", "total": 1, "next_after": None,
        "items": [{**unit["stored_relationships"]["items"][0], "kind": "supports",
                   "target_path": "Knowledge Base/Notes/Observations/Pier 00.md", "target_anchor": None}],
    }, unit
    # `relations` stays what the page's own text states, which names no link here.
    assert unit["unit"]["relations"] == [], unit["unit"]
    assert "stored_relationships_unchecked" not in unit


def test_an_exact_unit_read_without_stored_links_is_unchanged(served, writer, monkeypatch):  # noqa: F811
    unit_ref = _claim_with_stored_links(served, writer, 0)
    with library_scope():
        listed = _unit_read(served, unit_ref)
        monkeypatch.setattr(commands, "_unasked_stored_relationships", lambda *_arguments: {})
        unlisted = _unit_read(served, unit_ref)
    assert json.dumps(listed) == json.dumps(unlisted)
    assert not {"stored_relationships", "stored_relationships_unchecked"} & set(listed)


def test_an_unasked_unit_read_lists_ten_stored_links_and_an_asked_one_pages_as_before(served, writer):  # noqa: F811
    unit_ref = _claim_with_stored_links(served, writer, 12)
    with library_scope():
        unasked = _unit_read(served, unit_ref)["stored_relationships"]
        asked = _unit_read(served, unit_ref, relationship_limit=50)["stored_relationships"]
        first = _unit_read(served, unit_ref, relationship_limit=4)["stored_relationships"]
        rest = _unit_read(served, unit_ref, relationship_after=tuple(unasked["next_after"]))["stored_relationships"]
    assert (unasked["total"], len(unasked["items"])) == (12, 10) and unasked["next_after"] is not None
    assert (asked["total"], len(asked["items"]), asked["next_after"]) == (12, 12, None)
    assert (first["total"], len(first["items"])) == (12, 4)
    assert asked["items"] == unasked["items"] + rest["items"]


@pytest.mark.parametrize("refusal", ["parser pass", "fault"])
def test_an_unasked_unit_read_that_cannot_check_its_stored_links_says_so_and_still_answers(
    served, writer, monkeypatch, refusal,  # noqa: F811
):
    unit_ref = _claim_with_stored_links(served, writer, 1)

    def refuse(*_arguments, **_keywords):
        if refusal == "parser pass":
            raise OpError(store_read.DERIVED_BEHIND, "The stored semantic rows are not yet qualified.", "Wait.")
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store_read, "require_current_parser", refuse)
    with library_scope():
        unit = _unit_read(served, unit_ref)
    assert unit["status"] == "found" and "stored_relationships" not in unit, unit
    assert unit["stored_relationships_unchecked"] == commands.STORED_RELATIONSHIPS_UNCHECKED


def test_the_read_engine_gets_no_unit_read_while_the_entity_types_cannot_be_read(served, writer):  # noqa: F811
    """Catches an engine that shows a unit as one without stored links, where Python says that it could not look."""
    _claim_with_stored_links(served, writer, 1)
    unchecked = {"stored_relationships_unchecked": commands.STORED_RELATIONSHIPS_UNCHECKED}
    with library_scope():
        assert read_engine_unit_state.state(served) is not None
        assert commands._unasked_stored_relationships(served, SIGNAL, "lamp")["stored_relationships"]["total"] == 1
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Too many types.", puts=(write.PagePut(
        entity_types.extension_registry_path(served).relative_to(served).as_posix(),
        b"#" * (vocabulary_registry.MAX_OVERLAY_BYTES + 1),
    ),)))
    with library_scope():
        assert commands._unasked_stored_relationships(served, SIGNAL, "lamp") == unchecked
        assert read_engine_unit_state.state(served) is None


@pytest.mark.parametrize("secret", [(1,), (0, 1)], ids=["one withheld", "all withheld"])
def test_an_unasked_unit_read_shows_no_sign_of_a_link_whose_far_end_the_caller_may_not_see(
    served, writer, monkeypatch, secret,  # noqa: F811
):
    restrict_external(served, 'tags: ["secret"]')
    unit_ref = _claim_with_stored_links(served, writer, 2, secret=secret)
    with library_scope():
        owned = _unit_read(served, unit_ref)
    with request_scope(EXTERNAL):
        shared = _unit_read(served, unit_ref)
        monkeypatch.setattr(commands, "_unasked_stored_relationships", lambda *_arguments: {})
        unlisted = _unit_read(served, unit_ref)
    assert owned["stored_relationships"]["total"] == 2, owned
    if secret == (1,):
        assert shared["stored_relationships"]["total"] == 1, shared
        assert [item["target_path"] for item in shared["stored_relationships"]["items"]] == [
            "Knowledge Base/Notes/Observations/Pier 00.md",
        ]
    else:
        # Not a total, not a notice: the reply is the one a unit without stored links gets.
        assert json.dumps(shared) == json.dumps(unlisted), shared


def test_an_observation_relation_the_registry_does_not_know_is_refused_before_it_queues(
    served, writer, corpus_cache_on,  # noqa: F811
):
    """Defect: an observation that named a relation type the registry does not know came back queued and failed only
    at its replay with INVALID_SEMANTIC_RELATION, because no check before queueing ran the relation's registry
    resolution. The check gives the commit's own refusal."""
    source_path = "Knowledge Base/Notes/Observations/Tide.md"
    photo_path = "Knowledge Base/Sources/Photograph/Harbour/2026-12-06 tide table.jpg.md"
    photo_id = "5f0c6a52-9d3e-4c1b-8a7f-2e6d4b9c1a30"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the pages.",
        puts=(
            write.PagePut(source_path, b"---\ntitle: Tide\ntype: insight\nstatus: active\n---\n\n# Tide\n"),
            write.PagePut(photo_path, f"---\ntype: source\ntitle: Tide table\nexomem_id: {photo_id}\n---\n\n# Tide table\n".encode()),
        ),
    ))
    observe = dict(
        path=source_path, operation="add", category="finding", content="The table lists two high tides.",
        relations=[{"kind": "no_such_relation_kind", "target": f"exomem://memory/{photo_id}"}],
    )
    with pytest.raises(ValueError, match="INVALID_SEMANTIC_RELATION") as committed:
        commands.op_observe_memory(served, **observe)
    # The serving process keeps the semantic corpus and the link resolver resident; the check reads only those.
    commands.op_remember(
        served, validate_only=True, content="# Warm\n\n## Observations\n\n- [rule] Keep it warm #cache\n",
        title="Warm", slug="warm", suggestions=False,
    )
    find.shared_resolver(served)
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "observe_memory")

    refusal = commands.declared_refusal_before_queueing(command, observe, served)

    assert refusal is not None and str(refusal) == str(committed.value)
    assert commands.declared_refusal_before_queueing(
        command, {**observe, "relations": [{"kind": "evidenced_by", "target": f"exomem://memory/{photo_id}"}]}, served,
    ) is None


def test_an_observation_the_registry_or_a_profile_page_refuses_is_refused_before_it_queues_on_a_served_store(
    served, writer, corpus_cache_on,  # noqa: F811
):
    """Defect: an observation of a kind that the registry does not admit, or of a profile page named by its title and
    sent without the page's reviewed preview, came back queued and failed only at its replay, with
    UNSUPPORTED_SEMANTIC_KIND or PROFILE_PREVIEW_REQUIRED. The checks give the commit's own refusals from the pages
    that the serving process holds."""
    insight_path = "Knowledge Base/Notes/Observations/Tide.md"
    profile_path = "Knowledge Base/Notes/Profiles/harbour.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the pages.",
        puts=(
            write.PagePut(insight_path, b"---\ntitle: Tide\ntype: insight\nstatus: active\n---\n\n# Tide\n"),
            write.PagePut(profile_path, b"---\ntitle: Harbour\ntype: profile\nstatus: draft\n---\n\n# Harbour\n"),
        ),
    ))
    unknown_kind = dict(path=insight_path, operation="add", category="finding", content="Two high tides.",
                        kind="no_such_kind")
    on_a_profile = dict(path="Harbour", operation="add", category="rule", content="Prefer short sessions.")
    committed = {}
    for name, call in (("kind", unknown_kind), ("profile", on_a_profile)):
        with pytest.raises(ValueError) as error:
            commands.op_observe_memory(served, **call)
        committed[name] = error.value
    assert "UNSUPPORTED_SEMANTIC_KIND" in str(committed["kind"])
    assert "PROFILE_PREVIEW_REQUIRED" in str(committed["profile"])
    # The serving process keeps the semantic corpus and the link resolver resident; the checks read only those.
    commands.op_remember(
        served, validate_only=True, content="# Warm\n\n## Observations\n\n- [rule] Keep it warm #cache\n",
        title="Warm", slug="warm", suggestions=False,
    )
    find.shared_resolver(served)
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "observe_memory")

    for name, call in (("kind", unknown_kind), ("profile", on_a_profile)):
        refusal = commands.declared_refusal_before_queueing(command, call, served)
        assert refusal is not None and str(refusal) == str(committed[name])
    unkinded = {name: value for name, value in unknown_kind.items() if name != "kind"}
    assert commands.declared_refusal_before_queueing(command, unkinded, served) is None


def test_relationships_can_read_endpoints_on_a_read_only_reference(served, writer):  # noqa: F811
    from evermatter import audit

    manual = "Reference/Manual.md"
    source_path = "Knowledge Base/Notes/Observations/Tide.md"
    companion_path = "Knowledge Base/Notes/Observations/Companion.md"
    (served / manual).parent.mkdir()
    source_id = "e8f840b6-3cf8-44cf-ab95-12d05683a194"
    source = (
        f"---\ntitle: Tide\ntype: insight\nstatus: active\nexomem_id: {source_id}\n---\n\n"
        "See [[Companion]].\n\n- [rule] Check the tide. ^tide\n"
    ).encode()
    companion = b"---\ntitle: Companion\ntype: insight\nstatus: active\n---\n\nRecord tide changes.\n"
    original = b"---\ntitle: Manual\n---\n\n- [rule] Light the lamp. ^lamp\n"
    (served / manual).write_bytes(original)
    imported = importer.Importer(served, run=lambda work: work(writer)).import_paths([manual])
    assert imported.refreshed == [manual]
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record an observation.",
        puts=(write.PagePut(source_path, source), write.PagePut(companion_path, companion)),
    ))
    claim = semantic_index.selected_parent_index_state(served, source_path).document.units[0]
    result = commands.op_observe_memory(
        served, path=source_path, operation="assess", unit=observe_memory.unit_id(claim),
        kind="claim",
        relations=[
            {"kind": "supports", "target": "[[Reference/Manual]]"},
            {"kind": "supports", "target": "[[Reference/Manual#^lamp]]"},
        ],
        reason="Connect to the reference.",
    )
    assert result["mutated"]
    assert not projector.Projector(served, run=lambda work: work(writer)).run_pass().deferred
    assert (served / manual).read_bytes() == original
    with library_scope():
        linked = unit_edges.relationship_page(served, source_path, "tide")
        report = audit.audit(served, categories=[audit.RELATIONSHIP_ORPHAN])
    assert {(edge.target_path, edge.target.anchor if edge.target else None) for edge in linked.edges} == {
        (manual, None), (manual, "lamp"),
    }
    assert not report.findings
    (served / manual).unlink()
    with library_scope():
        assert unit_edges.relationship_page(served, source_path, "tide").total == 0
        report = audit.audit(served, categories=[audit.RELATIONSHIP_ORPHAN])
    assert {(item.path, item.meta.get("anchor")) for item in report.findings} == {
        (manual, None), (manual, "lamp"),
    }


def test_a_unit_linked_before_the_writer_changed_keeps_its_stored_identity(
    served, writer,  # noqa: F811
):
    ids = {ALPHA: memory_refs.new_id(), BETA: memory_refs.new_id()}
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record the rules.", puts=(
        write.PagePut(ALPHA, f"---\nexomem_id: {ids[ALPHA]}\n---\n\n- [rule] Check the tide. ^tide\n".encode()),
        write.PagePut(BETA, f"---\nexomem_id: {ids[BETA]}\n---\n\n- [rule] Light the lamp. ^lamp\n".encode()),
    )))
    vault_module.batch_atomic_write((), vault_root=served, _relationship_change=relationships.Change(
        actor="owner",
        # The identities an earlier release stored, in the scheme it wrote.
        identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide", f"exomem://memory/{ids[ALPHA]}"),
                    relationships.UnitIdentity("lamp-id", BETA, "lamp", f"exomem://memory/{ids[BETA]}")),
        added=(relationships.Relationship("edge-id", "tide-id", "supports", "lamp-id"),),
        reason="Link the two rules.",
    ))

    plan = unit_edges.plan_change(
        served, source=unit_edges.End(ALPHA, "tide", memory_refs.memory_ref(ids[ALPHA])),
        targets=(("supports", unit_edges.End(BETA, "lamp", memory_refs.memory_ref(ids[BETA]))),),
        visible=None, replacing=False, reason=None, writes=(), guards=(), preserved_types=frozenset(),
    )

    # The link already holds between the stored identities, so the unchanged pages get no second identity.
    assert plan is not None and plan.change is None


def _linked_pages(served, writer):  # noqa: F811
    """ALPHA supports BETA, projected; returns the projector, the watcher and ALPHA's relations file."""
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the rules.",
        puts=(write.PagePut(ALPHA, b"# Alpha\n\n- [rule] Check the tide. ^tide\n"),
              write.PagePut(BETA, b"# Beta\n\n- [rule] Light the lamp. ^lamp\n")),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                        relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("edge-id", "tide-id", "supports", "lamp-id"),),
        ),
    ))
    projection = projector.Projector(served, run=lambda work: work(writer))
    assert not projection.run_pass().deferred
    return projection, importer.Importer(served, run=lambda work: work(writer)), relationship_files.path_for(ALPHA)


def _save_alpha(writer, text):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Say more.",
        puts=(write.PagePut(ALPHA, b"# Alpha\n\n- [rule] Check the tide. ^tide\n\n" + text),),
    ))


def test_the_watcher_never_takes_a_relations_file_that_evermatter_just_wrote_for_an_edit(
    served, writer, monkeypatch,  # noqa: F811
):
    """The watcher's event arrives after the file is installed and before the page's own record."""
    projection, watcher, artifact = _linked_pages(served, writer)
    _save_alpha(writer, b"The tide turns.\n")
    seen = []
    recorded = projector.Projector._record_projected

    def record_after_the_watcher(self, page, *rest):
        if page.path == ALPHA:
            seen.append(watcher.import_paths([artifact]))
        recorded(self, page, *rest)

    monkeypatch.setattr(projector.Projector, "_record_projected", record_after_the_watcher)
    assert projection.run_pass().held == 0
    [report] = seen
    assert (report.held, report.imported) == ([], [])
    assert rows(served, "SELECT path FROM store_held") == []


@pytest.mark.parametrize("first", ["watcher", "projector"])
def test_a_relations_file_whose_record_a_crash_lost_is_not_held_after_a_later_save(
    served, writer, first,  # noqa: F811
):
    projection, watcher, artifact = _linked_pages(served, writer)
    before = rows(served, "SELECT sha256, size, mtime_ns, revision FROM store_manifest WHERE path = ?", artifact)[0]
    _save_alpha(writer, b"The tide turns.\n")
    assert projection.run_pass().held == 0
    published = (served / artifact).read_bytes()
    with writer.handle.transaction() as tx:  # the crash came after the install and before the record
        write.record_manifest(tx, artifact, *before)
    _save_alpha(writer, b"The tide turns twice.\n")
    if first == "watcher":
        report = watcher.import_paths([artifact])
        assert (report.held, report.imported) == ([], [])
    report = projection.run_pass()
    assert (report.held, report.deferred) == (0, {})
    assert (served / artifact).read_bytes() != published
    assert rows(served, "SELECT path FROM store_held") == []


def test_a_hold_of_evermatters_own_file_clears_and_a_hold_of_a_persons_edit_stays(served, writer):  # noqa: F811
    projection, watcher, artifact = _linked_pages(served, writer)
    beta = relationship_files.path_for(BETA)
    own, edit = (served / artifact).read_bytes(), (served / beta).read_bytes() + b"A person's line.\n"
    (served / beta).write_bytes(edit)
    assert watcher.import_paths([beta]).held == [beta]
    with writer.handle.transaction() as tx:
        projector.record_held(tx, artifact, "edit", 1, 1, hashlib.sha256(own).hexdigest(), own)
        projector.record_held(tx, ALPHA, "edit", 1, 1, hashlib.sha256((served / ALPHA).read_bytes()).hexdigest(), None)
    watcher.sweep()
    assert rows(served, "SELECT path FROM store_held") == [(beta,)]
    assert (served / beta).read_bytes() == edit


def test_a_held_older_rendering_is_released_when_its_page_is_projected_again(served, writer):  # noqa: F811
    projection, _watcher, artifact = _linked_pages(served, writer)
    old = (served / artifact).read_bytes()
    with writer.handle.transaction() as tx:
        tx.execute("DELETE FROM store_manifest WHERE path = ?", (artifact,))
        projector.record_held(tx, artifact, "edit", None, None, hashlib.sha256(old).hexdigest(), old)
    _save_alpha(writer, b"The tide turns.\n")
    assert projection.run_pass().held == 0
    assert rows(served, "SELECT path FROM store_held") == []
    assert (served / artifact).read_bytes() != old


@pytest.mark.parametrize("header", [
    b"[" * 200_000,
    b'{"a":' * 60_000,
    b'{"revision": 1, "canonical_sha256": "\\ud800"}',
    b'{"revision": 1, "revision": 1}',
    b'{"revision": true}',
    b'{"revision": 1, "canonical_sha256": ["x"]}',
    b"\xff\xfe",
    b'["revision"]',
    b"",
    None,
], ids=["deep", "deep and long", "surrogate", "repeated", "boolean", "list digest", "not text", "no object", "empty", "half a pair in an id"])
def test_a_relations_file_that_cannot_be_read_is_held_and_stops_no_other_file(served, writer, header):  # noqa: F811
    """Defect: one malformed relations file ended each pass, so no later page was imported or written."""
    projection, watcher, artifact = _linked_pages(served, writer)
    if header is None:
        own = (served / artifact).read_bytes().rstrip(b"\n")
        half = json.dumps("\ud800").encode()
        header = re.sub(rb'("id": ?)"[^"]+"', lambda found: found[1] + half, own)
        assert header != own
    (served / artifact).write_bytes(header + b"\n")
    person = "Knowledge Base/Notes/A person wrote this.md"
    (served / person).write_bytes(b"# A person wrote this\n")
    _save_alpha(writer, b"The tide turns.\n")
    later = "Knowledge Base/Notes/Zenith.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "later", puts=(write.PagePut(later, b"# Z\n"),)))
    watcher.import_paths([artifact, person])
    projection.run_pass()
    assert rows(served, "SELECT path FROM store_pages WHERE path = ?", person) == [(person,)]
    assert (served / later).read_bytes() == b"# Z\n"
    assert (served / artifact).read_bytes() == header + b"\n"
    assert [path for (path,) in rows(served, "SELECT path FROM store_held")] == [artifact]


@pytest.mark.parametrize("field", ["id", "source_unit_id", "relation_type", "target_page_path", "target_page_ref"])
def test_half_a_character_pair_in_a_relationship_is_no_text(field):
    """Defect: the store took such an id in and could not read it back, so every later pass failed."""
    row = {"id": "r", "source_unit_id": "u", "relation_type": "supports", "target_unit_id": None,
           "target_page_path": "Knowledge Base/Notes/A.md", "target_page_ref": None}
    assert relationship_files._relationship(row)
    row[field] = "\ud800" + ("/A.md" if field == "target_page_path" else "")
    with pytest.raises(OpError):
        relationship_files._relationship(row)
