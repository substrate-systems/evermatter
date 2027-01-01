"""A save of the core counts for the opening that the store keeps, and for no other (design D18)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import (
    kbdir,
    read_engine_client,
    save_rebuild,
    save_route,
    save_state_notes,
    writer_lease,
)
from evermatter.collection_store import connection, runtime
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault import _names_taken

COMMAND = "add_observation"


@pytest.fixture
def stands(stored, writer, monkeypatch):  # noqa: F811
    """What the core asks before it commits a save, of a request that began in an opening of its command."""
    with writer.handle.transaction(collection_free=True) as tx:
        assert save_rebuild.open_window(tx, COMMAND, "opening")
    monkeypatch.setattr(save_rebuild, "activation", lambda _root, _command: "opening")
    monkeypatch.setattr(save_rebuild, "admit", lambda *_: True)
    served = SimpleNamespace(path=connection.store_path(stored), reader_pool=lambda: None)
    monkeypatch.setattr(runtime, "_server", lambda _root: SimpleNamespace(runtime=served))
    monkeypatch.setattr(writer_lease, "active_mutation_trace", lambda: ("request", "observe_memory", "none"))
    monkeypatch.setattr(save_route, "_route", lambda _root: SimpleNamespace(grant=lambda _manager: {}))
    monkeypatch.setattr(save_route, "_python_refuses", lambda *_: None)
    monkeypatch.setattr(save_route, "_state", lambda *_, **__: {})
    monkeypatch.setattr(read_engine_client, "principal_frame", lambda *_: {})
    manager = SimpleNamespace(
        idempotency=SimpleNamespace(ask_core=lambda *_: True),
        _mutation_coordinator_for=lambda _root: SimpleNamespace(current_thread_holds_boundary=lambda: False))
    with request_scope(owner_principal(surface="mcp")):
        *_, asked = save_route._request(manager, stored, COMMAND, "token", {}, key="key", public_key=None)

    def passes() -> bool:
        asked.files.look_again()  # the route does, right before it asks the core
        return asked()

    assert passes(), "the save would not pass while its opening stands"
    return passes


def test_a_save_in_flight_does_not_pass_once_its_opening_has_ended(stands, writer):  # noqa: F811
    """Catches a save that no undo would rebuild. A config file that nobody could read for a moment ended the opening, and
    when the core asks, the file gives the same opening again."""
    assert save_rebuild.stage(writer, lambda _root, _command: None), "the opening did not end"
    assert not stands()


def test_a_save_in_flight_does_not_pass_in_a_later_opening(stands, writer):  # noqa: F811
    """Catches a save that counts for an opening that began after its request."""
    with writer.handle.transaction(collection_free=True) as tx:
        window = save_rebuild.interval(tx)
        window.commands[COMMAND] = "a later opening"
        save_rebuild._keep(tx, window)
    assert not stands()


def test_a_save_in_flight_does_not_pass_once_somebody_put_a_page_beside_the_store(stands, stored, writer):  # noqa: F811
    """Catches a link that is written, or a name that is taken, without regard to a file that a person dropped in after the
    state was read. No commit moves with it, so the core cannot see it."""
    dropped = stored / "Dropped by hand.md"
    dropped.write_text("# Dropped by hand\n", encoding="utf-8")
    assert "Dropped by hand.md" in save_state_notes.loose(stored, writer.handle.connection), "control: the state reads it"
    assert not stands()
    dropped.unlink()
    assert stands(), "control: only the file had moved"


def test_a_save_in_flight_passes_when_somebody_put_a_page_among_those_of_the_store(stands, stored, writer):  # noqa: F811
    """Catches a watch that gives a save back for a file that no writer reads. Such a file gets a row first, and that is a
    commit, which the core sees."""
    name = kbdir.managed_join("Dropped by hand.md")
    (stored / name).write_text("# Dropped by hand\n", encoding="utf-8")
    assert name not in save_state_notes.loose(stored, writer.handle.connection)
    file = stored / name
    assert not _names_taken(file.parent, file.name, stored)(file.name), "Python's own writer reads the file"
    assert stands()


def test_a_save_in_flight_does_not_pass_once_a_registry_of_the_vault_changed(stands, stored):  # noqa: F811
    """Catches a save planned by the words of a registry that a person has edited since."""
    registry = stored / kbdir.managed_join("_Schema") / "added-by-hand.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text("{}\n", encoding="utf-8")
    assert not stands()


def test_a_save_in_flight_passes_while_the_files_of_stored_pages_are_written(stands, stored, writer):  # noqa: F811
    """Catches a watch that gives back every save that runs beside the projection of an earlier one."""
    row = writer.handle.connection.execute("SELECT path FROM store_pages WHERE path LIKE '%.md' LIMIT 1").fetchone()
    file = stored / row[0]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("# Written again by the projection\n", encoding="utf-8")
    assert stands()
