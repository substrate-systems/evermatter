"""Another program holds the store for a moment: nothing that a person wrote is lost, refused or put on hold for it."""

import sqlite3
import threading
from contextlib import closing, contextmanager

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401
from test_vault_store_served import store_thread, worker_writes
from test_vault_store_write_path import served  # noqa: F401
from test_write_intake import _wait_for_state

from evermatter import (
    commands,
    relation_review,
    save_door,
    save_protocol,
    save_settle,
    write_intake,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import importer, relationship_files, relationships, write


@contextmanager
def _held(root, *, until=None):
    """Another program's write lock on the store, released on exit or after ``until`` seconds."""
    with closing(sqlite3.connect(connection.store_path(root), isolation_level=None, check_same_thread=False)) as other:
        other.execute("BEGIN IMMEDIATE")
        timer = None if until is None else threading.Timer(until, other.execute, ("ROLLBACK",))
        if timer is not None:
            timer.start()
        try:
            yield
        finally:
            if timer is None:
                other.execute("ROLLBACK")
            else:
                timer.join()


def test_an_edited_relations_file_is_imported_after_a_short_hold_and_never_put_on_hold(served, writer):  # noqa: F811
    """The first commit runs out of its wait, and the store is free again before a hold could be written."""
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
    importer.projector.Projector(served, run=lambda work: work(writer)).run_pass()
    watcher = importer.Importer(served, run=lambda work: work(writer))
    artifact = relationship_files.path_for(ALPHA)
    (served / artifact).write_bytes((served / artifact).read_bytes().replace(b"supports", b"depends_on"))
    writer.connection.execute("PRAGMA busy_timeout=400")
    with _held(served, until=0.6), pytest.raises(OpError) as refused:
        watcher.import_paths([artifact])
    assert refused.value.code == connection.STORE_BUSY
    assert watcher.sweep().imported == [artifact]
    assert rows(served, "SELECT path FROM store_held") == []


def test_a_refresh_waits_for_a_held_store_once_and_the_next_sweep_takes_every_file(stored, writer):  # noqa: F811
    units = []

    def run(work):
        units.append(work)
        work(writer)

    watcher = importer.Importer(stored, run=run)
    names = [f"Outside/File {number}.md" for number in range(5)]
    (stored / "Outside").mkdir()
    for name in names:
        (stored / name).write_text(f"# {name}\n\nText.\n", encoding="utf-8")
    writer.connection.execute("PRAGMA busy_timeout=50")
    with _held(stored), pytest.raises(OpError) as refused:
        watcher.import_paths(names)
    assert refused.value.code == connection.STORE_BUSY
    assert len(units) == 1
    assert sorted(watcher.sweep().refreshed) == names


def test_a_new_page_queues_behind_a_held_store_and_lands_once(stored, monkeypatch):  # noqa: F811
    """Defect: the draft's step gave the held store another code, so a new page was refused where an edit queued."""
    worker_writes(monkeypatch, False)
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "remember")
    commit, held = relation_review.commit_prepared_creation_draft, []

    def held_once(*args, **kwargs):
        if held:
            return commit(*args, **kwargs)
        held.append(True)
        with _held(stored):
            return commit(*args, **kwargs)

    monkeypatch.setattr(relation_review, "commit_prepared_creation_draft", held_once)
    with store_thread(stored):
        write_intake.start(stored)
        try:
            with request_scope(owner_principal(surface="mcp")):
                reply = writer_lease.invoke_command(
                    command, stored, implicit_idempotency_scope="principal:session-a",
                    title="Harbour log", status="active", summary="The harbour log is present.",
                    relation_disposition="reviewed_none", relation_review_reason="The log stands on its own.",
                    content="## Observations\n\n- [finding] The harbour log stands on its own.\n")
            assert held and reply.get("state") == "queued", reply
            _wait_for_state(stored, reply["queued_write"]["ref"], "applied")
        finally:
            write_intake.stop(stored)
    assert rows(stored, "SELECT count(*) FROM store_pages WHERE path LIKE '%arbour%log.md'") == [(1,)]


@pytest.mark.parametrize("held", [True, False], ids=["held", "not served"])
def test_only_a_save_core_that_keeps_the_store_is_ended_for_it(stored, writer, monkeypatch, held):  # noqa: F811
    """Defect: the store got a code of its own for a held lock, which the settling did not know. A stuck core then kept
    the store, and each retry of its save heard that nothing is known yet."""
    ended, token = [], save_protocol.new_token()

    def decide(*_arguments):
        if ended:
            return save_settle.Settled(token, saved=False)
        if not held:
            raise connection.busy("the live store is still borrowed")
        with _held(stored), writer.handle.transaction():
            raise AssertionError("another program holds the store")

    monkeypatch.setattr(save_settle, "_decide", decide)
    monkeypatch.setattr(save_door, "kill", lambda root: ended.append(root) or True)
    writer.connection.execute("PRAGMA busy_timeout=50")
    if held:
        assert not save_settle.settle(stored, token).saved
    else:
        with pytest.raises(OpError) as refused:
            save_settle.settle(stored, token)
        assert refused.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
    assert bool(ended) is held
