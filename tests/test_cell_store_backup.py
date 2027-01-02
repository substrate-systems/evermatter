"""Recover a store-mode cell from the Job's restic snapshot, with no surviving volume or process."""

from __future__ import annotations

import hashlib
import multiprocessing
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from record_fixtures import LEDGER_COLLECTION_PATH
from test_cell_backup import CAPTURED, CELL, ENDPOINT
from test_collection_store_preflight import ledger
from test_vault_store_migration import ALPHA, BETA, DIAGRAM, DIAGRAM_BYTES
from test_vault_store_served import call, commit, store_thread

from evermatter import (
    cell_backup,
    cell_init,
    cell_store,
    embedded_lease,
    procedure_approval,
    state_paths,
    vault,
)
from evermatter.__main__ import main
from evermatter.collection_store import authority, capability, chain, connection, replica
from evermatter.governance.principal import library_scope
from evermatter.lease_coordinator import SQLiteLeaseStore
from evermatter.vault_store import availability, mode, projector, read, write

pytestmark = [pytest.mark.skipif(sys.platform != "linux", reason="Linux cell volume"), pytest.mark.timeout(300)]


def _environment(data):
    host = data / "host"
    return {
        "HOME": str(host),
        "EVERMATTER_STATE_ROOT": str(host / ".local/state/evermatter/state"),
        "EVERMATTER_VAULT_PATH": str(data / "vault"),
        "EVERMATTER_CLOUD_CELL": "1",
        "EVERMATTER_CLOUD_CELL_ID": CELL,
        "EVERMATTER_DISABLE_EMBEDDINGS": "1",
        "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1",
        "EVERMATTER_WRITER_LEASE_TTL": "5",
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(host / "lease"),
    }


def _contents(root):
    with read.snapshot(root) as view:
        pages = {p.meta.path: (p.body, p.meta.revision) for p in view.page_sources()}
        assert view.binary(DIAGRAM).sha256 == hashlib.sha256(DIAGRAM_BYTES).hexdigest()
    assert vault.read_guarded_bytes(root, root / DIAGRAM)[0] == DIAGRAM_BYTES
    records = call(root, "record_memory", action="query", collection=LEDGER_COLLECTION_PATH,
                   include_agent_history=True)
    assert len(records["rows"]) == 4
    assert records["agent_history"]["events"]
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        head = chain.verify_store_chain(db)
        receipts = db.execute("SELECT transition_id, receipt_json FROM txns ORDER BY commit_seq").fetchall()
        history = db.execute("SELECT * FROM store_audit ORDER BY seq").fetchall()
        assert receipts and head[0] == len(receipts)
    marker = authority.parse_marker(root, authority.read_marker(root))
    fence = SQLiteLeaseStore(embedded_lease.database_path(root)).collection_store_fence(CELL)
    assert fence["generation"] == marker["collection_store_fence"]["generation"]
    assert fence["store_id"] == marker["store_id"]
    return pages, records["rows"], records["agent_history"], head, receipts, history, fence["generation"]


def _save(root, body):
    """Save through the door for background work, whose caller retries: it never waits for the vault boundary,
    and it refuses once after a stop that outlasted the writer lease, while the store takes a new one."""
    deadline = time.monotonic() + 60
    while True:
        try:
            return commit(root, puts=(write.PagePut(ALPHA, body),))
        except (projector.BoundaryBusy, connection.CollectionStoreError) as refused:
            if time.monotonic() >= deadline or getattr(refused, "code", None) not in (
                    None, "COLLECTION_STORE_BUSY", "COLLECTION_STORE_LEASE_REQUIRED"):
                raise
            time.sleep(0.05)


def _serve(data, pipe, restored):
    """A fresh cell process. A pinned reader keeps both acknowledged edits in the WAL at capture."""
    path = os.environ["PATH"]
    os.environ.clear()
    os.environ.update(_environment(data), PATH=path)
    root, host = data / "vault", data / "host"
    with library_scope():
        if not restored:
            assert cell_init.run_cell_init(root, host_root=host).vault_created
            ledger(root)
            (root / ALPHA).write_bytes(b"# Alpha\n\nBefore edits.\n")
            (root / BETA).write_bytes(b"# Beta\n\nSee [[Alpha]] and ![[diagram.bin]].\n")
            (root / DIAGRAM).write_bytes(DIAGRAM_BYTES)
            procedure_approval._ensure_key(root)
            capability.RELEASED |= {capability.VAULT_STORE_CLOUD_V1}
        else:
            assert not cell_init.run_cell_init(root, host_root=host, backed_up=True).vault_created
        key = None if restored else f"migrate:{secrets.token_hex(32)}"
        report = cell_store.run_in_cell(root, host_root=host, key=key)
        assert report["mode"] == mode.STORE_MODE, report
        availability.require_servable(root)
        with store_thread(root), closing(connection.open_reader(connection.store_path(root))) as pin:
            pin.execute("BEGIN")
            pin.execute("SELECT count(*) FROM store_meta").fetchone()
            if not restored:
                for body in (b"# Alpha\n\nFirst edit.\n", b"# Alpha\n\nAt capture.\n"):
                    _save(root, body)
                assert (root / ALPHA).read_bytes() != body
                assert vault.served_page_bytes(root, ALPHA) == body
            pipe.send(_contents(root))
            if not restored:
                # Stop every thread, including lease renewal, for the stand-in volume snapshot only.
                os.kill(os.getpid(), signal.SIGSTOP)
            number = 0
            while True:
                number += 1
                body = f"# Alpha\n\nLater save {number}.\n".encode()
                _save(root, body)
                assert vault.served_page_bytes(root, ALPHA) == body
                if restored or pipe.poll(0.1):
                    break
            pipe.send(number)


@contextmanager
def _cell(data, *, restored=False):
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=_serve, args=(data, child, restored))
    process.start()
    child.close()
    try:
        with parent:
            yield process, parent
        process.join(30)
        assert process.exitcode == 0
    finally:
        if process.is_alive():
            process.kill()
            process.join()


@pytest.fixture
def jobs(tmp_path, restic_binary, monkeypatch):
    infra = Path(__file__).resolve().parents[1] / "infra"
    for package in ("cellctl", "key-custodian"):
        monkeypatch.syspath_prepend(str(infra / package / "src"))
    from cellctl import manifests

    data = tmp_path / "mount"
    for name in tuple(os.environ):
        if name.startswith(("RESTIC_", "EVERMATTER_", "EXOMEM_")):
            monkeypatch.delenv(name)
    for name, value in _environment(data).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("RESTIC_REPOSITORY", str(tmp_path / "repo"))
    monkeypatch.setenv("RESTIC_PASSWORD", secrets.token_hex(32))
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(cell_backup, "DATA", data)
    monkeypatch.setattr(cell_backup, "TERMINATION_LOG", tmp_path / "report")
    spec = manifests.CellManifestSpec(
        cell_id=CELL, image="registry.example/cell@sha256:" + "a" * 64, replicas=1, read_only=False,
        hold_started_at=CAPTURED, enforce_pod_templates=True, local_volume=True, store_backup_checks=True,
    )

    def run(render, **kwargs):
        job = render(spec, endpoint=ENDPOINT, bucket_name="backups", **kwargs)
        pod = job["spec"]["template"]["spec"]
        command = pod["containers"][0]["command"]
        name = spec.env_name("EXOMEM_CLOUD_STORE_BACKUP_CHECKS")
        assert {"name": name, "value": "1"} in pod["containers"][0]["env"]
        monkeypatch.setenv("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS", "1")
        if "claim_name" in kwargs:
            claim = next(v for v in pod["volumes"] if v["name"] == "data")["persistentVolumeClaim"]
            assert claim == {"claimName": kwargs["claim_name"], "readOnly": True}
        # Run the rendered CLI arguments with the temporary mount and termination log.
        assert main(command[command.index("cell-process") + 2:]) == 0

    return manifests, run


def _fingerprint(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").digest()


def test_restic_recovers_the_last_store_revision_and_its_fence(tmp_path, jobs, monkeypatch):
    manifests, run = jobs
    live, mount = tmp_path / "volume", cell_backup.DATA
    with _cell(live) as (writer, pipe):
        expected = pipe.recv()
        assert os.WIFSTOPPED(os.waitpid(writer.pid, os.WUNTRACED)[1])
        shutil.copytree(live, mount)
        # The clone retains the state key of the cell's vault, mounted at /data/vault in both pods.
        state = Path(os.environ["EVERMATTER_STATE_ROOT"]) / state_paths.vault_state_key(live / "vault")
        monkeypatch.setattr(state_paths, "vault_state_key", lambda root: state.name)
        store = state / connection.STORE_FILENAME
        wal = store.with_name(store.name + "-wal")
        assert wal.stat().st_size > 32
        carried = [store, wal, state / embedded_lease.DATABASE_NAME, state / (embedded_lease.DATABASE_NAME + "-wal"),
                   state / procedure_approval.KEY_FILENAME,
                   replica.replica_path(mount / "vault")]
        before = {path: _fingerprint(path) for path in carried}
        os.kill(writer.pid, signal.SIGCONT)
        run(manifests.render_backup_job, claim_name="frozen", retention="none")
        pipe.send("stop")
        assert pipe.recv() > 1, "the cell must keep saving while the backup Job runs"
    snapshot = cell_backup.TERMINATION_LOG.read_text().split()[0]
    shutil.rmtree(live)
    shutil.rmtree(mount)
    subprocess.run(manifests.restic_verification_command(1, 1, 8192, int(time.time()) + 60),
                   check=True, timeout=90)
    run(manifests.render_restore_job, snapshot_id=snapshot)
    for path, digest in before.items():
        assert path.is_file(), f"snapshot omitted {path.name}"
        assert _fingerprint(path) == digest
    mount.rename(live)
    with _cell(live, restored=True) as (_, pipe):
        assert pipe.recv() == expected
        assert pipe.recv() == 1
