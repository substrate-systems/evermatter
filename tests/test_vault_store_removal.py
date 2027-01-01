"""One commit removes a Source for good, and nothing brings it back (OpenSpec remove-saved-source, D3 and D5).

The vault is the migration suite's generated vault in store mode, with the writer bound as the store thread binds it.
"""

from __future__ import annotations

import hashlib
import threading
import time

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_importer import importing  # noqa: F401
from test_vault_store_migration import (  # noqa: F401
    build_indexes,
    migrate_apply,
    rollback_apply,
    vault,
)
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_served import QUOKKA, call, store_thread, worker_writes
from test_vault_store_write_path import revision, served, store_rows  # noqa: F401

from evermatter import lexstore, save_route, write_intake, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview
from evermatter.collection_store.writer import CollectionWriter
from evermatter.vault_store import derivation, projector, relationships, removal, write

ID = "5b1b0f43-8a51-4a39-9b7e-0d7a6f2f1c11"
SOURCE = "Knowledge Base/Sources/Articles/2026-01-02-tidal-notes.md"
ORIGINAL = "Knowledge Base/Sources/Articles/tidal-notes.pdf"
CITING = "Knowledge Base/Notes/Tide review.md"
ADDRESS = "https://example.org/tidal-notes"
PDF = b"%PDF-1.4 tidal notes"
SOURCE_TEXT = (
    f"---\ntitle: Tidal notes\ntype: source\nexomem_id: {ID}\nurl: {ADDRESS}\n---\n# Tidal notes\n\n"
    "- [claim] The marigold gauge reads low. ^gauge\n"
).encode()
CITING_TEXT = b"---\ntitle: Tide review\ntype: note\n---\n# Tide review\n\n- [rule] Compare [[2026-01-02-tidal-notes]]. ^rule\n"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def save(writer, *puts, binaries=(), origin=write.Origin.GOVERNED, **more):  # noqa: F811
    return write.commit(writer, write.StoreChange(
        origin, "test", puts=tuple(write.PagePut(rel, raw) for rel, raw in puts),
        binaries=tuple(write.BinaryRecord(rel, sha(raw), len(raw)) for rel, raw in binaries), **more,
    ))


def confirmed(**changes):
    fields = {
        "reference": f"evermatter://memory/{ID}", "pages": {SOURCE: sha(SOURCE_TEXT)}, "originals": {ORIGINAL: sha(PDF)},
        "addresses": (ADDRESS,),
    }
    return removal.Confirmed(**{**fields, **changes})


def add_source(root, writer):  # noqa: F811
    """A Source with an original, its own unit, and a page that cites it and supports its unit."""
    (root / ORIGINAL).parent.mkdir(parents=True, exist_ok=True)
    (root / ORIGINAL).write_bytes(PDF)
    save(writer, (SOURCE, SOURCE_TEXT), (CITING, CITING_TEXT), binaries=((ORIGINAL, PDF),),
         relationship_change=relationships.Change(
             "owner",
             identities=(relationships.UnitIdentity("gauge-id", SOURCE, "gauge", f"exomem://memory/{ID}"),
                         relationships.UnitIdentity("rule-id", CITING, "rule")),
             added=(relationships.Relationship("edge-id", "rule-id", "supports", "gauge-id"),),
         ))
    derivation.drain(root.resolve(), writer)


@pytest.fixture
def source(served, writer):  # noqa: F811
    add_source(served, writer)
    return served


def test_the_commit_takes_the_rows_that_an_ordinary_delete_keeps(source, writer):  # noqa: F811
    """Defect: the unit, the relationship and its history outlive the page, so a later page at the path inherits them."""
    before = revision(source)
    removal.remove(source, confirmed())

    for table, column in (
        ("store_pages", "path"), ("store_unit_ids", "parent_path"), ("identities", "path"), ("store_path_keys", "path"),
    ):
        assert store_rows(source, f"SELECT 1 FROM {table} WHERE {column} = ?", SOURCE) == []
    assert store_rows(source, "SELECT 1 FROM store_binaries WHERE path = ?", ORIGINAL) == []
    assert store_rows(source, "SELECT id FROM store_relationships") == []
    assert store_rows(source, "SELECT relationship_id FROM store_relationship_history") == []
    # The citing page keeps its text and its own unit; its projected file is written again without the relationship.
    assert store_rows(source, "SELECT body FROM store_pages WHERE path = ?", CITING) == [(CITING_TEXT,)]
    assert store_rows(source, "SELECT id FROM store_unit_ids") == [("rule-id",)]
    assert store_rows(source, "SELECT operation FROM store_projection_queue WHERE path = ?", CITING) == [("write",)]
    marker = removal.find(writer.connection, f"exomem://memory/{ID}")
    assert (marker.state, marker.revision, marker.returned) == (removal.PURGING, before + 1, False)
    keys = {kind for (kind,) in store_rows(source, "SELECT kind FROM store_removal_keys")}
    assert keys == {"path", "page", "original", "address", "reference"}


def test_an_original_that_another_record_holds_gets_no_key(source, writer):  # noqa: F811
    """Defect: the removal of one Source blocks the bytes that another Source still keeps."""
    twin = "Knowledge Base/Sources/Articles/copy.pdf"
    save(writer, binaries=((twin, PDF),))

    removal.remove(source, confirmed())

    assert store_rows(source, "SELECT 1 FROM store_removal_keys WHERE kind = 'original'") == []
    assert not removal.returned_binary(writer.connection, sha(PDF))


def test_a_set_that_changed_after_it_was_shown_removes_nothing(source, writer):  # noqa: F811
    """Defect: the person confirms one set and the commit deletes another."""
    save(writer, (SOURCE, SOURCE_TEXT + b"\nA later line.\n"))
    before = revision(source)

    with pytest.raises(OpError) as changed:
        removal.remove(source, confirmed())
    assert changed.value.code == removal.CODE_CHANGED

    grown = confirmed(pages={SOURCE: sha(SOURCE_TEXT + b"\nA later line.\n")})
    with pytest.raises(OpError) as larger:
        removal.remove(source, grown, reread=lambda tx: confirmed(pages={**grown.pages, CITING: sha(CITING_TEXT)}))
    assert larger.value.code == removal.CODE_CHANGED
    assert revision(source) == before
    assert not removal.present(writer.connection)


def test_a_stop_inside_the_commit_leaves_the_source_whole(source, writer, monkeypatch):  # noqa: F811
    """Defect: the pages go and no marker says that work is left, or the marker stands beside a Source that stays."""
    before = store_rows(source, "SELECT path, body FROM store_pages ORDER BY path")
    real = removal.record

    def stop(*arguments):
        real(*arguments)
        raise KeyboardInterrupt

    monkeypatch.setattr(removal, "record", stop)
    with pytest.raises(KeyboardInterrupt):
        removal.remove(source, confirmed())

    assert store_rows(source, "SELECT path, body FROM store_pages ORDER BY path") == before
    assert len(store_rows(source, "SELECT id FROM store_relationships")) == 1
    assert store_rows(source, "SELECT 1 FROM store_removals") == []


def test_an_unfinished_governed_deletion_refuses_the_removal(source, writer, monkeypatch):  # noqa: F811
    """Defect: the removal takes a page that a governed deletion still has to settle, which then stays open for good."""
    from evermatter.governance import lifecycle

    item = {"source_path": SOURCE, "trash_path": "Knowledge Base/_trash/x.md"}
    markers = [(None, {"operation": "deletion", "state": "pending", "manifest": [item]})]
    monkeypatch.setattr(lifecycle, "_iter_tombstones", lambda _root: markers)
    with pytest.raises(OpError) as open_:
        removal.remove(source, confirmed())
    assert open_.value.code == removal.CODE_OPEN
    markers[0][1]["state"] = "committed"
    removal.remove(source, confirmed())


# -------------------------------------------------------------------------------------------------- the doors


@pytest.mark.parametrize("rel, raw", [
    (SOURCE, SOURCE_TEXT),
    ("Knowledge Base/Notes/Moved elsewhere.md", SOURCE_TEXT),
    (SOURCE.replace("tidal-notes", "Tidal-Notes"), SOURCE_TEXT + b"\nEdited since.\n"),
    ("Knowledge Base/Notes/Moved elsewhere.md", SOURCE_TEXT + b"\nEdited since.\n"),
])
def test_an_outside_copy_of_a_removed_page_is_refused(source, writer, rel, raw):  # noqa: F811
    """Defect: a sync tool brings the page back, under a new name, in other letters or edited, and the store adopts it."""
    removal.remove(source, confirmed())
    for origin in (write.Origin.OUTSIDE_EDITOR, write.Origin.MIGRATION):
        with pytest.raises(removal.SourceRemoved):
            save(writer, (rel, raw), origin=origin)
    with pytest.raises(removal.SourceRemoved):
        save(writer, binaries=((ORIGINAL.replace("tidal", "other"), PDF),), origin=write.Origin.OUTSIDE_EDITOR)


def test_another_file_at_the_removed_path_is_an_ordinary_page(source, writer):  # noqa: F811
    """Defect: the path alone blocks a file that has nothing to do with the removed Source."""
    removal.remove(source, confirmed())
    other = b"---\ntitle: Tidal notes\ntype: note\n---\n# Tidal notes\n\nMy own words.\n"
    save(writer, (SOURCE, other), origin=write.Origin.OUTSIDE_EDITOR)
    assert store_rows(source, "SELECT body FROM store_pages WHERE path = ?", SOURCE) == [(other,)]


@pytest.mark.parametrize("rel", [SOURCE, "Knowledge Base/Sources/Articles/saved-again.md"])
def test_the_same_thing_with_a_new_reference_goes_in_from_every_door(source, writer, importing, rel):  # noqa: F811
    """Defect: the match by the old reference also refuses what the owner saved again on purpose, which has its own."""
    project(source, writer)
    removal.remove(source, confirmed())
    project(source, writer)
    again = SOURCE_TEXT.replace(ID.encode(), b"0d9f4f5e-5d0e-4c39-8d7c-3a1c4c1f2a77")
    on_disk(source, rel, again)
    report = importing.sweep()
    assert (report.returned, report.imported) == ([], [rel])
    save(writer, (rel, again + b"\nA line of my own.\n"))
    assert store_rows(source, "SELECT exomem_id FROM identities WHERE path = ?", rel) == [
        ("0d9f4f5e-5d0e-4c39-8d7c-3a1c4c1f2a77",)]


def test_a_page_that_the_store_holds_can_still_be_edited(source, writer):  # noqa: F811
    """Defect: a page copied the Source's reference before the removal, and each later edit of it counts as a return."""
    copy = SOURCE_TEXT + b"\nMy copy.\n"
    save(writer, ("Knowledge Base/Notes/My copy.md", copy))
    removal.remove(source, confirmed())
    save(writer, ("Knowledge Base/Notes/My copy.md", copy + b"\nEdited.\n"), origin=write.Origin.OUTSIDE_EDITOR)
    assert store_rows(source, "SELECT body FROM store_pages WHERE path = 'Knowledge Base/Notes/My copy.md'") == [
        (copy + b"\nEdited.\n",)]


@pytest.mark.parametrize("change", [
    {"puts": ((SOURCE, b"---\ntitle: Tidal notes\n---\nAgain.\n"),)},
    {"puts": (("Knowledge Base/Sources/Articles/new-name.md", f"---\nurl: {ADDRESS}\n---\nAgain.\n".encode()),)},
    {"binaries": (("Knowledge Base/Sources/Articles/new-name.pdf", PDF),)},
])
def test_a_save_accepted_before_the_removal_is_refused_and_a_later_one_is_kept(source, writer, change):  # noqa: F811
    """Defect: a queued save brings the Source back after its removal, or the owner can never save the thing again."""
    accepted_at = time.time()
    removal.remove(source, confirmed())
    puts, binaries = change.get("puts", ()), change.get("binaries", ())

    with removal.accepted(accepted_at), pytest.raises(removal.SourceRemoved):
        save(writer, *puts, binaries=binaries)
    with removal.accepted(time.time()):
        save(writer, *puts, binaries=binaries)
    # The change of mind retires the key, so the same content also passes from outside.
    save(writer, *((rel, raw + b"\n") for rel, raw in puts), binaries=binaries, origin=write.Origin.OUTSIDE_EDITOR)


def test_a_job_that_started_before_the_removal_files_nothing(source, writer):  # noqa: F811
    """Defect: a comments job files a page that no key names, because only its address ties it to the Source."""
    started = time.time()
    removal.remove(source, confirmed())
    discussion = ("Knowledge Base/Sources/Discussions/tidal.md", b"---\ntitle: Discussion\n---\nFirst!\n")
    with removal.accepted(started, address=ADDRESS), pytest.raises(removal.SourceRemoved):
        save(writer, discussion)
    with removal.accepted(started, address="https://example.org/other"):
        save(writer, discussion)


# -------------------------------------------------------------------------------------------------- a file that returns


def project(source, writer):  # noqa: F811
    return projector.Projector(source, run=lambda work: work(writer)).run_pass()


def on_disk(source, rel, raw):
    (source / rel).parent.mkdir(parents=True, exist_ok=True)
    (source / rel).write_bytes(raw)


def indexed(source, rel):
    return store_rows(source, "SELECT path FROM pages WHERE path = ?", rel)


@pytest.mark.parametrize("rel, raw", [
    (SOURCE, SOURCE_TEXT),
    (SOURCE.replace("tidal-notes", "Tidal-Notes"), SOURCE_TEXT + b"\nEdited since.\n"),
    (ORIGINAL, PDF),
    ("Outside/Tidal notes.md", SOURCE_TEXT),
    ("Knowledge Base/Notes/Moved elsewhere.md", SOURCE_TEXT + b"\nEdited since.\n"),
    ("Outside/Moved elsewhere.md", SOURCE_TEXT + b"\nEdited since.\n"),
])
def test_a_file_that_returns_is_reported_and_not_adopted(source, writer, importing, rel, raw):  # noqa: F811
    """Defect: a sync tool brings the file back and the sweep imports it, makes it searchable, writes a page for an
    original, or ignores it silently because its bytes are Evermatter's own."""
    project(source, writer)
    removal.remove(source, confirmed())
    project(source, writer)
    assert not (source / SOURCE).exists()
    (source / ORIGINAL).unlink(missing_ok=True)
    assert removal.returned_files(source) == []

    on_disk(source, rel, raw)
    report = importing.sweep()

    assert (report.returned, report.imported, report.held, report.unjudged) == ([rel], [], [], {})
    assert store_rows(source, "SELECT path FROM store_pages WHERE path IN (?, ?)", rel, f"{rel}.md") == []
    assert indexed(source, rel) == []
    assert removal.markers(writer.connection)[0].returned
    assert rel not in str(store_rows(source, "SELECT reference, returned FROM store_removals"))
    assert [file.path for file in removal.returned_files(source)] == [rel]
    assert (source / rel).read_bytes() == raw


def test_an_outside_note_that_only_cites_a_removed_source_is_adopted(source, writer, importing):  # noqa: F811
    """Defect: treating a mentioned Source reference as the note's own identity blocks an unrelated note."""
    project(source, writer)
    removal.remove(source, confirmed())
    project(source, writer)
    rel = "Knowledge Base/Notes/Independent observation.md"
    raw = (f"---\ntitle: Independent observation\ntype: note\n---\n"
           f"# Independent observation\n\nSee evermatter://memory/{ID}.\n").encode()
    on_disk(source, rel, raw)

    report = importing.sweep()
    derivation.drain(source.resolve(), writer)

    assert rel in report.imported and rel not in report.returned
    assert store_rows(source, "SELECT body FROM store_pages WHERE path = ?", rel) == [(raw,)]
    assert indexed(source, rel) == [(rel,)]


def test_the_owner_deletes_a_returned_file_only_as_it_was_shown(source, writer, importing):  # noqa: F811
    """Defect: the choice deletes a file that the person changed after it was shown, or any file that a caller names."""
    project(source, writer)
    removal.remove(source, confirmed())
    project(source, writer)
    on_disk(source, SOURCE, SOURCE_TEXT)
    importing.sweep()
    (shown,) = removal.returned_files(source)

    on_disk(source, SOURCE, SOURCE_TEXT + b"\nMy own line.\n")
    with pytest.raises(OpError):
        removal.delete_returned(source, shown)
    with pytest.raises(OpError):
        removal.delete_returned(source, removal.Returned(CITING, sha((source / CITING).read_bytes())))
    assert (source / SOURCE).exists() and (source / CITING).exists()

    on_disk(source, SOURCE, SOURCE_TEXT)
    removal.delete_returned(source, shown)
    assert not (source / SOURCE).exists()
    assert not removal.markers(writer.connection)[0].returned


def test_a_returned_file_outside_the_pages_can_be_kept_too(source, writer, importing):  # noqa: F811
    """Defect: the kept file still carries the old reference, so the next sweep reports it again, for ever."""
    project(source, writer)
    removal.remove(source, confirmed())
    project(source, writer)
    rel = "Outside/Moved elsewhere.md"
    on_disk(source, rel, SOURCE_TEXT + b"\nEdited since.\n")
    importing.sweep()

    removal.keep_returned(source, removal.returned_files(source)[0])

    kept = (source / rel).read_bytes()
    assert ID.encode() not in kept and b"Edited since." in kept
    assert removal.returned_files(source) == []
    assert importing.sweep().returned == []
    assert not removal.markers(writer.connection)[0].returned


def test_a_returned_file_kept_as_new_gets_its_own_identity(source, writer, importing):  # noqa: F811
    """Defect: the kept file takes the removed Source's identity, so an old reference opens it as if nothing happened."""
    project(source, writer)
    removal.remove(source, confirmed())
    project(source, writer)
    on_disk(source, SOURCE, SOURCE_TEXT)
    importing.sweep()
    removal.keep_returned(source, removal.returned_files(source)[0])
    derivation.drain(source.resolve(), writer)
    project(source, writer)

    ((body,),) = store_rows(source, "SELECT body FROM store_pages WHERE path = ?", SOURCE)
    assert ID.encode() not in body and b"The marigold gauge reads low." in body
    assert (source / SOURCE).read_bytes() == body
    assert removal.find(writer.connection, f"evermatter://memory/{ID}") is not None
    assert removal.returned_files(source) == []
    assert importing.sweep().returned == []


@pytest.mark.parametrize("identity", [ID, "0d9f4f5e-5d0e-4c39-8d7c-3a1c4c1f2a77"])
def test_a_held_edit_of_a_removed_page_is_told_by_its_reference(source, writer, identity):  # noqa: F811
    """Defect: the hold of an outside edit asks only for the path or the bytes, so a moved and edited copy is held."""
    removal.remove(source, confirmed())
    rel, raw = "Knowledge Base/Notes/Moved elsewhere.md", SOURCE_TEXT.replace(ID.encode(), identity.encode()) + b"\nMine.\n"
    with writer.handle.transaction(collection_free=True) as tx:
        projector.record_held(tx, rel, projector.HELD_EDIT, None, None, sha(raw), raw)
    assert [path for (path,) in store_rows(source, "SELECT path FROM store_held")] == ([] if identity == ID else [rel])
    assert removal.markers(writer.connection)[0].returned == (identity == ID)


def test_an_outside_edit_of_a_removed_page_is_not_held(source, writer):  # noqa: F811
    """Defect: the person edits the file between the commit and its deletion, and the hold keeps the removed text."""
    project(source, writer)
    removal.remove(source, confirmed())
    on_disk(source, SOURCE, SOURCE_TEXT + b"\nEdited since.\n")
    project(source, writer)
    assert store_rows(source, "SELECT path FROM store_held") == []
    assert store_rows(source, "SELECT path FROM store_projection_queue") == []
    assert (source / SOURCE).exists()
    assert removal.markers(writer.connection)[0].returned


def test_a_removal_holds_through_file_mode_and_the_next_migration(stored, tmp_path, capsys):  # noqa: F811
    """Defect: the return to file mode drops the keys, or the migration stores, indexes or links what came back."""
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)  # noqa: F811
        bound = preview._BOUND.set((stored.resolve(), writer, False))
        add_source(stored, writer)
        removal.remove(stored, confirmed())
        derivation.drain(stored.resolve(), writer)
        project(stored, writer)
        preview._BOUND.reset(bound)
    manager = writer_lease.get_manager()
    manager.close()  # the service stops before an owner changes the mode
    writer_lease._MANAGERS.pop(manager.config, None)
    keys = store_rows(stored, "SELECT kind, digest, removal FROM store_removal_keys ORDER BY 1, 2")
    assert rollback_apply(stored, tmp_path / "export") == 0, capsys.readouterr().err
    assert not (stored / SOURCE).exists()

    edited = SOURCE_TEXT + b"\nEdited since.\n"
    copies = {
        SOURCE: SOURCE_TEXT, "Knowledge Base/Notes/Copied.pdf": PDF, "Outside/Tidal notes.md": SOURCE_TEXT,
        "Knowledge Base/Notes/Moved elsewhere.md": edited, "Outside/Moved elsewhere.md": edited,
    }
    for rel, raw in copies.items():
        on_disk(stored, rel, raw)
    build_indexes(stored)
    assert migrate_apply(stored) == 0, capsys.readouterr().err

    paths = sorted(copies)
    for table, column in (
        ("store_pages", "path"), ("store_binaries", "path"), ("pages", "path"), ("semantic_units", "parent_path"),
        ("graph_nodes", "path"), ("identities", "path"), ("store_unit_ids", "parent_path"),
    ):
        assert [row for rel in paths for row in store_rows(stored, f"SELECT {column} FROM {table} WHERE {column} = ?", rel)] == []
    edges = store_rows(stored, "SELECT * FROM graph_edges WHERE source_path = ?", CITING)
    assert edges and SOURCE not in str(edges)
    assert store_rows(stored, "SELECT kind, digest, removal FROM store_removal_keys ORDER BY 1, 2") == keys
    assert [file.path for file in sorted(removal.returned_files(stored), key=lambda file: file.path)] == paths


def test_the_index_repair_of_file_mode_leaves_the_store_and_its_keys(source, writer):  # noqa: F811
    """Defect: the repair of a damaged index moves a file aside and builds a new one. On the store's own file it drops
    the keys and every page with them."""
    removal.remove(source, confirmed())
    store, index = connection.store_path(source), lexstore.lexical_path(source)
    keys = store_rows(source, "SELECT kind, digest, removal FROM store_removal_keys ORDER BY 1, 2")
    index.write_bytes(b"not an index" * 1000)
    index.with_name(f"{index.name}-wal").write_bytes(b"left by a stop")
    file = store.stat().st_ino

    assert lexstore.get_store(source).rebuild_atomic()

    assert index.read_bytes().startswith(b"SQLite format 3")
    assert store.stat().st_ino == file
    assert keys and store_rows(source, "SELECT kind, digest, removal FROM store_removal_keys ORDER BY 1, 2") == keys
    assert store_rows(source, "SELECT path FROM store_pages WHERE path = ?", CITING)


def test_a_save_that_waits_in_the_queue_since_before_the_removal_is_refused(stored, monkeypatch):  # noqa: F811
    """Defect: a save was sent twice, the owner removed the page of the first, and the replay of the second brings it
    back. Or the removal blocks the owner's own new save of it."""
    worker_writes(monkeypatch)
    busy, commit, put = threading.Event(), write.commit, []

    def busy_store(writer, change, *arguments, **keywords):  # noqa: F811
        if busy.is_set():
            put[:] = change.puts
            raise OpError("COLLECTION_STORE_BUSY", "another writer holds the store", details={"committed": False})
        return commit(writer, change, *arguments, **keywords)

    def settled(answer):
        deadline = time.monotonic() + 60
        while "queued_write" in answer and time.monotonic() < deadline:
            answer = write_intake.read(stored, ref=answer["queued_write"]["ref"])
            if answer["queued_write"]["state"] in ("applied", "failed"):
                return answer["queued_write"]
            time.sleep(0.1)
        return answer

    monkeypatch.setattr(write, "commit", busy_store)
    with store_thread(stored):
        write_intake.start(stored)
        try:
            with monkeypatch.context() as paused:
                paused.setattr(write_intake, "_claim_head", lambda _root: 0.05)
                busy.set()
                waiting = call(stored, "remember", **QUOKKA, idempotency_key="sent-before-the-removal")
                busy.clear()
                page = next(page for page in put if page.rel.endswith(f"{QUOKKA['title']}.md"))
                projector.store_thread_runner(stored)(lambda writer: save(writer, (page.rel, page.body)))
                removal.remove(stored, removal.Confirmed(None, {page.rel: sha(page.body)}))
            refused = settled(waiting)
            assert refused["state"] == "failed" and removal.CODE_REMOVED in str(refused), refused
            assert store_rows(stored, "SELECT 1 FROM store_pages WHERE path = ?", page.rel) == []

            settled(call(stored, "remember", **QUOKKA, idempotency_key="sent-after-the-removal"))
            assert store_rows(stored, "SELECT path FROM store_pages WHERE path = ?", page.rel) == [(page.rel,)]
        finally:
            write_intake.stop(stored)


def test_the_save_core_takes_no_command_that_files_a_source():
    """Defect: a save that was accepted before the removal brings the Source back, because only `write.apply` asks the
    record of removals (`removal.admit`). A release that opens one of these in the core brings that question there first."""
    assert not {name for name in save_route._OPEN if "source" in name or "evidence" in name or "upload" in name}
