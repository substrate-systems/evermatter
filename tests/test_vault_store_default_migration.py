"""The shared backup-first migration that managed upgrade and first start call."""

from __future__ import annotations

from contextlib import closing
from types import SimpleNamespace

import pytest
from filelock import FileLock
from record_fixtures import LEDGER_MANIFEST_TEXT, init_vault_without_lists, ledger_item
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

from evermatter import record_formats, records, vault_backup
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import admission as collection_admission
from evermatter.collection_store import authority, capability, connection, custody
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.governance.principal import library_scope
from evermatter.init import init_vault
from evermatter.kbdir import Layout
from evermatter.vault_store import default_migration, mode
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


def _recording_backup(monkeypatch, calls):
    def run_now(vault, *, wait=None):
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
    init_vault_without_lists(vault_root)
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
    init_vault_without_lists(vault_root, vault_layout=Layout.ROOT)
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
    init_vault_without_lists(vault_root)
    _ledger_in(vault_root, "Knowledge Base/Records/Publications/_collection.md")
    (vault_root / "Knowledge Base/log.md").unlink()
    _recording_backup(monkeypatch, [])

    result = default_migration.migrate_by_default(vault_root, why="missing log drill")

    assert mode.store_mode_active(vault_root)
    assert result["collection_store"] == {"created": True, "collections_migrated": 0}
    [blocked] = [row for row in result["collections"]["collections"] if row["status"] == "blocked"]
    assert "Knowledge Base/log.md" in blocked["blocker"]["reason"]


def test_a_small_vaults_downtime_estimate_includes_the_cost_that_every_upgrade_pays(vault_root):
    """Defect that this guards: the estimate scaled the migration step by page count alone, so a small vault
    was promised about a second, while the stop, the store's creation and the restart that every upgrade
    pays took far longer. A small vault's estimate starts from that fixed cost, and its basis names it."""
    init_vault(vault_root)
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

    def run_now(vault, *, wait=None):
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

    def run_now(vault, *, wait=None):
        return {"ran": ["backup"], "backup": entry}

    monkeypatch.setattr(vault_backup, "run_now", run_now)

    with pytest.raises(OpError) as caught:
        default_migration.migrate_by_default(vault_root, why="incomplete backup drill")

    assert caught.value.code == default_migration.BACKUP_INCOMPLETE
    assert state in str(caught.value)
    assert not connection.store_path(vault_root).exists()
    assert mode.state(vault_root) == mode.FILE_MODE


def test_a_vault_migration_refusal_leaves_the_pages_in_file_mode(vault_root, monkeypatch):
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


def test_init_creates_a_new_vault_in_store_mode_when_the_default_capability_is_on(vault_root, monkeypatch):
    """A fresh init moves its plan list into the collection store and verifies its scaffold into store mode."""
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})

    report = init_vault(vault_root)

    assert report["store_mode"] is True
    assert mode.store_mode_active(vault_root)
    marker = authority.parse_marker(vault_root, authority.read_marker(vault_root))
    assert len(marker["collections"]) == 1
    with closing(connection.open_reader(connection.store_path(vault_root), governed=False)) as store:
        assert store.execute("SELECT COUNT(*) FROM store_pages").fetchone()[0] > 0
        assert store.execute("SELECT COUNT(*) FROM collections").fetchone() == (1,)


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

    def run_now(vault, *, wait=None):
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

    def run_now(vault, *, wait=None):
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
    from evermatter import commands, writer_lease

    init_vault_without_lists(vault_root)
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
