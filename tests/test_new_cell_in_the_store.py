"""A new Cloud cell starts in the store, and a created cell that lost its store or vault never starts anew."""

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
from pathlib import Path

import pytest
from hard_kill import kill_self
from test_cell_store import CELL, CELL_RELEASED, FIRST, LEASE_VARIABLES, SECOND, forget_lease

from evermatter import __main__ as cli
from evermatter import (
    cell_init,
    cell_store,
    cloud_import,
    cloud_import_job,
    embedded_lease,
    server_runtime,
)
from evermatter.collection_store import capability, connection
from evermatter.vault import _is_vault
from evermatter.vault_store import availability, mode


@pytest.fixture
def volume(tmp_path, monkeypatch):
    """An empty cell volume: Cloud mode, the cell's id, the creation signal, and no lease variables."""
    forget_lease(monkeypatch)
    data = tmp_path / "data"
    host = data / "host"
    host.mkdir(parents=True)
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(host / "state"))
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "3")
    monkeypatch.setenv(cell_store.CREATE_ENV, "1")
    monkeypatch.setattr(cell_init, "account_home", lambda: host)
    monkeypatch.setattr(cell_init, "TERMINATION_LOG", tmp_path / "termination-log")
    monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)
    monkeypatch.setattr(capability, "RELEASED", CELL_RELEASED)
    return data / "vault"


def start(root: Path, monkeypatch, capsys) -> tuple[int, dict]:
    """One cell-init run through the CLI entry, with its own embedded coordinator; its exit code and JSON line."""
    monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)
    for name in LEASE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    capsys.readouterr()
    code = cli._dispatch_main(["cell-init", "--vault", str(root), "--json"])
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def created(root: Path, monkeypatch, capsys) -> None:
    code, report = start(root, monkeypatch, capsys)
    assert (code, report) == (0, {"vault_created": True, "vault_store": {"mode": mode.STORE_MODE, "last_outcome": None}})
    assert cell_store.creation_state(root) == cell_store.DONE


def serve(root: Path, monkeypatch) -> None:
    """The serving process's own start, up to a loaded runtime."""
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)
    server_runtime.initialize_runtime(load_dotenv_func=lambda **_kwargs: None)


def lose_the_store(root: Path) -> None:
    path = connection.store_path(root)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def test_a_new_cell_starts_in_the_store_and_stays_there_on_a_restart(volume, monkeypatch, capsys):
    """Defect: a new cell gets a file vault, and only a later upgrade could move it."""
    created(volume, monkeypatch, capsys)
    availability.require_servable(volume)

    monkeypatch.delenv(cell_store.CREATE_ENV)
    calls = []
    monkeypatch.setattr("evermatter.vault_store.default_migration.migrate_on_cell", lambda *a, **kw: calls.append(a))
    code, report = start(volume, monkeypatch, capsys)

    assert (code, report["vault_created"], report["vault_store"]["mode"]) == (0, False, mode.STORE_MODE)
    assert calls == []


def _start_and_die(environment: dict, released: frozenset, root: str, point: str) -> None:
    """A first cell-init that is killed right after ``point``."""
    os.environ.clear()
    os.environ.update(environment)
    from evermatter import records
    from evermatter.vault_store import default_migration, migrate

    capability.RELEASED = released
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    host = Path(environment["EVERMATTER_STATE_ROOT"]).parent
    cell_init.account_home = lambda: host

    def die_after(owner, name):
        original = getattr(owner, name)

        def step(*arguments, **options):
            original(*arguments, **options)
            kill_self()

        setattr(owner, name, step)

    die_after(*{
        "pending": (cell_store, "begin_creation"),
        "renamed": (cell_init, "_ensure_vault"),
        "collections": (default_migration.collection_admission, "migrate_route"),
        "pages": (migrate, "_cutover"),
        "store": (default_migration, "migrate_on_cell"),
    }[point])
    cli._dispatch_main(["cell-init", "--vault", root, "--json"])


@pytest.mark.timeout(300)  # a killed cell-init, its lease's lapse and the next start
@pytest.mark.parametrize("point", ["pending", "renamed", "collections", "pages", "store"])
def test_a_kill_at_each_step_ends_in_the_store_at_the_next_start(volume, monkeypatch, capsys, point):
    """Defect: a kill after the vault took its path leaves a vault that the next start takes for an old file cell."""
    child = multiprocessing.get_context("spawn").Process(
        target=_start_and_die, args=(dict(os.environ), CELL_RELEASED, str(volume), point))
    child.start()
    child.join(240)
    assert child.exitcode not in (0, None), "cell-init was not killed"
    assert cell_store.creation_state(volume) == cell_store.PENDING
    was_store = mode.store_mode_active(volume) if _is_vault(volume) else False
    assert was_store == (point in ("pages", "store"))
    # The signal goes when the controller sees the cell served; the record alone must carry the start on.
    monkeypatch.delenv(cell_store.CREATE_ENV)

    code, report = start(volume, monkeypatch, capsys)

    assert (code, report["vault_store"]["mode"]) == (0, mode.STORE_MODE)
    assert cell_store.creation_state(volume) == cell_store.DONE
    availability.require_servable(volume)


def test_an_unfinished_creation_never_moves_a_cell_that_has_a_backup(volume, monkeypatch, capsys):
    """Defect: an image from before the record served the vault on files, and the next start moved it with no key."""
    monkeypatch.delenv(cell_store.CREATE_ENV)
    assert start(volume, monkeypatch, capsys)[0] == 0
    cell_store.begin_creation(volume)  # what a killed creation leaves beside a vault that is still on files
    page = volume / "Knowledge Base" / "Notes" / "saved.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("# Saved\n", encoding="utf-8")
    page.with_name("Saved.md").write_text("# Twin\n", encoding="utf-8")  # such a pair cannot move at all
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_BACKED_UP", "true")

    code, report = start(volume, monkeypatch, capsys)

    assert (code, report["vault_store"]["mode"]) == (0, mode.FILE_MODE)
    assert page.read_text(encoding="utf-8") == "# Saved\n"
    assert cell_store.creation_state(volume) is None
    cell_store.require_finished_creation(volume)


def test_a_failed_move_fails_the_start_and_the_next_start_goes_on(volume, monkeypatch, capsys):
    """Defect: a new cell whose move failed completes cell-init, so the service takes saves on files."""
    from evermatter.cli_ops import OpError
    from evermatter.vault_store import default_migration

    def refuse(*_args, **_kwargs):
        raise OpError("VAULT_STORE_VERIFY_FAILED", "the tables differ")

    with monkeypatch.context() as patched:
        patched.setattr(default_migration, "migrate_on_cell", refuse)
        code, report = start(volume, monkeypatch, capsys)
    assert (code, report) == (1, {"ok": False, "step": "vault_store", "error_code": "VAULT_STORE_VERIFY_FAILED"})
    assert not mode.store_mode_active(volume)
    with pytest.raises(cell_store.CreationRefused):
        serve(volume, monkeypatch)

    assert start(volume, monkeypatch, capsys)[0] == 0
    assert mode.store_mode_active(volume)


def test_the_signal_leaves_a_volume_that_holds_a_vault_as_it_is(volume, monkeypatch, capsys):
    """Defect: a wrong signal converts a cell that already served, without its restore point."""
    monkeypatch.delenv(cell_store.CREATE_ENV)
    assert start(volume, monkeypatch, capsys)[0] == 0
    assert not mode.store_mode_active(volume)
    monkeypatch.setenv(cell_store.CREATE_ENV, "1")

    code, report = start(volume, monkeypatch, capsys)

    assert (code, report["vault_store"]["mode"]) == (0, mode.FILE_MODE)
    assert cell_store.creation_state(volume) is None


def test_a_backed_up_cell_with_an_empty_volume_is_not_created_anew(volume, monkeypatch, capsys):
    """Defect: the creation signal wins over the recorded backup and starts a second history."""
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_BACKED_UP", "true")

    code, report = start(volume, monkeypatch, capsys)

    assert (code, report["error_code"]) == (1, cell_init.EMPTY_VOLUME_REFUSED)
    assert cell_store.creation_state(volume) is None and not _is_vault(volume)


def test_a_build_without_the_cloud_step_creates_nothing(volume, monkeypatch, capsys):
    """Defect: a build that cannot move the vault leaves a scaffold on files behind the signal."""
    monkeypatch.setattr(capability, "RELEASED", CELL_RELEASED - {capability.VAULT_STORE_CLOUD_V1})

    code, report = start(volume, monkeypatch, capsys)

    assert (code, report["error_code"]) == (1, cell_store.NOT_RELEASED)
    assert not _is_vault(volume) and cell_store.creation_state(volume) is None


@pytest.mark.parametrize("lost", ["store", "vault", "host"])
def test_a_cell_that_lost_its_store_refuses_instead_of_starting_on_files(volume, monkeypatch, capsys, lost):
    """Defect: a missing store, vault or host root reads as file mode, or as a new cell, and saves begin a second
    history beside the one in the backup."""
    created(volume, monkeypatch, capsys)
    if lost == "store":
        lose_the_store(volume)
    elif lost == "vault":
        shutil.rmtree(volume)
    else:
        shutil.rmtree(Path(os.environ["EVERMATTER_STATE_ROOT"]))

    code, report = start(volume, monkeypatch, capsys)

    assert (code, report["error_code"]) == (1, cell_store.STORE_LOST if lost == "vault" else availability.STORE_ELSEWHERE)
    if lost == "vault":
        assert not _is_vault(volume)
    else:
        with pytest.raises(connection.CollectionStoreError) as refused:
            serve(volume, monkeypatch)
        # cell-init runs before every start. This is the service's own refusal, should the store go after it.
        assert refused.value.code == ("COLLECTION_STORE_ABSENT" if lost == "store" else availability.STORE_ELSEWHERE)
        assert not connection.store_path(volume).exists(), "the refused start opened an empty store"


@pytest.mark.parametrize("content", ["{", json.dumps({"v": 1, "cell": "another", "state": "done"})])
def test_an_unreadable_or_foreign_creation_record_refuses(volume, monkeypatch, capsys, content):
    """Defect: a damaged record reads as "never created in the store"."""
    created(volume, monkeypatch, capsys)
    cell_store.creation_path(volume).write_text(content)

    code, report = start(volume, monkeypatch, capsys)

    assert (code, report["error_code"]) == (1, cell_store.CREATION_INVALID)


def test_a_created_cell_goes_back_to_files_returns_and_survives_the_restore_of_its_file_period(
    volume, tmp_path, monkeypatch, capsys,
):
    """Defect: a rollback on the cell's key strands a created cell; or a move that is undone by restoring the cell's
    file-mode restore point leaves the creation record behind, and every later start refuses a sound vault."""
    created(volume, monkeypatch, capsys)
    monkeypatch.setenv(cell_store.KEY_ENV, f"rollback:{FIRST}")
    code, report = start(volume, monkeypatch, capsys)
    assert (code, report["vault_store"]) == (0, {"mode": mode.FILE_MODE, "last_outcome": cell_store.ROLLED_BACK})
    cloud_import_job._require_replaceable(volume, "an-import")  # a cell on files takes a whole-vault import again
    host = Path(os.environ["EVERMATTER_STATE_ROOT"]).parent
    for path in (volume, host):
        shutil.copytree(path, tmp_path / "restore-point" / path.name, symlinks=True)

    monkeypatch.setenv(cell_store.KEY_ENV, f"migrate:{SECOND}")
    code, report = start(volume, monkeypatch, capsys)
    assert (code, report["vault_store"]["mode"]) == (0, mode.STORE_MODE)

    for path in (volume, host):  # cloud_restore.sh replaces both backed-up roots and leaves cell-init's records
        shutil.rmtree(path)
        shutil.copytree(tmp_path / "restore-point" / path.name, path, symlinks=True)
    code, report = start(volume, monkeypatch, capsys)
    assert (code, report["vault_store"]["mode"]) == (0, mode.FILE_MODE)
    assert report["vault_store"]["retry_after"], "the operator cannot permit another attempt"


def test_a_rollback_that_failed_leaves_the_created_cell_in_its_store(volume, monkeypatch, capsys):
    """Defect: a failed rollback leaves a created cell on files, or without a way to try again."""
    from evermatter.vault_store import rollback

    created(volume, monkeypatch, capsys)
    monkeypatch.setenv(cell_store.KEY_ENV, f"rollback:{FIRST}")

    def fail(*_args, **_kwargs):
        raise RuntimeError("no route back")

    monkeypatch.setattr(rollback, "apply_route", fail)
    code, report = start(volume, monkeypatch, capsys)

    block = report["vault_store"]
    assert (code, block["mode"], block["last_outcome"]) == (0, mode.STORE_MODE, cell_store.FAILED)
    assert block["retry_after"], "the operator cannot permit another attempt"


@pytest.mark.parametrize("lost", [False, True])
@pytest.mark.parametrize("prior_left", [False, True])
def test_a_whole_vault_import_is_refused_in_the_store_and_when_the_store_is_lost(
    volume, monkeypatch, capsys, lost, prior_left,
):
    """Defect: a cell that must not serve files is filled with files while its store is missing; or the folder that
    a killed import left behind lets its repeat move the state of a store that was restored since."""
    created(volume, monkeypatch, capsys)
    if lost:
        lose_the_store(volume)
    if prior_left:
        (volume.parent / ".restore-prior-an-import" / "vault").mkdir(parents=True)
    with pytest.raises(cloud_import.ArchiveRefused) as refused:
        cloud_import_job._require_replaceable(volume, "an-import")
    assert refused.value.code == "IMPORT_REPLACES_STORE_VAULT"
