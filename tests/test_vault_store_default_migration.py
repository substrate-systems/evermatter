"""The shared backup-first migration that managed upgrade and first start call."""

from __future__ import annotations

import asyncio
import errno
import json
import shlex
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from filelock import FileLock
from record_fixtures import LEDGER_MANIFEST_TEXT, ledger_item
from test_collection_store_migration import (
    MIGRATE,
    OPERATOR,
    PLANNING,
    WORK,
    X3,
    legacy_vault,
    stop_writer,
)
from test_managed_collections_migration import OPERATOR_SECRET, coordinator_url  # noqa: F401
from test_service_manager import _store_default_supervisor

from evermatter import __main__ as cli
from evermatter import (
    memory_refs,
    record_formats,
    records,
    service_manager,
    source_custody,
    vault_backup,
    writer_lease,
)
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import admission as collection_admission
from evermatter.collection_store import authority, capability, connection, custody, export
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.governance.principal import library_scope, request_scope
from evermatter.init import init_vault
from evermatter.kbdir import Layout, managed_root
from evermatter.vault_store import availability, default_migration, mode, rollback
from evermatter.vault_store import migrate as vault_migrate

RELEASED = MIGRATE | {capability.VAULT_STORE_V1}


def _lease_environment(tmp_path, url):
    return {
        "EVERMATTER_VAULT_PATH": str(tmp_path / "vault"),
        "EVERMATTER_WRITER_LEASE_URL": url,
        "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "store-default",
        "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": "lease",
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "lease-service"),
        "EVERMATTER_WRITER_LEASE_PREFERRED": "1",
        "EVERMATTER_WRITER_LEASE_TTL": "10",
    }


@pytest.fixture
def own_children(monkeypatch):
    """A child that another test left in this process is not one that this test's runtime started."""
    if sys.platform != "linux":
        return  # the scan reads /proc
    scan, left_over = service_manager._scan_descendants, service_manager._descendants()
    monkeypatch.setattr(service_manager, "_scan_descendants", lambda sessions: {
        pid: row for pid, row in scan(sessions).items() if pid not in left_over})


@pytest.fixture
def vault_root(tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    """A vault path under a real loopback coordinator, with the offline owner's credential."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    monkeypatch.setattr("evermatter.records._capture_sweep_carrier", lambda *a, **kw: None)
    monkeypatch.setattr("evermatter.records._due_state_carrier", lambda *a, **kw: None)
    for name, value in _lease_environment(tmp_path, coordinator_url).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    monkeypatch.setattr(capability, "RELEASED", RELEASED)
    if capability.vault_store_migration_platform_refusal():
        monkeypatch.setattr(capability, "sys", SimpleNamespace(platform="linux"))
    with library_scope():
        yield tmp_path / "vault"
    stop_writer()


def _fail(error, *_args, **_kwargs):
    raise error


def _backup_result():
    return {
        "ran": ["backup"],
        "backup": {
            "state": vault_backup.COMPLETE,
            "snapshot_id": "0123456789abcdef",
            "findings": [],
            "at": 10.0,
            "ok_at": 10.0,
            "due_at": 20.0,
        },
    }


def _ready_backup(monkeypatch):
    """A configured, recent backup whose target answers, for a test of the checks after it."""
    monkeypatch.setattr(vault_backup, "require_recent", lambda vault: None, raising=False)
    monkeypatch.setattr(vault_backup, "require_ready", lambda vault: None, raising=False)


def _recording_backup(monkeypatch, calls):
    def run_now(vault, *, wait=None, only_backup=False):
        # The migration runs with the worker stopped under its own deadline: it must never wait for another flight.
        assert wait == 0
        calls.append(("backup", vault))
        return _backup_result()

    monkeypatch.setattr(vault_backup, "run_now", run_now)


def test_the_default_migration_backs_up_then_moves_collections_and_pages(vault_root, monkeypatch):
    """One shared step enrols the store, migrates both file layouts, then verifies the vault migration."""
    root = legacy_vault(vault_root)
    calls = []
    _recording_backup(monkeypatch, calls)
    real_collections = collection_admission.migrate_route
    real_vault = vault_migrate.apply_route

    def collections_step(root_arg, **kwargs):
        calls.append(("collections", root_arg))
        return real_collections(root_arg, **kwargs)

    def vault_step(root_arg, **kwargs):
        calls.append(("vault", root_arg))
        return real_vault(root_arg, **kwargs)

    monkeypatch.setattr(collection_admission, "migrate_route", collections_step)
    monkeypatch.setattr(vault_migrate, "apply_route", vault_step)

    result = default_migration.migrate_by_default(root, why="default drill")

    assert [step for step, _ in calls] == ["backup", "collections", "vault"]
    assert all(path == root for _step, path in calls)
    assert result["backup"]["backup"]["state"] == vault_backup.COMPLETE
    assert result["collection_store"]["created"] is True
    assert result["collections"]["status"] == "marker_admitted"
    assert result["migration"]["status"] == "migrated"
    assert result["in_store"] == default_migration.in_store(root) and result["in_store"]["collections"] >= 3
    assert result["downtime"]["expected_seconds"] > 0
    assert mode.store_mode_active(root)

    marker = authority.parse_marker(root, authority.read_marker(root))
    paths = {entry["manifest_path"] for entry in marker["collections"]}
    assert {WORK, PLANNING, X3} <= paths
    assert {entry["layout"] for entry in marker["collections"]} == {"markdown-items", "markdown-log"}
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as store:
        assert store.execute("SELECT COUNT(*) FROM store_pages").fetchone()[0] > 0
        layouts = dict(store.execute("SELECT manifest_path, layout FROM collections"))
        assert layouts[WORK] == "markdown-items"
        assert layouts[X3] == "markdown-log"


def test_the_default_migration_enrols_an_empty_store_for_a_vault_with_no_collections(vault_root, monkeypatch):
    """A vault with nothing to migrate still gets the collection store that store mode needs."""
    init_vault(vault_root)
    calls = []
    _recording_backup(monkeypatch, calls)

    result = default_migration.migrate_by_default(vault_root, why="empty enrolment drill")

    assert result["collection_store"] == {"created": True, "collections_migrated": 0}
    assert mode.store_mode_active(vault_root)
    marker = authority.parse_marker(vault_root, authority.read_marker(vault_root))
    assert marker["collections"] == []
    with closing(connection.open_reader(connection.store_path(vault_root), governed=False)) as store:
        assert store.execute("SELECT COUNT(*) FROM collections").fetchone() == (0,)
        assert store.execute("SELECT COUNT(*) FROM txns").fetchone() == (0,)
        assert store.execute("SELECT COUNT(*) FROM store_pages").fetchone()[0] > 0


def _ledger_in(root, manifest_path):
    """One file Records collection at `manifest_path`, with one row and the audit event its write logs."""
    manifest = root / manifest_path
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(LEDGER_MANIFEST_TEXT, encoding="utf-8")
    (manifest.parent / "Entries").mkdir()
    loaded = collections.load_manifest(root, manifest)
    records.bulk_upsert_records(
        root, manifest_path, why="seed one entry", rows=[{"item": ledger_item()}],
        expected_container_hash=record_formats.load_adapter(root, loaded).read().snapshot)
    stop_writer()


def test_the_default_migration_moves_a_root_layout_vault_and_its_file_collection(vault_root, monkeypatch):
    """Defect: the audit scan read `Knowledge Base/log.md` in every vault, so a root-layout vault, the layout
    every new vault gets, was refused "the migration inputs changed at the final comparison" and kept file mode."""
    init_vault(vault_root, vault_layout=Layout.ROOT)
    _ledger_in(vault_root, "Records/Publications/_collection.md")
    assert (vault_root / "log.md").is_file() and not (vault_root / "Knowledge Base").exists()
    _recording_backup(monkeypatch, [])

    result = default_migration.migrate_by_default(vault_root, why="root layout drill")

    assert result["status"] == "migrated"
    assert result["migration"]["status"] == "migrated"
    assert result["collection_store"] == {"created": True, "collections_migrated": 1}
    assert mode.store_mode_active(vault_root)


def test_a_vault_without_its_activity_log_names_the_missing_log(vault_root, monkeypatch):
    """A collection's audit history lives in the activity log. Without the log the collection waits in files and
    its blocker names the log, instead of a refusal that says the inputs changed."""
    init_vault(vault_root)
    _ledger_in(vault_root, "Knowledge Base/Records/Publications/_collection.md")
    (vault_root / "Knowledge Base/log.md").unlink()
    _recording_backup(monkeypatch, [])

    result = default_migration.migrate_by_default(vault_root, why="missing log drill")

    assert mode.store_mode_active(vault_root)
    assert result["collection_store"] == {"created": True, "collections_migrated": 0}
    [blocked] = [row for row in result["collections"]["collections"] if row["status"] == "blocked"]
    assert "Knowledge Base/log.md" in blocked["blocker"]["reason"]


def test_a_small_vaults_downtime_estimate_includes_the_cost_that_every_upgrade_pays(vault_root, monkeypatch):
    """Defect that this guards: the estimate scaled the migration step by page count alone, so a small vault
    was promised about a second, while the stop, the store's creation and the restart that every upgrade
    pays took far longer. A small vault's estimate starts from that fixed cost, and its basis names it."""
    init_vault(vault_root)
    _ready_backup(monkeypatch)
    fixed = default_migration.expected_downtime_seconds(0)

    downtime = default_migration.downtime_estimate(vault_root)["downtime"]

    assert fixed > 1.0, "an empty vault's estimate holds no fixed cost"
    assert downtime["expected_seconds"] > fixed
    assert "restart" in downtime["basis"]


def test_a_blocked_collection_waits_in_files_and_never_keeps_the_vault_in_file_mode(vault_root, monkeypatch):
    """Design D16: a vault with no collection store still switches when one collection's proof
    blocks; every file collection waits in files, and the result names them for the service's import."""
    root = legacy_vault(vault_root)
    log = root / X3.replace("_collection.md", "Training Log.md")
    log.write_bytes(log.read_bytes().replace(b"- Tricep Press | blue short | 17\n",
                                             b"- Tricep Press | blue short | 17\nFelt strong today.\n", 1))
    _recording_backup(monkeypatch, [])

    result = default_migration.migrate_by_default(root, why="blocked collection drill")

    assert mode.store_mode_active(root)
    assert result["collection_store"] == {"created": True, "collections_migrated": 0}
    assert [row["path"] for row in result["collections"]["collections"] if row["status"] == "blocked"] == [X3]
    assert not [row["path"] for row in result["collections"]["collections"] if row["status"] == "ready"]
    assert {WORK, PLANNING} <= {row["path"] for row in result["collections"]["collections"] if row["status"] == "skipped"}
    assert authority.parse_marker(root, authority.read_marker(root))["collections"] == []
    assert {WORK, PLANNING, X3} <= set(result["migration"]["file_collections"]["waiting"])


def test_a_stopped_default_migration_discards_its_empty_staging_and_never_publishes_it(vault_root, monkeypatch):
    """The empty store staged for a blocked collection is only the default migration's. A run that stops
    discards it, so a managed handoff does not request the collections step for it; once the collection
    passes again, `collections migrate --apply` stages from the files and moves every one."""
    from evermatter.collection_store import migration

    root = legacy_vault(vault_root)
    log = root / X3.replace("_collection.md", "Training Log.md")
    original = log.read_bytes()
    log.write_bytes(original.replace(b"- Tricep Press | blue short | 17\n",
                                     b"- Tricep Press | blue short | 17\nFelt strong today.\n", 1))
    _recording_backup(monkeypatch, [])
    real_check = migration._require_current_coordinator

    def coordinator_outage(*args, **kwargs):
        monkeypatch.setattr(migration, "_require_current_coordinator", real_check)
        raise CollectionStoreError("COLLECTION_STORE_BUSY", "the coordinator did not answer")

    monkeypatch.setattr(migration, "_require_current_coordinator", coordinator_outage)
    with pytest.raises((CollectionStoreError, OpError)):
        default_migration.migrate_by_default(root, why="stopped before publication")
    assert not connection.store_path(root).exists()
    # The supervisor requests a handoff's collections step while any staging directory exists.
    assert connection.migration_staging_directories(root) == []
    log.write_bytes(original)

    result = collection_admission.migrate_route(root, step="apply")

    assert result["verdict"] == "migratable"
    paths = {entry["manifest_path"] for entry in authority.parse_marker(root, authority.read_marker(root))["collections"]}
    assert {WORK, PLANNING, X3} <= paths



def test_a_stopped_default_migration_keeps_its_own_error_when_its_staging_cannot_be_read(
    vault_root, monkeypatch, caplog
):
    """The empty-staging discard runs after the cutover. A busy store there must not replace the run's own
    outcome with a database error, and the owner's log says the staging stayed."""
    import sqlite3

    from evermatter.collection_store import migration

    root = legacy_vault(vault_root)
    log = root / X3.replace("_collection.md", "Training Log.md")
    log.write_bytes(log.read_bytes().replace(b"- Tricep Press | blue short | 17\n",
                                             b"- Tricep Press | blue short | 17\nFelt strong today.\n", 1))
    _recording_backup(monkeypatch, [])
    real_check = migration._require_current_coordinator
    real_stageable = migration._require_stageable
    stopped = []

    def coordinator_outage(*args, **kwargs):
        monkeypatch.setattr(migration, "_require_current_coordinator", real_check)
        stopped.append(True)
        raise CollectionStoreError("COLLECTION_STORE_BUSY", "the coordinator did not answer")

    def busy_after_the_stop(root_arg):
        if stopped:
            raise sqlite3.OperationalError("database is locked")
        return real_stageable(root_arg)

    monkeypatch.setattr(migration, "_require_current_coordinator", coordinator_outage)
    monkeypatch.setattr(migration, "_require_stageable", busy_after_the_stop)
    with caplog.at_level("WARNING", logger=migration.__name__), \
            pytest.raises((CollectionStoreError, OpError)) as raised:
        default_migration.migrate_by_default(root, why="stopped before publication")

    assert "COLLECTION_STORE_BUSY" in str(raised.value)
    assert stopped
    assert any("staging" in record.getMessage() for record in caplog.records)

def test_a_rerun_after_a_stopped_default_migration_still_names_the_blocked_collection(vault_root, monkeypatch):
    """The empty staging a stopped run left is staged again, so the rerun's report names the
    collection that still blocks instead of reporting nothing to migrate."""
    from evermatter.collection_store import migration

    root = legacy_vault(vault_root)
    log = root / X3.replace("_collection.md", "Training Log.md")
    log.write_bytes(log.read_bytes().replace(b"- Tricep Press | blue short | 17\n",
                                             b"- Tricep Press | blue short | 17\nFelt strong today.\n", 1))
    _recording_backup(monkeypatch, [])
    real_check = migration._require_current_coordinator

    def coordinator_outage(*args, **kwargs):
        monkeypatch.setattr(migration, "_require_current_coordinator", real_check)
        raise CollectionStoreError("COLLECTION_STORE_BUSY", "the coordinator did not answer")

    monkeypatch.setattr(migration, "_require_current_coordinator", coordinator_outage)
    with pytest.raises((CollectionStoreError, OpError)):
        default_migration.migrate_by_default(root, why="stopped before publication")

    result = default_migration.migrate_by_default(root, why="rerun")

    assert mode.store_mode_active(root)
    assert result["collections"]["blocked"] == [X3]
    assert authority.parse_marker(root, authority.read_marker(root))["collections"] == []


def test_a_default_migration_beside_a_collection_store_names_a_collection_that_discovery_blocks(
    vault_root, monkeypatch
):
    """With a store and nothing to move, the collections step does not run, and its result still names the
    copied collection folder that discovery blocks, so the owner learns what stays in files and why."""
    root = legacy_vault(vault_root)
    assert collection_admission.migrate_route(root, step="apply")["status"] == "marker_admitted"
    copy = root / "Knowledge Base" / "Records" / "Work copy" / "_collection.md"
    copy.parent.mkdir(parents=True)
    copy.write_bytes((root / WORK).read_bytes())
    _recording_backup(monkeypatch, [])

    result = default_migration.migrate_by_default(root, why="blocked copy drill")

    assert mode.store_mode_active(root)
    assert result["collections"]["blocked"] == [copy.relative_to(root).as_posix()]


def test_a_backup_refusal_is_first_and_leaves_file_mode_untouched(vault_root, monkeypatch):
    """The migration never starts without the product backup's reachable target."""
    init_vault(vault_root)

    def run_now(vault, *, wait=None, only_backup=False):
        raise vault_backup.BackupError(vault_backup.NOT_CONFIGURED)

    monkeypatch.setattr(vault_backup, "run_now", run_now)

    with pytest.raises(vault_backup.BackupError) as caught:
        default_migration.migrate_by_default(vault_root, why="no backup drill")

    assert caught.value.code == vault_backup.NOT_CONFIGURED
    assert not connection.store_path(vault_root).exists()
    assert mode.state(vault_root) == mode.FILE_MODE


@pytest.mark.parametrize(
    "entry,state",
    [
        ({"state": vault_backup.FAILED, "code": "some_code", "findings": []}, vault_backup.FAILED),
        (
            {"state": vault_backup.PARTIAL, "code": "source_unreadable", "snapshot_id": "0123456789abcdef", "findings": []},
            vault_backup.PARTIAL,
        ),
    ],
)
def test_an_incomplete_backup_refuses_and_leaves_file_mode_untouched(vault_root, monkeypatch, entry, state):
    """A backup that did not complete never lets the migration touch the vault."""
    init_vault(vault_root)

    def run_now(vault, *, wait=None, only_backup=False):
        return {"ran": ["backup"], "backup": entry}

    monkeypatch.setattr(vault_backup, "run_now", run_now)

    with pytest.raises(OpError) as caught:
        default_migration.migrate_by_default(vault_root, why="incomplete backup drill")

    assert caught.value.code == default_migration.BACKUP_INCOMPLETE
    assert state in str(caught.value)
    assert not connection.store_path(vault_root).exists()
    assert mode.state(vault_root) == mode.FILE_MODE


def test_a_vault_migration_refusal_leaves_the_pages_in_file_mode(vault_root, monkeypatch, capsys):
    """A refusal after collection migration is named, while the vault itself never enters store mode."""
    legacy_vault(vault_root)
    _recording_backup(monkeypatch, [])

    def refuse(root, **kwargs):
        raise CollectionStoreError("VAULT_STORE_TEST_REFUSAL", "the verified migration refused")

    monkeypatch.setattr(vault_migrate, "apply_route", refuse)

    with pytest.raises(CollectionStoreError) as caught:
        default_migration.migrate_by_default(vault_root, why="refusal drill")

    assert caught.value.code == "VAULT_STORE_TEST_REFUSAL"
    assert mode.state(vault_root) == mode.FILE_MODE
    assert connection.store_path(vault_root).exists()

    assert cli.main(["store-mode", "migrate", "--apply", "--why", "move the vault", "--vault", str(vault_root)]) == 1
    reason = capsys.readouterr().err
    assert "collections are already in the store" in reason and "The pages are still in files" in reason


def test_init_creates_a_new_vault_in_store_mode_when_the_default_capability_is_on(vault_root, monkeypatch):
    """A fresh init enrols its empty collection store and verifies its scaffold into store mode."""
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})

    report = init_vault(vault_root)

    assert report["store_mode"] is True
    assert mode.store_mode_active(vault_root)
    marker = authority.parse_marker(vault_root, authority.read_marker(vault_root))
    assert marker["collections"] == []
    with closing(connection.open_reader(connection.store_path(vault_root), governed=False)) as store:
        assert store.execute("SELECT COUNT(*) FROM store_pages").fetchone()[0] > 0
        assert store.execute("SELECT COUNT(*) FROM collections").fetchone() == (0,)


@pytest.mark.parametrize(("known_by", "named"), [
    ("the vault path in the environment", "EVERMATTER_VAULT_PATH"),
    ("the lease that it saved under", "EVERMATTER_WRITER_LEASE_VAULT_ID"),
])
def test_init_of_a_second_vault_leaves_the_first_one_able_to_save(vault_root, monkeypatch, capsys, known_by, named):
    """Defect: a new vault took the fence of a lease id that a file-mode vault saves under, which then never saved again."""
    init_vault(vault_root)
    stop_writer()
    second = vault_root.with_name("second")
    first_vaults_lease = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    if known_by == "the lease that it saved under":
        monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(second))
        first_vaults_lease.release(first_vaults_lease.acquire().fencing_token)
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})

    assert cli._dispatch_main(["init", "--vault", str(second)]) == 0

    shown = capsys.readouterr().out
    assert named in shown and "file mode" in shown and default_migration.OWNER_COMMAND in shown
    assert mode.state(second) == mode.FILE_MODE and not connection.store_path(second).exists()
    assert first_vaults_lease.acquire().granted


@pytest.mark.parametrize("command", [["store-mode", "migrate", "--apply", "--why", "move the vault"],
                                     ["collections", "migrate", "--apply"],
                                     ["collections", "create", "--manifest-path", "Lamps/_collection.md",
                                      "--manifest-file", "/dev/null", "--why", "keep lamps"],
                                     ["collections", "cutover", "--plan-id", "plan", "--why", "move the vault",
                                      "--backup-to", "snapshot"]], ids=["pages", "collections", "create", "cutover"])
def test_a_move_under_the_settings_of_another_vault_leaves_both_vaults_as_they_are(vault_root, capsys, command):
    """Defect: moving a second vault took the fence of the vault that the settings name."""
    for vault in (vault_root, second := vault_root.with_name("second")):
        init_vault(vault)
        stop_writer()
    lease = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())

    assert cli.main([*command, "--vault", str(second)]) == 1

    shown = capsys.readouterr().err
    assert default_migration.SETTINGS_OF_ANOTHER_VAULT in shown and "Set EVERMATTER_VAULT_PATH" in shown
    assert mode.state(second) == mode.FILE_MODE and not connection.store_path(second).exists()
    assert lease.acquire().granted


def test_an_upgrade_move_under_the_settings_of_another_vault_makes_no_backup_and_moves_nothing(vault_root, monkeypatch):
    for vault in (vault_root, second := vault_root.with_name("second")):
        init_vault(vault)
        stop_writer()
    backups = []
    _recording_backup(monkeypatch, backups)
    lease = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())

    with pytest.raises(OpError) as caught:
        default_migration.migrate_by_default(second, why="upgrade")

    assert caught.value.code == default_migration.SETTINGS_OF_ANOTHER_VAULT and not backups
    assert mode.state(second) == mode.FILE_MODE and not connection.store_path(second).exists()
    assert lease.acquire().granted


def test_init_without_the_operator_credential_names_the_setting(vault_root, monkeypatch, capsys):
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
    monkeypatch.delenv("EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN")

    assert cli._dispatch_main(["init", "--vault", str(vault_root)]) == 0

    shown = capsys.readouterr().out
    assert "file mode" in shown and "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN" in shown


def test_a_vault_that_moved_without_collections_returns_to_files_and_moves_again(
        vault_root, monkeypatch, tmp_path, capsys):
    """Defect: the export of an empty collection store wrote a record that no command could read back, so the vault
    could neither finish the export, nor give it up, nor move again."""
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
    assert init_vault(vault_root)["store_mode"] is True
    stop_writer()
    rollback.apply_route(vault_root, export_to=tmp_path / "audit", why="back to files")
    stop_writer()

    def exported(*flags):
        capsys.readouterr()
        code = cli._collections_main(["export", "--vault", str(vault_root), *flags])
        stop_writer()
        return code, capsys.readouterr().out

    code, shown = exported("--dry-run")
    assert code == 0
    plan = json.loads(shown)["plan_id"]
    with monkeypatch.context() as stopped:
        stopped.setattr(export, "_write_and_verify", partial(_fail, CollectionStoreError("STOPPED", "a stop")))
        assert exported("--plan-id", plan, "--why", "a downgrade")[0] == 1
    code, shown = exported("--plan-id", plan, "--why", "a downgrade")
    assert code == 0 and json.loads(shown)["status"] == "exported"
    assert not connection.store_path(vault_root).exists()

    default_migration.migrate_for_owner(vault_root, why="the owner moves it")
    assert mode.store_mode_active(vault_root)


def test_init_and_owner_move_name_the_command_for_unfinished_collections(vault_root, monkeypatch, capsys):
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
    _full_disk(monkeypatch, lasts=True)

    assert cli.main(["init", "--vault", str(vault_root)]) == 0
    init_message = capsys.readouterr().out
    assert default_migration.collections_unfinished(vault_root)
    stop_writer()

    assert cli.main(["store-mode", "migrate", "--apply", "--why", "move the vault", "--vault", str(vault_root)]) == 1
    owner_message = capsys.readouterr().err

    for message in (init_message, owner_message):
        assert "The step that moves the collections did not finish" in message
        assert "`evermatter collections migrate --apply`" in message


def test_init_keeps_file_mode_while_the_default_capability_stays_unreleased(vault_root):
    """The new fence is not in RELEASED, so ordinary init behavior cannot change by accident."""
    report = init_vault(vault_root)

    assert report.get("store_mode") is not True
    assert mode.state(vault_root) == mode.FILE_MODE
    assert not connection.store_path(vault_root).exists()


def test_first_start_migrates_a_file_mode_vault_when_its_capability_is_on(vault_root, monkeypatch):
    """Startup runs the same backup-first step before it opens any serving runtime state."""
    from evermatter import server_runtime
    from evermatter.governance import projection_runtime

    init_vault(vault_root)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault_root))
    monkeypatch.setattr(
        capability,
        "RELEASED",
        RELEASED | {capability.VAULT_STORE_FIRST_START_V1},
    )
    _recording_backup(monkeypatch, [])
    monkeypatch.setattr(server_runtime, "_start_metrics_persistence", lambda: None)
    monkeypatch.setattr(projection_runtime, "preactivate_projection_runtime", lambda root: None)

    runtime = server_runtime.initialize_runtime(load_dotenv_func=lambda **_kwargs: None)

    assert runtime.vault_root == vault_root
    assert mode.store_mode_active(vault_root)


def test_a_supervised_worker_leaves_the_first_start_migration_to_the_supervisor(vault_root, monkeypatch):
    """The standby or cold worker of a managed upgrade must not migrate beside its supervisor."""
    from evermatter import server_runtime

    init_vault(vault_root)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault_root))
    monkeypatch.setenv("EVERMATTER_STORE_MIGRATION_OWNER", "supervisor")
    monkeypatch.setattr(
        capability,
        "RELEASED",
        RELEASED | {capability.VAULT_STORE_FIRST_START_V1},
    )
    backups = []
    _recording_backup(monkeypatch, backups)

    server_runtime._migrate_file_mode_at_first_start(vault_root)

    assert mode.state(vault_root) == mode.FILE_MODE
    assert backups == []

    monkeypatch.delenv("EVERMATTER_STORE_MIGRATION_OWNER")
    server_runtime._migrate_file_mode_at_first_start(vault_root)
    assert mode.store_mode_active(vault_root)
    assert backups


def test_a_read_only_vault_start_leaves_it_in_file_mode(vault_root, monkeypatch):
    """A vault set read-only for a move restarts to drain its work; migrating its storage then would change it
    mid-move. The migration waits until the mode is lifted."""
    from evermatter import server_runtime, serving_vault

    init_vault(vault_root)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault_root))
    monkeypatch.setenv(serving_vault.READ_ONLY_ENV, "1")
    monkeypatch.setattr(
        capability,
        "RELEASED",
        RELEASED | {capability.VAULT_STORE_FIRST_START_V1},
    )
    backups = []
    _recording_backup(monkeypatch, backups)

    server_runtime._migrate_file_mode_at_first_start(vault_root)

    assert mode.state(vault_root) == mode.FILE_MODE
    assert backups == []


def test_a_cloud_cell_start_leaves_a_file_mode_vault_to_cell_init(vault_root, monkeypatch):
    """Defect: a Cloud cell's serving start ran the first-start migration outside an upgrade hold, and the refusal
    of that migration then stopped the cell from serving. Only cell-init changes a cell's mode, on the hold's key."""
    from evermatter import cloud_cell, server_runtime

    init_vault(vault_root)
    monkeypatch.setenv(cloud_cell.CLOUD_MODE_ENV, "1")
    monkeypatch.setattr(
        capability,
        "RELEASED",
        RELEASED | {capability.VAULT_STORE_FIRST_START_V1},
    )
    backups = []
    _recording_backup(monkeypatch, backups)

    server_runtime._migrate_file_mode_at_first_start(vault_root)

    assert mode.state(vault_root) == mode.FILE_MODE
    assert backups == []


def test_a_second_store_migration_owner_refuses_instead_of_running_a_second_backup(vault_root, monkeypatch):
    """The per-vault lock makes the whole backup-and-migration step single-owner."""
    from evermatter import state_paths

    init_vault(vault_root)
    backups = []
    _recording_backup(monkeypatch, backups)
    lock = FileLock(
        state_paths.ensure_vault_state_dir(vault_root) / "vault-store-default-migration.lock",
        thread_local=False,
    )

    with lock:
        with pytest.raises(Exception) as caught:
            default_migration.migrate_by_default(vault_root, why="competing owner drill")

    assert getattr(caught.value, "code", None) == "VAULT_STORE_MIGRATION_IN_PROGRESS"
    assert "another process is migrating this vault" in str(caught.value)
    assert backups == []
    assert mode.state(vault_root) == mode.FILE_MODE


def test_first_start_surfaces_a_competing_store_migration_owner(vault_root, monkeypatch):
    """A worker that starts while the managed migration owns the vault refuses to serve."""
    from evermatter import server_runtime, state_paths

    init_vault(vault_root)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault_root))
    monkeypatch.setattr(
        capability,
        "RELEASED",
        RELEASED | {capability.VAULT_STORE_FIRST_START_V1},
    )
    backups = []
    _recording_backup(monkeypatch, backups)
    lock = FileLock(
        state_paths.ensure_vault_state_dir(vault_root) / "vault-store-default-migration.lock",
        thread_local=False,
    )

    with lock:
        with pytest.raises(RuntimeError) as caught:
            server_runtime._migrate_file_mode_at_first_start(vault_root)

    message = str(caught.value)
    assert "VAULT_STORE_MIGRATION_IN_PROGRESS" in message
    assert server_runtime.LAST_FILE_MODE_RELEASE in message
    assert backups == []
    assert mode.state(vault_root) == mode.FILE_MODE


def test_a_completed_default_migration_is_already_store_without_a_second_backup(vault_root, monkeypatch):
    init_vault(vault_root)
    backups = []
    _recording_backup(monkeypatch, backups)

    first = default_migration.migrate_by_default(vault_root, why="first drill")
    assert first["status"] == "migrated"
    backup_count = len(backups)

    second = default_migration.migrate_by_default(vault_root, why="second drill")

    assert second["status"] == "already-store"
    assert "backup" not in second
    assert len(backups) == backup_count


def test_first_start_refusal_names_the_refusal_and_the_last_file_mode_release(vault_root, monkeypatch):
    """When file mode has retired, a vault that cannot migrate never serves stale files."""
    from evermatter import server_runtime

    init_vault(vault_root)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault_root))
    monkeypatch.setattr(
        capability,
        "RELEASED",
        RELEASED | {capability.VAULT_STORE_FIRST_START_V1},
    )

    def run_now(vault, *, wait=None, only_backup=False):
        raise vault_backup.BackupError(vault_backup.NOT_CONFIGURED)

    monkeypatch.setattr(vault_backup, "run_now", run_now)

    with pytest.raises(RuntimeError) as caught:
        server_runtime.initialize_runtime(load_dotenv_func=lambda **_kwargs: None)

    message = str(caught.value)
    assert vault_backup.NOT_CONFIGURED in message
    assert server_runtime.LAST_FILE_MODE_RELEASE in message
    assert "configure a backup target" in message
    assert mode.state(vault_root) == mode.FILE_MODE


def test_first_start_refusal_covers_a_plan_failure_without_a_doubled_code(vault_root, monkeypatch):
    """A preflight refusal before the migration starts gets the same refusal shape."""
    from evermatter import server_runtime

    init_vault(vault_root)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault_root))
    monkeypatch.setattr(
        capability,
        "RELEASED",
        RELEASED | {capability.VAULT_STORE_FIRST_START_V1},
    )

    def refuse_plan(vault):
        raise OpError("COLLECTION_MARKER_MALFORMED", "the collection marker cannot be read")

    monkeypatch.setattr(default_migration, "migration_plan", refuse_plan)

    with pytest.raises(RuntimeError) as caught:
        server_runtime.initialize_runtime(load_dotenv_func=lambda **_kwargs: None)

    message = str(caught.value)
    assert "COLLECTION_MARKER_MALFORMED" in message
    assert "the collection marker cannot be read" in message
    assert server_runtime.LAST_FILE_MODE_RELEASE in message
    assert message.count("COLLECTION_MARKER_MALFORMED") == 1
    assert mode.state(vault_root) == mode.FILE_MODE


def test_the_managed_migrator_command_runs_the_shared_default_migration(vault_root, monkeypatch, capsys):
    """The target release's managed migrator entrypoint performs the same end-to-end migration."""
    from evermatter.__main__ import main

    init_vault(vault_root)
    _recording_backup(monkeypatch, [])

    assert main([
        "maintain", "--vault", str(vault_root), "--migrate-state", "--offline",
        "--migrate-store-default", "--json",
    ]) == 0

    assert mode.store_mode_active(vault_root)
    payload = __import__("json").loads(capsys.readouterr().out)
    assert payload["success"] is True
    assert payload["data"]["vault_store"]["status"] == "migrated"


def test_the_managed_migrator_command_reports_a_backup_refusal_as_json(vault_root, monkeypatch, capsys):
    """The managed step must carry the refusal reason back to the handoff instead of a bare traceback."""
    from evermatter.__main__ import main

    init_vault(vault_root)

    def run_now(vault, *, wait=None, only_backup=False):
        raise vault_backup.BackupError(vault_backup.NOT_CONFIGURED)

    monkeypatch.setattr(vault_backup, "run_now", run_now)

    assert main([
        "maintain", "--vault", str(vault_root), "--migrate-state", "--offline",
        "--migrate-store-default", "--json",
    ]) == 1

    payload = __import__("json").loads(capsys.readouterr().out)
    assert payload["success"] is False
    assert vault_backup.NOT_CONFIGURED in payload["error"]["message"]
    assert mode.state(vault_root) == mode.FILE_MODE


def _ready_backup_in_target(runtime):
    probe = runtime._interpreter_probe
    source = str(Path(service_manager.__file__).parents[1])
    prelude = (
        f"import sys; sys.path.insert(0, {source!r})\n"
        "from exomem import vault_backup\n"
        "from exomem.collection_store import capability\n"
        "capability.RELEASED |= {capability.VAULT_STORE_V1}\n"
        "vault_backup.require_recent = vault_backup.require_ready = lambda root: None\n"
    )

    async def with_ready_backup(interpreter, code, **options):
        return await probe(interpreter, prelude + code, **options)

    runtime._interpreter_probe = with_ready_backup


@pytest.mark.skipif(sys.platform != "linux", reason="The test runs the Linux upgrade supervisor")
@pytest.mark.usefixtures("own_children")
def test_store_move_refusals_keep_page_names_out_of_managed_output(vault_root, monkeypatch, tmp_path, capfd):
    from evermatter import server_runtime

    init_vault(vault_root)
    notes = managed_root(vault_root) / "Notes"
    names = ("Seed Log.md", "seed log.md")
    for name in names:
        (notes / name).write_text("---\ntitle: Seed Log\ntype: note\n---\n# Seed Log\n", encoding="utf-8")
    if (notes / names[0]).samefile(notes / names[1]):
        pytest.skip("the fixture needs a filesystem that keeps both spellings")
    _recording_backup(monkeypatch, [])

    assert cli.main(["store-mode", "migrate", "--dry-run", "--vault", str(vault_root)]) == 1
    owner_refusal = capfd.readouterr().err
    assert all(name in owner_refusal for name in names)

    async def managed_refusals():
        runtime = service_manager.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime._operator_credential = lambda: (OPERATOR_SECRET, None)
        _ready_backup_in_target(runtime)
        with pytest.raises(service_manager.StoreMoveRefused) as planned:
            await runtime.store_default_plan({"python": sys.executable})

        older_python = tmp_path / "older-python"
        old_reason = f"the move refused at {notes / names[0]}"
        older_python.write_text(
            f"#!{sys.executable}\nimport json, sys\nreason = {old_reason!r}\n"
            "print(json.dumps({'error': {'message': reason}}))\nprint(reason, file=sys.stderr)\nsys.exit(1)\n"
        )
        older_python.chmod(0o700)
        with pytest.raises(service_manager.StoreMoveFailed) as older:
            await runtime.migrate_store_default({"python": str(older_python)}, timeout=10)
        assert all(name not in str(older.value) for name in names)

        return str(planned.value)

    planned_refusal = asyncio.run(managed_refusals())
    assert cli.main(["maintain", "--vault", str(vault_root), "--migrate-state", "--offline",
                     "--migrate-store-default", "--json"]) == 1
    captured = capfd.readouterr()
    migrator_refusal = json.loads(captured.out)["error"]["message"]
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_FIRST_START_V1})
    monkeypatch.delenv(server_runtime.STORE_MIGRATION_OWNER_ENV, raising=False)
    with pytest.raises(RuntimeError) as first_start:
        server_runtime._migrate_file_mode_at_first_start(vault_root)
    assert first_start.value.__suppress_context__
    for refusal in (planned_refusal, migrator_refusal, str(first_start.value)):
        assert all(name not in refusal for name in names)
        assert "CASE_COLLISION" in refusal and "store-mode migrate --dry-run" in refusal
    assert all(name not in captured.out + captured.err for name in names)
    assert mode.state(vault_root) == mode.FILE_MODE


@pytest.mark.skipif(sys.platform != "linux", reason="The test runs the Linux upgrade supervisor")
@pytest.mark.parametrize("collections", [False, True], ids=["state", "state-and-collections"])
@pytest.mark.usefixtures("own_children")
def test_a_failed_offline_preparation_leaves_its_cause_in_the_journal(tmp_path, monkeypatch, capfd, collections):
    """Defect: the service stayed stopped, and neither the journal nor the upgrade's answer said why."""
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(tmp_path))
    target = tmp_path / "target-python"
    target.write_text(f"#!{sys.executable}\nimport sys\nprint('the report names the cause')\n"
                      "print('and so does the error stream', file=sys.stderr)\nsys.exit(1)\n")
    target.chmod(0o700)

    async def scenario():
        runtime = service_manager.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime._operator_credential = lambda: (OPERATOR_SECRET, None)
        runtime.store_migration_owner = True
        runtime.collections_migration = {"state": "requested"} if collections else None
        with pytest.raises(RuntimeError, match="offline target preparation failed"):
            await runtime.migrate({"python": str(target)}, timeout=30)

    asyncio.run(scenario())
    shown = capfd.readouterr()
    assert "the report names the cause" in shown.out and "and so does the error stream" in shown.err


@pytest.mark.usefixtures("own_children")
def test_a_rejected_operator_token_refuses_the_move_before_the_second_stop(vault_root, monkeypatch, tmp_path):
    from evermatter import writer_lease

    init_vault(vault_root)
    reader = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    before = reader.collection_store_fence()

    async def scenario():
        manager, _, worker, target = _store_default_supervisor(tmp_path)
        runtime = service_manager.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
        runtime._operator_credential = lambda: ("rejected-fixture-credential", None)
        _ready_backup_in_target(runtime)
        worker.store_default_plan = runtime.store_default_plan
        refused = await manager.upgrade(target)
        assert refused["ok"] is True
        assert refused["handoff"]["vault_store"]["state"] == "refused"
        assert "rejected the operator credential" in refused["handoff"]["vault_store"]["reason"]
        assert worker.events.count("stop") == 1 and "store-migrate" not in worker.events

        worker.events.clear()
        runtime._operator_credential = lambda: (OPERATOR_SECRET, None)

        class Migrator:
            returncode = 0

            async def wait(self):
                return 0

        async def spawn(command, *, environment, stdout, **options):
            assert environment[OPERATOR] == OPERATOR_SECRET
            stdout.write(b'{"data": {"vault_store": {"status": "migrated"}}}')
            runtime.child = Migrator()

        async def stop_migrator(timeout):
            runtime.child = None

        async def migrate(target, timeout):
            # Replacing the file between the plan and the second stop cannot substitute a credential.
            runtime._operator_credential = lambda: ("replaced-fixture-credential", None)
            return await runtime.migrate_store_default(target, timeout)

        runtime._spawn = spawn
        runtime.stop = stop_migrator
        worker.migrate_store_default = migrate
        admitted = await manager.upgrade(target)
        assert admitted["handoff"]["vault_store"]["state"] == "migrated"
        assert worker.events.count("stop") == 2

    asyncio.run(scenario())
    assert reader.collection_store_fence() == before


def test_the_default_capability_is_the_managed_migration_declaration(monkeypatch):
    """The target declares the managed step only when its default capability is released."""
    monkeypatch.setattr(capability, "RELEASED", RELEASED)
    assert capability.VAULT_STORE_DEFAULT_V1 not in capability.offline_migrations()
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
    assert capability.VAULT_STORE_DEFAULT_V1 in capability.offline_migrations()
    assert capability.VAULT_STORE_FIRST_START_V1 not in capability.offline_migrations()
    monkeypatch.setattr(
        capability,
        "RELEASED",
        RELEASED | {capability.VAULT_STORE_DEFAULT_V1, capability.VAULT_STORE_FIRST_START_V1},
    )
    assert capability.VAULT_STORE_FIRST_START_V1 in capability.offline_migrations()


def test_the_owner_keeps_referent_counts_after_the_default_migration_enrols_an_empty_collection_store(
    vault_root, monkeypatch
):
    """Design D8: an enrolled collection store that routes no collection owns no path, so the release
    gate stays open for the owner, who still receives the counts that only the owner may see."""
    from evermatter import commands

    init_vault(vault_root)
    for folder, entity_type, title in (("People", "person", "Jane Zephyr"), ("Organizations", "organization", "Acme Corp"),
                                       ("Organizations", "organization", "Secretco Holdings")):
        page = vault_root / "Knowledge Base" / "Entities" / folder / f"{title.lower().replace(' ', '-')}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(f"---\ntype: entity\nentity_type: {entity_type}\ntitle: {title}\nstatus: active\n"
                        f"---\n# {title}\n\n{title} entity page.\n", encoding="utf-8")
    _recording_backup(monkeypatch, [])
    default_migration.migrate_by_default(vault_root, why="empty collection store drill")
    assert authority.parse_marker(vault_root, authority.read_marker(vault_root))["collections"] == []
    ask = next(command for command in commands.PRODUCT_COMMANDS if command.name == "ask_memory")

    answer = writer_lease.invoke_command(ask, vault_root, query="which person is Jane Zephyr", detail="full")

    assert answer["referents"]["reasons"]["type_mismatch"] == 2, answer["referents"]


def _unconfigured_backup(root, monkeypatch):
    monkeypatch.delenv(vault_backup.CONFIG_ENV, raising=False)


def _no_recorded_backup(root, monkeypatch):
    secret = root.parent / "backup-password"
    secret.write_text("an invented repository password\n", encoding="utf-8")
    config = root.parent / "backup.json"
    config.write_text(json.dumps({"vaults": {str(root.resolve()): {
        "repository": str(root.parent / "repository"), "password_file": str(secret)}}}), encoding="utf-8")
    monkeypatch.setenv(vault_backup.CONFIG_ENV, str(config))
    monkeypatch.setattr(vault_backup, "require_ready", lambda vault: None)


def _unsupported_platform(root, monkeypatch):
    _ready_backup(monkeypatch)
    monkeypatch.setattr(capability, "sys", SimpleNamespace(platform="win32"))


def _no_lease(root, monkeypatch):
    _ready_backup(monkeypatch)
    stop_writer()
    for name in _lease_environment(root, ""):
        if name.startswith("EVERMATTER_WRITER_LEASE_"):
            monkeypatch.delenv(name)


def _coordinator_down(root, monkeypatch):
    _ready_backup(monkeypatch)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_URL", "http://127.0.0.1:1")


def _case_twins(root, monkeypatch):
    _ready_backup(monkeypatch)
    # The refusal reads names, so a filesystem that folds case can supply the pair too.
    listed = vault_migrate.ownership.iter_owned

    def twinned(vault, **kwargs):
        for file in listed(vault, **kwargs):
            yield file
            if file.rel.endswith("index.md"):
                yield replace(file, rel=file.rel.replace("index.md", "INDEX.md"))

    monkeypatch.setattr(vault_migrate.ownership, "iter_owned", twinned)


def _governance_catalog(root, monkeypatch):
    _ready_backup(monkeypatch)
    from evermatter.governance import store as governance_store

    monkeypatch.setattr(governance_store, "authorization_session_schema_version", lambda vault: 4)


def _erasure_enabled(root, monkeypatch):
    _ready_backup(monkeypatch)
    monkeypatch.setenv("EVERMATTER_SOURCE_ERASURE_POLICY", '{"enabled_systems":["archive"]}')


def _erasure_policy_unreadable(root, monkeypatch):
    _ready_backup(monkeypatch)
    monkeypatch.setenv("EVERMATTER_SOURCE_ERASURE_POLICY", "not json")


def _custody(root, *, complete):
    reference = memory_refs.memory_ref(memory_refs.new_id())
    path = source_custody.manifest_path(root, reference)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source_custody.Manifest(
        source_ref=source_custody.context_refs.stored(reference), allocated_hash="0" * 64,
        retirement=source_custody.RetirementFence(operation_id="erase-one", source_hash="0" * 64, complete=complete),
    ).model_dump_json(), encoding="utf-8")
    return path


def _erasure_unfinished(root, monkeypatch):
    _ready_backup(monkeypatch)
    _custody(root, complete=False)


def _custody_unreadable(root, monkeypatch):
    _ready_backup(monkeypatch)
    _custody(root, complete=True).write_text("{", encoding="utf-8")


ERASURE_CASES = [_erasure_enabled, _erasure_policy_unreadable, _erasure_unfinished, _custody_unreadable]


@pytest.mark.parametrize(("prepare", "code"), [
    (_unconfigured_backup, vault_backup.NOT_CONFIGURED),
    (_no_recorded_backup, "backup_not_recent"),
    (_unsupported_platform, "VAULT_STORE_WINDOWS_UNSUPPORTED"),
    (_no_lease, collection_admission.COORDINATION_REQUIRED),
    (_coordinator_down, "WRITER_COORDINATOR_UNAVAILABLE"),
    (_case_twins, "CASE_COLLISION"),
    (_governance_catalog, availability.GOVERNANCE_CATALOG),
    *((case, "VAULT_STORE_SOURCE_ERASURE_IN_USE") for case in ERASURE_CASES),
])
def test_the_plan_refuses_while_the_worker_serves_what_the_move_would_refuse(vault_root, monkeypatch, prepare, code):
    """Defect: the plan answered with an estimate alone, so a move that could never succeed still stopped the
    verified worker a second time on every upgrade."""
    init_vault(vault_root)
    prepare(vault_root, monkeypatch)

    with pytest.raises(Exception) as caught:
        default_migration.downtime_estimate(vault_root)

    assert getattr(caught.value, "code", None) == code
    assert not connection.store_path(vault_root).exists()


def test_a_vault_without_a_backup_is_refused_before_the_walk(vault_root, monkeypatch):
    """Requests wait during the plan, and a missing backup is one file read away."""
    init_vault(vault_root)
    _unconfigured_backup(vault_root, monkeypatch)
    walked = []
    monkeypatch.setattr(vault_migrate, "preflight", lambda root, **_kwargs: walked.append(root))

    with pytest.raises(vault_backup.BackupError) as caught:
        default_migration.downtime_estimate(vault_root)
    assert caught.value.code == vault_backup.NOT_CONFIGURED and walked == []


def test_the_plan_counts_the_pages_in_the_walk_that_checks_them(vault_root, monkeypatch):
    init_vault(vault_root)
    _ready_backup(monkeypatch)
    counted = default_migration._page_count(vault_root)
    monkeypatch.setattr(default_migration, "_page_count", lambda root: pytest.fail("the plan walked the vault again"))
    assert default_migration.downtime_estimate(vault_root)["pages"] == counted > 0


def test_the_plan_of_a_vault_that_can_move_is_its_estimate(vault_root, monkeypatch):
    """A missing collection store is no refusal here, because the default move creates it. The plan binds the
    owner itself: the supervisor asks for it outside any library scope."""
    init_vault(vault_root)
    _ready_backup(monkeypatch)
    with request_scope(None):
        plan = default_migration.downtime_estimate(vault_root)
    assert plan["store_mode"] is False and plan["pages"] > 0
    _recording_backup(monkeypatch, [])
    assert default_migration.migrate_by_default(vault_root, why="planned")["status"] == "migrated"
    monkeypatch.delattr(vault_backup, "require_ready", raising=False)
    assert default_migration.downtime_estimate(vault_root)["store_mode"] is True


@pytest.mark.parametrize("prepare", ERASURE_CASES)
@pytest.mark.parametrize("move", ["explicit", "cell", "init", "default"])
def test_no_route_moves_a_vault_that_still_needs_source_erasure(vault_root, monkeypatch, prepare, move):
    """Store mode refuses every erasure, so a move would take away a privacy function that the host enabled or
    strand an erasure that it admitted. Nothing moves, the collections included."""
    root = legacy_vault(vault_root)
    if move == "explicit":
        assert collection_admission.migrate_route(root, step="apply")["status"] == "marker_admitted"
    prepare(root, monkeypatch)
    _recording_backup(monkeypatch, [])
    run = {
        "explicit": vault_migrate.apply_route,
        "cell": default_migration.migrate_on_cell,
        "init": default_migration.migrate_new_vault,
        "default": default_migration.migrate_by_default,
    }[move]

    with pytest.raises(OpError) as caught:
        run(root, why="a move that loses erasure")

    assert caught.value.code == "VAULT_STORE_SOURCE_ERASURE_IN_USE"
    assert "erasure" in caught.value.message
    assert mode.state(root) == mode.FILE_MODE
    assert connection.store_path(root).exists() is (move == "explicit")


def test_a_finished_erasure_does_not_hold_the_move(vault_root, monkeypatch):
    init_vault(vault_root)
    _custody(vault_root, complete=True)
    monkeypatch.setenv("EVERMATTER_SOURCE_ERASURE_POLICY", '{"enabled_systems":[]}')
    _recording_backup(monkeypatch, [])
    assert default_migration.migrate_by_default(vault_root, why="erasure is finished")["status"] == "migrated"


def test_the_owners_lasting_no_holds_every_default_move_and_not_their_own(vault_root, monkeypatch):
    """Defect: an owner had to decline at each upgrade, and an unattended one moved the vault against their wish."""
    init_vault(vault_root)
    _recording_backup(monkeypatch, [])
    _ready_backup(monkeypatch)
    monkeypatch.setenv(default_migration.KEEP_FILES_ENV, "1")

    for move in (default_migration.downtime_estimate, partial(default_migration.migrate_by_default, why="an upgrade")):
        with pytest.raises(OpError) as caught:
            move(vault_root)
        assert caught.value.code == default_migration.KEPT_IN_FILES
    assert mode.state(vault_root) == mode.FILE_MODE and not connection.store_path(vault_root).exists()

    monkeypatch.setenv(default_migration.KEEP_FILES_ENV, "0")
    assert default_migration.downtime_estimate(vault_root)["store_mode"] is False


def test_kept_and_rolled_back_vaults_tell_the_owner_to_stop_before_the_move(tmp_path, monkeypatch):
    monkeypatch.setattr(mode, "rolled_back", lambda root: True)
    for keep, code in (("1", default_migration.KEPT_IN_FILES), ("0", default_migration.ROLLED_BACK)):
        monkeypatch.setenv(default_migration.KEEP_FILES_ENV, keep)
        with pytest.raises(OpError) as caught:
            default_migration.refuse_against_the_owner(tmp_path)
        assert caught.value.code == code
        message = caught.value.message
        assert message.index("stop the service") < message.index("`evermatter backup run`")
        assert default_migration.OWNER_COMMAND in message


@pytest.mark.parametrize("no", ["y", "enabled", "Keep"])
def test_a_no_in_unexpected_words_keeps_the_vault_in_files_also_a_new_one(vault_root, monkeypatch, no):
    """Defect: a "no" that is not one of four words moved the vault, and init did not read the setting at all."""
    monkeypatch.setattr(capability, "vault_store_default_enabled", lambda: True)
    monkeypatch.setenv(default_migration.KEEP_FILES_ENV, no)
    report = init_vault(vault_root)
    assert report["store_mode"] is False and default_migration.KEEP_FILES_ENV in report["store_mode_reason"]
    with pytest.raises(OpError) as caught:
        default_migration.refuse_against_the_owner(vault_root)
    assert caught.value.code == default_migration.KEPT_IN_FILES


def test_the_command_that_a_refusal_prints_moves_a_vault_without_collections(vault_root, monkeypatch, capsys):
    """Defect: the printed command lacked its reason, and then refused for want of a store that nothing creates."""
    init_vault(vault_root)
    monkeypatch.setenv(default_migration.KEEP_FILES_ENV, "1")
    with pytest.raises(OpError) as caught:
        default_migration.refuse_against_the_owner(vault_root)
    program, command, *arguments = shlex.split(caught.value.message.split("`")[3])
    assert (program, command) == ("evermatter", "store-mode")
    assert not connection.store_path(vault_root).exists()

    assert cli._store_mode_main(["migrate", "--dry-run", "--vault", str(vault_root)]) == 0
    assert not connection.store_path(vault_root).exists()
    capsys.readouterr()
    assert cli._store_mode_main([*arguments, "--vault", str(vault_root)]) == 0
    assert "collections" in capsys.readouterr().out

    assert mode.store_mode_active(vault_root)


@pytest.mark.reads_repository_docs
def test_deployment_guide_explains_which_collections_the_owner_move_imports():
    guide = (Path(__file__).resolve().parents[1] / "docs/deployment.md").read_text(encoding="utf-8")
    _, _, steps = guide.partition("3. Run `evermatter store-mode migrate --apply")
    move_step, _, _ = steps.partition("4. Run `evermatter store-mode status`")
    assert "moves each collection it can" in move_step


@pytest.mark.usefixtures("own_children")
def test_a_vault_in_the_store_needs_no_credential_to_be_reported_as_such(vault_root, monkeypatch, tmp_path):
    """Defect: without `operator.env` its owner read at every upgrade that the vault stays in files."""
    init_vault(vault_root)
    _recording_backup(monkeypatch, [])
    default_migration.migrate_by_default(vault_root, why="the vault is in the store")
    stop_writer()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault_root))
    runtime = service_manager.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
    runtime._operator_credential = lambda: (None, "operator credential file missing")
    probe = runtime._interpreter_probe

    async def probe_this_checkout(interpreter, code, **options):
        source = str(Path(service_manager.__file__).parents[1])
        return await probe(interpreter, f"import sys; sys.path.insert(0, {source!r})\n{code}", **options)

    runtime._interpreter_probe = probe_this_checkout
    plan = asyncio.run(runtime.store_default_plan({"python": sys.executable, "version": "1.2.3"}))
    assert plan["store_mode"] is True


def test_a_vault_that_went_back_stays_on_files_until_its_owner_moves_it(vault_root, monkeypatch, tmp_path):
    """Defect: after `store-mode rollback` the next managed upgrade moved the vault again."""
    init_vault(vault_root)
    backups = []
    _recording_backup(monkeypatch, backups)
    _ready_backup(monkeypatch)
    default_migration.migrate_by_default(vault_root, why="first move")
    stop_writer()
    rollback.apply_route(vault_root, export_to=tmp_path / "audit", why="back to files")
    stop_writer()
    backups.clear()

    for step in (default_migration.downtime_estimate,
                 lambda root: default_migration.migrate_by_default(root, why="the next upgrade")):
        with pytest.raises(OpError) as caught:
            step(vault_root)
        assert caught.value.code == "VAULT_STORE_ROLLED_BACK"
        assert "store-mode migrate" in str(caught.value) + (caught.value.remediation or "")
    assert backups == [] and mode.state(vault_root) == mode.FILE_MODE

    assert vault_migrate.apply_route(vault_root, why="the owner moves it")["status"] == "migrated"
    assert mode.store_mode_active(vault_root)


def test_a_rollback_still_counts_after_a_collections_export_set_its_store_aside(vault_root, monkeypatch, tmp_path):
    init_vault(vault_root)
    _recording_backup(monkeypatch, [])
    _ready_backup(monkeypatch)
    default_migration.migrate_by_default(vault_root, why="first move")
    stop_writer()
    rollback.apply_route(vault_root, export_to=tmp_path / "audit", why="back to files")
    stop_writer()
    live = connection.store_path(vault_root)
    with closing(sqlite3.connect(live)) as store:
        store.execute("PRAGMA journal_mode=DELETE")
    # What `collections export` leaves of the live store: `export._tombstone_store` renames it beside itself.
    live.rename(live.with_name(live.name + export.EXPORTED + "20260101T000000Z"))

    with pytest.raises(OpError) as caught:
        default_migration.downtime_estimate(vault_root)
    assert caught.value.code == "VAULT_STORE_ROLLED_BACK"


def test_the_safety_copy_is_the_only_backup_work_in_the_outage(vault_root, monkeypatch):
    init_vault(vault_root)
    asked = []

    def run_now(vault, **options):
        asked.append(options)
        return _backup_result()

    monkeypatch.setattr(vault_backup, "run_now", run_now)
    default_migration.migrate_by_default(vault_root, why="backup only")
    assert asked == [{"wait": 0, "only_backup": True}]


@pytest.mark.parametrize("prepare", [_coordinator_down, _erasure_enabled])
def test_init_that_cannot_move_leaves_a_working_file_mode_vault(vault_root, monkeypatch, capsys, prepare):
    """Defect: `init` created the vault, then failed with an error when its coordinator did not answer."""
    from evermatter import __main__ as cli

    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
    prepare(vault_root, monkeypatch)

    assert cli._dispatch_main(["init", "--vault", str(vault_root)]) == 0

    shown = capsys.readouterr()
    assert "file mode" in shown.out + shown.err
    assert ("WRITER_COORDINATOR_UNAVAILABLE" if prepare is _coordinator_down
            else "VAULT_STORE_SOURCE_ERASURE_IN_USE") in shown.out + shown.err
    assert mode.state(vault_root) == mode.FILE_MODE
    assert not connection.store_path(vault_root).exists()
    assert managed_root(vault_root).is_dir()


def _no_operator_credential(root, monkeypatch):
    monkeypatch.delenv(OPERATOR)


@pytest.mark.parametrize(("prepare", "named"), [
    (_no_operator_credential, "operator credential"),
    (_unsupported_platform, "platform"),
])
def test_init_that_may_not_move_says_so(vault_root, monkeypatch, capsys, prepare, named):
    """Defect: on a machine without the preconditions `init` made a file-mode vault and said nothing."""
    from evermatter import __main__ as cli

    prepare(vault_root, monkeypatch)
    with monkeypatch.context() as before_the_flip:
        before_the_flip.setattr(capability, "RELEASED", RELEASED)
        assert cli._dispatch_main(["init", "--vault", str(vault_root.with_name("earlier"))]) == 0
        assert "file mode" not in capsys.readouterr().out

    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
    assert cli._dispatch_main(["init", "--vault", str(vault_root)]) == 0

    shown = capsys.readouterr().out
    assert "file mode" in shown and named in shown
    assert mode.state(vault_root) == mode.FILE_MODE


@pytest.mark.skipif(sys.platform != "linux", reason="Managed lifecycle is Linux-only")
@pytest.mark.parametrize("interrupted", ["the_worker_never_becomes_ready", "the_supervisor_dies"])
def test_a_committed_move_that_nothing_serves_goes_back_to_files_and_resumes(
    vault_root, monkeypatch, tmp_path, interrupted
):
    """The worst moment: the pages are in the store and no worker is. The way out is a rollback, then a resume."""
    init_vault(vault_root)
    _recording_backup(monkeypatch, [])
    _ready_backup(monkeypatch)

    def through_the_vault(manager, runtime):
        """Give a scripted supervisor the real plan, move and records of this vault."""
        async def plan(target):
            runtime.events.append("store-plan")
            try:
                return default_migration.downtime_estimate(vault_root)
            except OpError as error:
                raise service_manager.StoreMoveRefused(str(error)) from error

        async def migrate(target, timeout):
            runtime.events.append("store-migrate")
            moved = default_migration.migrate_by_default(vault_root, why="the managed upgrade")
            stop_writer()
            if interrupted == "the_supervisor_dies":
                raise asyncio.CancelledError
            runtime.failure = "start"
            return moved

        runtime.store_default_plan, runtime.migrate_store_default = plan, migrate
        return manager

    async def scenario():
        manager, _ingress, runtime, target = _store_default_supervisor(tmp_path)
        through_the_vault(manager, runtime)
        if interrupted == "the_supervisor_dies":
            with pytest.raises(asyncio.CancelledError):
                await manager.upgrade(target)
            # The unit starts a new supervisor over the same records; it serves nothing by itself.
            manager, _ingress, runtime, target = _store_default_supervisor(tmp_path)
            through_the_vault(manager, runtime)
            await manager.start()
            assert "start" not in runtime.events
        else:
            assert (await manager.upgrade(target))["ok"] is False
        assert manager.phase == "recovery-required"
        assert mode.store_mode_active(vault_root)

        rollback.apply_route(vault_root, export_to=tmp_path / "audit", why="the store did not start")
        stop_writer()
        runtime.failure = None
        runtime.events.clear()
        resumed = await manager.upgrade(None, resume=True)

        assert resumed["ok"] is True, resumed
        assert "store-migrate" not in runtime.events
        assert resumed["handoff"]["vault_store"]["state"] == "refused"
        assert default_migration.ROLLED_BACK in resumed["handoff"]["vault_store"]["reason"]
        assert mode.state(vault_root) == mode.FILE_MODE

    asyncio.run(scenario())


def test_what_lives_in_the_store_is_read_from_the_records(vault_root, monkeypatch):
    """A move that stopped part-way reports what the records say, never what its process reported."""
    root = legacy_vault(vault_root)
    assert default_migration.in_store(root) == {"pages": False, "collections": 0, "collections_unfinished": False}
    collection_admission.migrate_route(root, step="apply")
    stop_writer()
    moved = default_migration.in_store(root)
    assert moved["pages"] is False and moved["collections"] >= 3
    vault_migrate.apply_route(root, why="the pages")
    assert default_migration.in_store(root) == {**moved, "pages": True}


def _full_disk(monkeypatch, *, lasts):
    """The vault's copy of the store meets a full disk, once or until the returned call makes room."""
    publish, failed = collection_admission._publish_current_epoch, []

    def full(*args, **kwargs):
        if lasts or not failed:
            failed.append(1)
            raise OSError(errno.ENOSPC, "No space left on device")
        return publish(*args, **kwargs)

    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "3")
    monkeypatch.setattr(collection_admission, "_publish_current_epoch", full)
    return partial(monkeypatch.setattr, collection_admission, "_publish_current_epoch", publish)


@pytest.mark.parametrize("move", [
    partial(default_migration.migrate_by_default, why="the upgrade"),
    partial(default_migration.migrate_new_vault, why="a new vault"),
])
def test_a_move_that_met_a_full_disk_once_leaves_the_collections_usable(vault_root, monkeypatch, move):
    """Defect: the store was in place without its copy and marker, so the vault refused every collection until someone
    ran the move again."""
    root = legacy_vault(vault_root)
    _recording_backup(monkeypatch, [])
    _full_disk(monkeypatch, lasts=False)

    with pytest.raises(Exception, match="No space left on device"):
        move(root)

    held = default_migration.in_store(root)
    assert held["pages"] is False and held["collections"] >= 3 and held["collections_unfinished"] is False
    assert mode.state(root) == mode.FILE_MODE


@pytest.mark.parametrize("with_collections", [True, False])
def test_a_move_that_the_disk_keeps_from_finishing_says_so_and_the_named_command_finishes_it(
    vault_root, monkeypatch, with_collections,
):
    """Defect: the vault was said to stay in files, and nothing said that its collections could not be used."""
    root = legacy_vault(vault_root) if with_collections else vault_root
    if not with_collections:
        init_vault(root)
    _recording_backup(monkeypatch, [])
    make_room = _full_disk(monkeypatch, lasts=True)

    with pytest.raises(Exception, match="No space left on device"):
        default_migration.migrate_by_default(root, why="the upgrade")
    assert default_migration.in_store(root) == {"pages": False, "collections": 0, "collections_unfinished": True}

    make_room()
    stop_writer()
    time.sleep(3.1)  # the failed step's lease
    assert cli.main(["collections", "migrate", "--apply", "--vault", str(root)]) == 0
    held = default_migration.in_store(root)
    assert held["collections_unfinished"] is False and (held["collections"] >= 3) is with_collections
