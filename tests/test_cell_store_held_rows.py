"""A Cloud cell's move and its way back keep every held row (a refused write that waits for its owner)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from uuid import UUID

import pytest
from test_cell_store import CELL, CELL_RELEASED, FIRST, LEASE_VARIABLES, SECOND, step
from test_collection_store_legacy_import import _held
from test_collection_store_migration import PLANNING, WORK, legacy_vault
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_default_migration import vault_root  # noqa: F401

from evermatter import cell_store, embedded_lease
from evermatter.collection_store import authority, capability, connection
from evermatter.vault_store import mode


@pytest.fixture
def file_cell(vault_root, tmp_path, monkeypatch):  # noqa: F811
    """A cell whose collections are still in files; one of them has a held row."""
    root = legacy_vault(vault_root)
    for name in LEASE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "3")
    monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)
    monkeypatch.setattr(capability, "RELEASED", CELL_RELEASED)
    host = tmp_path / "host"
    host.mkdir()
    return root, host


def held_files(root):
    return {path.name: path.read_bytes() for path in (root / WORK).parent.joinpath("Held").glob("*.md")}


def held_in_store(root):
    # The product's readers refuse this table to a bare statement, so the test reads the closed file itself.
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as reader:
        return {row[0] + ".md": bytes(row[1]) for row in reader.execute("SELECT held_id,held_bytes FROM held_candidates")}


def routed(root):
    return authority.parse_marker(root, authority.read_marker(root))["collections"]


def test_a_cell_keeps_its_held_rows_through_the_move_and_the_way_back(file_cell, monkeypatch):
    """Defect: a held row is dropped, applied or rewritten when its cell changes mode."""
    root, host = file_cell
    before = held_files(root)
    assert len(before) == 1

    assert step(root, host, f"migrate:{FIRST}", monkeypatch) == {
        "mode": mode.STORE_MODE, "last_outcome": cell_store.MIGRATED}
    assert routed(root)
    assert held_in_store(root) == before
    assert held_files(root) == before

    assert step(root, host, f"rollback:{SECOND}", monkeypatch)["last_outcome"] == cell_store.ROLLED_BACK
    assert held_in_store(root) == before
    assert held_files(root) == before


def test_a_held_edit_of_a_removed_row_leaves_every_collection_in_files_and_moves_the_pages(file_cell, monkeypatch):
    """Defect: a held edit whose row is gone stops the cell's move, or disappears in it."""
    root, host = file_cell
    _held(root / WORK, 2, {"action": "update", "changes": {"title": "Changed"}}, target_key=str(UUID(int=7)))
    before = held_files(root)
    assert len(before) == 2

    moved = step(root, host, f"migrate:{FIRST}", monkeypatch)
    assert (moved["mode"], moved["last_outcome"]) == (mode.STORE_MODE, cell_store.MIGRATED)
    assert moved["collections_in_files"] >= 2
    assert step(root, host, None, monkeypatch) == moved
    assert routed(root) == []
    assert held_in_store(root) == {}
    assert held_files(root) == before
    assert (root / WORK).is_file() and (root / PLANNING).is_file()
