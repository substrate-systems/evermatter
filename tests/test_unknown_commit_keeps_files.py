"""A trash, a recovery or a save whose COMMIT nobody can read back keeps every file and its request key.

The next start of the store may find the rows of such a commit. Each file that those rows name must then still be
where they say, and what a policy restricts must stay withheld until somebody reads which outcome it was.
"""

from __future__ import annotations

import sqlite3

import pytest
from test_committed_save_keeps_its_answer import (
    UNKNOWN,
    Caller,
    as_the_next_start_reads_it,
    stop_the_sync_of_the_commit,
)
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_bypass_writers import govern
from test_vault_store_governed_writers import stored_page, tombstones, trashed_beta
from test_vault_store_migration import BETA
from test_vault_store_migration import vault as vault  # noqa: F401
from test_vault_store_read_write import ALPHA, DIAGRAM, stored, writer  # noqa: F401
from test_vault_store_write_path import served as served

from evermatter import delete_file, recover_from_trash, relation_review
from evermatter.governance import lifecycle, receipts
from evermatter.vault_store import batch as store_batch
from evermatter.vault_store import importer, projector, relationship_files, relationships, write
from evermatter.writer_lease import CommitUnconfirmed

LOGO = "Knowledge Base/_Schema/assets/logo.png"
MOVES = "SELECT from_path, path FROM store_projection_queue WHERE operation = 'move' AND from_path IS NOT NULL"


def lose_the_commit_of_the_change(monkeypatch, handle):
    """The next batch writes its rows to the log, and then neither its sync nor the commit over it succeeds."""
    usual = store_batch.commit_batch

    def commit_batch(*args, **kwargs):
        monkeypatch.setattr(store_batch, "commit_batch", usual)
        stop_the_sync_of_the_commit(monkeypatch, handle, for_good=True)
        return usual(*args, **kwargs)

    monkeypatch.setattr(store_batch, "commit_batch", commit_batch)


@pytest.mark.parametrize("rel", [ALPHA, DIAGRAM, LOGO], ids=["page", "original", "overlay file"])
def test_a_trash_with_an_unknown_commit_keeps_every_file_that_its_rows_name(
    served, writer, tmp_path, monkeypatch, rel,  # noqa: F811
):
    if rel == LOGO:
        logo = write.PagePut(LOGO, b"\x89PNG\r\n\x1a\n\x00\xff\xfe a logo")
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "logo", puts=(logo,)))
        projector.Projector(served, run=lambda work: work(writer)).run_pass()
    held = (served / rel).read_bytes()
    lose_the_commit_of_the_change(monkeypatch, writer.handle)

    with pytest.raises(CommitUnconfirmed):
        delete_file.delete_file(served, path=rel, confirm=True, force_orphan=True)

    later = as_the_next_start_reads_it(writer.handle, tmp_path / "later", MOVES)
    assert later, "the next start finds the rows of the trash"
    assert [source for source, _path in later if not (served / source).is_file()] == []
    assert (served / rel).read_bytes() == held


def test_a_governed_trash_with_an_unknown_commit_stays_withheld_until_it_is_settled(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    govern(served, BETA)
    lose_the_commit_of_the_change(monkeypatch, writer.handle)

    with pytest.raises(CommitUnconfirmed):
        delete_file.delete_file(served, path=BETA, confirm=True, force_orphan=True)

    # The trashed copy that the next start may find is named by the tombstone that is still there.
    [marker] = tombstones(served)
    later = as_the_next_start_reads_it(writer.handle, tmp_path / "later", MOVES)
    assert (BETA, marker["manifest"][0]["trash_path"]) in later
    assert marker["state"] == "pending" and lifecycle.is_tombstoned(served, BETA)

    writer.handle.connection.set_authorizer(None)
    receipts.reconcile(served, dry_run=False)
    assert stored_page(served, BETA) and tombstones(served) == []


def test_a_governed_recovery_with_an_unknown_commit_keeps_its_marker(
    served, writer, monkeypatch,  # noqa: F811
):
    trash_path = trashed_beta(served)
    lose_the_commit_of_the_change(monkeypatch, writer.handle)

    with pytest.raises(CommitUnconfirmed):
        recover_from_trash.recover_from_trash(served, trash_path=trash_path)

    assert len(lifecycle.staged_recoveries(served)) == 1
    writer.handle.connection.set_authorizer(None)
    receipts.reconcile(served, dry_run=False)
    assert lifecycle.staged_recoveries(served) == [] and stored_page(served, trash_path)


def test_an_edited_relations_file_with_an_unknown_commit_is_read_again_and_not_held(
    served, writer, monkeypatch,  # noqa: F811
):
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record the rules.",
        puts=(write.PagePut(ALPHA, b"# Alpha\n\n- [rule] Check the tide. ^tide\n"),
              write.PagePut(BETA, b"# Beta\n\n- [rule] Light the lamp. ^lamp\n")),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                        relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("old-id", "tide-id", "supports", "lamp-id"),),
        ),
    ))
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    artifact = relationship_files.path_for(ALPHA)
    edited = (served / artifact).read_bytes().replace(b'"supports"', b'"contradicts"')
    (served / artifact).write_bytes(edited)
    watcher = importer.Importer(served, run=lambda work: work(writer))
    stop_the_sync_of_the_commit(monkeypatch, writer.handle, for_good=True)

    with pytest.raises(CommitUnconfirmed):
        watcher.import_paths([artifact])
    writer.handle.connection.set_authorizer(None)

    report = watcher.import_paths([artifact])
    assert (report.imported, report.held) == ([artifact], [])
    assert (served / artifact).read_bytes() == edited


def test_a_new_page_with_an_unknown_commit_keeps_its_request_key(tmp_path):
    def create():
        try:
            raise CommitUnconfirmed()
        except Exception as error:
            raise relation_review._translate(error) from error

    caller = Caller(tmp_path, create)
    assert (caller.send(), caller.send(), caller.runs) == (UNKNOWN, UNKNOWN, 1)


@pytest.mark.parametrize("stopped", ["before", "after"])
def test_a_commit_that_runs_out_of_memory_is_unknown_once_its_transaction_is_over(
    stored, writer, monkeypatch, stopped,  # noqa: F811
):
    usual = writer.handle.core.commit

    def commit():
        monkeypatch.setattr(writer.handle.core, "commit", usual)
        if stopped == "after":
            usual()
        raise MemoryError

    monkeypatch.setattr(writer.handle.core, "commit", commit)
    with pytest.raises(CommitUnconfirmed if stopped == "after" else MemoryError):
        with writer.handle.transaction(collection_free=True) as tx:
            tx.execute("CREATE TABLE buoys (name TEXT)")
    found = writer.handle.connection.execute("SELECT count(*) FROM sqlite_master WHERE name = 'buoys'").fetchone()[0]
    assert found == (stopped == "after")
    assert isinstance(writer.handle.connection, sqlite3.Connection) and not writer.handle.connection.in_transaction
