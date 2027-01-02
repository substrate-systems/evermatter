"""The store commits relationship history and projection work with its page changes."""

import hashlib
import json
import re
import shutil
import sqlite3
import time
from contextlib import closing
from dataclasses import replace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import rows, stored, stored_body, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_served import store_thread
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    command_surface,
    commands,
    context_refs,
    context_views,
    curation,
    entity_types,
    epistemic_graph,
    find,
    held_operation,
    memory_refs,
    memory_settings,
    observe_memory,
    read_engine_unit_state,
    request_budget,
    reserved_paths,
    schema,
    semantic_contract,
    semantic_index,
    semantic_writes,
    session_units,
    state_migration,
    state_paths,
    unit_corrections,
    unit_edges,
    vault_portability,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError, error_dict, public_refusal
from evermatter.collection_store import connection, preview
from evermatter.governance import egress, policy
from evermatter.governance.principal import (
    ClientBinding,
    OriginSessionBinding,
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.server_rest import RestJSONResponse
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


@pytest.fixture(autouse=True)
def _a_loaded_host_reads_links_slowly(monkeypatch: pytest.MonkeyPatch) -> None:
    """A lookup that runs out of its short bound says so in place of its links, which is another case than these."""
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 10.0)


def store_without_extra_pages(root, other):
    """Copy the common fixture before adding pages that only one vault will ever hold."""
    shutil.copytree(root, other)
    state = state_paths.vault_state_dir(other)
    state.mkdir(parents=True)
    manifest = state_migration._load_manifest(state_paths.vault_state_dir(root), vault_root=root)
    manifest["vault_identity"] = state_paths.vault_state_key(other)
    state_migration._write_manifest(state, manifest)
    with closing(sqlite3.connect(connection.store_path(root))) as source:
        with closing(sqlite3.connect(connection.store_path(other))) as destination:
            source.backup(destination)
    return other


def reply_bytes(reply):
    return RestJSONResponse(reply).body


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


def test_linking_a_compact_unit_in_store_mode_keeps_it_plain_unless_the_call_needs_a_rich_unit(served, writer):  # noqa: F811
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
            commands.op_observe_memory(served, **link, verdict="refuted")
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


def test_add_observation_keeps_a_plain_lines_link_to_another_page_as_a_stored_link(stored, monkeypatch):  # noqa: F811
    """Defect (2026-12-31): the `links` text told agents that a plain line could only cite its Source or
    Evidence, while a store keeps any registered relation on one, so agents wrote no link."""
    from test_consolidated_tools import _build, _tool

    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance import principal

    note = "Knowledge Base/Notes/Observations/Tide.md"
    target = "Knowledge Base/Notes/Observations/Harbour.md"
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record the pages.", puts=(
                write.PagePut(note, (
                    b"---\ntitle: Tide\ntype: insight\nstatus: active\n"
                    b"exomem_id: 00000000-0000-4000-8000-000000000095\n---\n\n# Tide\n\nExisting prose.\n"
                )),
                write.PagePut(target, (
                    b"---\ntitle: Harbour\ntype: insight\nstatus: active\n"
                    b"exomem_id: 00000000-0000-4000-8000-000000000096\n---\n\n# Harbour\n\nThe pier floods.\n"
                )),
            ),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected == 2
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        saved = _tool(mcp, "add_observation", {
            "note": note, "category": "finding", "text": "Spring tides reach the pier.",
            "links": [{"relation": "supports", "page": "Harbour"}],
        })
    assert "error" not in saved, saved
    assert "- [finding] Spring tides reach the pier." in stored_body(stored, note).decode()
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        read_back = _tool(mcp, "read_page", {"page": target})
    incoming = read_back["stored_links"]["incoming"]
    assert [(item["kind"], item["source_path"]) for item in incoming["items"]] == [("supports", note)], incoming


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


_LEDGER_ID = "7a1e2b3c-4d5e-4f60-8a9b-0c1d2e3f4a5b"
_LEDGER = "Knowledge Base/Notes/Observations/quiet-ledger.md"
_CLOSED_LINKS = (
    "[[Quiet Ledger]]", f"[[{_LEDGER}|the book]]", "[[Dusk Book]]", "[[quiet-ledger#^one]]", _LEDGER,
    f"exomem://memory/{_LEDGER_ID}", "[[No Such Page]]",
)
_HARBOUR = "Knowledge Base/Notes/Observations/harbour.md"
_LINKED_PAGES = {
    _TIDE: (
        "---\ntitle: Tide\ntype: insight\nstatus: active\n"
        "exomem_id: 00000000-0000-4000-8000-000000000102\n---\n\n# Tide\n\n## Claim\n- id: pier\n"
        + "".join(f"- relations: supports: {link}\n" for link in ("[[Open Chart]]", *_CLOSED_LINKS))
        + "\nThe pier floods.\n\n## Relations\n\n- links_to [[Open Chart]]\n"
    ),
    _HARBOUR: (
        "---\ntitle: Harbour\ntype: insight\nstatus: active\nsupersedes: \"[[Quiet Ledger|the year]]\"\n"
        "exomem_id: 00000000-0000-4000-8000-000000000177\n---\n\n# Harbour\n\n## Claim\n- id: quay\n"
        f"- relations: supports: [[quiet-ledger#^one|the book]]\n- relations: supports: exomem://memory/{_LEDGER_ID}\n"
        "\nThe quay floods.\n\n## Observations\n\n- [finding] The tide is high.\n\n## Relations\n\n"
        f"- links_to [[Open Chart]]\n- supports [[{_LEDGER}]]\n- supports [[Dusk Book|the book]]\n"
        f"- extends [[quiet-ledger#^one]]\n- supports [[Quiet Ledger {'x' * 300}]]\n"
    ),
    _LEDGER: (
        "---\ntitle: Quiet Ledger\naliases: [Dusk Book]\ntype: insight\nstatus: active\ntags: [secret]\n"
        f"exomem_id: {_LEDGER_ID}\n---\n\n# Quiet Ledger\n\n## Claim\n- id: one\n\nThe book is closed.\n"
    ),
    "Knowledge Base/Notes/Observations/open-chart.md": (
        "---\ntitle: Open Chart\ntype: insight\nstatus: active\n"
        "exomem_id: 00000000-0000-4000-8000-000000000109\n---\n\n# Open Chart\n\nTwo high tides.\n"
    ),
}


def _record_linked_pages(root, bound):
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "Record the pages.",
        puts=tuple(write.PagePut(rel, text.encode()) for rel, text in _LINKED_PAGES.items()),
    ))
    projector.Projector(root, run=lambda work: work(bound)).run_pass()


@pytest.fixture(params=["file", "store"])
def guest_editor(request, tmp_path, monkeypatch):
    """A vault in each mode, and a caller that may edit its notes and may not read the page tagged `secret`.

    `service` is the store mode with the service's own store thread, so that a write goes through the dispatcher.
    """
    from granted_writer import grant_writer

    from evermatter.collection_store.writer import CollectionWriter

    if request.param == "service":
        root = request.getfixturevalue("stored")
        with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
            _record_linked_pages(root, CollectionWriter(root, handle))
    elif request.param == "file":
        root = request.getfixturevalue("vault")
        for rel, text in _LINKED_PAGES.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(text.encode())
    else:
        root = request.getfixturevalue("served")
        _record_linked_pages(root, request.getfixturevalue("writer"))
    restrict_external(root, 'tags: ["secret"]')
    inbox = "Knowledge Base/Notes/Inbox"
    (root / inbox).mkdir(parents=True, exist_ok=True)
    guest = grant_writer(root, tmp_path, monkeypatch, writable_paths=["Notes/**"], capture_paths=[inbox],
                         protected=["01ARZ3NDEKTSV4RRFFQ69G5FAV"], assign_public_vocabulary=True)("external")
    if request.param == "service":
        with store_thread(root):
            yield root, guest
    else:
        yield root, guest


def _dispatched(root, name, **arguments):
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == name)
    injected = (root, schema.load_source_schema(root)) if command.needs_schema else (root,)
    return writer_lease.invoke_command(command, *injected, **arguments)


def _pier_update(root, **fields):
    page = commands.op_read_memory(root, path=_TIDE)
    unit = next(unit for unit in semantic_index.selected_parent_index_state(root, _TIDE).document.units
                if unit.anchor == "pier")
    return dict(path=_TIDE, unit_ref=unit.unit_ref, expected_fingerprint=unit.fingerprint,
                expected_hash=page["content_hash"], content="The pier floods at spring tide.",
                **{"operation": "update", "kind": "claim", "category": "claim", **fields})


def test_an_update_reply_names_in_dropped_links_only_the_pages_that_the_caller_reads(guest_editor):
    root, guest = guest_editor
    line = "- relations: supports: "
    with request_scope(owner_principal(surface="mcp")):
        owned = commands.op_observe_memory(root, **_pier_update(root, operation="validate"))
    assert [item["target"] for item in owned["relations_dropped"]] == ["[[Open Chart]]", *_CLOSED_LINKS]
    assert "supports: [[Quiet Ledger]]" in owned["outcome"]

    with request_scope(guest):
        body = commands.op_read_memory(root, path=_TIDE)["body"]
        read = [text.removeprefix(line) for text in body.splitlines() if text.startswith(line)]
        compact = {"kind": "observation", "category": "finding"}
        replies = [
            commands.op_observe_memory(root, **_pier_update(root, operation="validate", **compact)),
            commands.op_observe_memory(root, **_pier_update(root, operation="validate")),
            commands.op_observe_memory(root, **_pier_update(root)),
        ]
    assert read == ["[[Open Chart]]", *[egress.UNAVAILABLE_REFERENCE] * len(_CLOSED_LINKS)]
    for reply in replies:
        assert reply["relations_dropped"] == [{"kind": "supports", "target": target} for target in read]
        assert f"{len(read)} relations" in reply["outcome"] and "supports: [[Open Chart]]" in reply["outcome"]
        shown = json.dumps([reply["relations_dropped"], reply["outcome"]])
        assert not [name for name in ("Ledger", "ledger", "Dusk", _LEDGER_ID, "No Such") if name in shown]
    assert [reply["mutated"] for reply in replies] == [False, False, True]


@pytest.mark.parametrize("guest_editor", ["file", "service"], indirect=True)
def test_a_replayed_update_shows_the_dropped_links_as_the_first_reply_did(guest_editor):
    root, guest = guest_editor
    with request_scope(guest):
        update = _pier_update(root)
        first, again = (
            _dispatched(root, "observe_memory", **update, idempotency_key="pier", response_detail="legacy")
            for _ in range(2)
        )
    assert again["relations_dropped"] == first["relations_dropped"] == [
        {"kind": "supports", "target": target}
        for target in ("[[Open Chart]]", *[egress.UNAVAILABLE_REFERENCE] * len(_CLOSED_LINKS))
    ]
    assert again["outcome"] == first["outcome"]


def _relation_facts(value):
    if isinstance(value, dict):
        if "raw_target" in value and "target_status" in value:
            yield value
        for item in value.values():
            yield from _relation_facts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _relation_facts(item)


_CLOSED_WORDS = ("Ledger", "ledger", "Dusk", _LEDGER_ID, "^one", "the book", "the year")


def _tide_edit(root, **arguments):
    return _dispatched(root, "edit_memory", path=_HARBOUR, why="Correct the tide.", operation={
        "kind": "replace_string", "old_string": "tide is high", "new_string": "tide is low"}, **arguments)


def _assert_describes_open_links(reply):
    shown = json.dumps(reply)
    assert not [word for word in _CLOSED_WORDS if word in shown]
    assert list(_relation_facts(reply))


@pytest.mark.timeout(110)
@pytest.mark.parametrize("guest_editor", ["file", "service"], indirect=True)
def test_a_write_preview_describes_only_links_that_the_caller_reads(guest_editor):
    root, guest = guest_editor
    with request_scope(owner_principal(surface="mcp")):
        owned = _tide_edit(root, validate_only=True, response_detail="full")
    assert {fact["raw_target"] for fact in _relation_facts(owned)} >= {
        "Dusk Book|the book", "quiet-ledger#^one", "[[quiet-ledger#^one|the book]]", "Quiet Ledger|the year"}
    with request_scope(guest):
        compact, full = (_tide_edit(root, validate_only=True, response_detail=detail) for detail in ("compact", "full"))
    _assert_describes_open_links(compact)
    _assert_describes_open_links(full)
    # A link that the caller follows keeps its name, and the page's own side of each relation too.
    assert "Open Chart" in {fact["raw_target"] for fact in _relation_facts(full)}
    assert {fact["authored_path"] for fact in _relation_facts(full)} == {_HARBOUR}


@pytest.mark.timeout(110)
@pytest.mark.parametrize("guest_editor", ["file", "service"], indirect=True)
def test_a_write_and_its_replay_describe_only_links_that_the_caller_reads(guest_editor):
    root, guest = guest_editor
    with request_scope(guest):
        for detail in ("legacy", "legacy", "full"):
            _assert_describes_open_links(_tide_edit(root, idempotency_key="tide", response_detail=detail))


@pytest.mark.timeout(110)
@pytest.mark.parametrize("guest_editor", ["file", "service"], indirect=True)
def test_a_new_page_and_a_new_line_describe_only_links_that_the_caller_reads(guest_editor):
    root, guest = guest_editor
    with request_scope(guest):
        _assert_describes_open_links(_dispatched(
            root, "remember", title="Pier Note", validate_only=True, response_detail="full", content=(
                "## Observations\n\n- [finding] A pier.\n\n## Relations\n\n- supports [[Dusk Book|the book]]\n")))
        _assert_describes_open_links(_dispatched(
            root, "observe_memory", path=_HARBOUR, operation="add", kind="observation", category="finding",
            content="A gull sat.", response_detail="full"))


def _retyped(root, old, new, **arguments):
    """An edit that gives the lines of one relation type another type, and repeats no link."""
    return _dispatched(root, "edit_memory", path=_HARBOUR, why="Name the relation.", response_detail="full", operation={
        "kind": "replace_string", "old_string": f"- {old} ", "new_string": f"- {new} ", "replace_all": True}, **arguments)


@pytest.mark.timeout(110)
@pytest.mark.parametrize("guest_editor", ["file", "service"], indirect=True)
def test_a_preview_lists_a_weak_relation_with_the_link_that_the_caller_reads(guest_editor):
    root, guest = guest_editor

    def listed(old):
        semantic = _retyped(root, old, "mentions", validate_only=True)["semantic"]
        assert all(edge["relation"] == "mentions" and edge["options"] for edge in semantic["weak_relations"])
        assert semantic["weak_relation_count"] == len(semantic["weak_relations"])
        return [edge["target"] for edge in semantic["weak_relations"]]

    with request_scope(owner_principal(surface="mcp")):
        assert listed("extends") == ["quiet-ledger#^one"]
    with request_scope(guest):
        assert listed("extends") == [egress.UNAVAILABLE_REFERENCE]
        assert listed("supports") == [egress.UNAVAILABLE_REFERENCE] * 3
        assert listed("links_to") == ["Open Chart"]


@pytest.mark.timeout(110)
@pytest.mark.parametrize("guest_editor", ["file", "service"], indirect=True)
@pytest.mark.parametrize(("relation", "code"), [
    ("relates_to", "GENERIC_RELATION_REFUSED"), ("mentions", "FALLBACK_RELATION_NEEDS_REVIEW")])
def test_a_refused_relation_is_told_with_the_link_that_the_caller_reads(guest_editor, relation, code):
    root, guest = guest_editor

    def refused(old):
        with pytest.raises(ValueError) as raised:
            _retyped(root, old, relation)
        # REST and the command line answer with this block, and the MCP reply adds it to its own words.
        plain = error_dict(raised.value)
        full = command_surface.agent_refusal_result(
            public_refusal(raised.value), raised.value, "edit_memory", {"response_detail": "full"}, (), write=True)
        assert plain["code"] == code and code in json.dumps(full)
        edge = plain.get("edge") or plain["weak_relations"][0]
        assert edge["relation"] == relation
        return edge["target"], plain["routes"], json.dumps([plain, full, str(raised.value)])

    with request_scope(owner_principal(surface="mcp")):
        target, routes, _shown = refused("extends")
    assert target == "quiet-ledger#^one"
    assert "bullet `- <key> [[quiet-ledger#^one]]`" in routes["specific"]["do"]
    assert "`see [[quiet-ledger#^one]]`" in routes["prose_link"]["do"]
    with request_scope(guest):
        target, routes, shown = refused("extends")
        assert target == egress.UNAVAILABLE_REFERENCE
        assert "bullet `- <key> <the same link>`" in routes["specific"]["do"]
        assert "`see <the same link>`" in routes["prose_link"]["do"]
        assert not [word for word in _CLOSED_WORDS if word in shown]
        assert refused("links_to")[0] == "Open Chart"


@pytest.mark.parametrize("guest_editor", ["file"], indirect=True)
def test_the_error_that_a_refusal_was_raised_from_is_told_by_the_same_view(guest_editor):
    root, guest = guest_editor

    def refusal():
        finding = semantic_contract.ContractFinding(
            "missing_semantic_unit", "error", _HARBOUR, None, "See [[Quiet Ledger]].", "Read [[Open Chart]].", (),
            ("semantic_units", "*", "minimum"))
        cause = semantic_writes.SemanticWriteError(
            "GENERIC_RELATION_REFUSED", "See [[Quiet Ledger]].", (finding,), {"routes": {"do": f"Open [[{_LEDGER}]]."}})
        middle, error = ValueError("Not saved."), OpError("NOT_SAVED", "Not saved.", None)
        cause.__cause__ = error  # A chain may close on itself.
        middle.__cause__, error.__context__ = cause, middle
        return error, cause

    error, cause = refusal()
    with request_scope(owner_principal(surface="mcp")):
        told = error_dict(egress.postfilter_error("edit_memory", error, root))
    assert told["message"] == "See [[Quiet Ledger]]." and told["routes"] == {"do": f"Open [[{_LEDGER}]]."}

    error, cause = refusal()
    with request_scope(guest):
        told = error_dict(egress.postfilter_error("edit_memory", error, root))
    marker = egress.UNAVAILABLE_REFERENCE
    assert told["message"] == f"See {marker}." and told["routes"] == {"do": f"Open {marker}."}
    assert [(item.detail, item.remediation) for item in cause.validation_findings] == [
        (f"See {marker}.", "Read [[Open Chart]].")]


def test_the_findings_of_a_review_error_below_a_refusal_are_told_by_the_same_view(guest_editor):
    from evermatter.relation_review import RelationReviewError

    root, guest = guest_editor

    def told(caller):
        finding = semantic_contract.ContractFinding(
            "invalid_relation", "error", _HARBOUR, None, "See [[Quiet Ledger]].", "Read [[Dusk Book]].", (), ())
        error = OpError("SEMANTIC_CONTRACT_BLOCKED", "Not saved.", None)
        error.__cause__ = RelationReviewError("RELATION_REVIEW_FAILED", "Not saved.", validation_findings=(finding,))
        with request_scope(caller):
            error = egress.postfilter_error("edit_memory", error, root)
            reply = command_surface.agent_refusal_result(public_refusal(error), error, "edit_memory", {}, (), write=True)
        return json.dumps(reply)

    owned, shown = told(owner_principal(surface="mcp")), told(guest)
    assert "See [[Quiet Ledger]]." in owned and "Read [[Dusk Book]]." in owned
    marker = egress.UNAVAILABLE_REFERENCE
    assert shown == owned.replace("[[Quiet Ledger]]", marker).replace("[[Dusk Book]]", marker)


def _closed_by_path(root, *also, files=True):
    """The linked pages, as files unless a store holds them. The place of a page that is not made yet is judged by its path, so the scope names the
    closed page by its path."""
    for rel, text in _LINKED_PAGES.items() if files else ():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text.encode())
    restrict_external(root, f"paths: {json.dumps([rel.partition('/')[2] for rel in (_LEDGER, *also)])}")


def test_a_stored_plan_shows_the_links_of_an_entity_that_it_creates_as_a_page_shows_them(vault):  # noqa: F811
    _closed_by_path(vault)
    links = ["[[Quiet Ledger]]", f"[[{_LEDGER}]]", "Dusk Book", "[[quiet-ledger#^one|the book]]", "[[Open Chart]]"]
    steps = [{"step_id": f"entity-{number}", "kind": "create-entity", "args": {
        "entity_type": "person", "name": f"Cy Dock {number}", "summary": "Cy works at the quay.",
        "relations": [{"kind": "relates_to", "target": link}],
    }} for number, link in enumerate(links)]
    steps[0]["args"]["connections"] = ["Quiet Ledger", "Open Chart"]

    def preview_as(caller):
        with request_scope(caller):
            return _dispatched(vault, "maintain_memory", mode="curation", curation_action="preview", run_id=run_id)

    owner = owner_principal(surface="mcp")
    with request_scope(owner):
        run_id = curation.propose(vault, {"version": 1, "title": "Record the crew", "steps": steps})["run_id"]
    owned, shown = preview_as(owner), preview_as(EXTERNAL)

    assert owned["actions"] == steps
    assert "Step entity-0: A save would leave out its link to Quiet Ledger." in owned["warnings"]
    assert not [word for word in _CLOSED_WORDS if word in json.dumps(shown)]
    marker = egress.UNAVAILABLE_REFERENCE
    names = [marker] * 4 + ["Open Chart"]
    assert shown["warnings"] == [
        f"Step entity-{number}: A save would leave out its link to {name}." for number, name in enumerate(names)]
    left_out = [item["prepared"]["relations_left_out"][0] for item in shown["binding_manifest"]]
    assert [row["title"] for row in left_out] == names and not left_out[0]["options"] and left_out[4]["options"]
    assert [step["args"]["relations"][0]["target"] for step in shown["actions"]] == [marker] * 4 + ["[[Open Chart]]"]
    assert shown["actions"][0]["args"]["connections"] == [marker, "Open Chart"]
    assert shown["title"] == "Record the crew" and preview_as(owner) == owned


def test_a_stored_plan_shows_the_link_facets_that_the_registry_declares_as_a_page_shows_them(vault):  # noqa: F811
    _closed_by_path(vault)
    registry = vault / "Knowledge Base/_Schema/entity-types.yaml"
    site = {"folder": "Sites", "label": "Site", "aliases": [], "capture_guidance": "A stable physical place."}
    declared = {"operator": {"cardinality": "single", "value": "wikilink"}, "motto": {"cardinality": "single"},
                "neighbours": {"cardinality": "multi", "value": "wikilink"}}

    def declare(facets):
        registry.parent.mkdir(parents=True, exist_ok=True)
        types = {"site": site} if facets else {}
        registry.write_text(json.dumps({"schema_version": 1, "entity_types": types, "facets": facets}))

    declare({"site": declared})
    # The writer passes over an empty connection.
    facets = [{"operator": "Quiet Ledger", "neighbours": ["Dusk Book", "[[Open Chart]]"], "motto": "High and dry"},
              {"operator": "Open Chart", "neighbours": ["[[quiet-ledger#^one|the book]]"]}]
    steps = [{"step_id": f"entity-{number}", "kind": "create-entity", "args": {
        "entity_type": "site", "name": f"Dock {number}", "summary": "A dock at the quay.", "facets": values,
        "connections": [None, "", "Open Chart"],
    }} for number, values in enumerate(facets)]

    def preview_as(caller):
        with request_scope(caller):
            return _dispatched(vault, "maintain_memory", mode="curation", curation_action="preview", run_id=run_id)

    owner, marker = owner_principal(surface="mcp"), egress.UNAVAILABLE_REFERENCE
    with request_scope(owner):
        run_id = curation.propose(vault, {"version": 1, "title": "Record the docks", "steps": steps})["run_id"]
    assert preview_as(owner)["actions"] == steps
    previewed = preview_as(EXTERNAL)
    assert not [word for word in _CLOSED_WORDS if word in json.dumps(previewed)]
    shown = [step["args"] for step in previewed["actions"]]
    assert [args["facets"] for args in shown] == [
        {"operator": marker, "neighbours": [marker, "[[Open Chart]]"], "motto": "High and dry"},
        {"operator": "Open Chart", "neighbours": [marker]}]
    assert shown[0]["connections"] == [None, "", "Open Chart"]

    # The plan was sealed under declarations that no longer hold, so none of them says that a value is no link.
    for later in ({"site": {**declared, "operator": {"cardinality": "single"}}}, {}):
        declare(later)
        shown = [step["args"]["facets"] for step in preview_as(EXTERNAL)["actions"]]
        assert not [word for word in _CLOSED_WORDS if word in json.dumps(shown)]
        assert shown[1]["operator"] == "Open Chart" and preview_as(owner)["actions"] == steps


def _crew_writer(root, tmp_path, monkeypatch, *, files=True):
    """The linked pages, a restricted caller that may record people, and a call that applies, for one caller, a plan
    that the owner wrote."""
    from granted_writer import grant_writer

    _closed_by_path(root, files=files)
    people = "Knowledge Base/Entities/People"
    (root / people).mkdir(parents=True, exist_ok=True)
    guest = grant_writer(root, tmp_path, monkeypatch, writable_paths=["Notes/**", "Entities/**"], capture_paths=[people],
                         protected=["01ARZ3NDEKTSV4RRFFQ69G5FAV"], assign_public_vocabulary=True)("external")

    def applied_by(caller, names, **args):
        steps = [{"step_id": f"entity-{number}", "kind": "create-entity", "args": {
            "registry_scope": "public", "entity_type": "person", "name": name, **args}}
            for number, name in enumerate(names)]
        with request_scope(owner_principal(surface="mcp")):
            sealed = _dispatched(root, "maintain_memory", mode="curation", curation_action="propose", plan={
                "version": 1, "title": "Record the crew", "steps": steps}, response_detail="full")["diagnostics"]
        with request_scope(caller):
            return _dispatched(
                root, "maintain_memory", mode="curation", curation_action="apply", run_id=sealed["run_id"],
                plan_id=sealed["plan_id"], expected_plan_fingerprint=sealed["plan_fingerprint"], why="Approved.",
                response_detail="full")

    def saved(name):
        page = f"{people}/{name}.md"
        return (root / page).exists() if files else stored_body(root, page) is not None

    return guest, applied_by, saved


@pytest.mark.parametrize(("link", "prose"), [("[[Quiet Ledger]]", "Dusk Book"), ("Dusk Book", "Quiet Ledger")])
def test_the_reply_to_a_plan_that_another_caller_wrote_shows_its_links_as_the_page_does(
        vault, tmp_path, monkeypatch, link, prose):  # noqa: F811
    from evermatter import capture_sweep

    # The advisory about a name that two pages link needs a current link index, which this vault does not keep.
    monkeypatch.setattr(capture_sweep, "entity_candidate", lambda *_a, **_k: {"identities": [{"name": prose}]})
    guest, applied_by, saved = _crew_writer(vault, tmp_path, monkeypatch)
    args = {"summary": f"Works at [[{prose}]].",
            "relations": [{"kind": "relates_to", "target": target} for target in (link, "[[Open Chart]]")]}
    owned, shown = applied_by(owner_principal(surface="mcp"), ["Cy Dock"], **args), applied_by(guest, ["Bo Dock"], **args)
    assert [word for word in _CLOSED_WORDS if word in json.dumps(owned)]
    assert shown["phase"] == "completed" and saved("Bo Dock")
    assert not [word for word in _CLOSED_WORDS if word in json.dumps(shown)]
    leaf, marker = shown["diagnostics"]["step"]["leaf_result"], egress.UNAVAILABLE_REFERENCE
    # The writer orders the links that it leaves out by their identities, which differ from page to page.
    titles = [row["title"] for row in leaf["relations_left_out"]]
    assert sorted(titles) == sorted([marker, "Open Chart"])
    assert leaf["outcome"] == f"It was saved without its links to {' and '.join(titles)}"
    assert set(leaf["warnings"]) == {f"wikilink {marker!r} does not resolve to any file in the vault"}
    # The names of links without a page are the author's words, so no advisory lists them for this caller.
    assert "undeclared_referents" not in shown and "entity_candidate" in json.dumps(owned)


@pytest.fixture
def crew_writer(request, tmp_path, monkeypatch):
    """`_crew_writer` in file mode, or with the service's own store thread."""
    if getattr(request, "param", "file") == "file":
        root = request.getfixturevalue("vault")
        yield root, *_crew_writer(root, tmp_path, monkeypatch)
        return
    from evermatter.collection_store.writer import CollectionWriter

    root = request.getfixturevalue("stored")
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        _record_linked_pages(root, CollectionWriter(root, handle))
    made = _crew_writer(root, tmp_path, monkeypatch, files=False)
    with store_thread(root):
        yield root, *made


@pytest.mark.parametrize(("crew_writer", "ending"), [
    ("file", "recovered"), ("service", "recovered"), ("file", "stopped"), ("file", "raised"),
], indirect=["crew_writer"])
def test_a_step_that_saves_and_then_raises_leaves_no_names_for_the_end_of_the_call(crew_writer, monkeypatch, ending):
    from evermatter import due_state

    vault, guest, applied_by, saved = crew_writer  # noqa: F811
    summary, owner = "At [[Dusk Book]] and [[Night Shoal]].", owner_principal(surface="mcp")
    link = commands.op_link
    names = ["Bo Dock", "Di Dock"] if ending == "stopped" else ["Bo Dock"]

    def saves_then_raises(*args, **fields):
        link(*args, **fields)
        raise ValueError("GOVERNANCE_CATALOG_PUBLICATION_UNCERTAIN: canonical bytes committed")

    def settles_late(barrier):
        if barrier == "after-leaf-witness" and saved(names[-1]):
            raise curation.CurationRunBusy("CURATION_RUN_BUSY", "Another call finishes this step.")

    if ending == "recovered":
        monkeypatch.setattr(commands, "op_link", saves_then_raises)
        owned, shown = applied_by(owner, ["Cy Dock"], summary=summary), applied_by(guest, names, summary=summary)
        assert "Night Shoal" in json.dumps(owned["undeclared_referents"])
        assert '"recovered-committed"' in json.dumps(shown) and shown["phase"] == "completed"
    elif ending == "stopped":
        monkeypatch.setattr(curation, "_fault_barrier", settles_late)
        shown = applied_by(guest, names, summary=summary)
        assert shown["diagnostics"]["stopped"]["code"] == "CURATION_RUN_BUSY"
    else:
        monkeypatch.setattr(curation, "_fault_barrier", settles_late)
        with due_state.batch_scope(vault):
            with pytest.raises(Exception, match="MUTATION_COMMITTED"):
                applied_by(guest, names, summary=summary)
        shown = due_state.take_batch_referents(vault)
        assert shown == []
    assert all(map(saved, names))
    assert not [word for word in (*_CLOSED_WORDS, "Night Shoal") if word in json.dumps(shown)]


_MINUTES = "Knowledge Base/Sources/Articles/dusk-minutes.md"


def test_a_stored_plan_shows_the_pages_that_a_note_or_a_unit_names_as_a_page_shows_them(vault):  # noqa: F811
    _closed_by_path(vault, _MINUTES)
    for rel, title, number in ((_MINUTES, "Dusk Minutes", 201), (_MINUTES.replace("dusk", "day"), "Day Minutes", 202)):
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(f"---\ntitle: {title}\ntype: source\nsource_type: article\ncaptured: 2026-07-14\n"
                                 f"exomem_id: 00000000-0000-4000-8000-000000000{number}\n---\n\n# {title}\n\nRead aloud.\n")
    chart, text = "Knowledge Base/Notes/Observations/open-chart.md", "## Observations\n\n- [finding] The tide turns at noon. ^noon\n"
    reviewed = {"content": text, "relation_disposition": "reviewed_none", "relation_review_reason": "It stands alone."}
    sources = ["Dusk Minutes", "[[Dusk Minutes]]", "Day Minutes"]
    bridge = {"bridge_of": ["Quiet Ledger", "Open Chart"], "bridge_scope": "the-quay", "bridge_review": "2099-01-01"}
    correction = _correction(vault, "pier", "The pier floods at noon.")["steps"][0]
    correction["args"]["observation"]["target_fingerprints"] = {}
    correction["args"]["observation"]["relations"] = [
        {"kind": "depends_on", "target": target} for target in ("Dusk Book", "Open Chart")]
    plans = [
        [{"step_id": "note", "kind": "create-note", "args": {
            "title": "Noon", "sources": sources, **reviewed, **bridge}}],
        [{"step_id": "next", "kind": "supersede", "args": {
            "old_path": chart, "title": "Noon Chart", "sources": sources, "reason": "Newer.", **reviewed}}],
        [correction],
    ]
    owner, marker = owner_principal(surface="mcp"), egress.UNAVAILABLE_REFERENCE
    replies = []
    for steps in plans:
        with request_scope(owner):
            run_id = curation.propose(vault, {"version": 1, "title": "Record noon", "steps": steps}, allow_records=True)["run_id"]
        for caller in (owner, EXTERNAL):
            with request_scope(caller):
                replies.append(_dispatched(
                    vault, "maintain_memory", mode="curation", curation_action="preview", run_id=run_id))
        assert replies[-2]["actions"] == steps
        assert not [word for word in _CLOSED_WORDS if word in json.dumps(replies[-1])]
    note, successor, unit = (reply["actions"][0]["args"] for reply in replies[1::2])
    assert note["sources"] == successor["sources"] == [marker, marker, "Day Minutes"]
    assert note["bridge_of"] == [marker, "Open Chart"]
    assert [row["target"] for row in unit["observation"]["relations"]] == [marker, "Open Chart"]


def test_the_refusal_of_a_planned_note_shows_its_sources_as_the_preview_does(vault, tmp_path, monkeypatch):  # noqa: F811
    from granted_writer import grant_writer

    notes = "Knowledge Base/Notes/Insights"
    # The second title is a word of the refusal, in another case.
    pages = {_MINUTES: "Dusk Minutes", _MINUTES.replace("dusk-minutes", "material"): "Material"}
    for folder in (vault / notes, (vault / _MINUTES).parent):
        folder.mkdir(parents=True, exist_ok=True)
    for number, (page, title) in enumerate(pages.items(), 201):
        (vault / page).write_text(f"---\ntitle: {title}\ntype: source\nsource_type: article\ncaptured: 2026-07-14\n"
                                  f"exomem_id: 00000000-0000-4000-8000-000000000{number}\n---\n\n# {title}\n\nRead aloud.\n")
    _closed_by_path(vault, *pages)
    guest = grant_writer(vault, tmp_path, monkeypatch, writable_paths=["Notes/**"], capture_paths=[notes],
                         protected=["01ARZ3NDEKTSV4RRFFQ69G5FAV"], assign_public_vocabulary=True)("external")
    owner = owner_principal(surface="mcp")
    note = {"content": "## Observations\n\n- [finding] The tide turns at noon. ^noon\n", "sources": [*pages.values()],
            "relation_disposition": "reviewed_none", "relation_review_reason": "It stands alone."}

    def refused(caller, name, **arguments):
        with request_scope(caller), pytest.raises(Exception) as caught:
            _dispatched(vault, name, **arguments)
        return error_dict(caught.value), caught.value

    applied = []
    for title in ("Noon", "Late Noon"):
        with request_scope(owner):
            sealed = curation.propose(vault, {"version": 1, "title": title, "steps": [
                {"step_id": "note", "kind": "create-note", "args": {"title": title, **note}}]})
        applied.append(dict(mode="curation", curation_action="apply", run_id=sealed["run_id"], plan_id=sealed["plan_id"],
                            expected_plan_fingerprint=sealed["plan_fingerprint"], why="Approved."))
    shown, error = refused(guest, "maintain_memory", **applied[0])
    # A direct write goes on naming what its caller sent, and the owner reads every refusal as it was written.
    direct, _ = refused(guest, "remember", title="Noon", **note)
    for page in pages:
        (vault / page).unlink()
    owned, _ = refused(owner, "maintain_memory", **applied[1])
    assert shown["unresolved_sources"] == [egress.UNAVAILABLE_REFERENCE] * 2
    assert direct["unresolved_sources"] == [*pages.values()]
    assert owned["unresolved_sources"] == [page[:-3] for page in pages]
    assert shown | {"unresolved_sources": owned["unresolved_sources"]} == owned
    while error is not None:
        assert not [word for word in _CLOSED_WORDS if word in f"{error!r} {getattr(error, 'details', '')}"]
        error = error.__cause__ or error.__context__


@pytest.mark.parametrize("judged", [True, False])
@pytest.mark.parametrize("names", [["Bo Dock"], ["Bo Dock", "Di Dock"]])
def test_a_step_that_is_refused_repeats_no_link_that_the_preview_marks(vault, tmp_path, monkeypatch, names, judged):  # noqa: F811
    """A writer can put the words of its request in any part of its error, and raise it from another one."""
    from evermatter import link as link_module
    from evermatter import request_budget

    guest, applied_by, saved = _crew_writer(vault, tmp_path, monkeypatch)
    save, view = curation._dispatch_step, egress.link_targets_by_view
    long = "Quiet Ledger of the western harbour and every pier that it keeps"

    targets, looked_up = ("[[quiet-ledger|The Dusk Ledger]]", long, _LEDGER), []

    def looking(root, path, links):
        looked_up.append(path)
        if not judged:
            raise request_budget.ReadBudgetExhausted
        return view(root, path, links)

    def refusing(root, step, *args, **kwargs):
        if step["args"]["name"] != names[-1]:
            return save(root, step, *args, **kwargs)
        monkeypatch.setattr(egress, "link_targets_by_view", looking)
        finding = semantic_contract.ContractFinding("link_unknown", "error", "", None, "No page has the name Dusk Book.", "", (), ("", "", ""))
        below = semantic_writes.SemanticWriteError(
            "LINK_UNKNOWN", "'![[quiet-ledger#^one|The Dusk Ledger]]' is no page", (finding,), {"links": [{"to": ("The Dusk Ledger", "dusk book")}]})
        error = link_module.LinkError("INVALID_LINK", ["relations"], f"{long[:60]}… and {targets[0]} and {_LEDGER[:-3]} in Bo Dock")
        error.add_note("See [[Dusk Book|the book]].")
        raise error from below

    monkeypatch.setattr(curation, "_dispatch_step", refusing)
    raised = []
    if len(names) == 1:
        with pytest.raises(curation.CurationError, match="INVALID_LINK") as caught:
            applied_by(guest, names, summary="Works at [[Dusk Book]].",
                       relations=[{"kind": "relates_to", "target": target} for target in targets])
        raised.append(caught.value)
        told = ""
    else:
        reply = applied_by(guest, names, summary="Works at [[Dusk Book]].",
                           relations=[{"kind": "relates_to", "target": target} for target in targets])
        assert saved("Bo Dock") and reply["phase"] == "partial"
        told = json.dumps(reply)
        assert "INVALID_LINK" in told
    while raised and raised[-1] is not None:
        error = raised[-1]
        told += repr([str(error), error.args, *(getattr(error, name, None) for name in (
            "reason", "details", "validation_findings", "__notes__"))])
        raised.append(error.__cause__ or error.__context__)
    assert len(raised) != 1 and egress.UNAVAILABLE_REFERENCE in told and "in Bo Dock" in told
    assert not [word for word in ("ledger", "dusk") if word in told.lower()]
    assert looked_up == [f"Knowledge Base/Entities/People/{names[-1]}.md"]


# A store refuses this link at the step, in fixed words.
@pytest.mark.parametrize("guest_editor", ["file"], indirect=True)
def test_the_reply_to_a_planned_correction_shows_its_relations_as_the_preview_does(guest_editor):
    root, guest = guest_editor
    plan = _correction(root, "pier", "The pier floods at noon.")
    plan["steps"][0]["args"]["observation"] |= {"target_fingerprints": {}, "relations": [
        {"kind": "depends_on", "target": target} for target in (
            "[[quiet-ledger|Quiet Ledger]]", "Open Chart", "[[Path]]")]}  # The last one is called like a field of the reply.
    with request_scope(owner_principal(surface="mcp")):
        sealed = curation.propose(root, plan, allow_records=True)
    with request_scope(guest):
        reply = _dispatched(root, "maintain_memory", mode="curation", curation_action="apply", run_id=sealed["run_id"],
                            plan_id=sealed["plan_id"], expected_plan_fingerprint=sealed["plan_fingerprint"],
                            why="Approved.", response_detail="full")
    leaf, marker = reply["diagnostics"]["step"]["leaf_result"], egress.UNAVAILABLE_REFERENCE
    assert [row["target"] for row in leaf["unit"]["relations"]] == [marker, "Open Chart", marker]
    assert leaf["path"] == reply["path"] == _TIDE
    assert not [word for word in ("ledger", "dusk") if word in json.dumps(reply).lower()]


def test_each_field_of_a_relation_fact_is_marked_or_names_no_page():
    from dataclasses import fields

    from evermatter import relation_review

    by_link = {"raw_target", *egress._LINK_SIDES, *egress._LINK_PARTS}
    # A target is resolved over the pages that the writer sees, so these are empty or tell of such a page. The path
    # and reference rules decide the paths and references again.
    of_a_resolved_target = {
        "resolved_target_path", "logical_source_ref", "logical_target_ref", "target_page_type", "target_kind",
        "target_unit_status", "target_unit_fingerprint",
    }
    of_the_page_that_holds_the_link = {
        "authored_path", "authored_line", "authored_anchor", "authored_projects", "authored_page_type", "source_kind",
        "raw_relation", "canonical_relation", "family", "registry_status", "registry_instance", "origin", "authored",
        "reviewer_accepted", "direction",
    }
    verdicts = {"identity", "fact_identity", "target_status", "qualifies", "reasons", "target_truncated"}
    for kind in (semantic_contract.RelationFact, relation_review.RelationCandidate):
        names = {field.name for field in fields(kind)}
        assert names <= by_link | of_a_resolved_target | of_the_page_that_holds_the_link | verdicts, (
            "decide in `egress._marked_fact` whether the new field repeats words of the link")
        assert by_link & names >= {"raw_target", *egress._LINK_SIDES}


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
    with library_scope():
        listed = commands.op_read_memory(served, path=note)["stored_links"]["outgoing"]
    assert [(item["kind"], item["target_path"]) for item in listed["items"]] == [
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
    assert "'no_such_relation_kind' is not known here" in str(refusal) and ", such as " in str(refusal)
    assert commands.declared_refusal_before_queueing(
        command, {**observe, "relations": [{"kind": "evidenced_by", "target": f"exomem://memory/{photo_id}"}]}, served,
    ) is None


def test_a_relation_that_does_not_fit_says_which_ends_it_takes():
    """Failure caught: a refusal that names neither the relation nor its rule, so the writer guesses again."""
    from evermatter import observe_memory, relation_registry

    registry = relation_registry.core_registry()
    definition = replace(registry.core["supports"], source_kinds=frozenset({"claim"}), projects=frozenset({"harbour"}))
    found = relation_registry.RelationResolution(
        raw="supports", canonical="supports", parent=None, status="scope_violation", definition=definition,
    )
    refusal = observe_memory._unfit_relation(registry, "supports", found)

    assert refusal.startswith(
        "the relation 'supports' does not fit these ends: it starts at a unit of kind claim, belongs to certain projects;"
    )
    assert "harbour" not in refusal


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


@pytest.mark.parametrize("line", [b"", b"A person's line.\n"], ids=["ours", "a person's"])
def test_a_held_relations_file_is_judged_again_at_start_with_no_save_of_its_page(served, writer, line):  # noqa: F811
    """Defect: a held rendering waited for a choice until its page happened to be saved again."""
    projection, _watcher, artifact = _linked_pages(served, writer)
    kept = (served / artifact).read_bytes() + line
    (served / artifact).write_bytes(kept)
    with writer.handle.transaction() as tx:
        tx.execute("DELETE FROM store_manifest WHERE path = ?", (artifact,))
        projector.record_held(tx, artifact, "edit", None, None, hashlib.sha256(kept).hexdigest(), kept)
    projection.settle_own_files()
    report = projection.run_pass()
    assert (report.held, report.deferred) == (0, {})
    assert rows(served, "SELECT path FROM store_held") == ([(artifact,)] if line else [])
    if line:
        assert (served / artifact).read_bytes() == kept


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


def test_page_reads_show_both_ends_of_stored_links(served, writer):  # noqa: F811
    unit_ref = _claim_with_stored_links(served, writer, 3)
    target = "Knowledge Base/Notes/Observations/Pier 00.md"
    with library_scope():
        replies = [
            commands.op_read_memory(served, path=SIGNAL, **options)
            for options in ({}, {"links": True}, {"include_raw": True}, {"units": True})
        ]
        other = commands.op_read_memory(served, path=target)
        metadata = commands.op_read_memory(served, path=SIGNAL, frontmatter_only=True)
        exact = _unit_read(served, unit_ref)
        brief = commands.op_read_memory(served, path=SIGNAL, brief=True)
        unlinked = commands.op_read_memory(served, path=ALPHA)

    links = replies[0]["stored_links"]
    for reply in replies:
        keys = list(reply)
        assert keys[keys.index("frontmatter") - 1] == "stored_links"
        assert reply["stored_links"] == links
    assert list(links) == ["outcome", "outgoing", "incoming"]
    assert list(links["outgoing"]) == ["status", "total", "items"]
    assert links["outgoing"]["total"] == 3
    assert links["incoming"] == {"status": "available", "total": 0, "items": []}
    assert [item["target_path"] for item in links["outgoing"]["items"]] == [
        item["target_path"] for item in exact["stored_relationships"]["items"]
    ]
    incoming = other["stored_links"]["incoming"]
    assert incoming["total"] == 1
    [item] = incoming["items"]
    assert list(item)[:6] == ["id", "kind", "source_path", "source_anchor", "target_path", "target_anchor"]
    assert (item["kind"], item["source_path"], item["source_anchor"], item["target_anchor"]) == (
        "supports", SIGNAL, "lamp", None,
    )
    for reply in (metadata, exact, brief, unlinked):
        assert "stored_links" not in reply
        assert "stored_links_unchecked" not in reply


def test_a_failed_link_lookup_does_not_break_the_page_read(served, writer, monkeypatch):  # noqa: F811
    from evermatter import unit_edges

    _claim_with_stored_links(served, writer, 1)

    def broken(*_args, **_kwargs):
        raise AssertionError("an invented fault")

    monkeypatch.setattr(unit_edges, "page_links", broken)
    with library_scope():
        reply = commands.op_read_memory(served, path=SIGNAL)
    assert reply["body"]
    assert reply["stored_links_unchecked"] == unit_edges.PAGE_LINKS_UNCHECKED


def test_inbound_keeps_stored_links_apart_from_written_links(served, writer):  # noqa: F811
    _claim_with_stored_links(served, writer, 1)
    target = "Knowledge Base/Notes/Observations/Pier 00.md"
    with library_scope():
        reply = commands.op_list_inbound_links(served, target=target)
        shorthand = commands.op_list_inbound_links(served, target=target.removeprefix("Knowledge Base/"))
    assert next(iter(reply)) == "stored_links"
    assert reply["stored_links"]["incoming"]["total"] == 1
    assert shorthand["stored_links"] == reply["stored_links"]
    assert reply["inbound"] == []
    assert reply["count"] == 0
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a written reference.",
        puts=(write.PagePut(ALPHA, f"# Alpha\n\nSee [[{target.removesuffix('.md')}]].\n".encode()),),
    ))
    with library_scope():
        mixed = commands.op_list_inbound_links(served, target=target)
    assert next(iter(mixed)) == "stored_links"
    [written] = mixed["inbound"]
    assert written["path"] == ALPHA
    assert mixed["count"] == mixed["stored_links"]["incoming"]["total"] == 1
    outcome = mixed["stored_links"]["outcome"].lower()
    assert "one stored link" in outcome and "one link is written" in outcome


def test_deleting_a_page_names_its_stored_inbound_links(served, writer, monkeypatch):  # noqa: F811
    _claim_with_stored_links(served, writer, 2)
    target = "Knowledge Base/Notes/Observations/Pier 00.md"
    with library_scope():
        reply = commands.op_delete(served, path=target, confirm=True)
    assert next(iter(reply)) == "stored_links"
    [link] = reply["stored_links"]["incoming"]["items"]
    assert (link["source_path"], link["source_anchor"]) == (SIGNAL, "lamp")
    assert reply["inbound_link_count"] == 0

    def behind(*_args, **_kwargs):
        raise OpError(store_read.DERIVED_BEHIND, "The parser is catching up.", "Wait.")

    monkeypatch.setattr(store_read, "require_current_parser", behind)
    with library_scope():
        unchecked = commands.op_delete(
            served, path="Knowledge Base/Notes/Observations/Pier 01.md", confirm=True,
        )
    assert next(iter(unchecked)) == "stored_links_unchecked"
    assert unchecked["inbound_link_count"] == 0


def test_a_line_with_the_name_of_a_moved_one_says_that_its_links_are_unchecked(served, writer):  # noqa: F811
    """Defect (2026-12-28): on a page without an id, the address of a moved line hides a new line of the same name.
    An inbound read and a delete of a page that the new line links then ended in a bare assertion."""
    berth, harbour = "Knowledge Base/Notes/Observations/Berth.md", "Knowledge Base/Notes/Observations/Harbour.md"
    pier, chart = "Knowledge Base/Notes/Observations/Pier.md", "Knowledge Base/Notes/Observations/Chart.md"
    earlier, later = (relationships.UnitIdentity(name, berth, "lines") for name in ("earlier-line", "later-line"))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the berth rules.",
        puts=(
            write.PagePut(berth, b"---\ntitle: Berth\n---\n\n# Berth\n\n- [rule] Keep the lines dry. ^lines\n"),
            write.PagePut(harbour, b"---\ntitle: Harbour\n---\n\n# Harbour\n\n- [rule] Watch the tide. ^tide\n"),
            write.PagePut(pier, b"# Pier\n"), write.PagePut(chart, b"# Chart\n"),
        ),
        relationship_change=relationships.Change(
            actor="owner", identities=(earlier,),
            added=(relationships.Relationship("pier-link", earlier.id, "supports", target_page_path=pier),),
        ),
    ))
    with library_scope():
        commands.op_observe_memory(
            served, harbour, operation="move", unit_ref=context_refs.vault_ref(berth) + "#lines",
            reason="Keep the harbour rules together.",
        )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record another berth rule.",
        puts=(write.PagePut(berth, b"---\ntitle: Berth\n---\n\n# Berth\n\n- [rule] Coil the lines. ^lines\n"),),
        relationship_change=relationships.Change(
            actor="owner", identities=(later,),
            added=(relationships.Relationship("chart-link", later.id, "supports", target_page_path=chart),),
        ),
    ))
    with library_scope():
        assert commands.op_read_memory(served, path=pier)["stored_links"]["incoming"]["total"] == 1
        replies = {
            "the linked page": commands.op_read_memory(served, path=chart),
            "the page of the line": commands.op_read_memory(served, path=berth),
            "inbound": commands.op_list_inbound_links(served, target=chart),
            "delete": commands.op_delete(served, path=chart, confirm=True),
        }
    for name, reply in replies.items():
        assert reply.get("stored_links_unchecked") == unit_edges.PAGE_LINKS_UNCHECKED, name
        assert "stored_links" not in reply, name


@pytest.fixture
def linked_picture(served, writer):  # noqa: F811
    from test_attachment_source_ingestion import _PNG

    original = "Knowledge Base/Notes/Charts/marker.png"
    companion = f"{original}.md"
    (served / original).parent.mkdir(parents=True, exist_ok=True)
    (served / original).write_bytes(_PNG)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a picture of the marker.",
        puts=(
            write.PagePut(SIGNAL, b"# Signal\n\n- [rule] Use the marker. ^lamp\n"),
            write.PagePut(companion, f"---\ntitle: Marker picture\ndata_file: {original}\n---\n\n# Marker\n".encode()),
        ),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("lamp", SIGNAL, "lamp"),),
            added=(relationships.Relationship("marker-link", "lamp", "supports", target_page_path=companion),),
        ),
    ))
    return original, companion


def test_deleting_an_ordinary_picture_names_links_to_its_remaining_page(served, linked_picture):  # noqa: F811
    original, companion = linked_picture
    with library_scope():
        reply = commands.op_delete(served, path=original, confirm=True)
        remaining = commands.op_read_memory(served, path=companion)
    assert next(iter(reply)) == "stored_links"
    [item] = reply["stored_links"]["incoming"]["items"]
    assert (item["source_path"], item["source_anchor"], item["target_path"]) == (SIGNAL, "lamp", companion)
    assert reply["inbound_link_count"] == 0
    assert not (served / original).exists()
    assert (served / reply["trash_path"]).is_file()
    assert remaining["path"] == companion


def test_restricted_delete_matches_a_vault_without_the_linking_page(served, writer, tmp_path):  # noqa: F811
    import time_machine
    from test_read_views import VIEW, _declare
    from test_vault_store_rederive import store_writer

    target = "Knowledge Base/Notes/Charts/Marker.md"
    _declare(served, ("Notes/Charts/**",))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a marker note.", puts=(write.PagePut(target, b"# Marker\n"),),
    ))
    control = store_without_extra_pages(served, tmp_path / "without-linking-page")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a separate reading.",
        puts=(write.PagePut(SIGNAL, b"# Signal\n\n- [rule] Use the marker. ^lamp\n"),),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("lamp", SIGNAL, "lamp"),),
            added=(relationships.Relationship("marker-link", "lamp", "supports", target_page_path=target),),
        ),
    ))
    with library_scope():
        assert commands.op_read_memory(served, path=target)["stored_links"]["incoming"]["total"] == 1
    caller = owner_principal(surface="mcp").with_read_view(VIEW)
    with time_machine.travel("2026-03-01T12:00:00Z", tick=False), request_scope(caller):
        assert "stored_links" not in commands.op_read_memory(served, path=target)
        reply = commands.op_delete(served, path=target, confirm=True)
        with store_writer(control) as bound, preview.offline_owner(control, bound, production=False):
            without = commands.op_delete(control, path=target, confirm=True)
    assert reply_bytes(reply) == reply_bytes(without)
    assert not {"stored_links", "stored_links_unchecked"} & reply.keys()
    assert reply["inbound_link_count"] == 0
    assert reply["trash_path"]


def test_page_reads_use_legacy_rows_before_the_graph_and_change_no_rows(served, writer, monkeypatch):  # noqa: F811
    _claim_with_stored_links(served, writer, 0)
    target = "Knowledge Base/Notes/Observations/Chart.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a chart.",
        puts=(write.PagePut(target, b"# Chart\n\nCheck the chart.\n"),),
    ))
    with library_scope():
        baseline = {path: commands.op_read_memory(served, path=path) for path in (SIGNAL, target)}
    with writer.handle.transaction() as tx:
        tx.execute(
            "INSERT INTO store_unit_ids VALUES (?, ?, ?, ?)",
            ("lamp", SIGNAL, "exomem://memory/00000000-0000-4000-8000-000000000098", "lamp"),
        )
        tx.execute(
            "INSERT INTO store_relationships VALUES (?, ?, ?, NULL, ?, NULL, 1, NULL)",
            ("old-link", "lamp", "supports", target),
        )
    before = rows(served, "SELECT revision FROM store_mode")
    queue = rows(served, "SELECT * FROM store_derivation_queue")
    assert queue == []
    with library_scope():
        linked = {path: commands.op_read_memory(served, path=path) for path in (SIGNAL, target)}
    for path, reply in linked.items():
        assert {name: value for name, value in reply.items() if name != "stored_links"} == baseline[path]
    outgoing = linked[SIGNAL]["stored_links"]["outgoing"]
    incoming = linked[target]["stored_links"]["incoming"]
    assert outgoing["items"] == incoming["items"]
    assert incoming["items"][0]["id"] == "old-link"
    assert rows(served, "SELECT revision FROM store_mode") == before
    assert rows(served, "SELECT * FROM store_derivation_queue") == queue
    with monkeypatch.context() as parked:
        parked.setattr(derivation, "committed", lambda *_args, **_kwargs: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Link the signal to the note.",
            relationship_change=relationships.Change(
                actor="owner",
                added=(relationships.Relationship("new-link", "lamp", "supports", target_page_path=BETA),),
            ),
        ))
    assert rows(served, "SELECT edge_key FROM graph_edges WHERE edge_key=?", "stored:new-link") == []
    with library_scope():
        outgoing = commands.op_read_memory(served, path=SIGNAL)["stored_links"]["outgoing"]
        incoming = commands.op_read_memory(served, path=BETA)["stored_links"]["incoming"]
    assert outgoing["total"] == 2
    assert [item["id"] for item in incoming["items"]] == ["new-link"]


def test_restricted_reads_hide_withheld_targets(served, writer, tmp_path):  # noqa: F811
    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 2)
    control = store_without_extra_pages(served, tmp_path / "without-withheld")
    withheld = "Knowledge Base/Notes/Observations/Pier 02.md"
    absent = "Knowledge Base/Notes/Observations/Missing Pier.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a separate pier note.",
        puts=(write.PagePut(withheld, b"---\ntags: [secret]\n---\n\n# Pier\n"),),
    ))
    with library_scope():
        commands.op_observe_memory(
            served, path=SIGNAL, operation="assess", unit="lamp", reason="Keep the pier link.",
            relations=[{"kind": "supports", "target": f"[[{withheld}]]"}],
        )
        assert commands.op_read_memory(served, path=SIGNAL)["stored_links"]["outgoing"]["total"] == 3
    with request_scope(EXTERNAL):
        reply = commands.op_read_memory(served, path=SIGNAL)
        assert reply["stored_links"]["outgoing"]["total"] == 2
        assert reply_bytes(reply) == reply_bytes(commands.op_read_memory(control, path=SIGNAL))
        target = commands.op_list_inbound_links(served, target=withheld)
        for root, path in ((control, withheld), (served, absent)):
            assert reply_bytes(target) == reply_bytes(commands.op_list_inbound_links(root, target=path))
        assert target == {"inbound": [], "count": 0}


def test_inbound_cursor_counts_visible_links_once_per_page(served, writer):  # noqa: F811
    origin = "Knowledge Base/Notes/Observations/Log.md"
    target = "Knowledge Base/Notes/Observations/Chart.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a log and a chart.",
        puts=(
            write.PagePut(origin, b"# Log\n\n- [rule] A line. ^one\n- [rule] A second line. ^two\n"),
            write.PagePut(target, b"# Chart\n"),
        ),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("one", origin, "one"), relationships.UnitIdentity("two", origin, "two")),
            added=(
                relationships.Relationship("first", "one", "supports", target_page_path=target),
                relationships.Relationship("second", "two", "supports", target_page_path=target),
            ),
        ),
    ))
    with library_scope():
        first = commands.op_list_inbound_links(served, target=target, limit=1)
        assert list(first["stored_links"]) == ["outcome", "incoming"]
        incoming = first["stored_links"]["incoming"]
        assert list(incoming) == ["status", "total", "next_after", "items"]
        second = commands.op_list_inbound_links(served, target=target, limit=1, continuation=incoming["next_after"])
    following = second["stored_links"]["incoming"]
    assert incoming["total"] == following["total"] == 2
    assert set(second) == {"stored_links"}
    assert "next_after" not in following
    assert [item["id"] for item in incoming["items"] + following["items"]] == ["first", "second"]

    restrict_external(served, f'paths: ["{origin}"]')
    with request_scope(EXTERNAL):
        refusals = []
        for path in (target, origin, "Knowledge Base/Notes/Missing.md"):
            with pytest.raises(ValueError, match="INVALID_CONTINUATION") as caught:
                commands.op_list_inbound_links(served, target=path, continuation="stored:damaged")
            refusals.append(str(caught.value).encode("utf-8"))
    assert len(set(refusals)) == 1


def test_inbound_picture_path_and_companion_basename_find_the_same_stored_links(served, linked_picture):  # noqa: F811
    original, companion = linked_picture
    targets = (original, companion, "marker.png")
    with library_scope():
        replies = [commands.op_list_inbound_links(served, target=target) for target in targets]
    for target, reply in zip(targets, replies, strict=True):
        assert next(iter(reply)) == "stored_links", target
        assert reply["stored_links"] == replies[0]["stored_links"]
    [item] = replies[0]["stored_links"]["incoming"]["items"]
    assert (item["source_path"], item["source_anchor"], item["target_path"]) == (SIGNAL, "lamp", companion)


def test_inbound_derived_mentions_continue_without_repeating_stored_links(served, writer):  # noqa: F811
    from test_vault_store_graph_readers import ENTITY, mention_pages

    pages = mention_pages(hidden=0)
    pages["Knowledge Base/Notes/Another use.md"] = "# Another use\n\nFlint Registry checked the log.\n"
    pages[SIGNAL] = "# Signal\n\n- [rule] Use the log. ^lamp\n"
    chart = "Knowledge Base/Notes/Charts/Chart.md"
    pages[chart] = "# Chart\n"
    pages["Knowledge Base/Notes/Surveys/Chart.md"] = "# Chart\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the registry and its uses.",
        puts=tuple(write.PagePut(path, body.encode()) for path, body in pages.items()),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("lamp", SIGNAL, "lamp"),),
            added=(
                relationships.Relationship("registry-link", "lamp", "supports", target_page_path=ENTITY),
                relationships.Relationship("chart-link", "lamp", "supports", target_page_path=chart),
            ),
        ),
    ))
    derivation.drain(served, writer)
    with library_scope():
        first = commands.op_list_inbound_links(served, target=ENTITY, limit=1)
        cursor = first["derived_mentions"]["continuation"]
        second = commands.op_list_inbound_links(served, target=ENTITY, limit=1, continuation=cursor)
        ambiguous = commands.op_list_inbound_links(served, target="Chart")
    assert first["stored_links"]["incoming"]["total"] == 1
    assert not {"stored_links", "stored_links_unchecked"} & second.keys()
    assert not {"stored_links", "stored_links_unchecked"} & ambiguous.keys()
    assert "continuation" not in second["derived_mentions"]
    assert [
        row["path"] for reply in (first, second) for row in reply["derived_mentions"]["mentions"]
    ] == ["Knowledge Base/Notes/Another use.md", "Knowledge Base/Notes/Visible use.md"]


def test_replaced_source_links_follow_two_corrections_without_an_old_anchor(
    served, writer, source_schema,  # noqa: F811
):
    from evermatter import add

    _claim_with_stored_links(served, writer, 0)
    with library_scope():
        old = add.add(
            served, source_schema, title="Old soundings", source_type="session",
            content="- [rule] Use the old tide chart. ^old-chart",
        )
        checked = commands.op_read_memory(served, path=old.path, units=True)
        [old_unit] = checked["units"]
        commands.op_observe_memory(
            served, path=SIGNAL, operation="assess", unit="lamp", reason="Keep both references.",
            relations=[
                {"kind": "supports", "target": old.ref},
                {"kind": "supports", "target": old_unit["unit_ref"]},
            ],
        )
        current = old
        for title in ("Revised soundings", "Final soundings"):
            before = commands.op_read_memory(served, path=current.path)
            current = add.add(
                served, source_schema, title=title, source_type="session", content=f"Use {title.lower()}.",
                correction={
                    "supersedes": current.ref, "expected_hash": before["content_hash"],
                    "reason": "The chart changed.",
                },
            )
        for path in (old.path, current.path):
            answer = commands.op_read_memory(served, path=path)
            assert answer["path"] == current.path
            incoming = answer["stored_links"]["incoming"]
            assert incoming["total"] == 2
            assert [(link["target_path"], link["target_anchor"], link["linked_version"]) for link in incoming["items"]] == [
                (current.path, None, old.ref),
                (current.path, None, old.ref),
            ]
            audible = json.dumps(incoming)
            assert old.path not in audible and "old-chart" not in audible
        outgoing = commands.op_read_memory(served, path=SIGNAL, units=True)
        [unit] = outgoing["units"]
        exact = _unit_read(served, unit["unit_ref"])["stored_relationships"]
        assert outgoing["stored_links"]["outgoing"]["total"] == exact["total"] == 2
        assert {item["target_path"] for item in exact["items"]} == {current.path}
        assert {item["linked_version"] for item in exact["items"]} == {old.ref}
        history = commands.op_read_memory(served, path=old.path, follow_corrections=False)
        history_items = history["stored_links"]["incoming"]["items"]
        assert {item["target_anchor"] for item in history_items} == {None, "old-chart"}
        assert all("linked_version" not in item for item in history_items)
        old_inbound = commands.op_list_inbound_links(served, target=old.path)
        new_inbound = commands.op_list_inbound_links(served, target=current.path)
        assert old_inbound["stored_links"] == new_inbound["stored_links"]
        assert old_inbound["stored_links"]["incoming"]["total"] == 2
        assert {item["source_anchor"] for item in old_inbound["stored_links"]["incoming"]["items"]} == {"lamp"}


def test_a_second_page_with_the_id_of_a_replaced_source(served, writer, source_schema):  # noqa: F811
    """Catches links that leave the page that answers without a word, and a reply that tells of a withheld second page."""
    from evermatter import add

    _claim_with_stored_links(served, writer, 0)
    with library_scope():
        old = add.add(served, source_schema, title="Quay survey", source_type="session", content="Use the east quay.")
        commands.op_observe_memory(
            served, path=SIGNAL, operation="assess", unit="lamp", reason="Keep the quay survey.",
            relations=[{"kind": "supports", "target": old.ref}],
        )
        before = commands.op_read_memory(served, path=old.path)
        current = add.add(
            served, source_schema, title="Revised quay survey", source_type="session",
            content="- [rule] Use the west quay. ^west-quay",
            correction={"supersedes": old.ref, "expected_hash": before["content_hash"], "reason": "The quay changed."},
        )
        assert commands.op_read_memory(served, path=current.path)["stored_links"]["incoming"]["total"] == 1
        plain = add.add(served, source_schema, title="Buoy count", source_type="session", content="Four buoys.")
        before = commands.op_read_memory(served, path=plain.path)
        unlinked = add.add(
            served, source_schema, title="Revised buoy count", source_type="session", content="Five buoys.",
            correction={"supersedes": plain.ref, "expected_hash": before["content_hash"], "reason": "One was missed."},
        )

        first = second = add.add(served, source_schema, title="Tide log", source_type="session", content="Low at six.")
        commands.op_observe_memory(
            served, path=SIGNAL, operation="assess", unit="lamp", reason="Keep the tide log.",
            relations=[{"kind": "supports", "target": first.ref}],
        )
        for title in ("Second tide log", "Third tide log"):
            middle, before = second, commands.op_read_memory(served, path=second.path)
            second = add.add(
                served, source_schema, title=title, source_type="session", content=f"{title}: low at seven.",
                correction={"supersedes": middle.ref, "expected_hash": before["content_hash"], "reason": "A late tide."},
            )
        third = second

    copy, plain_copy = "Knowledge Base/Sources/Quay survey copy.md", "Knowledge Base/Sources/Buoy count copy.md"
    middle_copy = "Knowledge Base/Sources/Tide log copy.md"
    restrict_external(served, f'paths: ["{copy}"]')

    def replies():
        return (commands.op_read_memory(served, path=current.path), commands.op_read_memory(served, path=SIGNAL),
                commands.op_list_inbound_links(served, target=current.path))

    with request_scope(EXTERNAL):
        alone = replies()
        assert alone[0]["stored_links"]["incoming"]["total"] == 1
    with store_read.snapshot(served) as view:
        bodies = {name: view.page(page.path).body
                  for name, page in ((copy, old), (plain_copy, plain), (middle_copy, middle))}
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a copy of the survey.",
        puts=tuple(write.PagePut(path, body) for path, body in bodies.items()),
    ))
    derivation.drain(served, writer)
    with request_scope(EXTERNAL):
        assert replies() == alone
    with library_scope():
        served_page, _, inbound = replies()
        for reply in (served_page, inbound, commands.op_read_memory(served, path=third.path)):
            assert reply.get("stored_links_unchecked") == unit_edges.PAGE_LINKS_UNCHECKED
            assert "stored_links" not in reply
        quiet = commands.op_read_memory(served, path=unlinked.path)
        assert not {"stored_links", "stored_links_unchecked"} & quiet.keys(), "nothing links the two pages"

    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Link a line of the revised survey.",
        relationship_change=relationships.Change(
            actor="owner", identities=(relationships.UnitIdentity("quay", current.path, "west-quay", current.ref),),
            added=(relationships.Relationship("quay-link", "quay", "supports", target_page_path=SIGNAL),),
        ),
    ))
    with library_scope():
        links = commands.op_read_memory(served, path=current.path)["stored_links"]
        assert links["incoming"] == {"status": "unavailable"}
        assert [link["target_path"] for link in links["outgoing"]["items"]] == [SIGNAL]


def test_a_link_to_a_replaced_source_says_when_no_page_is_known_to_answer(
    served, writer, source_schema, monkeypatch,  # noqa: F811
):
    """Defect (2026-12-28): after a rename of the successor, a search that could not finish made each link to the
    replaced Source vanish without a word."""
    from evermatter import add, cli_ops, memory_refs, source_capture

    _claim_with_stored_links(served, writer, 0)
    with library_scope():
        old = add.add(
            served, source_schema, title="Slipway plan", source_type="session", content="Use the north slip.",
        )
        commands.op_observe_memory(
            served, path=SIGNAL, operation="assess", unit="lamp", reason="Keep the slipway plan.",
            relations=[{"kind": "supports", "target": old.ref}],
        )
        expected_hash = commands.op_read_memory(served, path=old.path)["content_hash"]
        current = add.add(
            served, source_schema, title="Revised slipway plan", source_type="session", content="Use the south slip.",
            correction={"supersedes": old.ref, "expected_hash": expected_hash, "reason": "The slip changed."},
        )
        renamed = f"{current.path.removesuffix('.md')} filed.md"
        commands.op_move_file(served, current.path, renamed)

    def keep(path, body):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Keep another page.", puts=(write.PagePut(path, body),),
        ))
        derivation.drain(served, writer)

    keep("Knowledge Base/Sources/Tide table page.md",
         b"---\ntype: source\nevidence_file: Knowledge Base/Sources/Tide table.md\n---\n\n# Tide table\n")
    with library_scope():
        page = commands.op_read_memory(served, path=SIGNAL, units=True)
        [link] = page["stored_links"]["outgoing"]["items"]
        assert (link["target_path"], link["linked_version"]) == (renamed, old.ref), "another Source changes nothing"
        [unit] = page["units"]
        assert _unit_read(served, unit["unit_ref"])["stored_relationships"]["total"] == 1

    def says_unchecked():
        with library_scope():
            for reply in (commands.op_read_memory(served, path=SIGNAL),
                          commands.op_list_inbound_links(served, target=old.path)):
                assert reply.get("stored_links_unchecked") == unit_edges.PAGE_LINKS_UNCHECKED
                assert "stored_links" not in reply
            alone = _unit_read(served, unit["unit_ref"])
            assert "stored_relationships_unchecked" in alone and "stored_relationships" not in alone

    named = memory_refs.paths_for_ids_read_only
    successor = memory_refs.parse_memory_ref(current.ref)

    def busy(root, ids, **how):
        if successor in (ids := tuple(ids)):
            raise cli_ops.OpError("STORE_BUSY", "the store is busy")
        return named(root, ids, **how)

    with monkeypatch.context() as patched:
        patched.setattr(memory_refs, "paths_for_ids_read_only", busy)
        says_unchecked()

    [card, *_] = source_capture.card_names(renamed)
    outdated = (f"---\ntype: source\nsource_type: evidence\nevidence_file: {renamed}\n"
                f"binary_sha256: {'0' * 64}\nbinary_size: 1\n---\n\n# Another text\n").encode()
    keep(card, outdated)
    (served / card).parent.mkdir(parents=True, exist_ok=True)
    (served / card).write_bytes(outdated)  # The look for a card starts at its file.
    says_unchecked()
    (served / card).unlink()
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Drop the card.", deletes=(write.PageDelete(card),)))
    derivation.drain(served, writer)

    twin = "Knowledge Base/Sources/Slipway copy.md"
    with store_read.snapshot(served) as view:
        body = view.page(renamed).body
    keep(twin, body)
    says_unchecked()

    # The notice would tell a caller who may not see the successor, or its copy, that the page has a link.
    restrict_external(served, f'paths: ["{renamed}"]')
    scope = policy.governance_root(served) / "scopes" / "secret.yaml"
    for withheld in (renamed, twin):
        scope.write_text(scope.read_text().replace(renamed, withheld))
        with request_scope(EXTERNAL):
            for reply in (commands.op_read_memory(served, path=SIGNAL),
                          commands.op_list_inbound_links(served, target=old.path)):
                assert not {"stored_links", "stored_links_unchecked"} & reply.keys()
            with pytest.raises(ValueError, match="NOT_FOUND"):
                commands.op_read_memory(served, path=old.path)


def test_a_link_to_a_corrected_source_requires_both_versions(
    served, writer, source_schema, tmp_path, monkeypatch,  # noqa: F811
):
    import time_machine
    from test_vault_store_rederive import store_writer

    from evermatter import add

    _claim_with_stored_links(served, writer, 0)
    with library_scope():
        with time_machine.travel("2026-02-01T12:00:00Z", tick=False):
            old = add.add(
                served, source_schema, title="Quay plan", source_type="session", content="Use the east quay.",
            )
        expected_hash = commands.op_read_memory(served, path=old.path)["content_hash"]
        control = store_without_extra_pages(served, tmp_path / "without-link")
        commands.op_observe_memory(
            served, path=SIGNAL, operation="assess", unit="lamp", reason="Keep the quay plan.",
            relations=[{"kind": "supports", "target": old.ref}],
        )

        def correct(root):
            current = add.add(
                root, source_schema, title="Revised quay plan", source_type="session", content="Use the west quay.",
                correction={"supersedes": old.ref, "expected_hash": expected_hash, "reason": "The route changed."},
            )
            restrict_external(root, f'paths: ["{current.path}"]')
            return current.path

        with monkeypatch.context() as fixed, time_machine.travel("2026-03-01T12:00:00Z", tick=False):
            fixed.setattr(memory_refs, "new_id", lambda: "00000000-0000-4000-8000-000000000033")
            current = correct(served)
            with store_writer(control) as bound, preview.offline_owner(control, bound, production=False):
                control_current = correct(control)

    with request_scope(EXTERNAL):
        private = commands.op_read_memory(served, path=SIGNAL)
        assert not {"stored_links", "stored_links_unchecked"} & private.keys()
        errors = []
        for root in (served, control):
            assert commands.op_read_memory(root, path=old.path, follow_corrections=False)["path"] == old.path
            with pytest.raises(ValueError, match="NOT_FOUND") as caught:
                commands.op_read_memory(root, path=old.path)
            errors.append(str(caught.value).encode("utf-8"))
        assert errors[0] == errors[1]

    for root, successor in ((served, current), (control, control_current)):
        scope = policy.governance_root(root) / "scopes" / "secret.yaml"
        scope.write_text(scope.read_text().replace(successor, old.path))
    with request_scope(EXTERNAL):
        private = commands.op_read_memory(served, path=SIGNAL)
        assert reply_bytes(private) == reply_bytes(commands.op_read_memory(control, path=SIGNAL))
        assert not {"stored_links", "stored_links_unchecked"} & private.keys()
        inbound = commands.op_list_inbound_links(served, target=current)
        assert reply_bytes(inbound) == reply_bytes(commands.op_list_inbound_links(control, target=control_current))
        reply = commands.op_read_memory(served, path=current)
        assert reply_bytes(reply) == reply_bytes(commands.op_read_memory(control, path=control_current))
        assert not {"stored_links", "stored_links_unchecked"} & reply.keys()


def test_a_rich_unit_update_without_kind_keeps_its_written_link_and_saves_the_other(
    served, writer,  # noqa: F811
):
    source = "Knowledge Base/Sources/Tide export.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a claim and its sources.",
        puts=(
            write.PagePut(SIGNAL, (
                "---\ntype: insight\ntitle: Signal\n---\n\n# Signal\n\n"
                "## Claim\n- category: rule\n- id: lamp\n"
                f"- relations: derived_from: [[{source.removesuffix('.md')}]]\n\nCheck the tide.\n"
            ).encode()),
            write.PagePut(source, b"---\ntype: source\n---\n\n# Tide export\n"),
            write.PagePut(BETA, b"# Beta\n\nCheck the harbour.\n"),
        ),
    ))
    with library_scope():
        before = commands.op_read_memory(served, path=SIGNAL, units=True)
        [unit] = before["units"]
        original = _unit_read(served, unit["unit_ref"])
        commands.op_observe_memory(
            served, path=SIGNAL, operation="update", unit_ref=unit["unit_ref"],
            expected_fingerprint=original["unit"]["fingerprint"], expected_hash=before["content_hash"],
            category="rule", content="Check the tide at dusk.",
            relations=[
                {"kind": "derived_from", "target": f"[[{source.removesuffix('.md')}]]"},
                {"kind": "supports", "target": f"[[{BETA.removesuffix('.md')}]]"},
            ],
        )
        after = commands.op_read_memory(served, path=SIGNAL, units=True)
        [updated] = after["units"]
        exact = _unit_read(served, updated["unit_ref"])
    assert exact["unit"]["kind"] == "claim"
    assert "- relations: derived_from:" in after["body"] and "supports:" not in after["body"]
    [link] = exact["stored_relationships"]["items"]
    assert (link["kind"], link["target_path"]) == ("supports", BETA)


def test_stored_links_follow_each_window_of_extracted_text(served, writer):  # noqa: F811
    from test_vault_store_migration import DIAGRAM_BYTES

    from evermatter import extraction_parts, media_readings, preserve

    target = "Knowledge Base/Sources/Chart text.md"
    original = "Knowledge Base/Notes/Charts/Chart image.png"
    image = f"{original}.md"
    (served / original).parent.mkdir(parents=True, exist_ok=True)
    (served / original).write_bytes(DIAGRAM_BYTES)
    reading = media_readings.Batch(
        sha256="1" * 64, size=1, engine="fixture-reader", kind="client", version=None,
        units=(media_readings.Unit("c1", (0.0, 0.0, 0.5, 0.5), "Evening tide", None),),
    )
    image_text = media_readings.with_block(
        f"---\ntype: source\ntitle: Chart image\nmedia_type: image\nevidence_file: {original}\n---\n\n"
        f"# Chart image\n\n{preserve._EXTRACTED_HEADING}\n\nThe tide is high.\n",
        (reading,),
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a long chart text.",
        puts=(
            write.PagePut(SIGNAL, b"# Signal\n\n- [rule] Use the chart. ^lamp\n"),
            write.PagePut(image, image_text.encode()),
            write.PagePut(target, (
                f"---\ntype: source\ntitle: Chart text\n---\n\n# Chart text\n\n{preserve._EXTRACTED_HEADING}\n\n"
                + "Read the evening tide. " * (1 + extraction_parts.WINDOW_CHARS // 10)
            ).encode()),
        ),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("lamp", SIGNAL, "lamp"),),
            added=(
                relationships.Relationship("chart-link", "lamp", "supports", target_page_path=target),
                relationships.Relationship("chart-image-link", "lamp", "supports", target_page_path=image),
            ),
        ),
    ))
    with library_scope():
        first = commands.op_read_memory(served, path=target)
        second = commands.op_read_memory(served, path=target, offset=first["window"]["next_offset"])
        raw = commands.op_read_memory(served, path=target, include_raw=True)
        with_readings = commands.op_read_memory(served, path=image, include_raw=True)
        without_readings = commands.op_read_memory(served, path=image)
        by_original = commands.op_list_inbound_links(served, target=original)
        by_page = commands.op_list_inbound_links(served, target=image)
        removed = commands.op_delete(served, path=original, confirm=True)
        page_after = commands.op_read_memory(served, path=image)
    assert first["stored_links"] == second["stored_links"] == raw["stored_links"]
    for window in (first, second):
        assert "content_hash" not in window
        names = list(window)
        assert names[names.index("frontmatter") - 1] == "stored_links"
    assert with_readings["stored_links"] == without_readings["stored_links"]
    assert media_readings.HEADING in with_readings["body"]
    assert media_readings.HEADING not in without_readings["body"]
    assert "content_hash" not in without_readings and "readings_note" in without_readings
    assert by_original["stored_links"] == by_page["stored_links"]
    assert removed["stored_links"]["incoming"] == by_page["stored_links"]["incoming"]
    assert page_after["path"] == image


def test_an_unchecked_page_read_keeps_its_body_and_hides_the_relationship_probe(
    served, writer, monkeypatch,  # noqa: F811
):
    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    target = "Knowledge Base/Notes/Observations/Pier 00.md"

    def behind(*_args, **_kwargs):
        raise OpError(store_read.DERIVED_BEHIND, "The parser is catching up.", "Wait.")

    def failed(*_args, **_kwargs):
        raise sqlite3.OperationalError("read failed")

    with monkeypatch.context() as parked:
        parked.setattr(store_read, "require_current_parser", behind)
        with library_scope():
            connected = commands.op_read_memory(served, path=target)
            free = commands.op_read_memory(served, path=ALPHA)
        with request_scope(EXTERNAL):
            restricted = commands.op_read_memory(served, path=target)
            restricted_free = commands.op_read_memory(served, path=ALPHA)
            inbound = commands.op_list_inbound_links(served, target=target)
    assert connected["body"] and "stored_links" not in connected
    assert "stored_links_unchecked" not in free
    assert connected["stored_links_unchecked"] == restricted["stored_links_unchecked"]
    assert restricted["stored_links_unchecked"] == restricted_free["stored_links_unchecked"]
    assert next(iter(inbound)) == "stored_links_unchecked"
    monkeypatch.setattr(relationships, "touches", failed)
    with library_scope():
        for path in (target, ALPHA):
            answer = commands.op_read_memory(served, path=path)
            assert answer["body"] and "stored_links_unchecked" in answer


def test_a_page_counts_many_links_and_lists_ten_in_each_direction(served, writer):  # noqa: F811
    count = 620
    signal = b"# Signal\n\n- [rule] Read every sounding. ^lamp\n"
    chart = "# Chart\n\n" + "".join(f"- [rule] Sounding {i}. ^mark-{i}\n" for i in range(count))
    identities = tuple(relationships.UnitIdentity(f"mark-{i:04}", BETA, f"mark-{i}") for i in range(count))
    with writer.handle.transaction() as tx:
        # The links are inserted below after the pages stand, as on a store already holding a large link set.
        assert tx.execute("SELECT COUNT(*) FROM store_relationships").fetchone()[0] == 0
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a chart.", puts=(
            write.PagePut(SIGNAL, signal), write.PagePut(BETA, chart.encode()),
        ),
    ))
    with writer.handle.transaction() as tx:
        tx.executemany("INSERT INTO store_unit_ids VALUES (?, ?, ?, ?)", (
            (identity.id, identity.parent_path, identity.parent_ref, identity.anchor)
            for identity in (*identities, relationships.UnitIdentity("lamp", SIGNAL, "lamp"))
        ))
        tx.executemany("INSERT INTO store_relationships VALUES (?, ?, ?, ?, ?, NULL, 1, NULL)", (
            edge
            for i, unit in enumerate(identities)
            for edge in (
                (f"out-{i:04}", "lamp", "supports", unit.id, None),
                (f"in-{i:04}", unit.id, "supports", None, SIGNAL),
            )
        ))
        lookups = []
        tx.set_trace_callback(lookups.append)
        try:
            assert len(list(relationships.incoming_at(tx, (SIGNAL,)))) == count
            lamp = relationships.UnitIdentity("lamp", SIGNAL, "lamp")
            assert len(list(relationships.outgoing_unit_batch(tx, {lamp.id: lamp}, after=None, limit=10))) == 10
        finally:
            tx.set_trace_callback(None)
        incoming, outgoing = (
            " ".join(row[-1] for row in tx.execute(f"EXPLAIN QUERY PLAN {query}"))
            for query in lookups
        )
        assert "store_relationships_by_target_unit" in incoming
        assert "store_relationships_by_target_page" in incoming
        assert "store_relationships_by_source" in outgoing
        assert "TEMP B-TREE" not in incoming and "TEMP B-TREE" not in outgoing
    with library_scope():
        reply = commands.op_read_memory(served, path=SIGNAL)["stored_links"]
    for direction, prefix in (("outgoing", "out"), ("incoming", "in")):
        work = reply[direction]
        assert work["status"] == "available" and work["total"] == count
        assert [edge["id"] for edge in work["items"]] == [f"{prefix}-{i:04}" for i in range(10)]


def test_deleting_a_folder_reports_links_only_from_outside_it(served, writer):  # noqa: F811
    folder = "Knowledge Base/Notes/Charts"
    inside = f"{folder}/Inside.md"
    chart = f"{folder}/Map.md"
    inset = f"{folder}/Inset.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep the chart and its remarks.",
        puts=(
            write.PagePut(SIGNAL, b"# Signal\n\n- [rule] Outside this folder. ^lamp\n"),
            write.PagePut(inside, b"# Inside\n\n- [rule] Inside this folder. ^map\n"),
            write.PagePut(chart, b"# Map\n"),
            write.PagePut(inset, b"# Inset\n"),
        ),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("outer", SIGNAL, "lamp"), relationships.UnitIdentity("inner", inside, "map")),
            added=(
                relationships.Relationship("external-link", "outer", "supports", target_page_path=chart),
                relationships.Relationship("internal-link", "inner", "supports", target_page_path=inset),
            ),
        ),
    ))
    with library_scope():
        answer = commands.op_delete(served, path=folder, confirm=True, recursive=True)
    assert next(iter(answer)) == "stored_links"
    assert answer["inbound_link_count"] == 0
    [link] = answer["stored_links"]["incoming"]["items"]
    assert answer["stored_links"]["incoming"]["total"] == 1 and link["source_path"] == SIGNAL


def test_a_markdown_original_and_its_page_show_the_same_incoming_links(served, writer):  # noqa: F811
    original = "Knowledge Base/Notes/Charts/guide.md"
    companion = "Knowledge Base/Notes/Charts/guide-notes.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a guide and describe it.",
        puts=(
            write.PagePut(SIGNAL, b"# Signal\n\n- [rule] Use the guide. ^lamp\n"),
            write.PagePut(original, b"# Chart guide\n"),
            write.PagePut(companion, f"---\ntitle: Chart guide notes\ndata_file: {original}\n---\n\n# Chart guide notes\n".encode()),
        ),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("lamp", SIGNAL, "lamp"),),
            added=(
                relationships.Relationship("to-guide", "lamp", "supports", target_page_path=original),
                relationships.Relationship("to-notes", "lamp", "supports", target_page_path=companion),
            ),
        ),
    ))
    with library_scope():
        for path in (original, companion):
            answer = commands.op_read_memory(served, path=path)
            inbound = commands.op_list_inbound_links(served, target=path)
            listed = answer["stored_links"]["incoming"]
            assert inbound["stored_links"]["incoming"] == listed
            assert listed["total"] == 2
            assert [edge["target_path"] for edge in listed["items"]] == [original, companion]


def test_stored_links_follow_the_anchor_through_external_edits(served, writer, monkeypatch):  # noqa: F811
    retired_line = "- [rule] Take a sounding. ^sounding"
    outside_line = "- [rule] Mark the channel. ^channel"
    origin = (
        f"# Signal\n\n- [rule] Use the chart. ^lamp\n- [rule] Check the tide. ^tide\n"
        f"{retired_line}\n{outside_line}\n"
    ).encode()
    chart_id = "00000000-0000-4000-8000-000000000022"
    chart_header = f"---\nexomem_id: {chart_id}\n---\n\n# Chart\n".encode()
    target = chart_header + b"\n- [rule] The tide is high. ^chart\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the lines.",
        puts=(write.PagePut(SIGNAL, origin), write.PagePut(BETA, target)),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(
                relationships.UnitIdentity("lamp", SIGNAL, "lamp"),
                relationships.UnitIdentity("tide", SIGNAL, "tide"),
                relationships.UnitIdentity("chart", BETA, "chart"),
                relationships.UnitIdentity("sounding", SIGNAL, "sounding"),
                relationships.UnitIdentity("channel", SIGNAL, "channel"),
            ),
            added=(
                relationships.Relationship("to-unit", "lamp", "supports", target_unit_id="chart"),
                relationships.Relationship(
                    "to-page", "tide", "supports", target_page_path=BETA,
                    target_page_ref=f"exomem://memory/{chart_id}",
                ),
                relationships.Relationship("same-page", "tide", "supports", target_unit_id="lamp"),
                relationships.Relationship("sounding-link", "sounding", "supports", target_page_path=BETA),
                relationships.Relationship("channel-link", "channel", "supports", target_page_path=BETA),
            ),
        ),
    ))
    projecting = projector.Projector(served, run=lambda work: work(writer))
    watching = importer.Importer(served, run=lambda work: work(writer))

    def check(incoming, *, same_page=True):
        first = commands.op_read_memory(served, path=SIGNAL)["stored_links"]
        second = commands.op_read_memory(served, path=BETA)["stored_links"]["incoming"]
        outgoing = incoming | ({"same-page"} if same_page else set())
        assert first["incoming"]["total"] == 0
        assert first["outgoing"]["total"] == len(outgoing)
        assert second["total"] == len(incoming)
        assert {item["id"] for item in first["outgoing"]["items"]} == outgoing
        assert {item["id"] for item in second["items"]} == incoming

    def outside_edit(path, layout):
        projecting.run_pass()
        (served / path).write_bytes(layout)
        report = watching.import_paths([path])
        assert report.imported == [path], report

    with library_scope():
        check({"to-unit", "to-page", "sounding-link", "channel-link"})
        page = commands.op_read_memory(served, path=SIGNAL, units=True)
        retirement = [unit["unit_ref"] for unit in page["units"] if unit["unit_ref"].endswith("#sounding")]
        assert len(retirement) == 1
        edit = {"kind": "replace_string", "old_string": retired_line + "\n", "new_string": ""}
        reviewed = commands.op_edit_memory(
            served, SIGNAL, "Retire the sounding rule.", operation=edit, retire_units=retirement, validate_only=True,
        )["semantic"]
        commands.op_edit_memory(served, SIGNAL, "Retire the sounding rule.", operation={
            **edit,
            "transition_token": reviewed["transition_token"],
            "relation_disposition": "reviewed_none",
            "relation_review_hash": reviewed["relation_review_hash"],
            "relation_review_reason": "The edit removes a line.",
        }, retire_units=retirement)
        check({"to-unit", "to-page", "channel-link"})

        monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)
        stable = stored_body(served, SIGNAL).replace((outside_line + "\n").encode(), b"")
        for layout, incoming, same_page in (
            (stable, {"to-unit", "to-page"}, True),
            (stable.replace(b"Check the tide", b"Check the late tide"), {"to-unit", "to-page"}, True),
            (stable.replace(b"^lamp", b"^other"), {"to-page"}, False),
            (stable, {"to-unit", "to-page"}, True),
            (stable + b"- [rule] A duplicate marker. ^lamp\n", {"to-page"}, False),
            (stable, {"to-unit", "to-page"}, True),
        ):
            outside_edit(SIGNAL, layout)
            check(incoming, same_page=same_page)
        outside_edit(BETA, chart_header)
        check({"to-page"})
        write.commit(writer, write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "Record that the old chart is gone.", deletes=(write.PageDelete(BETA),),
        ))
        replacement = chart_header.replace(chart_id.encode(), b"00000000-0000-4000-8000-000000000023")
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record a different chart.", puts=(write.PagePut(BETA, replacement),),
        ))
        assert "stored_links" not in commands.op_read_memory(served, path=BETA)
        [item] = commands.op_read_memory(served, path=SIGNAL)["stored_links"]["outgoing"]["items"]
        assert item["id"] == "same-page"

        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Link the replacement chart.",
            relationship_change=relationships.Change(
                actor="owner",
                added=(relationships.Relationship("replacement-link", "tide", "supports", target_page_path=BETA),),
            ),
        ))
        check({"replacement-link"})
        trashed = commands.op_delete(served, path=BETA, confirm=True, force_orphan=True)
        assert trashed["stored_links"]["incoming"]["total"] == 1
        outgoing = commands.op_read_memory(served, path=SIGNAL)["stored_links"]["outgoing"]
        assert outgoing["total"] == 1
        assert [item["id"] for item in outgoing["items"]] == ["same-page"]


def test_an_inbound_read_of_a_withheld_original_cannot_find_its_visible_companion(
    served, writer, tmp_path,  # noqa: F811
):
    original = "Knowledge Base/Notes/Charts/survey.txt"
    companion = f"{original}.md"
    restrict_external(served, f'paths: ["{original}"]')
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a survey.",
        puts=(
            write.PagePut(SIGNAL, b"# Signal\n\n- [rule] Use the survey. ^lamp\n"),
            write.PagePut(companion, f"---\ntitle: Survey\ndata_file: {original}\n---\n\n# Survey\n".encode()),
        ),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("lamp", SIGNAL, "lamp"),),
            added=(relationships.Relationship("survey-link", "lamp", "supports", target_page_path=companion),),
        ),
    ))
    control = store_without_extra_pages(served, tmp_path / "without-original")
    (served / original).parent.mkdir(parents=True, exist_ok=True)
    (served / original).write_text("The chart marks the evening tide.", encoding="utf-8")
    with request_scope(EXTERNAL):
        visible = commands.op_list_inbound_links(served, target=companion)
        withheld = commands.op_list_inbound_links(served, target=original)
        missing = commands.op_list_inbound_links(control, target=original)
    assert visible["stored_links"]["incoming"]["total"] == 1
    assert missing == {"inbound": [], "count": 0}
    assert reply_bytes(withheld) == reply_bytes(missing)


def test_an_incoming_timeout_keeps_a_proven_outgoing_count(served, writer, monkeypatch):  # noqa: F811
    _claim_with_stored_links(served, writer, 1)
    target = "Knowledge Base/Notes/Observations/Pier 00.md"

    def out_of_time(*_args, **_kwargs):
        raise request_budget.ReadBudgetExhausted()

    monkeypatch.setattr(relationships, "incoming_at", out_of_time)
    with library_scope():
        source = commands.op_read_memory(served, path=SIGNAL)
        other = commands.op_read_memory(served, path=target)
    assert source["stored_links"]["outgoing"]["total"] == 1
    assert source["stored_links"]["incoming"] == {"status": "unavailable"}
    assert "links to this page could not be checked" in source["stored_links"]["outcome"]
    assert "stored_links" not in other and "stored_links_unchecked" in other


def test_restricted_reads_hide_links_from_withheld_sources(served, writer, tmp_path, monkeypatch):  # noqa: F811
    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    target = "Knowledge Base/Notes/Observations/Pier 00.md"
    only_hidden = "Knowledge Base/Notes/Observations/Chart.md"
    hidden = "Knowledge Base/Notes/Observations/Private chart.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Keep a chart.", puts=(write.PagePut(only_hidden, b"# Chart\n"),),
    ))
    control = store_without_extra_pages(served, tmp_path / "without-linking-page")
    hidden_body = b"---\ntags: [secret]\n---\n\n# Private chart\n\n- [rule] Use the chart. ^chart\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a separate reading.", puts=(write.PagePut(hidden, hidden_body),),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("hidden-chart", hidden, "chart"),),
            added=tuple(relationships.Relationship(
                f"chart-link-{index}", "hidden-chart", "supports", target_page_path=path,
            ) for index, path in enumerate((target, only_hidden))),
        ),
    ))

    def compare():
        with request_scope(EXTERNAL):
            for path, total in ((target, 1), (only_hidden, 0)):
                for operation, argument in ((commands.op_read_memory, "path"), (commands.op_list_inbound_links, "target")):
                    reply = operation(served, **{argument: path})
                    assert reply_bytes(reply) == reply_bytes(operation(control, **{argument: path}))
                    assert "stored_links_unchecked" not in reply
                    if total:
                        assert reply["stored_links"]["incoming"]["total"] == total
                    else:
                        assert "stored_links" not in reply

    compare()
    with monkeypatch.context() as parked:
        parked.setattr(derivation, "committed", lambda *_args, **_kwargs: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Revise the separate reading.",
            puts=(write.PagePut(hidden, hidden_body.replace(b"Use the chart", b"Use the newer chart")),),
        ))
    assert rows(served, "SELECT path FROM store_derivation_queue WHERE path = ?", hidden)
    compare()

    for root in (served, control):
        rule = policy.governance_root(root) / "rules" / "secret-external.yaml"
        rule.write_text(rule.read_text().replace("ceiling: 0", "ceiling: 1"))
    derivation.drain(served, writer)
    with request_scope(EXTERNAL):
        assert egress.release_level_for(served, hidden, record=False) == egress.LEVEL_NOTICE
    compare()


def test_more_withheld_links_than_the_bound_leave_the_reply_unchanged(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Catches a lookup whose bound counts rows that the caller may not see: with enough of them its reply says that the
    links could not be checked, where the reply of a vault without them gives a total."""
    from types import SimpleNamespace

    restrict_external(served, 'tags: ["secret"]')
    unit_ref = _claim_with_stored_links(served, writer, 1)
    target = "Knowledge Base/Notes/Observations/Pier 00.md"
    control = store_without_extra_pages(served, tmp_path / "without-withheld-links")
    hidden = [f"Knowledge Base/Notes/Observations/Private pier {index}.md" for index in range(3)]
    [(unit_id,)] = rows(served, "SELECT id FROM store_unit_ids WHERE parent_path=? AND anchor=?", SIGNAL, "lamp")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record more piers.",
        puts=tuple(write.PagePut(path, b"---\ntags: [secret]\n---\n\n# Pier\n\n- [rule] Mind the step. ^step\n") for path in hidden),
        relationship_change=relationships.Change(
            actor="owner",
            identities=tuple(relationships.UnitIdentity(f"step-{index}", path, "step") for index, path in enumerate(hidden)),
            added=tuple(edge for index, path in enumerate(hidden) for edge in (
                relationships.Relationship(f"a-out-{index}", unit_id, "supports", f"step-{index}"),
                relationships.Relationship(f"a-in-{index}", f"step-{index}", "supports", target_page_path=target),
            )),
        ),
    ))
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 1.0)
    # Deciding one withheld page costs more than the whole bound. Time moves in no other way.
    clock = [time.monotonic()]
    frozen = SimpleNamespace(**{**vars(time), "monotonic": lambda: clock[0]})
    monkeypatch.setattr(request_budget, "time", frozen)
    monkeypatch.setattr(unit_edges, "time", frozen)
    decide = egress.full_release_among
    decided = set()

    def slow(root, paths, **how):
        paths = tuple(paths)
        withheld = set(paths).intersection(hidden)
        decided.update(withheld)
        clock[0] += 2 * derivation.READ_WAIT_SECONDS * len(withheld)
        return decide(root, paths, **how)

    monkeypatch.setattr(egress, "full_release_among", slow)

    reads = (
        lambda root: commands.op_read_memory(root, path=SIGNAL),
        lambda root: commands.op_read_memory(root, path=target),
        lambda root: commands.op_list_inbound_links(root, target=target),
        lambda root: commands.op_read_memory(root, path=SIGNAL, unit_ref=unit_ref),
    )
    with request_scope(EXTERNAL):
        for read in reads:
            decided.clear()
            reply = read(served)
            assert decided
            assert not [key for key in reply if key.endswith("unchecked")]
            assert "could not be checked" not in str(reply)
            assert reply_bytes(reply) == reply_bytes(read(control))
        # Nor does it depend on what the call spent before it reached the links.
        with request_budget.bound_to(derivation.READ_WAIT_SECONDS / 1000):
            clock[0] += derivation.READ_WAIT_SECONDS
            assert unit_edges.page_links(served, (target,)).incoming.total == 1


def test_a_running_parser_pass_is_told_alike_when_only_withheld_pages_are_left(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    """Catches a reply that tells whether the pages that a parser pass still has to read are withheld ones."""
    from contextlib import nullcontext

    from test_vault_store_rederive import store_writer

    from evermatter.vault_store import mode, rederive

    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    control = store_without_extra_pages(served, tmp_path / "without-withheld-page")
    hidden = "Knowledge Base/tide.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a pier.", puts=(write.PagePut(hidden, b"---\ntags: [secret]\n---\n\n# Pier\n"),),
    ))
    monkeypatch.setattr(semantic_index, "PARSER_VERSION", semantic_index.PARSER_VERSION + 1)
    replies = {}
    for root in (served, control):
        with (nullcontext(writer) if root == served else store_writer(root)) as bound:
            # One page is left: the withheld one here, and a visible one in the vault without it.
            [(count,)] = rows(root, "SELECT COUNT(*) FROM store_pages")
            [(last,)] = rows(root, "SELECT MAX(path) FROM store_pages")
            assert (last == hidden) == (root == served)
            monkeypatch.setattr(rederive, "BATCH_PAGES", count - 1)
            assert rederive.settle(root, bound) == rederive.ADVANCED
        assert mode.status(root)["parser_pass"]["state"] == "running"
        with request_scope(EXTERNAL):
            replies[root] = [
                reply_bytes(commands.op_read_memory(root, path=ALPHA)),
                reply_bytes(commands.op_list_inbound_links(root, target=ALPHA)),
            ]
    assert replies[served] == replies[control]
    assert all(b"stored_links_unchecked" in reply for reply in replies[served])


@pytest.mark.parametrize("state", ["pending", "failed"])
def test_a_waiting_save_of_a_withheld_page_leaves_no_notice_in_any_reader(
    served, writer, tmp_path, monkeypatch, state,  # noqa: F811
):
    """Catches a reader that tells a restricted caller that recent saves wait, when only a withheld page was saved."""
    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    hidden = "Knowledge Base/Notes/Observations/Private pier.md"
    control = store_without_extra_pages(served, tmp_path / "without-withheld-page")
    with monkeypatch.context() as parked:
        parked.setattr(derivation, "committed", lambda *_args, **_kwargs: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record a pier.",
            puts=(write.PagePut(hidden, b"---\ntags: [secret]\n---\n\n# Pier\n"),),
        ))
    if state == "failed":
        with writer.handle.transaction() as tx:
            tx.execute("UPDATE store_derivation_queue SET attempts = ? WHERE path = ?", (derivation.ATTEMPTS, hidden))
    readers = {
        "graph": lambda root: commands.op_graph_context(root, path=SIGNAL),
        "search": lambda root: commands.op_ask_memory(root, query="lamp", mode="keyword", graph=False),
        "links": lambda root: commands.op_list_inbound_links(root, target=SIGNAL),
        "map": lambda root: commands.op_read_memory(root, path="evermatter://map"),
        "recall": lambda root: commands.op_activate_context(root, turn="When do I light the lamp?"),
    }
    behind = "Indexing is behind"
    with library_scope():
        assert "notice" in commands.op_graph_context(served, path=SIGNAL), "control: the owner is told"
        assert behind in str(memory_settings.op_memory_settings(served)), "control: the owner is told in the settings"
    with request_scope(EXTERNAL):
        assert behind not in str(memory_settings.op_memory_settings(served))
    for name, read in readers.items():
        with request_scope(EXTERNAL):
            reply, other = read(served), read(control)
        assert "notice" not in reply and not reply.get("stale"), name
        assert "store_registry" not in (reply.get("generation") or {}), name
        if name in {"graph", "links"}:
            assert reply_bytes(reply) == reply_bytes(other), name


def _save_and_let_wait(writer, monkeypatch, pages):  # noqa: F811
    """Commit `pages` in one save, and leave their rows for a drain that does not come."""
    with monkeypatch.context() as parked:
        parked.setattr(derivation, "committed", lambda *_args, **_kwargs: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Record places.",
            puts=tuple(write.PagePut(path, body) for path, body in pages.items()),
        ))


@pytest.mark.parametrize("state", ["pending", "failed"])
def test_a_waiting_save_that_the_caller_may_see_is_told_with_no_trace_of_a_withheld_one(
    served, writer, tmp_path, monkeypatch, state,  # noqa: F811
):
    """Catches a restricted caller that misses its own new page in a search and is not told that it still waits."""
    from contextlib import nullcontext

    from test_vault_store_rederive import store_writer

    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    control = store_without_extra_pages(served, tmp_path / "without-withheld-pages")
    # More withheld pages wait than one release decision takes, and each is a newer save than the visible page's.
    monkeypatch.setattr(store_read, "_DECIDED_TOGETHER", 2)
    withheld = {f"Knowledge Base/Charts/Pier {n}.md": b"---\ntags: [secret]\n---\n\n# Pier\n" for n in range(5)}
    visible = {"Knowledge Base/Notes/Observations/Quay.md": b"# Quay\n\nThe quay lamp is green.\n"}
    for root, saves in ((served, (visible, withheld)), (control, (visible,))):
        with (nullcontext(writer) if root == served else store_writer(root)) as bound:
            for pages in saves:
                _save_and_let_wait(bound, monkeypatch, pages)
            if state == "failed":
                with bound.handle.transaction() as tx:
                    tx.execute("UPDATE store_derivation_queue SET attempts = ?", (derivation.ATTEMPTS,))
    readers = {
        "graph": lambda root: commands.op_graph_context(root, path=SIGNAL),
        "search": lambda root: commands.op_ask_memory(root, query="lamp", mode="keyword", graph=False),
        "links": lambda root: commands.op_list_inbound_links(root, target=SIGNAL),
        "map": lambda root: commands.op_read_memory(root, path="evermatter://map"),
        "recall": lambda root: commands.op_activate_context(root, turn="When do I light the lamp?"),
    }
    with request_scope(EXTERNAL):
        assert "Indexing is behind" in str(memory_settings.op_memory_settings(served))
    for name, read in readers.items():
        with request_scope(EXTERNAL):
            reply, other = read(served), read(control)
        assert reply["notice"] == other["notice"] and "recently saved" in reply["notice"], name
        assert "lag" not in reply, f"{name}: the figures count withheld pages"
        if name in {"graph", "links"}:
            assert reply_bytes(reply) == reply_bytes(other), name


def _looks_at_a_waiting_place(served, writer, monkeypatch, label):  # noqa: F811
    """Withhold a place by its `label` and let it wait. The list grows with each look through the waiting pages.

    The place links a page: while such a page of a class waits, no verdict about another page may be kept."""
    from test_vault_store_graph_readers import run_owed_work

    restrict_external(served, label)
    _claim_with_stored_links(served, writer, 1)
    run_owed_work(served, writer)
    _save_and_let_wait(writer, monkeypatch, {
        "Knowledge Base/Notes/Observations/Quay.md":
            f"---\n{label}\n---\n\n# Quay\n\nIt lies beside [[Pier 00]].\n".encode(),
    })
    looks = []
    waiting_pages = derivation.waiting_pages

    def counted(conn, *, limit):
        looks.append(limit)
        return waiting_pages(conn, limit=limit)

    monkeypatch.setattr(derivation, "waiting_pages", counted)
    # A service reads beside the store's thread, so with no writer bound. The end of `served` takes this back too.
    preview._BOUND.set(None)
    return looks


@pytest.mark.parametrize("label", ["tags: [secret]", "sensitivity: [health]"])
def test_one_request_looks_through_the_waiting_pages_once(served, writer, monkeypatch, label):  # noqa: F811
    """Catches a reply that decides about every waiting page again for each of its parts."""
    looks = _looks_at_a_waiting_place(served, writer, monkeypatch, label)
    for request in (1, 2):
        with request_scope(EXTERNAL), store_read.request_snapshot(served):
            for reply in (
                commands.op_activate_context(served, turn="When do I light the lamp?"),
                commands.op_ask_memory(served, query="lamp", mode="keyword", graph=False),
            ):
                assert "recently saved" not in str(reply.get("notice"))
            assert store_read.request_registry_notice(served, restricted=True) is None
        assert len(looks) == request, "one look for each request"


def test_a_kept_look_at_the_waiting_pages_answers_its_own_caller_only(served, writer, monkeypatch):  # noqa: F811
    """Catches a caller that hears, or does not hear, of a waiting page because of another caller's answer."""
    looks = _looks_at_a_waiting_place(served, writer, monkeypatch, "tags: [secret]")
    with request_scope(EXTERNAL), store_read.request_snapshot(served):
        assert store_read.request_registry_notice(served, restricted=True) is None
        with request_scope(owner_principal(surface="library")):
            told = store_read.request_registry_notice(served, restricted=True)
        assert "recently saved" in told["notice"], "the owner may see the page that waits"
        assert store_read.request_registry_notice(served, restricted=True) is None
    assert len(looks) == 2


def _five_withheld_saves_and_a_visible_one(served, writer, monkeypatch, *, visible_first):  # noqa: F811
    """Let the saves of five withheld pages and of one visible page wait. The list names each page that is decided."""
    from test_vault_store_graph_readers import run_owed_work

    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    run_owed_work(served, writer)
    saves = [{f"Knowledge Base/Charts/Pier {n}.md": b"---\ntags: [secret]\n---\n\n# Pier\n"} for n in range(5)]
    saves.insert(0 if visible_first else 5, {"Knowledge Base/Notes/Observations/Quay.md": b"# Quay\n"})
    for pages in saves:
        _save_and_let_wait(writer, monkeypatch, pages)
    monkeypatch.setattr(store_read, "_DECIDED_TOGETHER", 1)
    decided = []
    release_among = egress.release_among

    def counted(root, paths, **options):
        decided.extend(paths)
        return release_among(root, paths, **options)

    monkeypatch.setattr(egress, "release_among", counted)
    return decided


def test_the_newest_waiting_save_is_told_of_beside_more_withheld_ones_than_one_look_takes(
    served, writer, monkeypatch,  # noqa: F811
):
    """Catches a look that takes the waiting saves in another order, and misses the page that the caller just saved."""
    decided = _five_withheld_saves_and_a_visible_one(served, writer, monkeypatch, visible_first=False)
    monkeypatch.setattr(store_read, "_WAITING_PAGES", 3)
    with request_scope(EXTERNAL):
        told = store_read.request_registry_notice(served, restricted=True)
    assert "recently saved" in told["notice"]
    assert decided == ["Knowledge Base/Notes/Observations/Quay.md"], "the newest save answers alone"


def test_a_look_at_the_waiting_saves_ends_after_the_newest_ones_and_says_nothing(
    served, writer, monkeypatch,  # noqa: F811
):
    """Catches a restricted read whose work grows with the withheld saves that wait."""
    decided = _five_withheld_saves_and_a_visible_one(served, writer, monkeypatch, visible_first=True)
    with request_scope(EXTERNAL):
        assert store_read.request_registry_notice(served, restricted=True) is not None, "control: a longer look finds it"
        decided.clear()
        monkeypatch.setattr(store_read, "_WAITING_PAGES", 3)
        assert store_read.request_registry_notice(served, restricted=True) is None
    assert decided == [f"Knowledge Base/Charts/Pier {n}.md" for n in (4, 3, 2)], "the three newest saves, once each"
    with request_scope(EXTERNAL):
        assert "notice" not in commands.op_graph_context(served, path=SIGNAL)
        assert "notice" not in commands.op_ask_memory(served, query="lamp", mode="keyword", graph=False)
    decided.clear()
    with library_scope():
        whole = store_read.request_registry_notice(served)
    waiting = rows(served, "SELECT COUNT(*) FROM store_derivation_queue")[0][0]
    assert "recently saved" in whole["notice"] and whole["lag"]["derived_pending"] == waiting >= 6
    assert not decided, "a caller with full access is told from the count, with no look"


def test_a_look_at_the_waiting_saves_ends_with_the_time_of_the_request(served, writer, monkeypatch):  # noqa: F811
    """Catches a look that goes on after the request's deadline, or that shows in the reply that it was cut."""
    decided = _five_withheld_saves_and_a_visible_one(served, writer, monkeypatch, visible_first=True)
    budget = request_budget.RequestBudget(seconds=600.0)
    token = request_budget.set_current(budget)
    try:
        with request_scope(EXTERNAL):
            assert store_read.request_registry_notice(served, restricted=True) is not None, "control: in time"
            decided.clear()
            counted = egress.release_among

            def last(root, paths, **options):
                released = counted(root, paths, **options)
                budget.deadline = time.monotonic()
                return released

            monkeypatch.setattr(egress, "release_among", last)
            assert store_read.request_registry_notice(served, restricted=True) is None
    finally:
        request_budget.reset_current(token)
    assert decided == ["Knowledge Base/Charts/Pier 4.md"], "no page is decided after the deadline"
    assert budget.as_response_block() is None, "the cut would tell of the withheld saves"


def test_the_newest_waiting_saves_come_from_an_index_without_a_sort(served, writer):  # noqa: F811
    """Catches a look that reads or sorts the whole queue to find its newest saves."""
    plan = [row[-1] for row in rows(served, f"EXPLAIN QUERY PLAN {derivation._NEWEST_INTENTS}", 256)]
    assert any("q USING INDEX store_derivation_queue_by_revision" in step for step in plan), plan
    assert any("SEARCH p USING" in step for step in plan), plan
    assert not any("TEMP B-TREE" in step for step in plan), plan


def test_a_page_that_became_withheld_or_went_away_is_no_waiting_page_of_the_caller(
    served, writer, monkeypatch,  # noqa: F811
):
    """Catches a notice that follows the page's earlier words, or a page whose label went away with it."""
    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    turned, gone = "Knowledge Base/Notes/Observations/Turned.md", "Knowledge Base/Notes/Observations/Gone.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record places.", puts=(
        write.PagePut(turned, b"# Turned\n"), write.PagePut(gone, b"---\ntags: [secret]\n---\n\n# Gone\n"),
    )))
    with monkeypatch.context() as parked:
        parked.setattr(derivation, "committed", lambda *_args, **_kwargs: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Withhold one place and remove another.",
            puts=(write.PagePut(turned, b"---\ntags: [secret]\n---\n\n# Turned\n"),),
            deletes=(write.PageDelete(gone),),
        ))
    assert {path for path, in rows(served, "SELECT path FROM store_derivation_queue")} >= {turned}
    with library_scope():
        assert "notice" in commands.op_graph_context(served, path=SIGNAL), "control: the owner is told"
    with request_scope(EXTERNAL):
        assert "notice" not in commands.op_graph_context(served, path=SIGNAL)
        assert "notice" not in commands.op_ask_memory(served, query="lamp", mode="keyword", graph=False)


def test_a_bare_name_counts_the_same_beside_a_withheld_page_of_that_name(served, writer, tmp_path):  # noqa: F811
    """Catches an answer whose count follows a withheld page of the same name while its stored links follow the visible
    one, so that the two together tell of the withheld page."""
    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    target = "Knowledge Base/Notes/Observations/Pier 00.md"
    twin = "Knowledge Base/Notes/Charts/Pier 00.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a written reference.",
        puts=(write.PagePut(ALPHA, b"# Alpha\n\nSee [[Pier 00]].\n"),),
    ))
    control = store_without_extra_pages(served, tmp_path / "without-twin")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a chart.",
        puts=(write.PagePut(twin, b"---\ntags: [secret]\n---\n\n# Pier\n"),),
    ))
    with request_scope(EXTERNAL):
        for name in ("Pier 00", "Pier 00.md", target):
            reply = commands.op_list_inbound_links(served, target=name)
            assert reply["count"] == len(reply["inbound"]) == 1, name
            assert reply["stored_links"]["incoming"]["total"] == 1, name
            assert "one link is written" in reply["stored_links"]["outcome"].lower(), name
            assert reply_bytes(reply) == reply_bytes(commands.op_list_inbound_links(control, target=name)), name
        alone = commands.op_list_inbound_links(served, target=twin)
        assert reply_bytes(alone) == reply_bytes(commands.op_list_inbound_links(control, target=twin))


def test_page_reads_preserve_a_relation_kind_defined_by_the_vault(served, writer):  # noqa: F811
    from test_vault_store_rederive import settle_to_the_end

    from evermatter import relation_registry

    registry = relation_registry.extension_registry_path(served).relative_to(served).as_posix()
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Describe a chart relation.",
        puts=(write.PagePut(registry, (
            b"schema_version: 1\nextensions:\n"
            b"  x.charts: {parent: supports, description: Shows a place on a chart}\n"
        )),),
    ))
    assert not projector.Projector(served, run=lambda work: work(writer)).run_pass().deferred
    settle_to_the_end(served, writer)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a chart reference.",
        puts=(
            write.PagePut(SIGNAL, b"# Signal\n\n- [rule] Chart the berth. ^lamp\n"),
            write.PagePut(BETA, b"# Beta\n\nThe berth is sheltered.\n"),
        ),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("lamp", SIGNAL, "lamp"),),
            added=(relationships.Relationship("chart-link", "lamp", "x.charts", target_page_path=BETA),),
        ),
    ))
    with library_scope():
        for path, direction in ((SIGNAL, "outgoing"), (BETA, "incoming")):
            answer = commands.op_read_memory(served, path=path)
            [item] = answer["stored_links"][direction]["items"]
            assert item["kind"] == "x.charts"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Remove the chart relation from the registry.",
        deletes=(write.PageDelete(registry),),
    ))
    assert not projector.Projector(served, run=lambda work: work(writer)).run_pass().deferred
    settle_to_the_end(served, writer)
    with library_scope():
        for path in (SIGNAL, BETA):
            assert not {"stored_links", "stored_links_unchecked"} & commands.op_read_memory(served, path=path).keys()


def test_stored_links_follow_moved_pages_and_leave_out_a_closed_folder(served, writer):  # noqa: F811
    """Catches a link that is lost or doubled when its page moves, and one that shows a folder that the owner closed."""
    first = b"# Alpha\n\n- [rule] Check the tide. ^tide\n"
    second = b"# Beta\n\n- [rule] Light the lamp. ^lamp\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record.", puts=(write.PagePut(ALPHA, first), write.PagePut(BETA, second)),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"), relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("link-id", "tide-id", "supports", "lamp-id"),
                   relationships.Relationship("page-target", "tide-id", "supports", target_page_path=BETA)),
        ),
    ))
    beta2, alpha2 = "Knowledge Base/Notes/Lantern.md", "Knowledge Base/Notes/Moon.md"
    with library_scope():
        for source, target, move in ((ALPHA, BETA, None), (ALPHA, beta2, (BETA, beta2)), (alpha2, beta2, (ALPHA, alpha2))):
            if move:
                write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Move.", moves=(write.PageMove(*move),)))
            out = commands.op_read_memory(served, path=source)["stored_links"]["outgoing"]
            inc = commands.op_read_memory(served, path=target)["stored_links"]["incoming"]
            for side in (out, inc):
                assert side["total"] == 2, (move, side)
                assert {i["source_path"] for i in side["items"]} == {source}
                assert {i["target_path"] for i in side["items"]} == {target}

    # A closed folder, for the owner: its page links here, and a line here links it.
    closed = "Knowledge Base/Archive/Chart.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Close.", puts=(write.PagePut(closed, b"# Chart\n\n- [rule] Use it. ^chart\n"),),
        relationship_change=relationships.Change(
            actor="owner", identities=(relationships.UnitIdentity("chart-id", closed, "chart"),),
            added=(relationships.Relationship("from-closed", "chart-id", "supports", "lamp-id"),
                   relationships.Relationship("to-closed", "tide-id", "supports", target_page_path=closed)),
        ),
    ))
    with library_scope():
        assert commands.op_read_memory(served, path=beta2)["stored_links"]["incoming"]["total"] == 3
    (served / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Archive\n")
    with library_scope():
        a, b = commands.op_read_memory(served, path=alpha2), commands.op_read_memory(served, path=beta2)
        assert a["stored_links"]["outgoing"]["total"] == 2
        assert b["stored_links"]["incoming"]["total"] == 2
        inbound = commands.op_list_inbound_links(served, target=beta2)
        assert inbound["stored_links"]["incoming"]["total"] == 2
        graph = commands.op_graph_context(served, path=beta2)
        assert "Archive" not in str((a, b, inbound, graph))
        deleted = commands.op_delete(served, path=beta2, confirm=True, force_orphan=True)
        assert deleted["stored_links"]["incoming"]["total"] == 2 and "Archive" not in str(deleted)
        after = commands.op_read_memory(served, path=alpha2)
        assert "stored_links" not in after and "stored_links_unchecked" not in after


def _live_links(root):
    """Each live stored link as `(relation, target page, target line's anchor or None)`."""
    return rows(root, """
        SELECT r.relation_type, COALESCE(r.target_page_path, u.parent_path), u.anchor
        FROM store_relationships AS r LEFT JOIN store_unit_ids AS u ON u.id = r.target_unit_id
        WHERE r.retired_revision IS NULL ORDER BY 1, 2
    """)


_LINKED_HARBOUR = "Knowledge Base/Notes/Observations/Harbour.md"


def test_link_observation_keeps_a_plain_line_plain_where_the_store_keeps_links(tide):
    """Defect (2026-12-31): a link call on an existing plain line demanded a rich kind, while a new or edited
    plain line with the same link stayed plain."""
    root, edit, state = tide
    held = state()
    reply = edit("link_observation", unit="log", links=[_PAGE_LINK])
    if isinstance(held, dict):  # a vault that keeps links in files has nowhere to put one on a plain line
        assert reply["error"]["code"] == "COMPACT_METADATA_REQUIRES_RICH_KIND" and state() == held, reply
        return
    assert "error" not in reply and reply["user_summary"].startswith("Updated"), reply
    assert stored_body(root, _TIDE) == _TIDE_PAGES[_TIDE].encode()
    assert _live_links(root) == [("supports", _LINKED_HARBOUR, None)]
    held = state()
    # The same target again, by its title or by its path, is one link.
    _assert_already_linked(edit("link_observation", unit="log", links=[_PAGE_LINK]))
    _assert_already_linked(edit("link_observation", unit="log", links=[
        {"relation": "supports", "page": "Knowledge Base/Notes/Observations/Harbour"}, _PAGE_LINK,
    ]), "The links are already recorded; nothing changed.")
    assert state() == held and _live_links(root) == [("supports", _LINKED_HARBOUR, None)]


@pytest.mark.parametrize("tide", ["store"], indirect=True)
@pytest.mark.parametrize("kind", [{}, {"kind": "observation"}])
def test_link_observation_on_a_plain_line_lifts_a_source_citation_as_a_new_line_does(tide, kind):
    root, edit, state = tide
    reply = edit("link_observation", unit="log", links=[_SOURCE_LINK], unlinked_reason="No note fits.", **kind)
    assert "error" not in reply, reply
    # The page cites the source already, so there is nothing to add and no stored link beside the citation.
    assert stored_body(root, _TIDE) == _TIDE_PAGES[_TIDE].encode() and _live_links(root) == []
    _assert_already_linked(reply)


_GAUGE = "Knowledge Base/Notes/Observations/Gauge.md"


def _record_gauge(writer, claim):  # noqa: F811
    """A page `Harbour` and a page `Gauge` that holds `claim`, with a plain line `^close` on `Old pier`."""
    head = "---\ntitle: {0}\ntype: insight\nstatus: active\nexomem_id: 00000000-0000-4000-8000-000000000{1}\n---\n\n# {0}\n\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the pages.", puts=(
            write.PagePut(_GAUGE, (head.format("Gauge", 105) + claim).encode()),
            write.PagePut(_LINKED_HARBOUR, (head.format("Harbour", 106) + "The pier floods.\n").encode()),
            write.PagePut(_PIER, (head.format("Old pier", 107) + "- [rule] Close it. ^close\n").encode()),
        ),
    ))


def test_a_link_from_a_plain_line_to_another_line_is_saved_and_shown_with_that_line(served, writer):  # noqa: F811
    _record_gauge(writer, "- [rule] Read the gauge. ^gauge\n")
    before = stored_body(served, _GAUGE)
    with library_scope():
        commands.op_observe_memory(
            served, path=_GAUGE, operation="assess", unit="gauge", reason="Record the support.",
            relations=[{"kind": "supports", "target": "[[Knowledge Base/Entities/Concepts/Old pier#^close]]"}],
        )
        page = commands.op_read_memory(served, path=_PIER)
    assert stored_body(served, _GAUGE) == before
    assert _live_links(served) == [("supports", _PIER, "close")]
    [item] = page["stored_links"]["incoming"]["items"]
    assert (item["kind"], item["source_path"], item["source_anchor"], item["target_anchor"]) == (
        "supports", _GAUGE, "gauge", "close",
    ), item


@pytest.mark.parametrize("relation", ["supports", "supersedes"])
def test_a_rich_unit_made_a_plain_line_keeps_its_written_link_as_a_stored_link(served, writer, relation):  # noqa: F811
    """Defect (2026-12-31): an update to a plain observation that sent the unit's own link again was refused as
    ambiguous content, with advice that did not help."""
    link = "[[Knowledge Base/Notes/Observations/Harbour]]"
    _record_gauge(writer, f"## Claim\n- category: rule\n- id: gauge\n- relations: {relation}: {link}\n\nRead the gauge.\n")
    with library_scope():
        saved = commands.op_observe_memory(
            served, path=_GAUGE, operation="update", unit=_unit_id(served, "gauge", _GAUGE), category="rule", content="Read the gauge.",
            kind="observation", reason="Shorten it.", relations=[{"kind": relation, "target": link}],
        )
    assert saved["mutated"] and "loses" not in str(saved), saved
    text = stored_body(served, _GAUGE).decode()
    assert "- [rule] Read the gauge. ^gauge" in text and "relations" not in text, text
    assert _live_links(served) == [(relation, _LINKED_HARBOUR, None)]


def test_a_rich_unit_made_a_plain_line_keeps_a_replacement_and_names_the_link_it_drops(served, writer):  # noqa: F811
    harbour, pier = "[[Knowledge Base/Notes/Observations/Harbour]]", "[[Knowledge Base/Entities/Concepts/Old pier]]"
    _record_gauge(writer, (
        f"## Claim\n- category: rule\n- id: gauge\n- relations: supersedes: {harbour}, supports: {pier}\n\n"
        "Read the gauge.\n"
    ))
    with library_scope():
        saved = commands.op_observe_memory(
            served, path=_GAUGE, operation="update", unit=_unit_id(served, "gauge", _GAUGE), category="rule", content="Read the gauge.",
            kind="observation", reason="Shorten it.",
        )
    assert f"loses 1 relation (supports: {pier})" in str(saved), saved
    assert _live_links(served) == [("supersedes", _LINKED_HARBOUR, None)]


@pytest.mark.parametrize("sent, lost", [
    ("[[Knowledge Base/Notes/Observations/Harbour]]", False),
    ("[[Knowledge Base/Entities/Concepts/Old pier]]", True),
])
def test_a_link_kept_under_another_spelling_is_not_named_as_lost(served, writer, sent, lost):  # noqa: F811
    """Defect (2026-12-31): the reply compared the text of two links, so a link sent again by its full path was
    stored and named as lost."""
    _record_gauge(writer, (
        "## Claim\n- category: rule\n- id: gauge\n- relations: supports: [[Harbour]]\n\nRead the gauge.\n"
    ))
    with library_scope():
        saved = commands.op_observe_memory(
            served, path=_GAUGE, operation="update", unit=_unit_id(served, "gauge", _GAUGE), category="rule",
            content="Read the gauge.", kind="observation", reason="Shorten it.",
            relations=[{"kind": "supports", "target": sent}],
        )
    assert ("loses 1 relation (supports: [[Harbour]])" in str(saved)) is lost, saved
    assert _live_links(served) == [("supports", sent.strip("[]") + ".md", None)]


def test_linking_a_plain_line_without_an_id_adds_the_id_and_changes_no_text(served, writer):  # noqa: F811
    _record_gauge(writer, "- [rule] Read the gauge. #tide (at dawn)\n")
    before = stored_body(served, _GAUGE).decode()
    with library_scope():
        linked = commands.op_observe_memory(
            served, path=_GAUGE, operation="assess", span="Read the gauge.", reason="Record the support.",
            relations=[{"kind": "supports", "target": "[[Knowledge Base/Notes/Observations/Harbour]]"}],
        )
    anchor = linked["unit"]["anchor"]
    after = stored_body(served, _GAUGE).decode()
    assert after.partition("# Gauge")[2] == before.partition("# Gauge")[2].replace(
        "(at dawn)", f"(at dawn) ^{anchor}"), after
    assert _live_links(served) == [("supports", _LINKED_HARBOUR, None)]


def test_linking_a_plain_line_to_a_source_cites_it_on_the_page(served, writer):  # noqa: F811
    _record_gauge(writer, "- [rule] Read the gauge. ^gauge\n")
    source = "Knowledge Base/Sources/gauge-export.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the source.", puts=(write.PagePut(source, (
            b"---\ntype: source\ntitle: Gauge export\ningested_into: []\n"
            b"exomem_id: 00000000-0000-4000-8000-000000000108\n---\n\n# Gauge export\n\nTwo readings.\n"
        )),),
    ))
    before = stored_body(served, _GAUGE).decode()
    with library_scope():
        linked = commands.op_observe_memory(
            served, path=_GAUGE, operation="assess", unit="gauge", reason="Record where it came from.",
            relations=[{"kind": "derived_from", "target": "[[Knowledge Base/Sources/gauge-export]]"}],
            relation_disposition="reviewed_none", relation_review_reason="No note fits yet.",
        )
    after = stored_body(served, _GAUGE).decode()
    frontmatter, body, _ = vault_module.parse_frontmatter(after)
    assert frontmatter["sources"] == ["[[Knowledge Base/Sources/gauge-export]]"], after
    assert body == vault_module.parse_frontmatter(before)[1] and _live_links(served) == []
    assert "Cited" in str(linked), linked


@pytest.mark.parametrize("sent", ["[[Knowledge Base/Sources/gauge-export]]", "[[Gauge export]]"])
def test_a_rich_unit_made_a_plain_line_with_its_citation_does_not_say_that_it_lost_it(served, writer, sent):  # noqa: F811
    source = "[[Knowledge Base/Sources/gauge-export]]"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the source.", puts=(write.PagePut("Knowledge Base/Sources/gauge-export.md", (
            b"---\ntype: source\ntitle: Gauge export\ningested_into: []\n"
            b"exomem_id: 00000000-0000-4000-8000-000000000108\n---\n\n# Gauge export\n\nTwo readings.\n"
        )),),
    ))
    _record_gauge(writer, f"## Claim\n- category: rule\n- id: gauge\n- relations: derived_from: {source}\n\nRead the gauge.\n")
    with library_scope():
        saved = commands.op_observe_memory(
            served, path=_GAUGE, operation="update", unit=_unit_id(served, "gauge", _GAUGE), category="rule",
            content="Read the gauge.", kind="observation", reason="Shorten it.",
            relations=[{"kind": "derived_from", "target": sent}],
            relation_disposition="reviewed_none", relation_review_reason="No note fits yet.",
        )
    assert saved["mutated"] and "Cited" in str(saved) and "loses" not in str(saved), saved
    frontmatter, body, _ = vault_module.parse_frontmatter(stored_body(served, _GAUGE).decode())
    assert frontmatter["sources"] == [source] and "relations" not in body, body
    assert _live_links(served) == []
