"""The relayout plan over a store-mode vault: it reads the store's pages, never the deleted files.

The vault is the migration suite's generated vault with the nested relayout fixture written into
it, with its scopes, access file and collection pages, and moved into store mode by
`store-mode migrate`. The plan of the same vault, read as files before their projections go, is
the reference.
"""

from __future__ import annotations

import itertools
import json
import multiprocessing
import os
import re
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest
from hard_kill import KILLED, kill_self
from relayout_fixture import (
    KB,
    RECORD_PAGE,
    add_attachment_links,
    add_governed_content,
    add_links_from_collection_and_part_pages,
    build_nested_vault,
)
from test_collection_store_migration import vault_bytes
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_relayout_plan import PART_PAGE
from test_sensitivity_lineage import settle_lineage, withheld_from_external
from test_vault_store_migration import (  # noqa: F401
    ALPHA,
    BETA,
    DIAGRAM,
    DIAGRAM_BYTES,
    OPERATOR,
    OPERATOR_SECRET,
    RELEASED,
    SHORT_LEASE_TTL,
    _until,
    build_indexes,
    migrate_apply,
    vault,
)
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external

from evermatter import __main__ as cli
from evermatter import (
    access,
    commands,
    context_refs,
    delete_file,
    epistemic_graph,
    extraction_parts,
    find,
    held_operation,
    kbdir,
    layout,
    layout_report,
    memory_refs,
    page_ids,
    records,
    recover_from_trash,
    relayout_record,
    reserved_paths,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import admission, authority, capability, connection, edit_back, preview, replica
from evermatter.collection_store.connection import store_path
from evermatter.governance import receipts
from evermatter.governance import store as governance_store
from evermatter.governance.principal import library_scope, request_scope
from evermatter.relayout import journal, plan, preflight, store_change, verify
from evermatter.vault_store import (
    canonicity,
    derivation,
    derive,
    held,
    importer,
    mode,
    ownership,
    projector,
    read,
    rederive,
    referrer_review,
    relationship_files,
    relationships,
    sensitivity_lineage,
    unit_anchors,
    write,
)


@pytest.fixture(autouse=True)
def linux_only():
    """The offline-owner lease that the migration takes is Linux-only; autouse fixtures run before `vault`."""
    if sys.platform != "linux":
        pytest.skip("The offline-owner lease is Linux-only")


def derive_what_is_owed(root: Path, owner) -> None:
    """Finish the passes that the store thread runs: every page first, because the lineage waits for that one."""
    while rederive.settle(root, owner) == rederive.ADVANCED:
        pass
    settle_lineage(root, owner)


def planned(capsys, root: Path) -> dict:
    code = cli.main(["store-mode", "relayout", "--plan", "--full", "--vault", str(root)])
    captured = capsys.readouterr()
    assert (code, captured.err) == (0, "")
    return json.loads(captured.out)


def planned_back(capsys, root: Path) -> dict:
    code = cli.main(["store-mode", "relayout", "--plan", "--full", "--target", "nested", "--vault", str(root)])
    captured = capsys.readouterr()
    assert (code, captured.err) == (0, "")
    return json.loads(captured.out)


def files_the_plan_lists(root: Path) -> int:
    """Files below the managed folder from os.walk, leaving out hidden folders except part folders."""
    found = 0
    for _folder, directories, names in os.walk(root / KB):
        directories[:] = [
            name for name in directories if not name.startswith(".") or name.endswith(".parts")
        ]
        found += len(names)
    return found


def test_a_store_mode_plan_equals_the_file_mode_plan_and_changes_nothing(
    vault,  # noqa: F811
    capsys,
    monkeypatch,
):
    build_nested_vault(vault)
    add_governed_content(vault)
    add_links_from_collection_and_part_pages(vault)
    add_attachment_links(vault)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    capsys.readouterr()
    owned = [
        item.rel
        for item in ownership.iter_owned(vault)
        if item.ownership is ownership.Ownership.PAGE
    ]
    expected_files = files_the_plan_lists(vault)
    with monkeypatch.context() as as_files:
        as_files.setattr(mode, "store_mode_for_reads", lambda _root: False)
        from_files = planned(capsys, vault)
    for rel in owned:
        (vault / rel).unlink()
    bytes_before = vault_bytes(vault)
    revision_before = read.current_revision(vault)

    body_reads: list[str] = []

    open_reader = connection.open_reader

    def trace_query(statement):
        query = statement.lower()
        if query.startswith("select") and "body" in query and "store_pages" in query:
            body_reads.append(statement)

    def counted_reader(*args, **options):
        reader = open_reader(*args, **options)
        reader.set_trace_callback(trace_query)
        return reader

    with monkeypatch.context() as counted:
        counted.setattr(connection, "open_reader", counted_reader)
        from_store = planned(capsys, vault)

    # Two passes read every page; a query per page and pass would cost twice the page count.
    assert 0 < len(body_reads) <= len(owned) // 4

    assert (
        from_files["diagnostics"]["read"]["mode"],
        from_store["diagnostics"]["read"]["mode"],
    ) == (
        "file",
        "store",
    )
    assert from_store["diagnostics"]["read"]["store_revision"] == revision_before
    # The equality below holds a disclosure that read policy, pages and collection pages.
    assert from_store["disclosure"]["scopes"]["state"] == "evaluated"
    assert from_store["disclosure"]["figures"]["differences"] > 0
    foreign = from_store["links_in_collection_and_part_pages"]["edits"]["items"]
    assert {RECORD_PAGE, PART_PAGE} <= {edit["page"] for edit in foreign}
    assert from_store["counts"]["files"] == from_files["counts"]["files"] == expected_files
    assert from_store["counts"]["link_edits_to_attachments"] == 1
    # The read section names the mode, the revision and the stage timings, so it differs by design.
    del from_files["diagnostics"]["read"], from_store["diagnostics"]["read"]
    assert from_store == from_files
    assert read.current_revision(vault) == revision_before
    assert vault_bytes(vault) == bytes_before


def settle_generated_collection(root, collection_writer):
    with read.snapshot(root) as snapshot:
        (collection, held), = snapshot.connection.execute("SELECT collection_id, held_id FROM held_candidates")
    discarded = collection_writer.discard_held(collection, held=held, why="Finish the generated collection's held review")
    collection_writer.reconcile_views()
    # The fixture has no running importer to observe the retired collection view.
    write.commit(collection_writer, write.StoreChange(
        write.Origin.GOVERNED, "test collection projection", refresh=tuple(discarded["affected_paths"]),
    ))


def test_offline_relayout_refuses_an_enrolled_governance_catalog(stored, tmp_path, monkeypatch, capsys):  # noqa: F811
    from test_governance_active_tuple import (
        _documents,
        _migrate_with_projection_items,
        _write_workspace,
    )

    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    _write_workspace(stored, _documents(ceiling=2))
    _migrate_with_projection_items(stored, items=((BETA, (stored / BETA).read_text()),), now=int(time.time()))
    backup = tmp_path / "vault backup.sqlite3"
    with read.snapshot(stored) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)
        revision = snapshot.revision
    capsys.readouterr()

    assert cli.main(["store-mode", "relayout", "--vault", str(stored), "--apply", "--backup", str(backup),
                     "--why", "Move an offline generated vault"]) == 1

    assert "VAULT_STORE_GOVERNANCE_CATALOG" in capsys.readouterr().err
    assert journal.load(stored) is None
    assert layout.of(stored) is layout.Layout.NESTED
    assert read.current_revision(stored) == revision


def test_relayout_preserves_the_field_release_of_an_unmaterialized_manifest(stored, tmp_path, monkeypatch, capsys):  # noqa: F811
    import yaml
    from test_collection_field_admission import release_document

    from evermatter.collection_store import field_admission
    from evermatter.governance import policy
    from evermatter.init import _SCAFFOLD

    marker = authority.parse_marker(stored, authority.read_marker(stored))
    path = f"{KB}/Records/Work/_collection.md"
    entry = next(entry for entry in marker["collections"] if entry["manifest_path"] == path)
    with read.snapshot(stored) as view:
        manifest, _ = authority.require_selected(view.connection, marker, entry, root=stored)
        basis, _, _ = field_admission.canonical_basis(view.connection, manifest)
    declared = yaml.safe_load(release_document({**basis, "path": manifest.path, "ref": manifest.path}))
    declared["field_release"]["paths"] = [{"path": "title", "subtree": False}]
    workspace = policy.governance_root(stored)
    grants = workspace / "grants"
    grants.mkdir(parents=True, exist_ok=True)
    (workspace / "README.md").write_bytes((_SCAFFOLD / "_Governance/README.md").read_bytes())
    (grants / "reviewed-fields.yaml").write_text(yaml.safe_dump(declared))
    (stored / manifest.path).unlink()
    capsys.readouterr()

    report = planned(capsys, stored)

    assert report["disclosure"]["path_authority"]["changes"]["items"] == [{
        "path": manifest.path, "new_path": manifest.path.removeprefix(f"{KB}/"),
        "rule": "collection_field_release", "approval": "grants/reviewed-fields.yaml",
    }]
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    assert cli.main(["store-mode", "relayout", "--vault", str(stored), "--apply",
                     "--backup", str(tmp_path / "vault backup.sqlite3"), "--why", "Move the generated vault"]) == 1
    error = capsys.readouterr().err
    assert "RELAYOUT_PATH_AUTHORITY_CHANGED" in error and "grants/reviewed-fields.yaml" in error
    assert journal.load(stored) is None
    assert not (stored / manifest.path).exists()


def test_relayout_keeps_page_moves_records_and_rekeyed_projections_together(stored, writer, tmp_path):  # noqa: F811
    backup = tmp_path / "backup.sqlite3"
    with read.snapshot(stored) as snapshot, pytest.raises(OpError, match="Resolve .*Records/Work/Held/") as held:
        preflight.require_store(stored, snapshot.connection, backup)
    assert held.value.code == "RELAYOUT_HELD_ITEM"
    settle_generated_collection(stored, writer)
    with read.snapshot(stored) as snapshot:
        alpha_body = snapshot.page(ALPHA).body
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Save an observation before relayout",
        puts=(write.PagePut(ALPHA, alpha_body + b"\nAnother observation.\n"),),
    ))
    with read.snapshot(stored) as snapshot, pytest.raises(OpError, match=f"Finish projecting {ALPHA}") as queued:
        preflight.require_store(stored, snapshot.connection, backup)
    assert queued.value.code == "RELAYOUT_PROJECTION_QUEUED"
    assert not projector.drain(stored, writer)
    assert not derivation.drain(stored, writer).failed
    draft = plan(stored)
    with read.snapshot(stored) as snapshot:
        with closing(sqlite3.connect(backup)) as saved:
            snapshot.connection.backup(saved)
            before_rowid, before_sha = saved.execute(
                "SELECT pages.rowid, store_pages.sha256 FROM pages JOIN store_pages USING(path) WHERE path = ?",
                (BETA,),
            ).fetchone()
            assert saved.execute(
                "SELECT 1 FROM graph_edges WHERE source_path = ? AND dst_key = ?",
                (ALPHA, f"file:{BETA}"),
            ).fetchone() == (1,)
        assert preflight.require_store(stored, snapshot.connection, backup) == snapshot.revision
        prepared = store_change.build(stored, draft, snapshot, operation="relayout", reason="test relayout")
        assert prepared.transfer.revision == snapshot.revision
        assert prepared.transfer.source.layout is layout.Layout.NESTED
        assert prepared.transfer.destination.layout is layout.Layout.ROOT
        hub = f"{KB}/Notes/index.md"
        assert [delete.rel for delete in prepared.change.deletes] == [hub]
        assert {move.src: move.dst for move in prepared.change.moves} | {
            move.src: move.dst for move in prepared.change.binary_moves
        } == {path: draft.moved[path] for path in (
            *(page.path for page in snapshot.pages(f"{KB}/") if page.path != hub),
            *(binary.path for binary in snapshot.binaries(f"{KB}/")),
        )}

    records = {put.rel: put.body.decode() for put in prepared.change.puts}
    assert "layout: root" in records[f"_Schema/{layout.RECORD_NAME}"]
    claims = relayout_record.parse(records[f"_Schema/{relayout_record.RECORD_NAME}"])
    original = f"{KB}/Notes/diagram.bin"
    assert claims.by_new_path[draft.moved[original]] == (original,)
    assert read.current_revision(stored) == prepared.transfer.revision

    with closing(sqlite3.connect(backup)) as saved, saved:
        saved.execute("UPDATE store_mode SET revision = revision - 1")
    with read.snapshot(stored) as snapshot, pytest.raises(OpError, match="current revision") as refused:
        preflight.require_store(stored, snapshot.connection, backup)
    assert refused.value.code == "RELAYOUT_BACKUP_STALE"
    with closing(sqlite3.connect(backup)) as saved, saved:
        saved.execute("UPDATE store_mode SET revision = revision + 1")
        saved.execute("DELETE FROM store_meta WHERE key = 'store_head_hash'")
    with read.snapshot(stored) as snapshot, pytest.raises(OpError, match="current head") as old_collection:
        preflight.require_store(stored, snapshot.connection, backup)
    assert old_collection.value.code == "RELAYOUT_BACKUP_STALE"

    result = write.commit(writer, prepared.change, layout_transfer=prepared.transfer)
    assert read.current_revision(stored) == result.revision == prepared.transfer.revision + 1
    # Inspect the underlying row ID to distinguish rekeying from rebuilding the unchanged page.
    with closing(sqlite3.connect(f"{store_path(stored).as_uri()}?mode=ro", uri=True)) as db:
        assert db.execute("SELECT 1 FROM store_pages WHERE path = ?", (BETA,)).fetchone() is None
        assert db.execute(
            "SELECT pages.rowid, store_pages.sha256 FROM pages JOIN store_pages USING(path) WHERE path = ?",
            (draft.moved[BETA],),
        ).fetchone() == (before_rowid, before_sha)
        # The whole-vault pass that the commit owes writes the graph again, so no edge keeps an old path until then.
        assert db.execute("SELECT count(*) FROM graph_edges").fetchone() == (0,)
        assert rederive.pending(db, stored) != rederive.IDLE
        # A page without an id of its own is opened by a hash of its path, so the hash moves with it.
        assert db.execute("SELECT path_head FROM identities WHERE path = ?", (draft.moved[BETA],)).fetchone() == (
            page_ids.id_head(None, draft.moved[BETA]),
        )


@pytest.mark.timeout(140)
def test_a_store_move_repeats_each_phase_and_keeps_what_it_did_not_place(stored, writer, tmp_path):  # noqa: F811
    settle_generated_collection(stored, writer)
    original_link = BETA.removesuffix(".md")
    work = f"{KB}/Records/Work/_collection.md"
    _manifest, declared = writer.manifest_text(work)
    authored_declaration = declared + f"\nSee [[{original_link}|the tide table]].\n"
    guards = writer.validate_revision(work, manifest_text=authored_declaration)["lifecycle_guards"]
    writer.revise_collection(work, manifest_text=authored_declaration, why="Link the reference table", **guards)
    writer.reconcile_views()
    writer.reconcile_views()
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test manifest projection", refresh=(work,)))
    assert not derivation.drain(stored, writer).failed
    event = stored / KB / "_Governance/events/fixture.json"
    event.parent.mkdir(parents=True, exist_ok=True)
    event.write_bytes(b"{}\n")
    (stored / KB / "_access.yaml").write_bytes(b"readonly: []\nexcluded: []\n")
    restrict_external(stored, f'paths: ["{KB}/Sources/Articles/**"]')
    file_manifest = stored / KB / "Records/Maintenance/_collection.md"
    file_manifest.parent.mkdir(parents=True, exist_ok=True)
    fixture = Path(__file__).parent / "fixtures/records/vehicle-maintenance/_collection.md"
    file_source = "Records/Maintenance/Entries"
    file_body = fixture.read_bytes().replace(b"source: Events", f"source: {KB}/{file_source} # keep comment".encode())
    file_manifest.write_bytes(file_body)
    source = f"{KB}/Sources/Articles/2026-05-02-reference.md"
    part = extraction_parts.part_path(Path(source), 2)
    (stored / part).parent.mkdir(parents=True, exist_ok=True)
    (stored / part).write_text(
        f"---\npart_of: ../{Path(source).name}\n---\n\nKeep these extraction bytes.\n", encoding="utf-8",
    )
    identity = "00000000-0000-4000-8000-000000000910"
    body = (
        f"---\nexomem_id: {identity}\ntype: source\ntitle: Reference\nextraction_parts: 2\n"
        f"ingested_into: ['[[{original_link}]]']\n"
        f"next_part: {part.relative_to(Path(source).parent).as_posix()}\n---\n# Reference\n\nSee [[{original_link}]].\n"
    ).encode()
    with read.snapshot(stored) as snapshot:
        beta_body = snapshot.page(BETA).body
    beta_with_id = b"---\nexomem_id: 00000000-0000-4000-8000-000000000911\n" + beta_body[4:]
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test source", puts=(write.PagePut(source, body), write.PagePut(BETA, beta_with_id)),
        refresh=(file_manifest.relative_to(stored).as_posix(), part.as_posix()),
    ))
    assert not projector.drain(stored, writer)
    assert not derivation.drain(stored, writer).failed
    derive_what_is_owed(stored, writer)
    draft = plan(stored)
    assert any(edit.page == work and edit.old == f"{original_link}|the tide table" for edit in draft.collection_links.edits)
    (scope,) = draft.disclosure.scopes
    assert scope.before == scope.after > 0
    marker_before = authority.read_marker(stored)
    original_authority = authority.parse_marker(stored, marker_before)
    backup = tmp_path / "backup.sqlite3"
    with read.snapshot(stored) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)
        basis = snapshot.revision
    assert draft.preview_digest is not None
    with pytest.raises(OpError, match="no longer matches") as stale:
        store_change.land(writer, draft, backup, reason="test relayout", preview_digest="stale preview")
    assert stale.value.code == "POINTER_PREVIEW_REQUIRED"
    assert journal.load(stored) is None
    assert read.current_revision(stored) == basis

    pending = store_change.land(writer, draft, backup, reason="test relayout", preview_digest=draft.preview_digest)

    assert journal.load(stored) == pending and pending.basis == basis
    with pytest.raises(layout.LayoutError, match="relayout still needs to finish"):
        layout.of(stored)
    with layout.relayout_recovery(stored), read.snapshot(stored) as snapshot:
        assert pending.is_committed(snapshot)
        assert snapshot.revision == pending.basis + 1
        saved = snapshot.connection.execute(
            "SELECT value FROM store_meta WHERE key = ?", (relayout_record.audit_key(pending.operation),),
        ).fetchone()
        audit = json.loads(saved[0])
        assert any(edit["page"] == source and edit["old"] == original_link for edit in audit["links"])
        proofs = {proof["page"]: proof for proof in audit["governed_pointer_writes"]}
        assert {draft.moved[source], draft.moved[part.as_posix()]} <= proofs.keys()
        assert all(proof["before_hash"] != proof["after_hash"] for proof in proofs.values())
        assert b'"[[Beta]]"' in snapshot.page(draft.moved[source]).body
        target_authority = audit["collection_authority"]["target"]
        assert target_authority["store_id"] == original_authority["store_id"]
        assert target_authority["authority_epoch"] == original_authority["authority_epoch"] + 1
        assert target_authority["collection_store_fence"] == original_authority["collection_store_fence"]
        canonical = original_authority["collections"][0]
        version = audit["collection_authority"]["manifests"][canonical["collection_id"]]["previous_version"]
        assert relayout_record.collection_manifest_origin(snapshot.connection, canonical["collection_id"], version) == (
            canonical["manifest_path"], layout.managed_of(stored),
        )
        assert snapshot.connection.execute(
            "SELECT manifest_path, manifest_version FROM collections WHERE collection_id = ?",
            (canonical["collection_id"],),
        ).fetchone() == (target_authority["collections"][0]["manifest_path"], version + 1)
        assert authority.read_marker(stored, layout=layout.Layout.ROOT) is None
        record = snapshot.page(f"_Schema/{relayout_record.RECORD_NAME}")
        assert any(row.old_path == source and row.exomem_id == identity
                   for row in relayout_record.operation_rows(record.body, pending.operation))

    store_change.finish_projection(writer, pending)
    store_change.finish_projection(writer, pending)
    assert (stored / draft.moved[BETA]).is_file()
    assert not (stored / BETA).exists()
    manifest = stored / KB / "Records/Work/_collection.md"
    original_manifest = manifest.read_bytes()
    source_marker = authority.marker_path(stored, layout=layout.Layout.NESTED)
    source_marker.write_bytes(marker_before + b"\n")
    with pytest.raises(OpError, match="Restore .*mode.json from the vault tree") as source_changed:
        store_change.finish_disk_entries(writer, pending)
    assert source_changed.value.code == "RELAYOUT_COLLECTION_MARKER_CHANGED"
    assert manifest.read_bytes() == original_manifest
    source_marker.write_bytes(marker_before)
    old_replica = replica.replica_path(stored, layout=layout.Layout.NESTED)
    original_replica = old_replica.read_bytes()
    new_replica = replica.replica_path(stored, layout=layout.Layout.ROOT)
    new_replica.parent.mkdir(exist_ok=True)
    new_replica.write_bytes(b"occupied")
    with pytest.raises(OpError, match="Move the existing") as collision:
        store_change.finish_disk_entries(writer, pending)
    assert collision.value.code == "RELAYOUT_DISK_COLLISION"
    assert new_replica.read_bytes() == b"occupied"
    new_replica.unlink()
    # A program that saves by rename leaves the same content under another inode, and so does a restore from a copy.
    # The projection has already moved the part folder with its page.
    part_folder = Path(draft.moved[part.as_posix()]).parent
    for number, entry in enumerate((f"{KB}/_Governance", f"{KB}/_access.yaml", part_folder)):
        copy = tmp_path / f"copy {number}"
        (shutil.copytree if (stored / entry).is_dir() else shutil.copy2)(stored / entry, copy)
        (stored / entry).rename(tmp_path / f"replaced {number}")
        copy.rename(stored / entry)
    store_change.finish_disk_entries(writer, pending)
    store_change.finish_disk_entries(writer, pending)
    assert new_replica.read_bytes() == old_replica.read_bytes() == original_replica
    assert not old_replica.samefile(new_replica)
    assert authority.read_marker(stored, layout=layout.Layout.NESTED) == marker_before
    assert json.loads(authority.read_marker(stored, layout=layout.Layout.ROOT)) == target_authority
    assert (stored / "Records/Work/_collection.md").read_bytes() == original_manifest
    assert not manifest.exists()
    assert not file_manifest.exists()
    assert not (stored / part.parent).exists()
    moved_part = stored / draft.moved[part.as_posix()]
    part_fields, part_body, _ = vault_module.parse_frontmatter(moved_part.read_text(encoding="utf-8"))
    assert part_fields["part_of"] == f"../{Path(draft.moved[source]).name}"
    assert part_body.strip() == "Keep these extraction bytes."
    moved_manifest = stored / "Records/Maintenance/_collection.md"
    expected_file_body = file_body.replace(f"{KB}/{file_source}".encode(), f'"{file_source}"'.encode())
    assert moved_manifest.read_bytes() == expected_file_body
    moved_manifest.write_bytes(expected_file_body + b"\nOut-of-band change.\n")
    with pytest.raises(OpError, match="Restore the planned bytes") as changed:
        store_change.finish_disk_entries(writer, pending)
    assert changed.value.code == "RELAYOUT_DISK_PAGE_CHANGED"
    assert moved_manifest.read_bytes().endswith(b"Out-of-band change.\n")
    moved_manifest.write_bytes(expected_file_body)
    assert (stored / "_Governance/events/fixture.json").read_bytes() == b"{}\n"
    assert (stored / "_access.yaml").read_bytes() == b"readonly: []\nexcluded: []\n"
    assert not event.exists()
    store_change.finish_derivation(writer, pending)
    assert b"[[Beta|the tide table]]" in (stored / draft.moved[work]).read_bytes()
    store_change.finish_derivation(writer, pending)
    active_manifest = stored / target_authority["collections"][0]["manifest_path"]
    published_fields, _, _ = vault_module.parse_frontmatter(active_manifest.read_text(encoding="utf-8"))
    assert published_fields["exomem_view"]["v"] == version + 1
    with closing(sqlite3.connect(f"{store_path(stored).as_uri()}?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT source_path, dst_key FROM graph_edges WHERE source_path = ?", (draft.moved[source],),
        ).fetchall()
        assert rows == [(draft.moved[source], f"file:{draft.moved[BETA]}")]
    with pytest.raises(layout.LayoutError, match="relayout still needs to finish"):
        layout.of(stored)
    verified = verify.verify_bytes(stored, backup, pending)
    assert verified["binaries_checked"] == 1
    assert verified["file_manifests_checked"] == 1
    assert verified["collection_revisions_checked"] == len(original_authority["collections"]) > 0
    assert verified["part_pages_checked"] == 1
    assert verified["graph_edges_checked"] > 0
    assert verified["kept_rows_checked"] > 0
    comparison = verify.compare_derivation(stored, pending, tmp_path)
    if comparison.differences:
        pytest.fail("\n".join(item.describe() for item in comparison.differences))
    foreign_part = moved_part.parent / "unplanned.bin"
    foreign_part.write_bytes(b"outside extraction")
    with pytest.raises(OpError, match="unplanned extraction entry") as unplanned:
        verify.verify_bytes(stored, backup, pending)
    assert unplanned.value.code == "RELAYOUT_PART_PATH"
    assert foreign_part.read_bytes() == b"outside extraction"
    foreign_part.unlink()
    original = draft.moved[f"{KB}/Notes/diagram.bin"]
    (stored / original).write_bytes(b"outside edit")
    with pytest.raises(OpError, match="differs from the bytes that the relayout planned") as refused:
        verify.verify_bytes(stored, backup, pending)
    assert refused.value.code == "RELAYOUT_BYTES_CHANGED"


@pytest.mark.timeout(140)
def test_a_new_offline_grant_recovers_the_committed_layout(stored, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", SHORT_LEASE_TTL)
    backup = tmp_path / "before-repack.sqlite3"
    first_token = None
    original = BETA.removesuffix(".md")
    pointer = f"evidence_file: '{KB}/Notes/diagram.bin' # preserve the scalar spelling\n"
    # A quoted link whose text holds an escape: the move reads it, and the revert must restore its exact bytes.
    folder, name = original.rsplit("/", 1)
    escaped = f"{folder}/\\x{ord(name[0]):02x}{name[1:]}|the chart"
    related = f'related: "[[{escaped}]]"\n'
    original_body = (
        f"---\n{pointer}{related}---\n# Alpha\n\n"
        "The earlier readings and the later readings agree with the table. "
        f"The table shows [[{original}|the first tide]].\n\n"
        "The forecast is distinct from the daily observations collected from the eastern shore. "
        f"Read [[{original}|the next tide]] before the trip.\n"
    ).encode()

    def leave_pending(_session, token, owner):
        nonlocal first_token
        settle_generated_collection(stored, owner)
        write.commit(owner, write.StoreChange(
            write.Origin.GOVERNED, "Create two illustrative links", puts=(write.PagePut(ALPHA, original_body),),
        ))
        assert not projector.drain(stored, owner)
        assert not derivation.drain(stored, owner).failed
        derive_what_is_owed(stored, owner)
        draft = plan(stored)
        with read.snapshot(stored) as snapshot, closing(sqlite3.connect(backup)) as saved:
            snapshot.connection.backup(saved)
        pending = store_change.land(owner, draft, backup, reason="Move the generated vault")
        store_change.finish_projection(owner, pending)
        first_token = token
        return {"status": "pending"}

    result = admission.store_mode_route(stored, "relayout", leave_pending)
    assert result == {"status": "pending", "lease": "expires", "lease_reason": "RELAYOUT_HANDOFF_PENDING"}
    pending = journal.load(stored)
    assert pending is not None
    assert authority.read_marker(stored, layout=layout.Layout.ROOT) is None
    client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    _until(lambda: (client.status().expires_at or 0) < time.time(), seconds=30)

    def recover(session, token, owner):
        assert token != first_token
        store_change.finish_projection(owner, pending)
        store_change.finish_disk_entries(owner, pending)
        store_change.finish_derivation(owner, pending)
        verified = verify.verify_bytes(stored, backup, pending)
        assert verified["collection_revisions_checked"] > 0
        published = admission.publish_current_epoch(session, owner, token)
        assert published.status == "published", published.reason
        store_change.finish_disk_entries(owner, pending)
        journal.clear(stored, pending, owner.handle.require_write_authority)
        return {"status": "relayout_complete"}

    assert admission.relayout_recovery_route(stored, pending, recover) == {"status": "relayout_complete"}
    assert journal.load(stored) is None
    assert layout.of(stored) is layout.Layout.ROOT
    legacy_replica = replica.replica_path(stored, layout=layout.Layout.NESTED)
    legacy_rel = legacy_replica.relative_to(stored).as_posix()
    assert legacy_replica.is_file()
    with pytest.raises(reserved_paths.ReservedPathLeafError, match="RESERVED_PATH"):
        reserved_paths.read_generic_bytes(stored, legacy_rel)
    cold_inventory = reserved_paths.IdentityCatalogue.from_vault(stored)
    assert any(
        (reserved_paths.REPLICA_DESCRIPTOR_ID, legacy_rel) in names
        for names in cold_inventory.published_paths.values()
    )
    reverse = plan(stored, layout.Layout.NESTED)
    assert reverse.reverts == pending.operation
    assert reverse.links.failures == []
    alpha = ALPHA.removeprefix(f"{KB}/Notes/")  # a page directly in Notes/ moves to the root
    assert reverse.moved[alpha] == ALPHA
    assert {edit.new for edit in reverse.links.edits if edit.page == alpha} == {
        f"{original}|the first tide", f"{original}|the next tide", escaped,
    }
    assert all(not collision.outside_entry.startswith(f"{KB}/_Collections/") for collision in reverse.collisions)

    with read.snapshot(stored) as snapshot:
        after_relayout = snapshot.page(alpha).body
    assert b"[[Beta|the next tide]]" in after_relayout
    assert b'related: "[[Beta|the chart]]"' in after_relayout
    edited = after_relayout.replace(b"# Alpha\n", b"# Alpha\n\n<!-- Added after the move. -->\n").replace(
        b"[[Beta|the next tide]]", b"[[Beta|my own words]]",
    ).replace(
        b"The table shows [[Beta|the first tide]]", b"The revised table shows [[Beta|the first tide]]",
    )
    old_link = b"[[Beta|the first tide]]"
    before_link, _, after_link = after_relayout.partition(old_link)
    copied_excerpt = before_link[-80:].replace(b"The table shows", b"The excerpt shows") + old_link + after_link[:80]
    copy = edited.replace(old_link, b"[[Beta|the morning tide]]", 1) + b"\n\nCopied passage: " + copied_excerpt + b"\n"

    def edit_after_move(_session, _token, owner, body):
        write.commit(owner, write.StoreChange(
            write.Origin.GOVERNED, "Edit one link and add a page after moving", puts=(
                write.PagePut(alpha, body),
                write.PagePut(
                    "Research/An Observation.md", b"---\ntype: research-note\nproject: example\n---\n\nSee [[Beta]].\n",
                ),
            ),
        ))
        assert not projector.drain(stored, owner)
        assert not derivation.drain(stored, owner).failed
        derive_what_is_owed(stored, owner)
        return {"status": "edited"}

    assert admission.store_mode_route(stored, "relayout", lambda *args: edit_after_move(*args, copy))["status"] == "edited"
    blocked = plan(stored, layout.Layout.NESTED)
    assert alpha in blocked.links.unrestored
    with pytest.raises(OpError, match="Resolve the audited spans"):
        preflight.require_plan(blocked)

    outside_context = after_relayout.replace(b"The earlier readings", b"The previous readings", 1)
    assert admission.store_mode_route(stored, "relayout", lambda *args: edit_after_move(*args, outside_context))["status"] == "edited"
    exact_pair = plan(stored, layout.Layout.NESTED)
    assert not exact_pair.links.unrestored
    assert {edit.new for edit in exact_pair.links.edits if edit.page == alpha} == {
        f"{original}|the first tide", f"{original}|the next tide", escaped,
    }

    assert admission.store_mode_route(stored, "relayout", lambda *args: edit_after_move(*args, edited))["status"] == "edited"
    reverse = plan(stored, layout.Layout.NESTED)
    assert not reverse.links.unrestored
    assert reverse.links.failures == []
    assert {edit.new for edit in reverse.links.edits if edit.page == alpha} == {f"{original}|the first tide", escaped}
    assert reverse.moved["Research/An Observation.md"] == f"{KB}/Notes/Research/Example/An Observation.md"

    def run_revert(session, token, owner):
        before_revert = tmp_path / "before-revert.sqlite3"
        with read.snapshot(stored) as snapshot, closing(sqlite3.connect(before_revert)) as saved:
            snapshot.connection.backup(saved)
        legacy_marker = authority.marker_path(stored, layout=layout.Layout.NESTED)
        retained = legacy_marker.read_bytes()
        legacy_marker.write_bytes(retained + b"\n")
        with pytest.raises(OpError, match="Move the existing") as occupied:
            store_change.land(owner, reverse, before_revert, reason="Revert the generated vault")
        assert occupied.value.code == "RELAYOUT_DISK_COLLISION"
        assert journal.load(stored) is None
        legacy_marker.write_bytes(retained)
        reverting = store_change.land(owner, reverse, before_revert, reason="Revert the generated vault")
        store_change.finish_projection(owner, reverting)
        store_change.finish_disk_entries(owner, reverting)
        store_change.finish_derivation(owner, reverting)
        verify.verify_bytes(stored, before_revert, reverting)
        published = admission.publish_current_epoch(session, owner, token)
        assert published.status == "published", published.reason
        journal.clear(stored, reverting, owner.handle.require_write_authority)
        return {"status": "reverted"}

    assert admission.store_mode_route(stored, "relayout", run_revert)["status"] == "reverted"
    assert layout.of(stored) is layout.Layout.NESTED
    assert f"[[{original}|the first tide]]".encode() in (stored / ALPHA).read_bytes()
    assert b"[[Beta|my own words]]" in (stored / ALPHA).read_bytes()
    assert b"The revised table shows" in (stored / ALPHA).read_bytes()
    assert pointer.encode() in (stored / ALPHA).read_bytes()
    assert related.encode() in (stored / ALPHA).read_bytes()
    record = (stored / layout.schema_folder(layout.Layout.NESTED) / relayout_record.RECORD_NAME).read_text()
    assert relayout_record.parse(record).by_new_path[ALPHA] == (alpha,)


@pytest.mark.timeout(180)
def test_relayout_cli_checks_the_backup_and_verifies_a_completed_move(stored, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    flags = ["store-mode", "relayout", "--vault", str(stored)]
    reason = 'Move after the review says "ready" (run 2).'
    backup = tmp_path / "layout backup.sqlite3"

    def prepare(_session, _token, owner):
        settle_generated_collection(stored, owner)
        return {"status": "ready"}

    assert admission.store_mode_route(stored, "relayout", prepare)["status"] == "ready"
    with read.snapshot(stored) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)
        before = snapshot.revision
    capsys.readouterr()
    assert cli.main([*flags, "--plan"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["moved_files"] > 0
    with pytest.raises(SystemExit) as both:
        cli.main([*flags, "--apply", "--revert", "--why", reason])
    assert both.value.code == 2
    assert "not allowed" in capsys.readouterr().err
    assert cli.main([*flags, "--apply", "--why", "  "]) == 2
    assert "non-blank" in capsys.readouterr().err

    assert cli.main([*flags, "--apply", "--why", reason]) == 1
    assert "RELAYOUT_BACKUP_REQUIRED" in capsys.readouterr().err

    apply = [*flags, "--apply", "--backup", str(backup), "--why", reason]
    client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    held = client.acquire(collection_store_capability=writer_lease.COLLECTION_STORE_CAPABILITY)
    assert held.granted
    try:
        assert cli.main(apply) == 1
        error = capsys.readouterr().err
        assert "COLLECTION_STORE_SERVICE_ACTIVE" in error and "stop it first" in error
    finally:
        client.release(held.fencing_token, collection_store_head=held.collection_store_head)

    # The nested hub no longer keeps a Notes folder in the root vault, so the blocking name is a page's own new name.
    blocking_name = stored / "Alpha.md"
    blocking_name.mkdir()
    assert cli.main(apply) == 1
    error = capsys.readouterr().err
    assert "RELAYOUT_PATH_COLLISION: Move the existing Alpha.md" in error
    blocking_name.rmdir()

    with monkeypatch.context() as volume:
        volume.setattr(preflight, "shutil", SimpleNamespace(disk_usage=lambda _path: SimpleNamespace(free=0)))
        assert cli.main(apply) == 1
    assert "RELAYOUT_DISK_SPACE: Free disk space on the store volume" in capsys.readouterr().err
    assert read.current_revision(stored) == before
    assert journal.load(stored) is None

    assert cli.main(apply) == 0
    moved = json.loads(capsys.readouterr().out)
    assert (moved["status"], moved["layout"]) == ("relayout_complete", "root")
    # Only the replica and marker kept for older builds hold the old wrapper: the move leaves no empty folder.
    assert sorted(path.relative_to(stored).as_posix() for path in (stored / KB).rglob("*")) == sorted([
        f"{KB}/_Collections", f"{KB}/_Collections/mode.json",
        replica.replica_path(stored, layout=layout.Layout.NESTED).relative_to(stored).as_posix(),
    ])
    assert relayout_record.load(stored).by_new_path["Alpha.md"] == (ALPHA,)
    relative_record = relayout_record.record_rel(stored)
    with pytest.raises(reserved_paths.ReservedPathLeafError, match="RESERVED_PATH"):
        reserved_paths.read_generic_bytes(stored, relative_record)
    assert cli.main([*flags, "--apply", "--backup", str(backup), "--why", reason]) == 1
    assert "RELAYOUT_NOTHING_TO_DO" in capsys.readouterr().err
    assert cli.main([*flags, "--verify", "--backup", str(backup)]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["status"] == "verified"
    assert verified["operation"] == moved["operation"]
    assert verified["derived_tables_checked"] > 0
    projected_schema = stored / layout.schema_folder(layout.Layout.ROOT) / layout.RECORD_NAME
    original_schema = projected_schema.read_bytes()
    projected_schema.write_bytes(original_schema + b"\n# Changed outside the store.\n")
    assert cli.main([*flags, "--verify", "--backup", str(backup)]) == 1
    error = capsys.readouterr().err
    assert "RELAYOUT_BYTES_CHANGED" in error and layout.RECORD_NAME in error
    projected_schema.write_bytes(original_schema)

    def advance_revision(_session, _token, owner):
        write.commit(owner, write.StoreChange(
            write.Origin.GOVERNED, "Save an observation during verification",
            puts=(write.PagePut("Notes/Observation.md", b"# Observation\n\nAn ordinary new note.\n"),),
        ))
        assert not projector.drain(stored, owner)
        assert not derivation.drain(stored, owner).failed
        return {"status": "written"}

    original_verify = verify.verify_bytes

    def verify_then_write(*args):
        result = original_verify(*args)
        assert admission.store_mode_route(stored, "relayout", advance_revision)["status"] == "written"
        return result

    with monkeypatch.context() as concurrent_writer:
        concurrent_writer.setattr(verify, "verify_bytes", verify_then_write)
        assert cli.main([*flags, "--verify", "--backup", str(backup)]) == 1
    assert "RELAYOUT_STORE_CHANGED" in capsys.readouterr().err

    retained = replica.replica_path(stored, layout=layout.Layout.NESTED)
    active = replica.replica_path(stored, layout=layout.Layout.ROOT)
    before_removal = retained.read_bytes()
    removal = ["doctor", "--vault", str(stored), "--remove-retained-replica", "--json"]
    retained.write_bytes(b"An unrelated fixture at the old replica path")
    assert cli.main(removal) == 1
    assert "RELAYOUT_REPLICA_CHANGED" in capsys.readouterr().err
    assert retained.read_bytes() == b"An unrelated fixture at the old replica path"
    retained.write_bytes(before_removal)
    assert cli.main(removal) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "removed"
    assert not retained.exists()
    assert not (stored / KB).exists()
    assert active.is_file()

    exported = tmp_path / "rollback export"
    assert cli.main([
        "store-mode", "rollback", "--vault", str(stored), "--apply", "--export-to", str(exported), "--why", "Keep the root layout",
    ]) == 0
    assert not mode.store_mode_active(stored)
    assert layout.resolve(stored) is layout.Layout.ROOT
    assert relayout_record.load(stored).by_new_path["Alpha.md"] == (ALPHA,)


@pytest.mark.parametrize(
    ("attempts", "failed_code", "named_page", "says"),
    [
        (0, None, ALPHA, "Start the service until it finishes deriving"),
        (derivation.ATTEMPTS, derivation.NO_ROOM, BETA, "(code no_room), so waiting will not finish it. Free disk space"),
        (derivation.ATTEMPTS, derivation.FAILED, BETA, "(code derivation_failed), so waiting will not finish it. Start the service, repair"),
    ],
    ids=["pending", "failed_for_room", "failed_derivation"],
)
def test_the_derivation_refusal_tells_a_row_that_waits_from_one_that_failed(
    stored, writer, tmp_path, attempts, failed_code, named_page, says,  # noqa: F811
):
    """A row that reached the attempt cap never finishes by waiting, so the old advice to start the service looped an owner forever."""
    settle_generated_collection(stored, writer)
    assert not projector.drain(stored, writer)
    assert not derivation.drain(stored, writer).failed
    with writer.handle.transaction() as tx:
        # A pending row that sorts first, so the failed row is chosen by its state and not by its place in the queue.
        derivation.enqueue(tx, [ALPHA, BETA], [], 1, "2000-01-01T00:00:00Z")
        if attempts:
            tx.execute(
                "UPDATE store_derivation_queue SET attempts = ?, failed_code = ? WHERE path = ?",
                (attempts, failed_code, BETA),
            )

    with read.snapshot(stored) as view, pytest.raises(OpError) as refused:
        preflight.require_store(stored, view.connection, tmp_path / "backup.sqlite3")

    assert refused.value.code == "RELAYOUT_DERIVATION_PENDING"
    assert named_page in refused.value.message and says in refused.value.message


@pytest.mark.timeout(140)
def test_relayout_preserves_the_restricted_readers_search_page_and_graph(stored, tmp_path, monkeypatch, capsys):  # noqa: F811
    """Stored path aliases and release membership must agree after the move."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    restrict_external(stored, f'paths: ["{KB}/Sources/Articles/**"]')
    alpha_id = "00000000-0000-4000-8000-000000000911"
    beta_id = "00000000-0000-4000-8000-000000000912"
    hidden_id = "00000000-0000-4000-8000-000000000913"
    hidden = f"{KB}/Sources/Articles/2026-05-02-Watch.md"
    missing = f"{KB}/Sources/Articles/2026-05-02-Absent.md"
    searched = "amberglass"
    backup = tmp_path / "layout.sqlite3"

    def prepare(_session, _token, owner):
        settle_generated_collection(stored, owner)
        with read.snapshot(stored) as snapshot:
            contents = {
                path: f"---\nexomem_id: {identity}\n".encode() + snapshot.page(path).body[4:]
                for path, identity in ((ALPHA, alpha_id), (BETA, beta_id))
            }
        contents[ALPHA] += f"\n{searched} [[{hidden.removesuffix('.md')}]]\n".encode()
        contents[BETA] += f"\n{searched}\n".encode()
        contents[hidden] = (
            f"---\nexomem_id: {hidden_id}\ntitle: Watch\ntype: source\ntags: [secret]\n---\n# Watch\n\n{searched}\n"
        ).encode()
        write.commit(owner, write.StoreChange(
            write.Origin.GOVERNED, "test release membership",
            puts=tuple(write.PagePut(path, content) for path, content in contents.items()),
        ))
        assert not projector.drain(stored, owner)
        derived = derivation.drain(stored, owner)
        assert not derived.stopped and not derived.failed
        return {"status": "ready"}

    assert admission.store_mode_route(stored, "relayout", prepare)["status"] == "ready"
    with read.snapshot(stored) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)
    capsys.readouterr()
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    alpha_ref = memory_refs.memory_ref(alpha_id)

    def read_identity(path):
        page = writer_lease.invoke_command(read_memory, stored, path=path)
        return memory_refs.parse_memory_ref(page["ref"])

    def released_identities():
        with request_scope(EXTERNAL):
            found = commands.op_find(
                stored, query=searched, mode="keyword", graph=False, rerank=False, include_timings=True,
            )
            graph = commands.op_graph_context(stored, path=alpha_ref, node_types=["file"])
            assert graph["available"]
            return (
                {read_identity(hit["path"]) for hit in found["hits"]},
                read_identity(alpha_ref),
                {read_identity(node["path"]) for node in graph["nodes"]},
            )

    before = released_identities()
    assert before == ({alpha_id, beta_id}, alpha_id, {alpha_id, beta_id})
    status = cli.main([
        "store-mode", "relayout", "--vault", str(stored), "--apply", "--backup", str(backup),
        "--why", "Move the generated vault",
    ])
    moved = capsys.readouterr()
    assert status == 0, moved.err
    assert json.loads(moved.out)["status"] == "relayout_complete"
    assert released_identities() == before
    assert read_identity(hidden) == hidden_id
    alpha = writer_lease.invoke_command(read_memory, stored, path=ALPHA)["path"]
    assert vault_module.normalize_wikilink(ALPHA, stored, strict=True) == (alpha.removesuffix(".md"), None)
    edit_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "edit_memory")
    with pytest.raises(ValueError, match="^NOT_FOUND:"):
        writer_lease.invoke_command(
            edit_memory, stored, path=ALPHA, why="Tag the new reading", validate_only=True,
            operation={"kind": "replace_tags", "tags": ["checked"]},
        )
    with request_scope(EXTERNAL):
        assert read_identity(ALPHA) == alpha_id
        errors = []
        for path in (hidden, missing):
            with pytest.raises(ValueError, match="^NOT_FOUND:") as refused:
                read_identity(path)
            errors.append(str(refused.value).replace(path, "<requested path>"))
        assert errors[0] == errors[1]


def _apply_until_killed(arguments, phase):
    capability.RELEASED = RELEASED
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    holder, name = {
        "marker": (journal, "write_new"),
        "commit": (store_change, "land"),
        "projection": (store_change, "finish_projection"),
        "disk": (store_change, "finish_disk_entries"),
        "derivation": (store_change, "finish_derivation"),
        "publication": (admission, "publish_current_epoch"),
    }[phase]
    run = getattr(holder, name)

    def stop_after(*args, **kwargs):
        result = run(*args, **kwargs)
        if phase != "publication" or result.status == "published":
            kill_self()
        return result

    setattr(holder, name, stop_after)
    with library_scope():
        raise SystemExit(cli.main(arguments))


@pytest.mark.timeout(230)
def test_each_killed_relayout_phase_keeps_readers_out_until_the_next_owner_finishes(stored, tmp_path, monkeypatch, capsys):  # noqa: F811
    """Six abrupt exits over one move prove recovery under fresh leases at each persisted boundary. The exit before the
    commit moved nothing, so the next owner starts a new operation there and continues the same one after it."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", SHORT_LEASE_TTL)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    backup = tmp_path / "before-layout.sqlite3"

    def prepare(_session, _token, owner):
        settle_generated_collection(stored, owner)
        return {"status": "ready"}

    assert admission.store_mode_route(stored, "relayout", prepare)["status"] == "ready"
    with read.snapshot(stored) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)
        before = snapshot.revision
    capsys.readouterr()
    flags = ["store-mode", "relayout", "--vault", str(stored), "--backup", str(backup)]
    apply = [*flags, "--apply", "--why", "Move the generated vault"]
    client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    operation = None
    for phase in ("marker", "commit", "projection", "disk", "derivation", "publication"):
        child = multiprocessing.get_context("spawn").Process(target=_apply_until_killed, args=(apply, phase))
        child.start()
        try:
            child.join(45)
            assert child.exitcode == KILLED, phase
        finally:
            if child.is_alive():
                child.kill()
                child.join()
        pending = journal.load(stored)
        assert pending is not None and pending.basis == before
        if phase != "marker":
            operation = operation or pending.operation
            assert pending.operation == operation
        with pytest.raises(layout.LayoutError, match="relayout still needs to finish") as refused:
            layout.bind(stored)
        assert refused.value.code == "RELAYOUT_PENDING"
        assert cli.main(["read_memory", ALPHA]) == 1
        failure = capsys.readouterr().err
        assert all(text in failure for text in ("RELAYOUT_PENDING", "--apply", "--revert")), failure
        _until(lambda: (client.status().expires_at or 0) < time.time(), seconds=30)

    status = cli.main(apply)
    finished = capsys.readouterr()
    assert status == 0, finished.err
    assert json.loads(finished.out)["operation"] == operation
    assert journal.load(stored) is None
    assert cli.main([*flags, "--verify"]) == 0, capsys.readouterr().err


@pytest.mark.timeout(240)
def test_the_relayout_removes_the_notes_hub_and_the_revert_brings_it_and_its_links_back(stored, tmp_path, monkeypatch, capsys):  # noqa: F811
    """The hub holds text its owner wrote, so its bytes and the spans of every link to it survive a move and a revert."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    flags = ["store-mode", "relayout", "--vault", str(stored)]
    backup, reverse_backup = tmp_path / "forward backup.sqlite3", tmp_path / "reverse backup.sqlite3"
    hub = f"{KB}/Notes/index.md"
    hub_body = b"# Notes\n\nSurvey order, as I keep it: Alpha first, then Beta.\n\n- [[Alpha]]\n- [[Beta]]\n"
    aliased = b"# Harbour log\n\nThe order is on [[Notes/index#Survey|the notes hub]], read it first.\n"
    plain = b"# Harbour chart\n\nStart from [[Notes/index]] and then the chart.\n\n![[Notes/index]]\n"
    pages = {
        f"{KB}/Notes/Harbour log.md": aliased,
        f"{KB}/Notes/Harbour chart.md": plain,
        f"{KB}/Notes/Navigation log.md": b"# Not a navigation page\n",
    }

    def prepare(_session, _token, owner):
        settle_generated_collection(stored, owner)
        write.commit(owner, write.StoreChange(
            write.Origin.GOVERNED, "Add the hub and two pages that link it",
            puts=(write.PagePut(hub, hub_body), *(write.PagePut(path, body) for path, body in pages.items())),
        ))
        assert not projector.drain(stored, owner)
        assert not derivation.drain(stored, owner).failed
        return {"status": "ready"}

    assert admission.store_mode_route(stored, "relayout", prepare)["status"] == "ready"
    with read.snapshot(stored) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)
        top_index = snapshot.page(f"{KB}/index.md").body
    capsys.readouterr()

    report = planned(capsys, stored)
    assert report["retired_pages"]["pages"]["items"] == [hub]
    assert report["kept_in_notes"]["pages"]["items"] == []
    unlinks = sorted(
        (edit["page"], edit["old"], edit["new"]) for edit in report["link_edits"]["items"] if edit["unlinks"]
    )
    assert report["counts"]["links_to_retired_pages"] == len(unlinks)
    assert unlinks == sorted([
        (f"{KB}/Notes/Harbour log.md", "[[Notes/index#Survey|the notes hub]]", "the notes hub"),
        (f"{KB}/Notes/Harbour chart.md", "[[Notes/index]]", "Notes/index"),
        (f"{KB}/Notes/Harbour chart.md", "![[Notes/index]]", "Notes/index"),
        # The scaffold's own top index links the hub with an alias, as `init` does for a root vault.
        (f"{KB}/index.md", f"[[{KB}/Notes/index|Notes]]", "Notes"),
    ])

    assert cli.main([*flags, "--apply", "--backup", str(backup), "--why", "Move the vault to the root layout"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "relayout_complete"
    with read.snapshot(stored) as snapshot:
        assert snapshot.page(hub) is None and snapshot.page("Notes/index.md") is None
        assert snapshot.page("Harbour log.md").body == aliased.replace(b"[[Notes/index#Survey|the notes hub]]", b"the notes hub")
        # An embed loses its `!` with the link.
        assert snapshot.page("Harbour chart.md").body == plain.replace(b"![[Notes/index]]", b"Notes/index").replace(
            b"[[Notes/index]]", b"Notes/index"
        )
        # Only the hub's line changes shape: the sibling listings stay links, as `init` writes a root vault's index.
        assert b"- Notes \xe2\x80\x94 compiled material\n" in snapshot.page("index.md").body
        assert b"- [[Sources/index|Sources]]" in snapshot.page("index.md").body
    assert cli.main([*flags, "--verify", "--backup", str(backup)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"

    assert not (stored / "Notes").exists()
    reverse_plan = planned_back(capsys, stored)
    assert reverse_plan["counts"]["restored_files"] == 1

    # A class scope added after the retirement leaves the restored hub's membership unknown; the refusal names the fix.
    restrict_external(stored, 'sensitivity: ["health"]')
    with pytest.raises(OpError, match="class scopes 01ARZ3NDEKTSV4RRFFQ69G5FAV. With the service stopped"):
        preflight.require_plan(plan(stored, layout.Layout.NESTED))
    for folder in ("scopes", "rules"):
        shutil.rmtree(stored / "_Governance" / folder)

    def occupy_the_hub_path(_session, _token, owner, change):
        write.commit(owner, change)
        assert not projector.drain(stored, owner)
        assert not derivation.drain(stored, owner).failed
        return {"status": "written"}

    # A page that the owner gave the hub's old name in the root layout would take the restored hub's path.
    taken = write.StoreChange(write.Origin.GOVERNED, "Name a page like the hub", puts=(write.PagePut("Notes/index.md", b"# Mine\n"),))
    assert admission.store_mode_route(stored, "relayout", lambda *args: occupy_the_hub_path(*args, taken))["status"] == "written"
    blocked = plan(stored, layout.Layout.NESTED)
    assert [(item.current_path, item.also) for item in blocked.unmappable] == [("Notes/index.md", (hub,))]
    with pytest.raises(OpError, match="Start the service and give Notes/index.md another place"):
        preflight.require_plan(blocked)
    freed = write.StoreChange(write.Origin.GOVERNED, "Free the hub's name", deletes=(write.PageDelete("Notes/index.md"),))
    assert admission.store_mode_route(stored, "relayout", lambda *args: occupy_the_hub_path(*args, freed))["status"] == "written"
    with read.snapshot(stored) as snapshot, closing(sqlite3.connect(reverse_backup)) as saved:
        snapshot.connection.backup(saved)
    assert cli.main([*flags, "--revert", "--backup", str(reverse_backup), "--why", "Use the nested paths again"]) == 0
    assert json.loads(capsys.readouterr().out)["layout"] == "nested"
    with read.snapshot(stored) as snapshot:
        assert snapshot.page(hub).body == hub_body
        assert {path: snapshot.page(path).body for path in pages if path != f"{KB}/Notes/Navigation log.md"} == {
            f"{KB}/Notes/Harbour log.md": aliased, f"{KB}/Notes/Harbour chart.md": plain,
        }
        assert snapshot.page(f"{KB}/index.md").body == top_index
    assert (stored / hub).read_bytes() == hub_body
    assert cli.main([*flags, "--verify", "--backup", str(reverse_backup)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"


def test_a_class_scoped_notes_hub_stays_a_listing_for_restricted_readers(
    stored, tmp_path, monkeypatch, capsys,  # noqa: F811
):
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    restrict_external(stored, 'sensitivity: ["health"]')
    hub = f"{KB}/Notes/index.md"
    kept = "Notes/index.md"
    paragraph = "The owner's handwritten quillwort navigation."
    frontmatter = "The owner's private heading"
    hub_body = (
        f"---\nexomem_id: 00000000-0000-4000-8000-000000000927\n"
        f"editor_heading: {frontmatter}\n---\n\n# Notes\n\n{paragraph}\n\n- [[Notes/Withheld entry]] about the clinic\n"
    ).encode()
    hidden = f"{KB}/Notes/Withheld entry.md"
    backup = tmp_path / "layout.sqlite3"

    def prepare(_session, _token, owner):
        settle_generated_collection(stored, owner)
        write.commit(owner, write.StoreChange(
            write.Origin.GOVERNED, "Add a listing and a restricted note",
            puts=(write.PagePut(hub, hub_body), write.PagePut(hidden, b"---\nsensitivity: [health]\n---\n\nWithheld.\n")),
        ))
        assert not projector.drain(stored, owner)
        assert not derivation.drain(stored, owner).failed
        return {"status": "ready"}

    assert admission.store_mode_route(stored, "relayout", prepare)["status"] == "ready"
    with read.snapshot(stored) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)

    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")

    def check_listing(path, hidden_path):
        with library_scope():
            assert paragraph in writer_lease.invoke_command(read_memory, stored, path=path)["body"]
        with request_scope(EXTERNAL):
            page = writer_lease.invoke_command(read_memory, stored, path=path, include_raw=True)
            with pytest.raises(ValueError, match="^NOT_FOUND:"):
                writer_lease.invoke_command(read_memory, stored, path=hidden_path)
            # Search keeps a listing out by its `index.md` basename, for every reader.
            found = commands.op_find(stored, query="quillwort", limit=15, graph=False, rerank=False)
        assert paragraph not in page["body"]
        assert paragraph not in (page.get("content") or "")
        assert frontmatter not in str(page.get("frontmatter"))
        assert "quillwort" not in json.dumps(found)

    check_listing(hub, hidden)
    capsys.readouterr()
    flags = ["store-mode", "relayout", "--vault", str(stored), "--backup", str(backup)]
    assert cli.main([*flags, "--apply", "--why", "Keep the Notes index with its classification"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "relayout_complete"
    check_listing(kept, "Withheld entry.md")
    assert cli.main([*flags, "--verify"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"


@pytest.mark.timeout(140)
def test_relayout_cli_reverts_a_pending_forward_move(stored, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", SHORT_LEASE_TTL)
    original_backup = tmp_path / "source.sqlite3"
    reverse_backup = tmp_path / "before revert.sqlite3"

    def interrupt(_session, _token, owner):
        settle_generated_collection(stored, owner)
        assert not derivation.drain(stored, owner).failed
        derive_what_is_owed(stored, owner)
        draft = plan(stored)
        with read.snapshot(stored) as snapshot, closing(sqlite3.connect(original_backup)) as saved:
            snapshot.connection.backup(saved)
        store_change.land(owner, draft, original_backup, reason="Move the generated vault")
        return {"status": "interrupted"}

    assert admission.store_mode_route(stored, "relayout", interrupt)["lease_reason"] == "RELAYOUT_HANDOFF_PENDING"
    capsys.readouterr()
    client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    _until(lambda: (client.status().expires_at or 0) < time.time(), seconds=30)
    flags = ["store-mode", "relayout", "--vault", str(stored), "--revert", "--why", "Use the nested paths again"]
    assert cli.main([*flags, "--backup", str(original_backup)]) == 1
    assert "unused filename" in capsys.readouterr().err
    assert journal.load(stored).target is layout.Layout.ROOT

    assert cli.main([*flags, "--backup", str(reverse_backup)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["layout"] == "nested"
    assert result["backup"] == str(reverse_backup)
    assert journal.load(stored) is None
    assert (stored / ALPHA).is_file()
    assert "root_copy" not in result and not (stored / "_Collections").exists()


CLIP = f"{KB}/Evidence/Video/clip.mp4.md"
CLIP_FRAME = f"{KB}/Evidence/Video/clip.mp4.frames/scene-001.jpg.md"


def _relate_observations(root: Path, variant: str) -> None:
    """A store-mode vault with a stored relationship, so its projected pages carry the managed relationships block.

    "classed" puts a sensitivity class under a class scope on one end. "frame" adds a classed video page with a
    relationship of its own, and a frame that inherits from it and has one too.
    """
    alpha = (root / ALPHA).read_text()
    if variant == "classed":
        alpha = alpha.replace("type: note\n", "type: note\nsensitivity: [health]\n")
    (root / ALPHA).write_text(alpha + "\n- [rule] Check the tide. ^tide\n")
    (root / BETA).write_text((root / BETA).read_text() + "\n- [rule] Light the lamp. ^lamp\n")
    identities = [
        relationships.UnitIdentity("tide-id", ALPHA, "tide"), relationships.UnitIdentity("lamp-id", BETA, "lamp"),
    ]
    added = [relationships.Relationship("link-id", "tide-id", "supports", "lamp-id")]
    if variant == "frame":
        (root / CLIP_FRAME).parent.mkdir(parents=True)
        (root / CLIP.removesuffix(".md")).write_bytes(b"not a real video")
        (root / CLIP).write_text(
            "---\ntitle: Clip\ntype: source\nsensitivity: [health]\n---\n\nA clip.\n\n- [rule] Watch it. ^watch\n"
        )
        (root / CLIP_FRAME).write_text(
            f"---\ntitle: Frame\ntype: source\nparent_media: {CLIP.removesuffix('.md')}\n---\n\nA frame.\n\n"
            "- [rule] Seen. ^seen\n"
        )
        identities += [
            relationships.UnitIdentity("watch-id", CLIP, "watch"),
            relationships.UnitIdentity("seen-id", CLIP_FRAME, "seen"),
        ]
        added += [
            relationships.Relationship("watch-link", "watch-id", "supports", "lamp-id"),
            relationships.Relationship("seen-link", "seen-id", "supports", "lamp-id"),
        ]
    if variant != "plain":
        restrict_external(root, 'sensitivity: ["health"]')
    build_indexes(root)
    assert migrate_apply(root) == 0
    _settle_in_store(root, relationships.Change(actor="owner", identities=tuple(identities), added=tuple(added)))


def _settle_in_store(root: Path, change: relationships.Change | None = None, puts: tuple = ()) -> None:
    """Commit `change` with `puts` to the store-mode vault at `root` as its owner, and finish the store thread's
    work."""

    def connect(owner):
        settle_generated_collection(root, owner)
        if change is not None:
            write.commit(owner, write.StoreChange(
                write.Origin.GOVERNED, "Connect the observations.", puts=puts, relationship_change=change,
            ))

    _as_owner(root, connect)


def _as_owner(root: Path, work) -> None:
    """Run `work` with the owner's writer of the store-mode vault at `root`, and finish the store thread's work."""

    def settle(_session, _token, owner):
        work(owner)
        assert not projector.drain(root, owner)
        assert not derivation.drain(root, owner).failed
        derive_what_is_owed(root, owner)
        return {"status": "ready"}

    with library_scope():
        assert admission.store_mode_route(root, "relayout", settle)["status"] == "ready"


def _backed_up(root: Path, backup: Path) -> list[str]:
    """Back the store up to `backup` and return the relayout flags that name it."""
    with read.snapshot(root) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)
    return ["store-mode", "relayout", "--vault", str(root), "--backup", str(backup)]


def _relayout_flags(root: Path, tmp_path: Path, capsys, *, revert: bool = False) -> list[str]:
    """Apply a relayout of `root`, or revert it, approving the plan's repoints of append-only pages, and return
    the CLI flags."""
    flags = _backed_up(root, tmp_path / ("before revert.sqlite3" if revert else "before relationships.sqlite3"))
    capsys.readouterr()
    digest = (planned_back if revert else planned)(capsys, root).get("preview_digest")
    approval = ["--preview-digest", digest] if digest else []
    action = ["--revert" if revert else "--apply", "--why", "Move the generated vault"]
    assert cli.main([*flags, *action, *approval]) == 0, capsys.readouterr().err
    capsys.readouterr()
    return flags


def _supporting(root: Path) -> list[str]:
    with library_scope():
        return sorted(hit.path for hit in find.find(root, query="", relations=["supports"], limit=15))


def _stored_edges(root: Path) -> list[tuple[str, str, str]]:
    with closing(connection.open_reader(store_path(root), governed=False)) as store:
        return sorted(store.execute(
            "SELECT edge_key, source_path, json_extract(metadata, '$.bound_target_path') FROM graph_edges "
            "WHERE edge_key LIKE 'stored:%'"
        ).fetchall())


@pytest.mark.timeout(140)
@pytest.mark.parametrize("variant", ["plain", "classed", "frame"])
def test_a_relayout_keeps_stored_relationships_answering_and_verifies(vault, tmp_path, monkeypatch, capsys, variant):  # noqa: F811
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    _relate_observations(vault, variant)
    # A search answers for a frame through its video, so the frame is not listed itself.
    answered = _supporting(vault)
    assert answered == sorted([ALPHA, BETA, *([CLIP] if variant == "frame" else [])])

    flags = _relayout_flags(vault, tmp_path, capsys)

    assert relationship_files.strip_block((vault / "Alpha.md").read_bytes()) != (vault / "Alpha.md").read_bytes()
    assert _supporting(vault) == sorted(path.removeprefix(f"{KB}/").removeprefix("Notes/") for path in answered)
    edges = _stored_edges(vault)
    links = ["stored:link-id", *(["stored:seen-link", "stored:watch-link"] if variant == "frame" else [])]
    assert [(key, target) for key, _source, target in edges] == [(key, "Beta.md") for key in links]
    # Under the paths that the move gave them; it also renames the frame after its title.
    assert edges[0][1] == "Alpha.md" and all((vault / source).is_file() for _key, source, _target in edges)
    assert cli.main([*flags, "--verify"]) == 0, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out)["status"] == "verified"


@pytest.mark.timeout(140)
@pytest.mark.parametrize(("refusal", "damage"), [
    ('"table":"scope_set_queue"', "INSERT INTO scope_set_queue(path) VALUES ('Alpha.md')"),
    ('"table":"page_scope_set"',
     "UPDATE page_scope_set SET state = 'unresolved', scope_set_id = NULL WHERE path = 'Alpha.md'"),
    ('"table":"graph_edges"', "UPDATE graph_edges SET metadata = json_set(metadata, '$.bound_target_path', 'Gone.md') "
                              "WHERE edge_key = 'stored:link-id'"),
    # The comparison of the graph's identities with the backup meets this one first.
    ("RELAYOUT_GRAPH_CHANGED", "DELETE FROM graph_edges WHERE edge_key = 'stored:link-id'"),
], ids=["a queue entry", "a scope row", "a stored edge's target", "a lost stored edge"])
def test_the_relayout_verify_of_block_pages_still_refuses_a_wrong_row(
    vault, tmp_path, monkeypatch, capsys, refusal, damage,  # noqa: F811
):
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    _relate_observations(vault, "plain")
    flags = _relayout_flags(vault, tmp_path, capsys)
    with connection.open_writer(store_path(vault), lease_check=lambda: True) as handle, handle.transaction() as tx:
        assert tx.execute(damage).rowcount == 1

    assert cli.main([*flags, "--verify"]) == 1
    error = capsys.readouterr().err
    assert refusal in error, error


GAMMA = f"{KB}/Notes/Gamma.md"


def _moved(path: str) -> str:
    """Where the relayout puts a page below `Notes/` of the generated vault."""
    return path.removeprefix(f"{KB}/").removeprefix("Notes/")


def _alias_landings(root: Path) -> set[tuple[str, str]]:
    """Each page that reaches a unit through an earlier reference, with the reference: by a link, and by a typed
    relation as a reader gets it."""
    with closing(connection.open_reader(store_path(root), governed=False)) as store:
        links = set(store.execute(
            "SELECT source_path, fragment FROM graph_unit_links "
            "WHERE fragment LIKE '^old-%' AND resolution = 'unit'"
        ).fetchall())
    with library_scope():
        edges = epistemic_graph.EpistemicGraphIndex(root).edges()
    return links | {
        (edge["source_path"], f"supports {edge['metadata']['target_fragment']}") for edge in edges
        if edge["relation_type"] == "supports" and edge["metadata"].get("target_fragment", "").startswith("^old-")
        and edge["metadata"]["fragment_resolution"] == "unit"
    }


DELTA = f"{KB}/Notes/Delta.md"


def _relate_three_pages(root: Path, variant: str) -> None:
    """Alpha, Beta and Gamma in a store-mode vault, with the stored relationships that `variant` names.

    "chain" runs from Alpha through Beta to Gamma and names Gamma once more as a whole page. Beta's unit stood on
    Gamma before, and Delta still links to it there. "lost" gives Gamma one relationship, whose target unit its page
    does not hold. "alias" gives a unit of Beta and one of Gamma an earlier reference: Gamma has a typed relation
    through the first, and Alpha links through the second, whose page has no identity but its path.
    """
    texts = {
        ALPHA: (root / ALPHA).read_text() + "\n- [rule] Check the tide. ^tide\n",
        BETA: (root / BETA).read_text() + "\n- [rule] Light the lamp. ^lamp\n",
        GAMMA: "---\ntitle: Gamma\ntype: note\n---\n# Gamma\n\n- [rule] Ring the bell. ^bell\n",
    }
    refs: dict[str, str] = {}
    if identified := {"chain": GAMMA, "alias": BETA}.get(variant):
        identity = memory_refs.new_id()
        texts[identified], _ = memory_refs.add_id_to_markdown(texts[identified], identity)
        refs[identified] = memory_refs.memory_ref(identity)
    for path, text in texts.items():
        (root / path).write_text(text)
    identities = [
        relationships.UnitIdentity("tide-id", ALPHA, "tide"),
        relationships.UnitIdentity("lamp-id", BETA, "lamp", refs.get(BETA)),
        relationships.UnitIdentity("bell-id", GAMMA, "bell", refs.get(GAMMA)),
    ]
    added = [relationships.Relationship("link-id", "tide-id", "supports", "lamp-id")]
    aliases, linking = {}, {}
    if variant == "chain":
        added += [
            relationships.Relationship("next-id", "lamp-id", "supports", "bell-id"),
            relationships.Relationship("page-link", "tide-id", "refines", target_page_path=GAMMA),
        ]
        aliases = {f"{refs[GAMMA]}#old-lamp": "lamp-id"}
        linking = {DELTA: "---\ntitle: Delta\ntype: note\n---\n# Delta\n\nSee [[Gamma#^old-lamp]].\n"}
    elif variant == "lost":
        identities.append(relationships.UnitIdentity("gone-id", BETA, "gone"))
        added.append(relationships.Relationship("gone-link", "bell-id", "supports", "gone-id"))
    else:
        aliases = {f"{refs[BETA]}#old-lamp": "lamp-id", f"{context_refs.vault_ref(GAMMA)}#old-bell": "bell-id"}
        linking = {
            GAMMA: texts[GAMMA] + "\n## Claim\n- id: follow\n- relations: supports: [[Beta#^old-lamp]]\n\n"
                                  "The lamp guides the boats.\n",
            ALPHA: texts[ALPHA] + "\nSee [[Gamma#^old-bell]].\n",
        }
    build_indexes(root)
    assert migrate_apply(root) == 0
    # A link lands through an earlier reference only when its page is derived after the store holds the alias.
    _settle_in_store(root, relationships.Change(
        actor="owner", identities=tuple(identities), added=tuple(added),
        aliases=tuple(unit_anchors.AliasRebinding(old, before=None, after=unit) for old, unit in aliases.items()),
    ), tuple(write.PagePut(path, text.encode()) for path, text in linking.items()))


@pytest.mark.timeout(230)
@pytest.mark.parametrize(("variant", "expected", "through_alias"), [
    ("chain", [("link-id", ALPHA, BETA), ("next-id", BETA, GAMMA), ("page-link", ALPHA, GAMMA)],
     {(DELTA, "^old-lamp")}),
    ("lost", [("link-id", ALPHA, BETA)], set()),
    ("alias", [("link-id", ALPHA, BETA)],
     {(GAMMA, "^old-lamp"), (GAMMA, "supports ^old-lamp"), (ALPHA, "^old-bell")}),
], ids=["a chain and a unit from another page", "a lost target unit", "a unit alias"])
def test_a_relayout_and_its_revert_keep_stored_relationships(
    vault, tmp_path, monkeypatch, capsys, variant, expected, through_alias,  # noqa: F811
):
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    _relate_three_pages(vault, variant)
    nested = [(f"stored:{link}", source, target) for link, source, target in expected]
    assert _stored_edges(vault) == nested
    assert _alias_landings(vault) == through_alias
    answered = _supporting(vault)

    flags = _relayout_flags(vault, tmp_path, capsys)

    assert _stored_edges(vault) == [(key, _moved(source), _moved(target)) for key, source, target in nested]
    assert _alias_landings(vault) == {(_moved(source), anchor) for source, anchor in through_alias}
    assert _supporting(vault) == sorted(_moved(path) for path in answered)
    assert cli.main([*flags, "--verify"]) == 0, capsys.readouterr().err
    capsys.readouterr()
    # `[[Alpha]]` is a full path now that the page stands at the top of the vault, and the revert keeps it one.
    later = b'---\ntitle: Later\ntype: insight\nsources: ["[[Alpha]]"]\n---\n# Later\n'
    _as_owner(vault, lambda owner: write.commit(owner, write.StoreChange(
        write.Origin.GOVERNED, "Cite a page after the move.", puts=(write.PagePut("Insights/Later.md", later),),
    )))

    back = _relayout_flags(vault, tmp_path, capsys, revert=True)

    assert _stored_edges(vault) == nested
    assert _alias_landings(vault) == through_alias
    assert _supporting(vault) == answered
    assert f'sources: ["[[{ALPHA.removesuffix(".md")}]]"]' in (vault / KB / "Notes/Insights/Later.md").read_text()
    assert cli.main([*back, "--verify"]) == 0, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out)["status"] == "verified"
    if variant != "alias":
        return
    # No page states these rows, so only the backup shows that a move lost one.
    for table, named in (
        ("store_unit_aliases", "the earlier reference"),
        (referrer_review.TABLE, "the review of the link"),
        (canonicity.TABLE, "the record of what"),
    ):
        with connection.open_writer(store_path(vault), lease_check=lambda: True) as handle, handle.transaction() as tx:
            assert tx.execute(f"DELETE FROM {table}").rowcount > 0
        assert cli.main([*back, "--verify"]) == 1
        error = capsys.readouterr().err
        assert "RELAYOUT_ROW_CHANGED" in error and named in error, error


@pytest.mark.timeout(140)
def test_a_relayout_heals_relationship_rows_that_an_earlier_relayout_rekeyed(
    vault, tmp_path, monkeypatch, capsys,  # noqa: F811
):
    """An earlier relayout keyed a stored relationship's row by its ends and could leave its former target in it."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    _relate_observations(vault, "plain")
    with connection.open_writer(store_path(vault), lease_check=lambda: True) as handle, handle.transaction() as tx:
        assert tx.execute(
            "UPDATE graph_edges SET edge_key = 'rekeyed-by-ends', "
            "metadata = json_set(metadata, '$.bound_target_path', 'Gone.md') WHERE edge_key = 'stored:link-id'"
        ).rowcount == 1

    flags = _relayout_flags(vault, tmp_path, capsys)

    assert _stored_edges(vault) == [("stored:link-id", "Alpha.md", "Beta.md")]
    assert _supporting(vault) == ["Alpha.md", "Beta.md"]
    assert cli.main([*flags, "--verify"]) == 0, capsys.readouterr().err


SUMMARY = f"{KB}/Notes/Insights/Summary.md"
SCAN = f"{KB}/Notes/Insights/Scan.md"
MOVED_SUMMARY, MOVED_SCAN = "Insights/Summary.md", "Insights/Scan.md"


def _cite_a_classed_page(root: Path, variant: str) -> None:
    """A store-mode vault in which a page inherits a class from another one, and no scope selects a class yet.

    The page cites it through a stored relationship or, in "link", through frontmatter links that the relayout
    rewrites: one with a display text, and a list that also names a page which does not move.
    """
    (root / SCAN).parent.mkdir(parents=True, exist_ok=True)
    (root / SCAN).write_text(
        "---\ntitle: Scan\ntype: insight\nsensitivity: [health]\n---\n# Scan\n\n- [rule] Read it. ^read\n"
    )
    links = ""
    if variant == "link":
        (root / "Glossary.md").write_text("# Glossary\n")  # outside the managed folder, so it stays
        scan = SCAN.removesuffix(".md")
        links = f'sources: ["[[{scan}|the scan]]"]\nrelated: ["[[{scan}]]", "[[Glossary]]"]\n'
    (root / SUMMARY).write_text(
        f"---\ntitle: Summary\ntype: insight\n{links}---\n# Summary\n\n- [rule] Keep it. ^keep\n"
    )
    build_indexes(root)
    assert migrate_apply(root) == 0
    change = None
    if variant == "relationship":
        change = relationships.Change(
            actor="owner",
            identities=(
                relationships.UnitIdentity("keep-id", SUMMARY, "keep"),
                relationships.UnitIdentity("read-id", SCAN, "read"),
            ),
            added=(relationships.Relationship("derived-link", "keep-id", "derived_from", "read-id"),),
        )
    _settle_in_store(root, change)


def _stopped_after_the_commit(root: Path, tmp_path: Path, capsys) -> list[str]:
    """Commit a relayout of `root` and stop before its projection and derivation, as a killed owner does. Return
    the CLI flags that resume it."""
    backup = tmp_path / "before the stop.sqlite3"
    flags = _backed_up(root, backup)
    capsys.readouterr()
    digest = planned(capsys, root).get("preview_digest")

    def interrupt(_session, _token, owner):
        store_change.land(owner, plan(root), backup, reason="Move the generated vault", preview_digest=digest)
        return {"status": "interrupted"}

    with library_scope():
        assert admission.store_mode_route(root, "relayout", interrupt)["lease_reason"] == "RELAYOUT_HANDOFF_PENDING"
    _end_the_lease(tmp_path)
    capsys.readouterr()
    return flags


def _end_the_lease(tmp_path: Path) -> None:
    """End the lease of an owner that stopped, in the coordinator's own record, as the passing of its time does."""
    with closing(sqlite3.connect(tmp_path / "coordinator.sqlite")) as db, db:
        assert db.execute("UPDATE leases SET expires_at = ?", (time.time() - 1,)).rowcount == 1


@pytest.mark.timeout(230)
@pytest.mark.parametrize(("variant", "stop"), [
    ("relationship", False), ("link", False), ("relationship", True),
], ids=["a stored relationship", "a rewritten link", "a stop after the commit"])
def test_a_relayout_moves_a_pages_inherited_class_with_it(
    vault, tmp_path, monkeypatch, capsys, variant, stop,  # noqa: F811
):
    """Defect: a relayout left the lineage under the old paths, so a class scope added later did not reach the page
    that had inherited the class."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    _cite_a_classed_page(vault, variant)
    assert sensitivity_lineage.page_classes(vault, SUMMARY) == ("health",)

    if stop:
        flags = _stopped_after_the_commit(vault, tmp_path, capsys)
        with closing(connection.open_reader(store_path(vault), governed=False)) as store:
            owed = {key for (key,) in store.execute("SELECT key FROM sensitivity_owed")}
        assert {MOVED_SUMMARY, MOVED_SCAN} <= owed
        assert cli.main([*flags, "--apply", "--why", "Move the generated vault"]) == 0, capsys.readouterr().err
        capsys.readouterr()
    else:
        flags = _relayout_flags(vault, tmp_path, capsys)

    summary = (vault / MOVED_SUMMARY).read_bytes()
    assert b"Notes/Insights/Scan" not in summary
    if variant == "link":
        assert b'sources: ["[[Insights/Scan|the scan]]"]' in summary
        assert b'related: ["[[Insights/Scan]]", "[[Glossary]]"]' in summary
    assert sensitivity_lineage.page_classes(vault, MOVED_SUMMARY) == ("health",)
    lineage = sensitivity_lineage.compare_with_fresh(vault)
    assert (lineage["missing_count"], lineage["behind"]) == (0, 0)
    assert cli.main([*flags, "--verify"]) == 0, capsys.readouterr().err
    restrict_external(vault, 'sensitivity: ["health"]')
    assert withheld_from_external(vault, [MOVED_SUMMARY, MOVED_SCAN]) == {MOVED_SUMMARY, MOVED_SCAN}


HEALTH_SCAN = f"{KB}/Evidence/Clinic/a/Scan.md"
READING = f"{KB}/Notes/Insights/Reading.md"
VISIT = f"{KB}/Evidence/Clinic/Visit.md"
FOLLOW_UP = f"{KB}/Notes/Insights/Follow-up.md"
AFTERCARE = f"{KB}/Notes/Insights/Aftercare.md"
CLINIC_CHART = f"{KB}/Evidence/Clinic/a/chart.png"
GALLERY = f"{KB}/Notes/Insights/Gallery.md"
CLIP_FILE = CLIP.removesuffix(".md")


def _page_text(title: str, body: str = "", *, label: str = "", identity: str = "") -> bytes:
    sensitivity = f"sensitivity: [{label}]\n" if label else ""
    exomem_id = f"exomem_id: {identity}\n" if identity else ""
    return f"---\n{exomem_id}title: {title}\ntype: note\n{sensitivity}---\n# {title}\n\n{body}\n".encode()


def _save(root: Path, pages: dict[str, bytes]) -> None:
    _as_owner(root, lambda owner: write.commit(owner, write.StoreChange(
        write.Origin.GOVERNED, "Edit the pages.", puts=tuple(write.PagePut(path, body) for path, body in pages.items()),
    )))


def _classes(root: Path, paths) -> dict[str, tuple[str, ...] | None]:
    return {path: sensitivity_lineage.file_classes(root, path) for path in paths}


def _reach_classes_through_names(root: Path) -> dict[str, str]:
    """A store-mode vault in which classes travel along spellings that a relayout changes, and no scope selects a
    class. Return each page's and file's path after the move.

    Reading cites a labelled page whose file name a page outside the managed folder shares. Follow-up cites a labelled
    page that was removed, and an unlabelled one took its path, whose file the move names after its title. Aftercare
    cites the removed page too, by part of its path. Gallery shows an image whose file name another image shares. A
    labelled video has a frame.
    """
    pages = {
        "Scan.md": b"# Scan\n",
        HEALTH_SCAN: _page_text("Scan", label="health"),
        READING: _page_text("Reading", f"## Relations\n\n- cites [[{HEALTH_SCAN.removesuffix('.md')}]]"),
        VISIT: _page_text("Visit", label="health"),
        FOLLOW_UP: _page_text("Follow-up", f"## Relations\n\n- cites [[{VISIT.removesuffix('.md')}]]"),
        AFTERCARE: _page_text("Aftercare", "## Relations\n\n- cites [[Clinic/Visit]]"),
        CLINIC_CHART: b"one chart",
        CLINIC_CHART.replace("/a/", "/b/"): b"another chart",
        GALLERY: _page_text("Gallery", f"![[{CLINIC_CHART}]]"),
        CLIP_FILE: b"not a real video",
        CLIP: _page_text("Clip", label="health"),
        CLIP_FRAME: f"---\ntitle: Frame\ntype: source\nparent_media: {CLIP_FILE}\n---\n\nA frame.\n".encode(),
    }
    for path, body in pages.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(body)
    build_indexes(root)
    assert migrate_apply(root) == 0
    _settle_in_store(root)
    _as_owner(root, lambda owner: write.commit(owner, write.StoreChange(
        write.Origin.GOVERNED, "Remove the visit.", deletes=(write.PageDelete(VISIT),),
    )))
    _save(root, {VISIT: _page_text("Walk").replace(b"type: note", b"type: source")})
    held = _classes(root, (HEALTH_SCAN, READING, VISIT, FOLLOW_UP, AFTERCARE, CLINIC_CHART, CLIP, CLIP_FILE, CLIP_FRAME))
    assert held == {**dict.fromkeys(held, ("health",)), VISIT: (), CLINIC_CHART: ()}
    moved = plan(root).moved
    assert Path(moved[VISIT]).name == "Walk.md"
    return moved


@pytest.mark.timeout(140)
def test_a_relayout_keeps_every_spelling_along_which_a_class_travels(vault, tmp_path, monkeypatch, capsys):  # noqa: F811
    """Defect: the relayout wrote names and link texts by which the lineage finds nothing. A class was lost at once, or
    a label that the owner set after the move did not reach what it covers."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    moved = _reach_classes_through_names(vault)

    flags = _relayout_flags(vault, tmp_path, capsys)

    assert cli.main([*flags, "--verify"]) == 0, capsys.readouterr().err
    # The owner labels the page that shows the image, and takes the label off the video.
    _save(vault, {
        moved[path]: (vault / moved[path]).read_bytes().replace(old, new)
        for path, old, new in (
            (GALLERY, b"type: note\n", b"type: note\nsensitivity: [health]\n"),
            (CLIP, b"sensitivity: [health]\n", b""),
        )
    })
    withheld = dict.fromkeys((GALLERY, READING, FOLLOW_UP, AFTERCARE), ("health",))
    pages = {**withheld, CLIP: (), CLIP_FRAME: ()}
    expected = {**pages, CLINIC_CHART: ("health",), CLIP_FILE: ()}
    assert _classes(vault, (moved[path] for path in expected)) == {
        moved[path]: classes for path, classes in expected.items()
    }
    restrict_external(vault, 'sensitivity: ["health"]')
    assert withheld_from_external(vault, [moved[path] for path in pages]) == {
        moved[path] for path, classes in pages.items() if classes
    }


def _facts(root: Path, paths) -> dict[str, set]:
    """What the pages at `paths` say, the classes that the items there hold, and what the graph connects them to."""
    wanted = json.dumps(sorted(paths))
    with closing(connection.open_reader(store_path(root), governed=False)) as store:
        return {
            "pages": set(store.execute(
                "SELECT path, body FROM store_pages WHERE path IN (SELECT value FROM json_each(?))", (wanted,),
            )),
            "classes": set(_classes(root, paths).items()),
            "edges": set(store.execute(
                "SELECT source_path, src_key, relation_type, origin, dst_key FROM graph_edges "
                "WHERE source_path IN (SELECT value FROM json_each(?))", (wanted,),
            )),
        }


@pytest.mark.timeout(230)
def test_a_relayout_a_revert_and_a_relayout_leave_the_vault_as_one_that_never_moved(
    vault, tmp_path, monkeypatch, capsys,  # noqa: F811
):
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    moved = _reach_classes_through_names(vault)
    paths = [ALPHA, BETA, HEALTH_SCAN, READING, VISIT, FOLLOW_UP, AFTERCARE, CLINIC_CHART, GALLERY, CLIP, CLIP_FILE, CLIP_FRAME]
    never_moved = _facts(vault, paths)
    _relayout_flags(vault, tmp_path, capsys)
    moved_once = _facts(vault, [moved[path] for path in paths])
    assert len(moved_once["pages"]) == len(never_moved["pages"]) and moved_once["edges"]
    _relayout_flags(vault, tmp_path, capsys, revert=True)

    assert _facts(vault, paths) == never_moved
    _relayout_flags(vault, tmp_path, capsys)
    assert _facts(vault, [moved[path] for path in paths]) == moved_once
    # The store renders a collection's history again, so its links need no edit and name pages that exist. The first
    # collection keeps a page for each item, and the second keeps one log.
    links = [
        link for folder in ("Publications", "Health/X3") for page in (vault / "Records" / folder).glob("_history.md")
        for link in re.findall(r"^- \[\[(.+)\]\]$", page.read_text(), re.M)
    ]
    assert links and all((vault / link).is_file() for link in links), links


@pytest.mark.timeout(230)
def test_a_resumed_relayout_that_lost_a_class_keeps_readers_out_until_its_revert(
    vault, tmp_path, monkeypatch, capsys,  # noqa: F811
):
    """The commit records the classes from before the move, so a stop between the commit and the check hides no loss,
    and the revert gives the lost class back."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    follow_up = _reach_classes_through_names(vault)[FOLLOW_UP]
    flags = _stopped_after_the_commit(vault, tmp_path, capsys)
    with connection.open_writer(store_path(vault), lease_check=lambda: True) as handle, handle.transaction() as tx:
        # Only these rows tie the class of the removed page to the page that cites it.
        assert tx.execute(f"DELETE FROM {sensitivity_lineage.RETIRED} WHERE class = 'health'").rowcount > 0
        assert tx.execute(
            "DELETE FROM sensitivity_support WHERE class = 'health' "
            "AND item_id IN (SELECT item_id FROM sensitivity_items WHERE key = ?)", (follow_up,),
        ).rowcount > 0

    for attempt in ("a resumed run", "one more run"):
        assert cli.main([*flags, "--apply", "--why", "Move the generated vault"]) == 1, attempt
        error = capsys.readouterr().err
        assert "RELAYOUT_CLASS_LOST" in error and follow_up in error and "--revert" in error, error
        with pytest.raises(layout.LayoutError, match="relayout still needs to finish"):
            layout.of(vault)
        _end_the_lease(tmp_path)
    revert = [
        "store-mode", "relayout", "--vault", str(vault), "--backup", str(tmp_path / "before the revert.sqlite3"),
        "--revert", "--why", "Return to the nested layout",
    ]
    # The video's frame is an append-only page. No plan can run while the move is pending, so the refusal gives the
    # digest to agree to.
    assert cli.main(revert) == 1
    agreed = re.search(r"--preview-digest (\w+)", capsys.readouterr().err)
    assert agreed and journal.load(vault) is not None
    _end_the_lease(tmp_path)
    assert cli.main([*revert, "--preview-digest", agreed[1]]) == 0, capsys.readouterr().err
    given_back = json.loads(capsys.readouterr().out)["classes_given_back"]
    assert {"item": FOLLOW_UP, "class": "health"} in given_back["sample"]
    assert layout.of(vault) is layout.Layout.NESTED
    assert _classes(vault, (READING, FOLLOW_UP)) == {READING: ("health",), FOLLOW_UP: ("health",)}


@pytest.mark.timeout(230)
@pytest.mark.parametrize("changed", [False, True], ids=["as the move left it", "with later titles and names"])
def test_a_revert_restores_link_texts_whatever_became_of_their_pages(
    vault, tmp_path, monkeypatch, capsys, changed,  # noqa: F811
):
    """Defects: the revert checked the recorded text of a link with a rule that knows no titles, so one link by title
    refused every revert, also the one that a lost class needs. Then it also put a text back that only the page's file
    name in `root` still matched, so the link named nothing. A link whose page the owner removed since refused it too."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    scan, table = f"{KB}/Evidence/Clinic/b/Scan.md", f"{KB}/Notes/Insights/tide-table.md"
    tide, gone = f"{KB}/Notes/Insights/Tide.md", f"{KB}/Notes/Insights/low-water.md"
    for path, text, kind in (
        (scan, _page_text("Scan of the harbour"), b"evidence"),
        (table, _page_text("Tide table"), b"insight"),
        (gone, _page_text("Low water mark"), b"insight"),
        (tide, _page_text("Tide", "[[Scan of the harbour]]\n\n[[tide table]]\n\n[[low-water]]"), b"insight"),
    ):
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_bytes(text.replace(b"type: note", b"type: " + kind))
    build_indexes(vault)
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    _settle_in_store(vault)

    def links(path: str) -> list[str]:
        return [line[2:-2] for line in (vault / path).read_text().splitlines() if line.startswith("[[")]

    _relayout_flags(vault, tmp_path, capsys)
    assert links("Insights/Tide.md") == ["Scan", "Tide table", "Low water mark"]
    if changed:
        renamed = (vault / "Insights/Tide table.md").read_bytes().replace(b"title: Tide table", b"title: Moon chart")
        later = _page_text("A later page").replace(b"type: note", b"type: insight")
        _save(vault, {"Insights/Tide table.md": renamed, "Insights/Scan of the harbour.md": later})
        monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)
        _Walk(vault, tmp_path, monkeypatch, capsys).move_out("Insights/Low water mark.md")
    flags = _relayout_flags(vault, tmp_path, capsys, revert=True)

    assert links(tide) == (
        ["Scan", "tide-table", "Low water mark"] if changed else ["Scan of the harbour", "tide table", "low-water"]
    )
    assert [vault_module.normalize_wikilink(link, vault, strict=True)[0] for link in links(tide)[:2]] == [
        scan.removesuffix(".md"), table.removesuffix(".md"),
    ]
    assert cli.main([*flags, "--verify"]) == 0, capsys.readouterr().err


@dataclass
class _Walk:
    """The commands that walk the store-mode vault at `root` through the states of a relayout, each with a backup name
    of its own."""

    root: Path
    tmp_path: Path
    monkeypatch: pytest.MonkeyPatch
    capsys: pytest.CaptureFixture
    numbers: itertools.count = field(default_factory=itertools.count)

    def command(self, action: str, *, saved: bool = True) -> list[str]:
        """`action` with a backup of the store as it is now or, when a revert takes it itself, an unused filename."""
        backup = self.tmp_path / f"backup {next(self.numbers)}.sqlite3"
        if saved:
            with layout.relayout_recovery(self.root):
                _backed_up(self.root, backup)
        return [
            "store-mode", "relayout", "--vault", str(self.root), "--backup", str(backup), action,
            "--why", "Walk the states",
        ]

    def run(self, arguments: list[str]) -> dict:
        self.capsys.readouterr()
        assert cli.main(arguments) == 0, self.capsys.readouterr().err
        assert journal.load(self.root) is None
        return json.loads(self.capsys.readouterr().out)

    def refused(self, arguments: list[str], *, behind_marker: bool) -> str:
        """The error of `arguments`, which keep the marker only when one stood before them."""
        self.capsys.readouterr()
        assert cli.main(arguments) == 1
        error = self.capsys.readouterr().err
        assert (journal.load(self.root) is not None) is behind_marker, error
        if behind_marker:
            _end_the_lease(self.tmp_path)
        return error

    def stop_after(self, holder, name: str, arguments: list[str]) -> journal.Pending:
        """Stop the owner that runs `arguments` when `name` returns. No service starts on what it leaves."""
        step = getattr(holder, name)

        def stop(*args, **kwargs):
            step(*args, **kwargs)
            raise OpError("STOPPED", "The owner stopped here.")

        with self.monkeypatch.context() as patched:
            patched.setattr(holder, name, stop)
            error = self.refused(arguments, behind_marker=True)
        assert "STOPPED" in error, error
        with pytest.raises(layout.LayoutError, match="relayout still needs to finish"):
            layout.bind(self.root)
        return journal.load(self.root)

    def edit(self, path: str) -> None:
        file = self.root / path
        file.write_bytes(file.read_bytes() + b"\nAn edit in another program.\n")

    def put_aside(self, path: str) -> None:
        (self.root / path).rename(self.tmp_path / f"aside {next(self.numbers)}")

    def imported(self, *paths: str) -> importer.ImportReport:
        """What the running service settles when it sees that another program changed `paths`."""
        reports = []
        _as_owner(self.root, lambda owner: reports.append(
            importer.Importer(self.root, run=lambda job: job(owner)).import_paths(paths)
        ))
        return reports[0]

    def take_in(self, pages: dict[str, bytes]) -> None:
        """Save `pages` in another program, and let the service take them in."""
        for path, body in pages.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_bytes(body)
        assert sorted(self.imported(*pages).imported) == sorted(pages)

    def hold_gone(self, *paths: str) -> None:
        """Move the files of stored pages out of the vault. The service holds each deletion and keeps the page."""
        for path in paths:
            self.put_aside(path)
        assert sorted(self.imported(*paths).held) == sorted(paths)

    def keep_mine(self) -> None:
        """Answer each held item as `held_operation.REMOVE_THE_PAGE_TOO` tells the owner."""

        def answer(owner):
            with preview.offline_owner(self.root, owner, production=False):
                for item in held_operation.listing(self.root)["items"]:
                    held_operation.resolve(
                        self.root, item["path"], held.KEEP_MINE, item["item_version"], "The owner moved the file out.",
                    )

        _as_owner(self.root, answer)

    def move_out(self, *paths: str) -> None:
        self.hold_gone(*paths)
        self.keep_mine()

    def use(self, tool, **arguments):
        """The result of the product's `tool`, with its removal marker settled as the running service settles it."""
        results = []

        def work(owner):
            with preview.offline_owner(self.root, owner, production=False):
                results.append(tool(self.root, **arguments))
                assert not projector.drain(self.root, owner)
                assert not derivation.drain(self.root, owner).failed
                receipts.reconcile(self.root)

        _as_owner(self.root, work)
        return results[0]

    def receipt_head(self) -> str:
        """The place that the head of the receipts records for the last durable receipt."""
        with closing(governance_store.open_connection(self.root)) as sidecar:
            [(path,)] = sidecar.execute("SELECT path FROM receipts_head").fetchall()
        return path

    def reads(self, path: str) -> dict[str, str]:
        """The page that each caller gets for `path`, without the callers who are told that there is none."""
        read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
        found = {}
        for name, scope in (("owner", library_scope()), ("external", request_scope(EXTERNAL))):
            with scope:
                try:
                    found[name] = writer_lease.invoke_command(read_memory, self.root, path=path)["path"]
                except ValueError as refused:
                    assert str(refused).startswith("NOT_FOUND"), refused
        return found


@pytest.fixture
def walk(stored, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    monkeypatch.setattr(edit_back, "SETTLE_SECONDS", 0)  # the importer takes a file in without its pause
    return _Walk(stored, tmp_path, monkeypatch, capsys)


@pytest.mark.timeout(230)
def test_from_every_state_of_the_marker_a_command_leads_to_a_readable_vault(walk):
    """The table "Every state has one way on" in the design of adopt-root-vault-layout. Defect: a stop before the
    commit locked the vault once the store revision moved, and an uncommitted revert had no way back.

    The states after a forward commit, and the refusal for a lost class, have their own tests above.
    """
    root = walk.root
    _settle_in_store(root)

    def move_the_revision() -> None:
        """Count one batch of a derivation pass, which commits no page."""
        with connection.open_writer(store_path(root), lease_check=lambda: True) as handle, handle.transaction() as tx:
            tx.execute("UPDATE store_mode SET revision = revision + 1 WHERE id = 1")

    # No marker, and no move to take back.
    assert "RELAYOUT_NOTHING_TO_DO" in walk.refused(walk.command("--revert"), behind_marker=False)

    # A forward move without its commit: `--revert` cancels it, and `--apply` starts again. Neither does either while
    # the layout record at its new place shows that the store is older than the vault tree.
    walk.stop_after(journal, "write_new", walk.command("--apply"))
    move_the_revision()
    record = root / layout.schema_folder(layout.Layout.ROOT) / layout.RECORD_NAME
    record.parent.mkdir()
    record.write_text(layout.record_text(layout.Layout.ROOT))
    assert "already at its new place" in walk.refused(walk.command("--revert"), behind_marker=True)
    shutil.rmtree(record.parent)
    assert walk.run(walk.command("--revert"))["status"] == "relayout_cancelled"
    assert layout.of(root) is layout.Layout.NESTED
    stopped = walk.stop_after(journal, "write_new", walk.command("--apply"))
    move_the_revision()
    moved = walk.run(walk.command("--apply"))
    assert moved["layout"] == "root" and moved["operation"] != stopped.operation

    # A move back without its commit: `--apply` cancels it.
    walk.stop_after(journal, "write_new", walk.command("--revert"))
    assert walk.run(walk.command("--apply"))["status"] == "relayout_cancelled"
    assert layout.of(root) is layout.Layout.ROOT

    # A move back with its commit: `--apply` can only finish it, and nothing stays that blocks the next move.
    walk.stop_after(store_change, "land", walk.command("--revert"))
    assert walk.run(walk.command("--apply"))["layout"] == "nested"
    assert not (root / "_Collections").exists()

    # The revert of an unfinished move, without its commit: the unfinished move stands again, and `--apply` ends it.
    forward = walk.stop_after(store_change, "land", walk.command("--apply"))
    assert walk.stop_after(journal, "write_new", walk.command("--revert", saved=False)).takes_back == forward
    finished = walk.run(walk.command("--apply"))
    assert (finished["layout"], finished["operation"]) == ("root", forward.operation)


@pytest.mark.timeout(230)
def test_a_revert_that_asks_for_agreement_goes_on_after_the_emptied_folders_went(vault, tmp_path, monkeypatch, capsys):  # noqa: F811
    """Defect: the revert of a stopped move finished that move, removed the emptied folders, and then asked for
    agreement. Each later command flushed the old folder of an extraction part, which was gone, and failed."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    walk = _Walk(vault, tmp_path, monkeypatch, capsys)
    tide, folder = f"{KB}/Notes/Insights/Tide.md", f"{KB}/Sources/Articles"
    part = f"{folder}/.Long.parts/part-02.md"
    for path, text in {
        tide: _page_text("Tide", identity="00000000-0000-4000-8000-000000000701").replace(b"type: note", b"type: insight"),
        f"{folder}/Long.md": (
            "---\nexomem_id: 00000000-0000-4000-8000-000000000702\ntype: source\ntitle: Long\nextraction_parts: 2\n"
            f"next_part: .Long.parts/part-02.md\n---\n# Long\n\nSee [[{tide.removesuffix('.md')}]].\n"
        ).encode(),
        part: b"---\npart_of: ../Long.md\n---\n\nThe second part of the text.\n",
    }.items():
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_bytes(text)
    build_indexes(vault)
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    _settle_in_store(vault)

    walk.stop_after(write, "commit", [*walk.command("--apply"), "--preview-digest", plan(vault).preview_digest])
    agreed = re.search(r"--preview-digest (\w+)", walk.refused(walk.command("--revert", saved=False), behind_marker=True))
    assert agreed and not (vault / folder).exists()
    assert walk.run([*walk.command("--revert", saved=False), "--preview-digest", agreed[1]])["layout"] == "nested"
    assert (vault / tide).exists() and (vault / part).exists()


@pytest.mark.timeout(230)
def test_a_changed_file_and_a_page_that_does_not_derive_never_lock_the_vault(walk):
    """The table "Every refusal names its repair" in the same design. Defect: a file that another program changed after
    the service stopped, and a page that did not derive, each stopped both commands, and their repair needed the
    service that the marker keeps out."""
    root = walk.root
    access = root / KB / "_access.yaml"
    access.write_bytes(b"readonly: []\nexcluded: []\n")
    _settle_in_store(root)
    moved = plan(root).moved
    alpha = (root / ALPHA).read_bytes()

    def does_not_derive(patched: pytest.MonkeyPatch, page: str) -> None:
        rederive_pages = derive.rederive_pages

        def fail(tx, root, paths, **options):
            if page in paths:
                raise RuntimeError("no parser reads this page")
            return rederive_pages(tx, root, paths, **options)

        patched.setattr(derive, "rederive_pages", fail)

    # Before the marker both are refused, and the service that repairs them can start.
    for path in (ALPHA, f"{KB}/Records/Work/_collection.md"):
        before = (root / path).read_bytes()
        walk.edit(path)
        error = walk.refused(walk.command("--apply"), behind_marker=False)
        assert f"changed or removed {path}" in error and "Start the service" in error, error
        (root / path).write_bytes(before)
    with connection.open_writer(store_path(root), lease_check=lambda: True) as handle, handle.transaction() as tx:
        rederive.record_overlay_change(tx, tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()[0])
    with walk.monkeypatch.context() as patched:
        does_not_derive(patched, BETA)
        error = walk.refused(walk.command("--apply"), behind_marker=False)
    assert f"{BETA} does not derive: no parser reads this page. Start the service" in error, error
    assert layout.of(root) is layout.Layout.NESTED
    _as_owner(root, lambda _owner: None)

    # Behind the marker the page is held at its old place, and the policy file is not the one that the marker recorded.
    forward = walk.stop_after(store_change, "land", walk.command("--apply"))
    walk.edit(ALPHA)
    policy = access.read_bytes()
    access.write_bytes(policy + b"# Saved in another program.\n")
    error = walk.refused(walk.command("--apply"), behind_marker=True)
    assert f"changed or removed {ALPHA}, so the relayout holds it" in error and "Move that file out" in error, error
    walk.put_aside(ALPHA)
    error = walk.refused(walk.command("--apply"), behind_marker=True)
    assert f"{KB}/_access.yaml changed during the relayout. Put it back" in error, error
    access.unlink()
    access.write_bytes(policy)
    assert walk.run(walk.command("--apply"))["operation"] == forward.operation
    assert (root / moved[ALPHA]).read_bytes() == alpha and not (root / ALPHA).exists()

    # The same edit before a move back.
    walk.edit(moved[ALPHA])
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert f"changed or removed {moved[ALPHA]}" in error and "Start the service" in error, error
    (root / moved[ALPHA]).write_bytes(alpha)
    assert walk.run(walk.command("--revert"))["layout"] == "nested"

    # A revert takes back a move whose pages do not derive, and asks for an edit made since that move to be put aside.
    walk.stop_after(store_change, "finish_projection", walk.command("--apply"))
    walk.edit(moved[ALPHA])
    with walk.monkeypatch.context() as patched:
        does_not_derive(patched, moved[BETA])
        error = walk.refused(walk.command("--apply"), behind_marker=True)
        assert f"{moved[BETA]} does not derive" in error and "--revert, which does not need it" in error, error
        error = walk.refused(walk.command("--revert", saved=False), behind_marker=True)
        assert f"changed or removed {moved[ALPHA]}" in error and "Move that file out" in error, error
        walk.put_aside(moved[ALPHA])
        revert = walk.command("--revert", saved=False)
        assert walk.run(revert)["layout"] == "nested"
    assert (root / ALPHA).read_bytes() == alpha
    assert cli.main([*revert[:6], "--verify"]) == 0, walk.capsys.readouterr().err
    assert json.loads(walk.capsys.readouterr().out)["graph_edges_checked"] is None


@pytest.mark.timeout(230)
def test_a_page_that_comes_back_to_its_old_place_is_for_the_owner_alone_until_the_vault_moves_back(walk):
    """An offline device brings a page back after the move, and the service takes it in. Defect: no selector names that
    place, so the page lost its scopes, and `--revert` refused because the page stood in its own way. The relayout
    record outlives a move back, so its presence alone must not withhold the pages of a `nested` vault. A tier that the
    owner wrote for the new place does not cover the old one in `nested`."""
    root = walk.root
    restrict_external(root, f'paths: ["{KB}/Sources/Articles/**"]')
    _settle_in_store(root)
    late, text = f"{KB}/Notes/Late.md", _page_text("Late", "Saved on a device that was offline.")
    reads = walk.reads

    walk.run(walk.command("--apply"))
    walk.take_in({late: text})
    assert reads(late) == {"owner": late}
    assert reads("Alpha.md") == {"owner": "Alpha.md", "external": "Alpha.md"}
    report = layout_report.report(root)
    assert [item["path"] for item in report["former_folder"]["sample"]] == [late]
    assert f"Move {late} to Late.md." in report["remedy"]
    assert not layout_report.settled(report)

    assert walk.run(walk.command("--revert"))["layout"] == "nested"
    assert (root / late).read_bytes() == text and reads(late) == {"owner": late, "external": late}
    assert layout_report.settled(layout_report.report(root))

    # The next move takes the page to its new place, and its old place proves nothing again. The old name of a moved
    # page still leads everybody else to its new place.
    walk.run(walk.command("--apply"))
    assert reads("Late.md") == {"owner": "Late.md", "external": "Late.md"}
    kept = f"{KB}/Notes/Insights/Kept back.md"
    walk.take_in({late: text, kept: _page_text("Kept back")})
    assert reads(late) == {"owner": late, "external": "Late.md"}

    # Two pages now want one place in `nested`.
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert f"{late} and Late.md cannot both" in error and f"Start the service and give {late} another place" in error, error
    walk.move_out(late)

    # Without it, a tier that names the new place only stops the move back, and the plan names the page.
    (root / "_access.yaml").write_text("excluded: [Insights]\n")
    _as_owner(root, lambda owner: None)
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert "Resolve the scope or access changes named by relayout --plan --target nested" in error, error
    [change] = planned_back(walk.capsys, root)["disclosure"]["access_tiers"]["changes"]
    assert (change["from"], change["to"]) == (access.TIER_EXCLUDED, access.TIER_READ_WRITE)
    assert change["sample"] == [{"path": kept, "new_path": kept}]
    (root / "_access.yaml").write_text("excluded: [Notes/Insights]\n")  # each layout reads this spelling
    _as_owner(root, lambda owner: None)
    assert walk.run(walk.command("--revert"))["layout"] == "nested"
    assert (root / late).read_bytes() == text
    assert (root / kept).is_file() and access.access_tier(root, kept) == access.TIER_EXCLUDED


@pytest.mark.timeout(230)
def test_a_deleted_page_never_comes_back_with_a_move_and_never_closes_the_way(walk):
    """The product deletes pages before and after a move. Defects: a removal marker written since the move names no place
    in `nested`, so the move back published such a page again when a device had brought it back, also under another file
    name. The refusal that followed named no repair, and the copy in the trash stopped each move without one."""
    root = walk.root
    folder = f"{KB}/Notes/Insights"
    restrict_external(root, f'paths: ["{folder}/**"]')
    _settle_in_store(root)

    def deleted(*paths: str) -> list[str]:
        return sorted(walk.use(delete_file.delete_file, path=path, confirm=True).trash_path for path in paths)

    walk.take_in({f"{folder}/Gone.md": _page_text("Gone")})
    [copy] = deleted(f"{folder}/Gone.md")
    error = walk.refused(walk.command("--apply"), behind_marker=False)
    assert f"name these files, and the move would part the files from them (1): {copy}. Start the service" in error, error
    assert "move the file out of the vault" in error and "choice keep-mine, which removes the page" in error, error
    walk.move_out(copy)
    walk.run(walk.command("--apply"))

    # Two pages are deleted at their new places. One comes back at its old place, the other under another name.
    draft = b"---\nexomem_id: 00000000-0000-4000-8000-000000000933\n" + _page_text("Draft")[4:]
    walk.take_in({"Insights/Withdrawn.md": _page_text("Withdrawn"), "Insights/Draft.md": draft})
    assert not (root / walk.receipt_head()).exists()  # the head still names the old place, and no reconcile runs
    copies = deleted("Insights/Withdrawn.md", "Insights/Draft.md")
    renamed, withdrawn = f"{folder}/First version.md", f"{folder}/Withdrawn.md"
    walk.take_in({renamed: draft, withdrawn: _page_text("Withdrawn")})
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert "after their pages were deleted" in error, error
    assert f"(2): {renamed}; {withdrawn}. Start the service and move each file out of the vault" in error, error
    walk.move_out(renamed, withdrawn)
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert all(copy in error for copy in copies) and "the move would part the files from them (2)" in error, error
    walk.move_out(*copies)
    assert walk.run(walk.command("--revert"))["layout"] == "nested"
    assert not any((root / path).exists() for path in (renamed, withdrawn, f"{folder}/Draft.md", f"{folder}/Gone.md"))
    walk.take_in({f"{folder}/Last.md": _page_text("Last")})
    assert not (root / walk.receipt_head()).exists()
    deleted(f"{folder}/Last.md")
    assert (root / walk.receipt_head()).is_file() and not (root / f"{folder}/Last.md").exists()


@pytest.mark.timeout(230)
def test_restricted_reads_and_recoveries_work_directly_after_a_move(walk):
    """A move takes the receipts along and leaves their head at the old place, as each earlier release did. Defects: the
    product refused that head, so after a move it answered no restricted caller and recovered no restricted page until
    somebody ran a reconcile. `--revert` knew a page by its identity alone, so it brought a page deleted since the move
    back to its folder, and it put a page recovered since the move into the trash again."""
    root = walk.root
    notes, moved = f"{KB}/Notes", "Notes/Harbour"  # a folder of no page type, so a recovery takes a plain note there
    folder = f"{KB}/{moved}"
    delete, recover = delete_file.delete_file, recover_from_trash.recover_from_trash
    restrict_external(root, f'paths: ["{folder}/**"]')
    _settle_in_store(root)
    fourth = _page_text("Fourth", "Amberglass.", identity="00000000-0000-4000-8000-000000000936")
    walk.take_in({
        f"{notes}/First.md": _page_text("First", "Amberglass.", identity="00000000-0000-4000-8000-000000000935"),
        f"{notes}/Second.md": _page_text("Second"),
        f"{folder}/Third.md": _page_text("Third"),
        f"{notes}/Fourth.md": fourth,
    })
    # Everybody may read these two, so their copies in the trash stop no move.
    first, second = [walk.use(delete, path=f"{notes}/{name}.md", confirm=True).trash_path for name in ("First", "Second")]
    walk.use(recover, trash_path=walk.use(delete, path=f"{folder}/Third.md", confirm=True).trash_path)

    def recover_directly_after(action: str, page: str, copy: str, restored: str) -> None:
        head = walk.receipt_head()
        assert (root / head).is_file()
        walk.run(walk.command(action))
        assert walk.receipt_head() == head and not (root / head).exists()
        assert walk.reads(page) == {"owner": page, "external": page}
        assert walk.receipt_head() == head
        assert walk.use(recover, trash_path=copy, restore_path=restored).restored_path == restored
        assert (root / walk.receipt_head()).is_file() and (root / restored).is_file()

    recover_directly_after("--apply", "Alpha.md", first.removeprefix(f"{KB}/"), f"{moved}/First.md")
    withdrawn = walk.use(delete, path="Fourth.md", confirm=True).trash_path
    # An offline device brings back its copies of that page, one of them in the trash of the former managed folder.
    returned, copies = f"{KB}/_trash/Fourth.md", (f"{moved}/Copy A.md", f"{moved}/Copy B.md")
    walk.take_in(dict.fromkeys((returned, *copies), fourth))
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert f"returns to the old place: {'; '.join(copies)}. Start the service and move each file" in error, error
    walk.move_out(*copies)
    recover_directly_after("--revert", ALPHA, second, f"{folder}/Second.md")
    places = (f"{folder}/First.md", first, f"{notes}/Fourth.md", f"{KB}/{withdrawn}", returned)
    assert [(root / path).is_file() for path in places] == [True, False, False, True, True]
    with library_scope():
        found = commands.op_find(root, query="amberglass", mode="keyword", graph=False, rerank=False)
    assert [hit["path"] for hit in found] == [f"{folder}/First.md"]


@pytest.mark.timeout(230)
def test_a_returned_copy_of_a_page_that_still_stands_never_closes_the_way_back(walk):
    """An offline device brings back a page that the move took away, with the same identity. Defects: `--revert` named
    the page at its new place, whose move helps nobody, because the revert finds it by its identity. An owner who then
    deleted the copy with the product got a refusal without a repair, because the copy's removal marker closes the
    place that the page returns to. A file that leaves the vault leaves its page in the store until the owner answers,
    and the refusal for that held item named no answer."""
    root = walk.root
    old, new = f"{KB}/Notes/Insights/Harbour.md", "Insights/Harbour.md"  # the page at the root sorts first
    page = b"---\nexomem_id: 00000000-0000-4000-8000-000000000934\n" + _page_text("Harbour", "The tide ledger.")[4:]
    restrict_external(root, f'paths: ["{KB}/Sources/Articles/**"]')
    _settle_in_store(root)
    _save(root, {old: page})
    walk.run(walk.command("--apply"))
    assert (root / new).is_file()
    walk.take_in({old: page + b"\nSaved on a device that was offline.\n"})
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert f"{old} and {new} cannot both" in error and f"Start the service and give {old} another place" in error, error

    copy = walk.use(delete_file.delete_file, path=old, confirm=True).trash_path
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert f"deleted a copy at {old}, which blocks that place, so {new} cannot go there. Start the service" in error, error
    assert "recover that copy from the trash and run manage_memory operation maintenance.reconcile" in error, error
    assert f"has the same identity, move {new} out first. At the end, put the same file back to the same path" in error, error

    # The copy has the page's identity, so its recovery needs those last sentences of the repair.
    recover = recover_from_trash.recover_from_trash
    with pytest.raises(recover_from_trash.RecoverError) as refused:
        walk.use(recover, trash_path=copy)
    assert f"another corpus owner: {new}" in refused.value.reason, refused.value.reason
    walk.move_out(new)
    returned = walk.use(recover, trash_path=copy).restored_path
    walk.hold_gone(returned)
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert f"Resolve the held item {returned} before relayout. Its file is gone" in error, error
    assert "keep-mine removes the page, and keep-store writes its file back" in error, error
    walk.keep_mine()
    walk.take_in({new: page})
    assert walk.run(walk.command("--revert"))["layout"] == "nested"
    assert (root / old).read_bytes() == page


@pytest.mark.timeout(230)
def test_a_file_that_the_store_does_not_hold_never_locks_the_vault(walk):
    """The same table. Defect: the plan did not see such a file, and the check after the commit counted it. Both
    commands then stopped behind the marker, and their message named no file."""
    root = walk.root
    text = _page_text("Manual", "Saved in another program.")

    def save(*paths: str) -> None:
        for path in paths:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(text)

    # No store row proves a file outside the managed folder, so the marker states the scopes that the plan read.
    kept, removed, added = "Reference/Manual.md", "Reference/Old manual.md", "Reference/New manual.md"
    save(kept, removed)
    restrict_external(root, f'paths: ["{KB}/Sources/Articles/**", "Reference/**"]')
    _settle_in_store(root)
    _as_owner(root, lambda owner: write.commit(owner, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "Read the pages outside the managed folder", refresh=(kept, removed),
    )))
    moved = plan(root).moved
    page, binary = f"{KB}/Notes/Insights/Late.md", f"{KB}/Notes/late.bin"
    new_page, new_binary = "Insights/Late.md", "Notes/late.bin"

    # Before the marker the command names each file, and the service that takes them in can start.
    save(page, binary)
    error = walk.refused(walk.command("--apply"), behind_marker=False)
    assert f"does not hold these files (2): {page}; {binary}. Start the service" in error, error
    walk.put_aside(page)
    walk.put_aside(binary)

    # Behind the marker, each file that the command names has a repair that needs no service.
    apply = walk.command("--apply")
    forward = walk.stop_after(store_change, "land", apply)
    save(new_page, new_binary, page, added)
    walk.put_aside(removed)
    closed = root / min(new for new in moved.values() if new.endswith(".md") and "/" in new)
    closed.parent.mkdir(parents=True, exist_ok=True)
    closed.parent.chmod(0o555)
    error = walk.refused(walk.command("--apply"), behind_marker=True)
    assert "Finish projecting " in error and "let this user write to that file and its folder" in error, error
    closed.parent.chmod(0o755)
    policy = (root / KB / "_Governance/scopes/secret.yaml").read_bytes()
    (root / KB / "_Governance/scopes/secret.yaml").write_bytes(policy + b"# Saved in another program.\n")
    error = walk.refused(walk.command("--apply"), behind_marker=True)
    assert "_Governance/scopes/secret.yaml is not as relayout --plan read it. Put it back" in error, error
    (root / "_Governance/scopes/secret.yaml").write_bytes(policy)
    save(ALPHA)
    error = walk.refused(walk.command("--apply"), behind_marker=True)
    assert f"{ALPHA} is again at the place that the relayout took it from. Move it out" in error, error
    walk.put_aside(ALPHA)

    # The store holds no bytes of a binary. A copy at the old place can be the only good one, so nothing says to delete it.
    (root / DIAGRAM).parent.mkdir(parents=True, exist_ok=True)
    (root / moved[DIAGRAM]).rename(root / DIAGRAM)
    walk.edit(DIAGRAM)
    error = walk.refused(walk.command("--apply"), behind_marker=True)
    assert f"{moved[DIAGRAM]} does not hold the recorded bytes" in error and "Do not delete it" in error, error
    assert "out of the vault, then run" not in error, error
    (root / DIAGRAM).rename(root / moved[DIAGRAM])

    # The other files change nothing that the move proved, so it ends and reports them.
    finished = walk.run(walk.command("--apply"))
    (root / moved[DIAGRAM]).write_bytes(DIAGRAM_BYTES)
    assert finished["operation"] == forward.operation
    assert finished["files_not_placed"]["sample"] == [new_page, page, new_binary, added]
    assert finished["files_gone"]["sample"] == [removed]
    assert {(root / path).read_bytes() for path in (new_page, new_binary, page, added)} == {text}
    verify_it = [*apply[:6], "--verify"]
    assert f"the service did not read them yet (3): {new_page}; {page}; {added}. Move them out" in walk.refused(
        verify_it, behind_marker=False,
    )
    walk.put_aside(new_page)
    walk.put_aside(page)
    walk.put_aside(added)
    assert walk.run(verify_it)["files_not_placed"]["sample"] == [new_binary]

    # The same for a move back, where `page` is a file that a device brought to its place from before the move.
    save(page)
    error = walk.refused(walk.command("--revert"), behind_marker=False)
    assert f"does not hold these files (2): {page}; {new_binary}. Start the service" in error, error
    walk.put_aside(new_binary)
    walk.put_aside(page)
    walk.stop_after(store_change, "finish_projection", walk.command("--revert"))
    save(moved[ALPHA], new_page, added)
    walk.put_aside(kept)
    error = walk.refused(walk.command("--revert"), behind_marker=True)
    assert f"{moved[ALPHA]} is again at the place that the relayout took it from. Move it out" in error, error
    walk.put_aside(moved[ALPHA])
    back = walk.run(walk.command("--revert"))
    assert (back["layout"], back["files_not_placed"]["sample"], back["files_gone"]["sample"]) == (
        "nested", [new_page, added], [kept],
    )

    # A file that keeps an area folder at the vault root blocks the next move, so the result names that folder.
    assert "stay at the vault root: Insights." in back["root_entries"]
    assert "Move the existing Insights" in walk.refused(walk.command("--apply"), behind_marker=False)


@pytest.mark.timeout(140)
def test_the_relayout_verify_refuses_lineage_that_it_cannot_prove(vault, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    _cite_a_classed_page(vault, "relationship")
    flags = _relayout_flags(vault, tmp_path, capsys)

    def refusal(damage: str, *values) -> str:
        with connection.open_writer(store_path(vault), lease_check=lambda: True) as handle, handle.transaction() as tx:
            assert tx.execute(damage, values).rowcount > 0
        assert cli.main([*flags, "--verify"]) == 1
        return capsys.readouterr().err

    with closing(connection.open_reader(store_path(vault), governed=False)) as store:
        (file, row), = store.execute(
            "SELECT min(key) FILTER (WHERE key LIKE '/binary/%'), min(key) FILTER (WHERE key LIKE '/row/%') "
            "FROM sensitivity_items WHERE retired = 0"
        )
    owed = refusal("INSERT INTO sensitivity_owed(key) VALUES (?), (?), (?)", MOVED_SCAN, file, row)
    assert '"table":"sensitivity_items"' in owed, owed
    assert all(name in owed for name in (MOVED_SCAN, file.removeprefix("/binary/"), '"record ')), owed
    lost = refusal(
        "DELETE FROM sensitivity_support WHERE item_id IN (SELECT item_id FROM sensitivity_items WHERE key = ?)",
        MOVED_SUMMARY,
    )
    assert "RELAYOUT_CLASS_LOST" in lost and MOVED_SUMMARY in lost, lost


@pytest.mark.timeout(60)
def test_a_class_that_a_removal_still_awaits_reaches_the_new_name_of_its_path(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a removal that waited for the store thread kept the old names only, so its class did not reach a page
    whose link the relayout had rewritten."""
    scan, visit, walk, follow_up, tide = (
        f"{KB}/Notes/{title}.md" for title in ("Scan", "Visit", "Walk", "Follow-up", "Tide")
    )

    def cite(title: str, path: str) -> bytes:
        return _page_text(title, f"## Relations\n\n- cites [[{path.removesuffix('.md')}]]")

    def commit(why: str, *puts, **change) -> None:
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, why, puts=tuple(write.PagePut(*put) for put in puts), **change,
        ))

    def settle() -> None:
        assert not projector.drain(stored, writer)
        derivation.drain(stored, writer)
        derive_what_is_owed(stored, writer)

    commit("Add the pages.", (scan, _page_text("Scan", label="health")), (visit, _page_text("Visit")),
           (follow_up, cite("Follow-up", visit)))
    settle()
    assert sensitivity_lineage.page_classes(stored, follow_up) == ()
    with monkeypatch.context() as paused:
        # Two saves wait for indexing, so the removal cannot tell yet which class the cited page brings.
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        commit("Cite the scan.", (visit, cite("Visit", scan)), (tide, _page_text("Tide")))
        commit("Remove the visit.", deletes=(write.PageDelete(visit),))
        commit("Reuse its path.", (visit, _page_text("Walk")))
    with read.snapshot(stored) as view:
        revision = view.revision
    nested = kbdir.Managed(layout.Layout.NESTED)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Name the file after its title.", moves=(write.PageMove(visit, walk),),
        puts=(write.PagePut(follow_up, cite("Follow-up", walk)),),
    ), layout_transfer=write.LayoutTransfer(nested, nested, revision, {visit: walk}))
    settle()

    assert sensitivity_lineage.page_classes(stored, follow_up) == ("health",)


@pytest.mark.timeout(290)
def test_a_relayout_and_its_revert_keep_relations_that_name_a_path(vault, tmp_path, monkeypatch, capsys):  # noqa: F811
    """Defects: a typed relation that names a missing page by its path made `--verify` refuse a correct move. A path
    without brackets in a relation field kept the old folder, so the move lost its edge, or passed when it named an
    attachment, or a heading of its page. Two entries whose places read alike once dots join them stopped the move."""
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    walk = _Walk(vault, tmp_path, monkeypatch, capsys)
    insights, chart = f"{KB}/Notes/Insights", f"{KB}/Evidence/files/tide chart.pdf"

    def note(title: str, body: str = "", front: str = "") -> bytes:
        return _page_text(title, body).replace(b"type: note\n", f"type: insight\n{front}".encode())

    pages = {
        f"{insights}/Tide.md": note("Tide"),
        **{f"{insights}/Gone {number}.md": note(f"Gone {number}", f"## Relations\n\n- supports [[{link}]]\n\nSee [[{link}]].")
           for number, link in enumerate((f"{insights}/Missing", "Notes/Insights/Missing", "Missing"))},
        f"{insights}/Plain.md": note("Plain", front=(
            f"sources:\n  - {insights}/Tide.md\n  - '{insights}/Tide'\n  - Notes/Insights/Tide.md\n  - {insights}/Missing.md\n"
            f"  - https://example.com/tide\n  - '{insights}/Tide.md#Crew'\n  - 'Notes/Insights/Tide#Crew'\n"
            f"  - tide.table: {insights}/Tide.md\n    tide:\n      table: {insights}/Plain.md\nevidence: {chart}\n"
        )),
        f"{insights}/Chart.md": note(
            "Chart", f"See [[{chart}]].\n\n## Relations\n\n- supports [[{chart}]]", f"evidence:\n  - '[[{chart}]]'\n",
        ),
    }
    for path, text in {**pages, chart: b"%PDF-1.4 chart"}.items():
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_bytes(text)
    build_indexes(vault)
    assert migrate_apply(vault) == 0, capsys.readouterr().err
    _settle_in_store(vault)

    draft = plan(vault)
    moved = draft.moved
    flags = [*walk.command("--apply"), "--preview-digest", draft.preview_digest or ""]
    walk.run(flags)
    layout.bind(vault)
    assert walk.run([*flags[:6], "--verify"])["status"] == "verified"
    plain, _body, _block = vault_module.parse_frontmatter((vault / moved[f"{insights}/Plain.md"]).read_text())
    tide = moved[f"{insights}/Tide.md"]
    assert plain["evidence"] == moved[chart]
    assert plain["sources"] == [
        tide, tide.removesuffix(".md"), tide, f"{insights}/Missing.md", "https://example.com/tide",
        f"{tide}#Crew", f"{tide.removesuffix('.md')}#Crew",
        {"tide.table": tide, "tide": {"table": moved[f"{insights}/Plain.md"]}},
    ]

    back = plan(vault, "nested")
    revert = [*walk.command("--revert"), "--preview-digest", back.preview_digest or ""]
    walk.run(revert)
    layout.bind(vault)
    assert {path: (vault / path).read_bytes() for path in pages} == pages
    assert walk.run([*revert[:6], "--verify"])["status"] == "verified"
