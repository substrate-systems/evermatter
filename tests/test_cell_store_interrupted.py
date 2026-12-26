"""A cell-init killed before the store commit leaves a file-mode cell that still backs up and can retry."""

from __future__ import annotations

import importlib
import multiprocessing
import os
from pathlib import Path

import pytest
from hard_kill import KILLED, kill_self
from test_cell_store import CELL_RELEASED, FIRST, SECOND, cell, step  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401

from evermatter import cell_backup_store, cell_store, state_migration
from evermatter.collection_store import capability
from evermatter.vault_store import availability, marker, migrate, mode, rollback

pytestmark = pytest.mark.timeout(110)
#: The last step that finished before the kill, in the order in which an install takes them.
POINTS = {
    "store id": (state_migration, "record_vault_store_compatibility"),
    "claim": (migrate, "_record_claim"),
    "publication": (migrate, "_require_published"),
    "rows": (migrate, "_recheck_files"),
}


@pytest.fixture
def placed(cell, tmp_path, monkeypatch):  # noqa: F811
    """The cell with its state under the host root, where the backup Job reads it."""
    root, host = cell
    state = host / ".local/state/evermatter/state"
    state.parent.mkdir(parents=True)
    Path(os.environ["EVERMATTER_STATE_ROOT"]).rename(state)
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))
    monkeypatch.setenv("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS", "1")
    return root, host


def _die_in(environment, point, root, host, key):
    """A cell-init process that the system kills right after ``point`` returns."""
    os.environ.clear()
    os.environ.update(environment)
    from evermatter import records

    capability.RELEASED = CELL_RELEASED
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    module, name = point
    owner = importlib.import_module(module)
    whole = getattr(owner, name)

    def then_die(*arguments, **options):
        whole(*arguments, **options)
        kill_self()

    setattr(owner, name, then_die)
    cell_store.run_in_cell(Path(root), host_root=Path(host), key=key)


def _killed(point, root, host, key):
    owner, name = point
    child = multiprocessing.get_context("spawn").Process(
        target=_die_in, args=(dict(os.environ), (owner.__name__, name), str(root), str(host), key))
    child.start()
    child.join(90)
    assert child.exitcode == KILLED


def _backs_up_and_retries(root, host, report, monkeypatch):
    assert report["mode"] == mode.FILE_MODE and report["last_outcome"] == cell_store.INTERRUPTED
    assert mode.state(root) == mode.FILE_MODE
    assert marker.read_replica(root).state != marker.STORE
    availability.require_servable(root)
    assert cell_backup_store.members(root.parent, root) == {}
    retried = step(root, host, f"migrate:{report['retry_after']}:{SECOND}", monkeypatch)
    assert retried == {"mode": mode.STORE_MODE, "last_outcome": cell_store.MIGRATED}
    assert cell_backup_store.members(root.parent, root)


@pytest.mark.parametrize("point", POINTS)
def test_a_conversion_killed_before_its_commit_still_backs_up_and_retries(placed, monkeypatch, point):
    """Defect: the killed attempt's store id refuses every backup, so no restore point can admit the retry."""
    root, host = placed
    _killed(POINTS[point], root, host, f"migrate:{FIRST}")
    assert mode.state(root) == mode.INTERRUPTED_ACTIVATION
    with pytest.raises(cell_backup_store.IncompleteStore):
        cell_backup_store.members(root.parent, root)
    # The Secret keeps the consumed key when the container restarts in the same pod.
    _backs_up_and_retries(root, host, step(root, host, f"migrate:{FIRST}", monkeypatch), monkeypatch)


@pytest.mark.parametrize("last", [(marker, "clear"), (rollback, "_drop_id")], ids=["before", "after"])
def test_a_killed_clean_up_finishes_at_the_next_start(placed, monkeypatch, last):
    """Defect: a clean-up that dies too leaves the cell without a backup for good."""
    root, host = placed
    _killed(POINTS["publication"], root, host, f"migrate:{FIRST}")
    _killed(last, root, host, None)
    _backs_up_and_retries(root, host, step(root, host, None, monkeypatch), monkeypatch)
