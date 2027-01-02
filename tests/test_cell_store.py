"""cell-init moves a Cloud cell between file and store mode on its upgrade hold's key (store batch 4, §3).

Each case runs the real cell-init store step on the migration suite's file-mode root, as a cell: Cloud mode,
no lease variables, and the coordinator that cell-init embeds. The record lives beside the root, outside the
backup roots, as `/data/cell-init` lives beside `/data/root` and `/data/host`.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
from pathlib import Path

import pytest
from hard_kill import kill_self
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, RELEASED, queue_writes, vault  # noqa: F401

from evermatter import __main__ as cli
from evermatter import (
    cell_init,
    cell_store,
    cloud_import,
    cloud_import_job,
    embedded_lease,
    lexstore,
    warmup,
)
from evermatter.collection_store import capability, custody
from evermatter.vault_store import availability, mode

CELL = "abcdefghijklmnop"
FIRST, SECOND = "0123abcd", "4567ef01"
CELL_RELEASED = RELEASED | {capability.VAULT_STORE_CLOUD_V1}
#: What this build ships, read before any fixture replaces it.
SHIPPED = capability.RELEASED
#: Every variable that an embedded coordinator sets, so the test's monkeypatch restores each one.
LEASE_VARIABLES = (
    "EVERMATTER_WRITER_LEASE_URL", "EVERMATTER_WRITER_LEASE_TOPOLOGY", "EVERMATTER_WRITER_LEASE_VAULT_ID",
    "EVERMATTER_WRITER_LEASE_REPLICA_ID", "EVERMATTER_WRITER_LEASE_TOKEN", "EVERMATTER_WRITER_LEASE_PREFERRED",
    "EVERMATTER_WRITER_LEASE_STATE_DIR", "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN",
)


def forget_lease(monkeypatch) -> None:
    """No lease variables now, nor after the test: an embedded coordinator sets them in this process."""
    for name in LEASE_VARIABLES:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


@pytest.fixture
def cell(vault, tmp_path, monkeypatch):  # noqa: F811
    """The root as a cell's: Cloud mode, the cell id, a release with the Cloud step, and no lease variables."""
    forget_lease(monkeypatch)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "3")
    monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)
    monkeypatch.setattr(capability, "RELEASED", CELL_RELEASED)
    host = tmp_path / "host"
    host.mkdir()
    return vault, host


def step(root: Path, host: Path, key: str | None, monkeypatch) -> dict:
    """One cell start's store step, in a process whose embedded coordinator is its own."""
    monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)
    for name in LEASE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return cell_store.run_in_cell(root, host_root=host, key=key)


def test_cell_init_migrates_on_its_key_through_the_entry(cell, monkeypatch, capsys):
    """Defect: cell-init ignores the upgrade hold's key, or migrates without reporting the mode it left."""
    root, host = cell
    monkeypatch.setattr(cell_init, "account_home", lambda: host)
    monkeypatch.setenv(cell_store.KEY_ENV, f"migrate:{FIRST}")
    capsys.readouterr()

    assert cli._dispatch_main(["cell-init", "--vault", str(root), "--json"]) == 0

    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert report["vault_store"] == {"mode": mode.STORE_MODE, "last_outcome": cell_store.MIGRATED}
    assert mode.store_mode_active(root)


def test_the_shipped_build_moves_only_a_cell_that_has_a_key(cell, monkeypatch):
    """Defect: the release refuses the key that its controller renders, or moves a cell that nobody named."""
    root, host = cell
    monkeypatch.setattr(capability, "RELEASED", SHIPPED)
    assert step(root, host, None, monkeypatch) == {"mode": mode.FILE_MODE, "last_outcome": None}
    assert step(root, host, f"migrate:{FIRST}", monkeypatch) == {
        "mode": mode.STORE_MODE, "last_outcome": cell_store.MIGRATED}


def test_a_start_without_a_key_keeps_the_last_code(cell, monkeypatch):
    """Defect: a restart without the key forgets the outcome, so cellctl cannot tell a migrated cell from a new one."""
    root, host = cell
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["last_outcome"] == cell_store.MIGRATED
    assert step(root, host, None, monkeypatch) == {"mode": mode.STORE_MODE, "last_outcome": cell_store.MIGRATED}


def test_a_restored_volume_with_the_same_key_does_not_migrate_again(cell, tmp_path, monkeypatch):
    """Defect: a restore of the restore point erases the consumed id, so a stale key migrates the cell twice."""
    root, host = cell
    state = Path(os.environ["EVERMATTER_STATE_ROOT"])  # the cell's state root lives under /data/host
    backup = tmp_path / "restore-point"
    shutil.copytree(root, backup / "vault")
    shutil.copytree(state, backup / "state")
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["last_outcome"] == cell_store.MIGRATED

    shutil.rmtree(root)
    shutil.rmtree(state)
    shutil.copytree(backup / "vault", root)
    shutil.copytree(backup / "state", state)

    undone = step(root, host, f"migrate:{FIRST}", monkeypatch)
    assert undone["mode"] == mode.FILE_MODE and undone["last_outcome"] == cell_store.MIGRATED
    # The restore undid the move, so the attempt failed: a new restore point alone starts no second one.
    assert step(root, host, f"migrate:{SECOND}", monkeypatch) == undone
    assert not mode.store_mode_active(root)
    retried = step(root, host, f"migrate:{undone['retry_after']}:{SECOND}", monkeypatch)
    assert retried == {"mode": mode.STORE_MODE, "last_outcome": cell_store.MIGRATED}


def _migrate_and_die(environment: dict, released: frozenset, root: str, host: str) -> None:
    """A fresh cell-init that dies once the migration's store commit returns, before its hand-back."""
    os.environ.clear()
    os.environ.update(environment)
    from evermatter import records
    from evermatter.vault_store import migrate

    capability.RELEASED = released
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    cutover = migrate._cutover

    def commit_then_die(*arguments, **options):
        cutover(*arguments, **options)
        kill_self()

    migrate._cutover = commit_then_die
    cell_store.run_in_cell(Path(root), host_root=Path(host), key=f"migrate:{FIRST}")


@pytest.mark.timeout(300)  # a killed cell-init, its lease's lapse and the next start
def test_a_kill_during_migration_ends_in_one_mode_with_a_named_code_and_no_second_migration(cell, monkeypatch):
    """Defect: a cell-init killed mid-migration leaves a cell that serves neither mode, or migrates again under
    the same restore point."""
    root, host = cell
    child = multiprocessing.get_context("spawn").Process(
        target=_migrate_and_die, args=(dict(os.environ), CELL_RELEASED, str(root), str(host)))
    child.start()
    child.join(240)
    assert child.exitcode not in (0, None), "cell-init was not killed"
    calls = []
    monkeypatch.setattr("evermatter.vault_store.default_migration.migrate_on_cell",
                        lambda *a, **kw: calls.append(a))

    block = step(root, host, f"migrate:{FIRST}", monkeypatch)

    assert block["last_outcome"] == cell_store.INTERRUPTED
    assert block["mode"] in (mode.STORE_MODE, mode.FILE_MODE)
    assert calls == []
    availability.require_servable(root)  # the next start serves the mode the store reports


def test_rollback_returns_to_file_mode_with_every_write_and_leaves_the_sidecars_to_the_first_start(
    cell, monkeypatch
):
    """Defect: a cell's rollback loses a write made in store mode, or spends the init container's time on the
    sidecar rebuilds that the service's first start does."""
    root, host = cell
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["last_outcome"] == cell_store.MIGRATED
    written = b"# Alpha\n\nA write made while the cell was in store mode.\n"
    queue_writes(root, (ALPHA, written))

    assert step(root, host, f"rollback:{SECOND}", monkeypatch) == {
        "mode": mode.FILE_MODE, "last_outcome": cell_store.ROLLED_BACK}

    assert (root / ALPHA).read_bytes() == written
    assert (host / "store-rollback" / SECOND / "audit.jsonl").is_file()
    assert warmup.warm_retrieval_catalog(root)  # the service's first start brings the catalogue current
    assert ALPHA in [path for path, _ in lexstore.search_bm25(root, "while the cell was", 3, scope="kb")]


def test_a_vault_with_a_sync_plugin_migrates_on_a_cell_and_still_refuses_locally(cell, monkeypatch):
    """Defect: an owner's plugin settings, which travel inside the root, block a cell that runs no sync client,
    or a local install with that plugin enabled loses its custody refusal."""
    root, host = cell
    settings = root / ".obsidian"
    settings.mkdir(exist_ok=True)
    (settings / "community-plugins.json").write_text(json.dumps(["remotely-save"]))
    assert custody.verify(root).verified

    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["last_outcome"] == cell_store.MIGRATED

    monkeypatch.delenv("EVERMATTER_CLOUD_CELL")
    found = custody.verify(root)
    assert not found.verified and "remotely-save" in found.reason


def test_a_whole_vault_import_into_a_moved_cell_is_refused_before_anything_moves(cell, monkeypatch):
    """Defect: a restored archive replaces a store vault with files, silently or after the first rename."""
    root, host = cell
    step(root, host, f"migrate:{FIRST}", monkeypatch)
    before = sorted(path.relative_to(root) for path in root.rglob("*"))
    request = cloud_import_job.CloudImportRequest.model_construct(import_id="11111111-1111-4111-8111-111111111111", kind="restore", cell_id=CELL)

    with pytest.raises(cloud_import.ArchiveRefused) as refused:
        cloud_import_job.run_import(request, root, lambda: pytest.fail("the archive was fetched"))

    assert refused.value.code == "IMPORT_REPLACES_STORE_VAULT" and "nothing was changed" in refused.value.member
    assert sorted(path.relative_to(root) for path in root.rglob("*")) == before
    assert mode.store_mode_active(root)


def test_low_space_keeps_file_mode_with_its_code(cell, monkeypatch):
    """Defect: a migration starts on a volume that cannot hold its staging, and fails part-way through the hold."""
    root, host = cell
    monkeypatch.setattr(cell_store, "free_bytes", lambda root: 0)

    failure = step(root, host, f"migrate:{FIRST}", monkeypatch)
    assert failure["last_outcome"] == cell_store.SPACE_SHORT and failure["mode"] == mode.FILE_MODE
    assert step(root, host, f"migrate:{SECOND}", monkeypatch) == failure
    assert cell_store.read_record(root)["consumed"] == [FIRST]
    retry = failure["retry_after"]
    second = step(root, host, f"migrate:{retry}:{SECOND}", monkeypatch)
    assert second["last_outcome"] == cell_store.SPACE_SHORT and second["retry_after"] != retry
    assert step(root, host, f"migrate:{retry}:aaaaaaaa", monkeypatch) == second
    assert cell_store.read_record(root)["consumed"] == [FIRST, SECOND]


def test_an_unreadable_record_reads_unknown_and_acts_on_no_key(cell, monkeypatch):
    """Defect: a damaged record reads as 'nothing consumed', so a stale key acts again, or readiness shows a code
    that the record does not hold."""
    root, host = cell
    record = cell_store.record_path(root)
    record.parent.mkdir(parents=True)
    record.write_text("{not json")

    assert step(root, host, f"migrate:{FIRST}", monkeypatch) == {
        "mode": mode.FILE_MODE, "last_outcome": cell_store.UNKNOWN}
    assert not mode.store_mode_active(root)


@pytest.mark.parametrize("release", [None, "v0.206.0"])  # an image before settings release S1 reads EXOMEM_ names
def test_cell_init_reads_the_key_that_cellctl_renders(monkeypatch, release):
    """cellctl cannot import the product. A copy of the key protocol that drifts leaves cell-init with no key or
    with CELL_STORE_KEY_INVALID, and cellctl then takes a new restore point at every hold."""
    import base64

    from evermatter import env_compat

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "infra" / "cellctl" / "src"))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "infra" / "key-custodian" / "src"))
    from cellctl.backup_source import SNAPSHOT_ID_RE
    from cellctl.manifests import (
        STORE_MIGRATE,
        STORE_ROLLBACK,
        CellManifestSpec,
        render_secret,
        render_statefulset,
    )

    digest = "sha256:" + "1" * 64
    restore_point = "0123abcd" * 8  # the full restic id that cellctl records from the backup Job
    assert SNAPSHOT_ID_RE.fullmatch(restore_point)
    for rendered, action in ((STORE_MIGRATE, cell_store.MIGRATE), (STORE_ROLLBACK, cell_store.ROLLBACK)):
        spec = CellManifestSpec(
            cell_id=CELL, image="registry.example/exomem-cell@" + digest, replicas=1, read_only=False,
            bearer_current="bearer", backup_password="password", volume_passphrase="passphrase",
            image_releases={digest: release} if release else {},
            store_migration=rendered, store_restore_point=restore_point,
        )
        secret = {key: base64.b64decode(value).decode() for key, value in render_secret(spec)["data"].items()}
        init = render_statefulset(spec)["spec"]["template"]["spec"]["initContainers"][0]
        # cell-init's environment as the kubelet resolves it from the cell Secret, then as the product reads it.
        environment = {entry["name"]: secret[entry["valueFrom"]["secretKeyRef"]["key"]] for entry in init["env"]
                       if "secretKeyRef" in entry.get("valueFrom", {})
                       and entry["valueFrom"]["secretKeyRef"]["key"] in secret}
        settings = env_compat.canonical_settings(environment, source="the rendered cell-init environment")

        assert cell_store.parse_key(settings[cell_store.KEY_ENV]) == cell_store.Key(action, restore_point)
