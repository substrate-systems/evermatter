"""A save of the core counts for the opening that the store keeps, and for no other (design D18)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import read_engine_client, save_rebuild, save_route, writer_lease
from evermatter.collection_store import connection, runtime
from evermatter.governance.principal import owner_principal, request_scope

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
    assert asked(), "the save would not pass while its opening stands"
    return asked


def test_a_save_in_flight_does_not_pass_once_its_opening_has_ended(stands, writer):  # noqa: F811
    """Catches a save that no undo would rebuild. A config file that nobody could read for a moment ended the opening, and
    when the core asks, the file gives the same opening again."""
    assert save_rebuild.stage(writer, COMMAND, lambda _root, _command: None), "the opening did not end"
    assert not stands()


def test_a_save_in_flight_does_not_pass_in_a_later_opening(stands, writer):  # noqa: F811
    """Catches a save that counts for an opening that began after its request."""
    with writer.handle.transaction(collection_free=True) as tx:
        window = save_rebuild._window(tx, COMMAND)
        window.epoch = "a later opening"
        save_rebuild._keep(tx, COMMAND, window)
    assert not stands()
