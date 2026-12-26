"""A Cloud cell whose Records are in files, moved or taken back by cell-init, then served as the cell serves it.

A move puts the collections in the store before the pages. Each test asks the served cell for its rows after the
step that left it in file mode with a store (make-vault-store-canonical, hosted-tenant-cell).
"""

from __future__ import annotations

import multiprocessing
import os
from pathlib import Path

import pytest
from hard_kill import kill_self
from test_cell_store import CELL, FIRST, LEASE_VARIABLES, SECOND, SHIPPED, step
from test_collection_store_migration import LEDGER_ID, legacy_vault
from test_collection_store_service import Service, call
from record_fixtures import ledger_item
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes

from evermatter import cell_lease, cell_store, writer_lease
from evermatter.collection_store import capability, connection, custody, runtime
from evermatter.governance.principal import library_scope
from evermatter.vault_store import availability, default_migration, mode

ALPHA = "Knowledge Base/Notes/Alpha.md"


@pytest.fixture
def cell(tmp_path, monkeypatch):
    """A file-mode Cloud cell with its Records in files, and the capabilities that this build ships."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "3")
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    monkeypatch.setattr("evermatter.records._capture_sweep_carrier", lambda *a, **kw: None)
    monkeypatch.setattr("evermatter.records._due_state_carrier", lambda *a, **kw: None)
    monkeypatch.setattr(capability, "RELEASED", SHIPPED)
    _own_process(monkeypatch)
    host = tmp_path / "host"
    host.mkdir()
    with library_scope():
        root = legacy_vault(tmp_path / "vault")
        (root / ALPHA).parent.mkdir(parents=True, exist_ok=True)
        (root / ALPHA).write_text("---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\nBody.\n")
        build_indexes(root)
        yield root, host


def _own_process(monkeypatch) -> None:
    """Drop what an earlier step's coordinator left, as a new process of the cell starts."""
    monkeypatch.setattr(cell_lease, "_EMBEDDED", None)
    for name in LEASE_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def served(root: Path, monkeypatch, *, save: str | None = None) -> set[str]:
    """The slugs of the ledger's rows from a serving process that starts as `server_runtime` starts it."""
    _own_process(monkeypatch)
    cell_lease.embed_for_store("serve", root)
    availability.require_servable(root)
    service = Service(root, writer_lease.start_server_lifecycle())
    runtime.serve(root, service.manager)
    try:
        if save is not None:
            call(root, "record_memory", action="append", collection=LEDGER_ID, why="A save on a served cell",
                 item=ledger_item(slug=save))
        rows = call(root, "record_memory", action="query", collection=LEDGER_ID)["rows"]
        return {row["slug"] for row in rows}
    finally:
        service.stop()


def test_a_cell_without_a_store_runs_no_coordinator(cell, monkeypatch):
    """Defect: every file-mode cell gets a lease that it never needed."""
    root, _host = cell
    assert not cell_lease.holds_store(root)
    assert cell_lease.embed_for_store("serve", root) is None
    assert not connection.store_path(root).exists()


@pytest.mark.parametrize("cause", ["a page that the index has not taken in", "two names that differ only by case"])
def test_a_move_that_refuses_after_the_collections_leaves_every_row_served(cell, monkeypatch, cause):
    """Defect: the pages stay in files, the collections do not, and the owner loses sight of all Records."""
    root, host = cell
    before = served(root, monkeypatch)
    assert before
    if cause.startswith("a page"):
        (root / ALPHA).write_text((root / ALPHA).read_text() + "\nA later line.\n")
    else:
        (root / ALPHA).with_name("alpha.md").write_text("# Twin\n")

    block = step(root, host, f"migrate:{FIRST}", monkeypatch)

    assert block["mode"] == mode.FILE_MODE and block["last_outcome"] != cell_store.MIGRATED
    assert cell_lease.holds_store(root), "the collections moved, so this is the state under test"
    assert served(root, monkeypatch, save="after-the-refusal") == before | {"after-the-refusal"}


def _move_and_die(environment: dict, released: frozenset, root: str, host: str) -> None:
    os.environ.clear()
    os.environ.update(environment)
    capability.RELEASED = released
    default_migration.vault_migrate.apply_route = lambda *args, **kwargs: kill_self()
    with library_scope():
        cell_store.run_in_cell(Path(root), host_root=Path(host), key=f"migrate:{FIRST}")


def test_a_kill_between_the_collections_and_the_pages_leaves_every_row_served(cell, monkeypatch):
    """Defect: as above, after a kill; and the next start with no key does not open the store."""
    root, host = cell
    before = served(root, monkeypatch)
    _own_process(monkeypatch)
    child = multiprocessing.get_context("spawn").Process(
        target=_move_and_die, args=(dict(os.environ), SHIPPED, str(root), str(host)))
    child.start()
    child.join(300)
    assert child.exitcode not in (0, None)

    block = step(root, host, None, monkeypatch)

    assert block["mode"] == mode.FILE_MODE and block["last_outcome"] == cell_store.INTERRUPTED
    assert served(root, monkeypatch) == before


def test_a_rollback_keeps_every_row_with_those_saved_in_store_mode(cell, monkeypatch):
    """Defect: the way back returns the pages, reports success and takes Records away."""
    root, host = cell
    before = served(root, monkeypatch)
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["last_outcome"] == cell_store.MIGRATED
    assert served(root, monkeypatch, save="in-the-store") == before | {"in-the-store"}

    assert step(root, host, f"rollback:{SECOND}", monkeypatch) == {
        "mode": mode.FILE_MODE, "last_outcome": cell_store.ROLLED_BACK}

    everything = before | {"in-the-store", "after-the-way-back"}
    assert served(root, monkeypatch, save="after-the-way-back") == everything


def test_a_build_without_the_release_still_takes_a_moved_cell_back(cell, monkeypatch):
    """Defect: withdrawing the switch leaves a moved cell with no way back, and uses up the key."""
    root, host = cell
    step(root, host, f"migrate:{FIRST}", monkeypatch)
    monkeypatch.setattr(capability, "RELEASED", SHIPPED - {capability.VAULT_STORE_CLOUD_V1})
    assert step(root, host, f"rollback:{SECOND}", monkeypatch)["last_outcome"] == cell_store.ROLLED_BACK


def test_a_file_mode_cell_starts_when_its_collection_store_does_not_open(cell, monkeypatch):
    """Defect: a damaged collection store keeps a cell down whose pages are in files."""
    from evermatter.collection_store import admission

    root, host = cell
    (root / ALPHA).with_name("alpha.md").write_text("# Twin\n")
    step(root, host, f"migrate:{FIRST}", monkeypatch)

    def refuses(*args, **kwargs):
        raise connection.CollectionStoreError("COLLECTION_STORE_UNAVAILABLE", "damaged")

    monkeypatch.setattr(admission, "store_mode_route", refuses)
    assert step(root, host, None, monkeypatch)["mode"] == mode.FILE_MODE
