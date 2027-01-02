"""A Cloud import releases a store claim only on a drained-export proof (store batch 4, §3 `cell-import`).

Each case exports the migration suite's store-mode vault, or copies its folder raw, and restores the result
into a second, file-mode cell vault through the real import job: real age, a real tar, the real swap and the
cell's own embedded coordinator.
"""

from __future__ import annotations

import hashlib
import io
import json
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import tarfile
import uuid
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from hard_kill import kill_self
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, RELEASED, migrate_apply, vault  # noqa: F401

from evermatter import cloud_import_job, embedded_lease, init, vault_portability
from evermatter.cloud_import import ArchiveRefused
from evermatter.collection_store import authority, capability, replica
from evermatter.vault_store import (
    availability,
    drained_export,
    import_release,
    marker,
    mode,
    release,
)

pytestmark = pytest.mark.skipif(not shutil.which("age"), reason="real age executable required")

CELL = "abcdefghijklmnop"


def exported_tree(root: Path, out: Path) -> Path:
    context = vault_portability.PortabilityContext(
        cell_id=CELL, vault_id=CELL, operation_id="import-release-001", created_at="2026-12-09T00:00:00+00:00",
        operator_authorized=True, lifecycle_state="quiesced", routing_stopped=True, active_mutations=0,
        background_writers_stopped=True, reads_allowed=True)
    result = vault_portability.export_quiesced_vault(root, out / "artifacts", context=context)
    tree = out / "tree"
    with zipfile.ZipFile(result.archive_path) as archive:
        archive.extractall(tree)
    (tree / vault_portability.MANIFEST_NAME).unlink()
    return tree


def raw_copy(root: Path, out: Path) -> Path:
    """The vault folder as a person copies it: the replica that says store, and no proof."""
    return shutil.copytree(root, out / "raw")


@pytest.fixture
def cell(vault, tmp_path, monkeypatch):  # noqa: F811
    """The migrated store-mode vault, a file-mode cell vault, and the step that puts the test in that cell.

    The export runs first, under the source's own lease; the cell then has Cloud mode and no lease variables.
    """
    assert migrate_apply(vault) == 0
    destination = tmp_path / "cell" / "vault"
    init.init_vault(destination)

    def enter() -> None:
        # Each variable that the import's embedded coordinator sets, so monkeypatch restores it after the test.
        for name in {*EMBEDDED_VARIABLES, *(name for name in os.environ if name.startswith(LEASE_PREFIXES))}:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
        monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
        monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "3")  # a killed import's lease lapses within the test
        monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)

    return vault, destination, enter


LEASE_PREFIXES = ("EVERMATTER_WRITER_LEASE_", "EVERMATTER_LEASE_COORDINATOR_")
EMBEDDED_VARIABLES = (
    "EVERMATTER_WRITER_LEASE_URL", "EVERMATTER_WRITER_LEASE_TOPOLOGY", "EVERMATTER_WRITER_LEASE_VAULT_ID",
    "EVERMATTER_WRITER_LEASE_REPLICA_ID", "EVERMATTER_WRITER_LEASE_TOKEN", "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN",
)


def request_for(destination: Path, tree: Path) -> tuple[cloud_import_job.CloudImportRequest, bytes]:
    import_id = str(uuid.uuid4())
    recipient = cloud_import_job.prepare(destination.parent, import_id, CELL)
    payload = io.BytesIO()
    paths = sorted(tree.rglob("*"))
    with tarfile.open(fileobj=payload, mode="w") as archive:
        for path in paths:
            archive.add(path, arcname=path.relative_to(tree).as_posix(), recursive=False)
    ciphertext = subprocess.run(["age", "-r", recipient], input=payload.getvalue(), capture_output=True,
                                check=True).stdout
    files = [path for path in paths if path.is_file()]
    request = cloud_import_job.CloudImportRequest(
        import_id=import_id, cell_id=CELL, kind="restore", declared_files=len(files),
        declared_bytes=sum(path.stat().st_size for path in files), ciphertext_bytes=len(ciphertext),
        ciphertext_sha256=hashlib.sha256(ciphertext).hexdigest())
    return request, ciphertext


def run(destination: Path, request, ciphertext: bytes) -> dict:
    return cloud_import_job.run_import(request, destination, lambda: io.BytesIO(ciphertext))


def files(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def assert_released(destination: Path) -> None:
    assert marker.read_replica(destination).state == marker.CLEAR
    assert mode.state(destination) == mode.FILE_MODE
    availability.require_servable(destination)  # no other root's claim refuses the cell's start


def test_a_drained_export_imports_and_its_claim_is_released(cell, tmp_path):
    """Defect: a Cloud import of an Evermatter export leaves the replica's store claim, so the cell refuses its
    own start with VAULT_STORE_ELSEWHERE."""
    source, destination, enter = cell
    tree = exported_tree(source, tmp_path / "export")
    enter()

    assert run(destination, *request_for(destination, tree))["ok"]

    assert_released(destination)
    assert (destination / ALPHA).read_bytes() == (tree / ALPHA).read_bytes()


@pytest.mark.parametrize("change", ["raw-copy", "one-page-differs", "generation-two"])
def test_an_unproven_claim_refuses_before_the_swap_and_the_destination_is_unchanged(cell, tmp_path, change):
    """Defect: an import adopts a folder copy as canonical, so the store's newer pages are lost, or it refuses
    after it moved the cell's vault aside."""
    source, destination, enter = cell
    if change == "raw-copy":
        tree, code = raw_copy(source, tmp_path / "copy"), import_release.CLAIM_UNPROVEN
    else:
        tree = exported_tree(source, tmp_path / "export")
        if change == "one-page-differs":
            (tree / ALPHA).write_bytes((tree / ALPHA).read_bytes() + b"\nAn edit after the export.\n")
            code = import_release.CLAIM_UNPROVEN
        else:
            raw = authority.parse_marker(tree, authority.read_marker(tree))
            raw["collection_store_fence"]["generation"] = 2
            authority.marker_path(tree).write_text(json.dumps(raw))
            code = import_release.MARKER_GENERATION
    enter()
    before = files(destination)

    with pytest.raises(ArchiveRefused) as refused:
        run(destination, *request_for(destination, tree))

    assert refused.value.code == code
    if change == "one-page-differs":
        assert refused.value.paths == [ALPHA]
        assert ALPHA in refused.value.member
    assert files(destination) == before
    assert not list(destination.parent.glob(".restore-prior-*"))


@pytest.mark.parametrize("outside", ["absolute", "parent"])
def test_a_proof_path_outside_the_archive_refuses(cell, tmp_path, outside):
    """Defect: the archive author's proof names a file outside staging and the import hashes it, which answers
    whether that file exists and what it holds."""
    source, _, _ = cell
    tree = exported_tree(source, tmp_path / "export")
    elsewhere = tmp_path / "outside.txt"
    elsewhere.write_bytes(b"a file outside the archive")
    path = str(elsewhere) if outside == "absolute" else os.path.relpath(elsewhere, tree)
    with closing(sqlite3.connect(replica.replica_path(tree))) as db, db:
        (raw,) = db.execute("SELECT value FROM store_meta WHERE key = ?", (drained_export.PROOF_KEY,)).fetchone()
        proof = json.loads(raw)
        # The entry matches the outside file, so only the path rule can refuse it.
        proof["pages"].append([path, hashlib.sha256(elsewhere.read_bytes()).hexdigest()])
        db.execute("UPDATE store_meta SET value = ? WHERE key = ?", (json.dumps(proof), drained_export.PROOF_KEY))

    with pytest.raises(ArchiveRefused) as refused:
        import_release.admit(tree)

    assert refused.value.code == import_release.CLAIM_UNPROVEN
    assert refused.value.paths == [path]


def test_a_replay_after_a_stop_between_the_swap_and_the_release_releases(cell, tmp_path, monkeypatch):
    """Defect: an import stopped after its swap never releases the claim, so the cell never starts."""
    source, destination, enter = cell
    tree = exported_tree(source, tmp_path / "export")
    enter()
    request, ciphertext = request_for(destination, tree)
    with monkeypatch.context() as stopped:
        def stop(*_arguments, **_options):
            raise RuntimeError("simulated process loss")

        stopped.setattr(import_release, "release_after_swap", stop)
        with pytest.raises(RuntimeError, match="simulated process loss"):
            run(destination, request, ciphertext)
    assert marker.read_replica(destination).state == marker.STORE

    assert run(destination, request, ciphertext)["ok"]
    assert_released(destination)


def _import_and_die_after_the_release_commit(environment: dict, released: frozenset, request_json: str,
                                             ciphertext: bytes, destination: str) -> None:
    """A fresh interpreter that commits the release and dies before the hand-back publishes the replica."""
    os.environ.clear()
    os.environ.update(environment)
    from evermatter import records

    capability.RELEASED = released
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    commit = release._release

    def commit_then_die(*arguments, **options):
        commit(*arguments, **options)
        kill_self()

    release._release = commit_then_die
    request = cloud_import_job.CloudImportRequest.model_validate_json(request_json)
    cloud_import_job.run_import(request, Path(destination), lambda: io.BytesIO(ciphertext))


@pytest.mark.timeout(300)  # a killed import, its lease's lapse and the replay
def test_a_replay_after_a_kill_between_the_release_commit_and_the_publish_releases(cell, tmp_path):
    """Defect: a replay after the release committed repeats the release, which refuses because nothing is held,
    or completes while the replica still says store."""
    source, destination, enter = cell
    tree = exported_tree(source, tmp_path / "export")
    enter()
    request, ciphertext = request_for(destination, tree)
    spawn = multiprocessing.get_context("spawn")
    child = spawn.Process(target=_import_and_die_after_the_release_commit, args=(
        dict(os.environ), RELEASED, request.model_dump_json(), ciphertext, str(destination)))
    child.start()
    child.join(300)
    assert child.exitcode not in (0, None), "the import was not killed"
    admitted = import_release.from_intent(json.loads(
        (destination.parent / f".restore-prior-{request.import_id}" / import_release.INTENT_NAME).read_text()))
    assert import_release.released(destination, admitted)
    assert marker.read_replica(destination).state == marker.STORE  # the publish never ran

    assert run(destination, request, ciphertext)["ok"]
    assert_released(destination)
