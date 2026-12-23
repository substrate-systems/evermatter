"""The relayout plan over a store-mode vault: it reads the store's pages, never the deleted files.

The vault is the migration suite's generated vault with the nested relayout fixture written into
it, with its scopes, access file and collection pages, and moved into store mode by
`store-mode migrate`. The plan of the same vault, read as files before their projections go, is
the reference.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing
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
from test_sensitivity_lineage import withheld_from_external
from test_vault_store_migration import (  # noqa: F401
    ALPHA,
    BETA,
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
    commands,
    extraction_parts,
    find,
    layout,
    memory_refs,
    records,
    relayout_record,
    reserved_paths,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import admission, authority, capability, connection, replica
from evermatter.collection_store.connection import store_path
from evermatter.governance.principal import library_scope, request_scope
from evermatter.relayout import journal, plan, preflight, store_change, verify
from evermatter.vault_store import (
    derivation,
    mode,
    ownership,
    projector,
    read,
    rederive,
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


@pytest.mark.timeout(140)
def test_a_pending_store_move_resumes_without_a_second_commit(stored, writer, tmp_path):  # noqa: F811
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
    store_change.settle(writer)
    draft = plan(stored)
    assert any(edit.page == work and edit.old == f"{original_link}|the tide table" for edit in draft.collection_links.edits)
    (scope,) = draft.disclosure.scopes
    assert scope.before == scope.after > 0
    marker_before = authority.read_marker(stored)
    original_authority = authority.parse_marker(stored, marker_before)
    backup = tmp_path / "backup.sqlite3"
    with read.snapshot(stored) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)
        pending = journal.Pending.create(stored, draft.current, draft.target, snapshot.revision)
    assert draft.preview_digest is not None
    with pytest.raises(OpError, match="no longer matches") as stale:
        store_change.land(writer, draft, backup, reason="test relayout", preview_digest="stale preview")
    assert stale.value.code == "POINTER_PREVIEW_REQUIRED"
    assert journal.load(stored) is None
    assert read.current_revision(stored) == pending.basis
    journal.write_new(stored, pending, writer.handle.require_write_authority)

    with pytest.raises(layout.LayoutError, match="relayout still needs to finish"):
        layout.of(stored)
    assert store_change.land(writer, draft, backup, reason="test relayout", preview_digest=draft.preview_digest) == pending
    assert store_change.land(writer, None, None, reason="test resume") == pending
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
    with pytest.raises(OpError, match="proven source collection marker") as source_changed:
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
        store_change.settle(owner)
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
        store_change.settle(owner)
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
    """Six abrupt exits over one move prove recovery under fresh leases at each persisted boundary."""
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
    with pytest.raises(OpError, match="Resolve the placement of Notes/index.md"):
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
        store_change.settle(owner)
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

    def settle(_session, _token, owner):
        settle_generated_collection(root, owner)
        if change is not None:
            write.commit(owner, write.StoreChange(
                write.Origin.GOVERNED, "Connect the observations.", puts=puts, relationship_change=change,
            ))
        assert not projector.drain(root, owner)
        assert not derivation.drain(root, owner).failed
        store_change.settle(owner)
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
    with closing(connection.open_reader(store_path(root), governed=False)) as store:
        return set(store.execute(
            "SELECT source_path, fragment FROM graph_unit_links "
            "WHERE fragment = '^old-lamp' AND resolution = 'unit'"
        ).fetchall())


def _relate_three_pages(root: Path, variant: str) -> None:
    """Alpha, Beta and Gamma in a store-mode vault, with the stored relationships that `variant` names.

    "chain" runs from Alpha through Beta to Gamma and names Gamma once more as a whole page. "lost" gives Gamma
    one relationship, whose target unit its page does not hold. "alias" gives Beta an identity and an earlier
    reference to its unit, and adds a relation from Gamma through that reference in the same commit.
    """
    beta_id = memory_refs.new_id() if variant == "alias" else None
    beta = (root / BETA).read_text() + "\n- [rule] Light the lamp. ^lamp\n"
    if beta_id is not None:
        beta, _ = memory_refs.add_id_to_markdown(beta, beta_id)
    (root / ALPHA).write_text((root / ALPHA).read_text() + "\n- [rule] Check the tide. ^tide\n")
    (root / BETA).write_text(beta)
    (root / GAMMA).write_text("---\ntitle: Gamma\ntype: note\n---\n# Gamma\n\n- [rule] Ring the bell. ^bell\n")
    beta_ref = memory_refs.memory_ref(beta_id) if beta_id is not None else None
    identities = [
        relationships.UnitIdentity("tide-id", ALPHA, "tide"),
        relationships.UnitIdentity("lamp-id", BETA, "lamp", beta_ref),
        relationships.UnitIdentity("bell-id", GAMMA, "bell"),
    ]
    added = [relationships.Relationship("link-id", "tide-id", "supports", "lamp-id")]
    aliases = ()
    if variant == "chain":
        added += [
            relationships.Relationship("next-id", "lamp-id", "supports", "bell-id"),
            relationships.Relationship("page-link", "tide-id", "refines", target_page_path=GAMMA),
        ]
    elif variant == "lost":
        identities.append(relationships.UnitIdentity("gone-id", BETA, "gone"))
        added.append(relationships.Relationship("gone-link", "bell-id", "supports", "gone-id"))
    else:
        aliases = (unit_anchors.AliasRebinding(f"{beta_ref}#old-lamp", before=None, after="lamp-id"),)
    build_indexes(root)
    assert migrate_apply(root) == 0
    # A relation lands through an earlier reference only when its page is derived after the store holds the alias.
    follow = b"\n## Claim\n- category: rule\n- id: follow\n- relations: supports: [[Beta#^old-lamp]]\n"
    puts = (write.PagePut(GAMMA, (root / GAMMA).read_bytes() + follow),) if aliases else ()
    _settle_in_store(root, relationships.Change(
        actor="owner", identities=tuple(identities), added=tuple(added), aliases=aliases,
    ), puts)


@pytest.mark.timeout(230)
@pytest.mark.parametrize(("variant", "expected"), [
    ("chain", [("link-id", ALPHA, BETA), ("next-id", BETA, GAMMA), ("page-link", ALPHA, GAMMA)]),
    ("lost", [("link-id", ALPHA, BETA)]),
    ("alias", [("link-id", ALPHA, BETA)]),
], ids=["a chain and a page target", "a lost target unit", "a unit alias"])
def test_a_relayout_and_its_revert_keep_stored_relationships(
    vault, tmp_path, monkeypatch, capsys, variant, expected,  # noqa: F811
):
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    _relate_three_pages(vault, variant)
    nested = [(f"stored:{link}", source, target) for link, source, target in expected]
    through_alias = {(GAMMA, "^old-lamp")} if variant == "alias" else set()
    assert _stored_edges(vault) == nested
    assert _alias_landings(vault) == through_alias
    answered = _supporting(vault)

    flags = _relayout_flags(vault, tmp_path, capsys)

    assert _stored_edges(vault) == [(key, _moved(source), _moved(target)) for key, source, target in nested]
    assert _alias_landings(vault) == {(_moved(source), anchor) for source, anchor in through_alias}
    assert _supporting(vault) == sorted(_moved(path) for path in answered)
    assert cli.main([*flags, "--verify"]) == 0, capsys.readouterr().err
    capsys.readouterr()

    back = _relayout_flags(vault, tmp_path, capsys, revert=True)

    assert _stored_edges(vault) == nested
    assert _supporting(vault) == answered
    assert cli.main([*back, "--verify"]) == 0, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out)["status"] == "verified"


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
    the CLI flags that resume it, once the dead owner's lease has expired."""
    backup = tmp_path / "before the stop.sqlite3"
    flags = _backed_up(root, backup)
    capsys.readouterr()
    digest = planned(capsys, root).get("preview_digest")

    def interrupt(_session, _token, owner):
        store_change.land(owner, plan(root), backup, reason="Move the generated vault", preview_digest=digest)
        return {"status": "interrupted"}

    with library_scope():
        assert admission.store_mode_route(root, "relayout", interrupt)["lease_reason"] == "RELAYOUT_HANDOFF_PENDING"
    client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    _until(lambda: (client.status().expires_at or 0) < time.time(), seconds=30)
    capsys.readouterr()
    return flags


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
        monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", SHORT_LEASE_TTL)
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


@pytest.mark.timeout(140)
@pytest.mark.parametrize(("refusal", "damage"), [
    ('"table":"sensitivity_support"',
     "DELETE FROM sensitivity_support WHERE item_id IN "
     "(SELECT item_id FROM sensitivity_items WHERE key = 'Insights/Summary.md')"),
    ('"table":"sensitivity_items"', "INSERT INTO sensitivity_owed(key) VALUES ('Insights/Summary.md')"),
], ids=["a lost class", "a page whose lineage is owed"])
def test_the_relayout_verify_refuses_lineage_that_it_cannot_prove(
    vault, tmp_path, monkeypatch, capsys, refusal, damage,  # noqa: F811
):
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    _cite_a_classed_page(vault, "relationship")
    flags = _relayout_flags(vault, tmp_path, capsys)
    with connection.open_writer(store_path(vault), lease_check=lambda: True) as handle, handle.transaction() as tx:
        assert tx.execute(damage).rowcount > 0

    assert cli.main([*flags, "--verify"]) == 1
    error = capsys.readouterr().err
    assert refusal in error, error
