"""The operator's offer Job against a real restic repository: which snapshot bytes become fixity's kept copy."""

import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from evermatter import (
    archive_members,
    cell_backup,
    cell_original_offer,
    kbdir,
    original_fixity,
    original_pool,
    reserved_paths,
    state_paths,
)
from evermatter.__main__ import main

CELL = "abcdefghijklmnop"
PAYLOAD = b"the bytes the binding names\n" * 4096
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
DAMAGED = PAYLOAD[:-5] + b"rotte"
ORIGINAL = "Knowledge Base/Evidence/Field/photo.bin"


@pytest.fixture(scope="module")
def repository(tmp_path_factory):
    """One restic repository for the module: `restic init` derives its key slowly, and each test uses its own paths."""
    if shutil.which("restic") is None:
        if os.environ.get("EVERMATTER_REQUIRE_RESTIC"):
            pytest.fail("restic is not on PATH: the core-tests job installs the pinned release")
        pytest.skip("restic is not on PATH; run scripts/ci-install-restic.sh or install restic >= 0.17.1")
    location = tmp_path_factory.mktemp("repository")
    environment = {**os.environ, "RESTIC_REPOSITORY": str(location), "RESTIC_PASSWORD": "an invented password"}
    subprocess.run(["restic", "init"], check=True, capture_output=True, env=environment)
    return location


@pytest.fixture
def archive(repository, tmp_path, monkeypatch):
    """A vault of a cell's shape under a temporary root, with the Job's restic environment pointing at the repository."""
    for name, value in {"RESTIC_REPOSITORY": str(repository), "RESTIC_PASSWORD": "an invented password",
                        "RESTIC_CACHE_DIR": str(tmp_path / "cache"), "EVERMATTER_CLOUD_CELL_ID": CELL}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(cell_original_offer, "TERMINATION_LOG", tmp_path / "termination")
    vault = tmp_path / "data" / "vault"
    vault.mkdir(parents=True)
    return vault


def _write(vault: Path, relative: str, content: bytes) -> None:
    target = vault / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


def _snapshot(vault: Path) -> str:
    done = subprocess.run(["restic", "backup", "--json", str(vault)], check=True, capture_output=True, text=True)
    summaries = [json.loads(line) for line in done.stdout.splitlines() if '"summary"' in line]
    return summaries[-1]["snapshot_id"]


def _offer(vault: Path, snapshot: str, *, path: str = ORIGINAL, kind: str = "file", sha256: str = DIGEST,
           not_before: str = "1970-01-01T00:00:00+00:00") -> int:
    request = vault.parent / "request"
    request.mkdir(exist_ok=True)
    for name, value in {"snapshot": snapshot, "path": path, "kind": kind, "sha256": sha256,
                        "not_before": not_before}.items():
        (request / name).write_text(value, encoding="utf-8")
    return main(["cell-original-offer", "--request-dir", str(request), "--vault", str(vault)])


def _folder(vault: Path) -> Path:
    return original_fixity.kept_path(vault, DIGEST).parent


@pytest.mark.parametrize("stored_layout", tuple(kbdir.Layout))
def test_the_pool_object_is_kept_when_the_snapshot_file_at_the_path_is_damaged(archive, capsys, stored_layout):
    relative = ORIGINAL if stored_layout is kbdir.Layout.NESTED else kbdir.managed_relative(
        ORIGINAL, layout=kbdir.Layout.NESTED,
    )
    pool_object = original_pool.object_path(archive, DIGEST, layout=stored_layout)
    _write(archive, pool_object.relative_to(archive).as_posix(), PAYLOAD)
    _write(archive, relative, DAMAGED)
    snapshot = _snapshot(archive)
    archive.rename(archive.with_name("unmounted-vault"))  # The Job mounts host state only.

    status = _offer(archive, snapshot, path=relative)

    assert status == 0
    assert capsys.readouterr().out.strip() == cell_original_offer.READY_LINE
    assert original_fixity.kept_path(archive, DIGEST).read_bytes() == PAYLOAD
    assert not list(_folder(archive).glob("*.part"))


def test_the_file_at_the_path_is_kept_when_the_snapshot_has_no_pool_object(archive):
    _write(archive, ORIGINAL, PAYLOAD)

    assert _offer(archive, _snapshot(archive)) == 0

    assert original_fixity.kept_path(archive, DIGEST).read_bytes() == PAYLOAD


def test_an_offer_whose_copy_is_in_place_is_ready_even_when_the_folder_sync_fails(archive, capsys, monkeypatch):
    """A refusal here would send the operator to retry or escalate while the server already restores from the copy."""
    _write(archive, ORIGINAL, PAYLOAD)
    snapshot = _snapshot(archive)

    def sync_fails(folder):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(cell_original_offer.private_state, "sync_directory", sync_fails)

    assert _offer(archive, snapshot) == 0

    assert capsys.readouterr().out.strip() == cell_original_offer.READY_LINE
    assert original_fixity.kept_path(archive, DIGEST).read_bytes() == PAYLOAD


@pytest.mark.parametrize(("not_before", "code"), [
    ("2999-01-01T00:00:00+00:00", cell_original_offer.OLDER_THAN_REMOVAL),
    ("2999-01-01T00:00:00", cell_original_offer.INVALID_REQUEST), ("", cell_original_offer.INVALID_REQUEST),
])
def test_a_snapshot_from_before_a_removal_offers_nothing(archive, capsys, not_before, code):
    """The failure: one original out of an old backup brings back a file that its owner had removed for good."""
    _write(archive, ORIGINAL, PAYLOAD)

    assert _offer(archive, _snapshot(archive), not_before=not_before) == 1

    assert capsys.readouterr().out.strip() == f"offer refused: {code}"
    assert not original_fixity.kept_path(archive, DIGEST).exists()


def test_a_member_blob_is_kept_uncompressed(archive):
    blob = archive / "Knowledge Base/Evidence/Field/_members/blob.gz"
    blob.parent.mkdir(parents=True)
    with blob.open("wb") as sink, archive_members.blob_writer(sink) as compressed:
        compressed.write(PAYLOAD)

    assert _offer(archive, _snapshot(archive), path=blob.relative_to(archive).as_posix(), kind="blob") == 0

    assert original_fixity.kept_path(archive, DIGEST).read_bytes() == PAYLOAD


def test_nothing_is_kept_and_the_path_is_not_printed_when_no_copy_matches(archive, capsys):
    _write(archive, ORIGINAL, DAMAGED)
    snapshot = _snapshot(archive)

    status = _offer(archive, snapshot)

    heard = capsys.readouterr()
    assert status != 0
    assert not list(_folder(archive).glob("*.kept")) and not list(_folder(archive).glob("*.part"))
    assert ORIGINAL not in heard.out + heard.err
    assert (archive.parent.parent / "termination").read_text() == cell_original_offer.NO_MATCH


def test_an_offer_whose_part_file_the_server_removed_ends_with_one_line_and_keeps_nothing(archive, capsys, monkeypatch):
    """The server's start clears `.part` files: the Job then refuses with a code, not a traceback."""
    _write(archive, ORIGINAL, PAYLOAD)
    snapshot = _snapshot(archive)
    stage = cell_original_offer._stage

    def staged_then_cleared(*args, **kwargs):
        part = stage(*args, **kwargs)
        original_fixity.clear_staging(archive)
        return part

    monkeypatch.setattr(cell_original_offer, "_stage", staged_then_cleared)

    status = _offer(archive, snapshot)

    heard = capsys.readouterr()
    assert status != 0
    assert heard.out.strip() == "offer refused: interrupted" and "Traceback" not in heard.err
    assert not list(_folder(archive).glob("*.kept"))
    assert (archive.parent.parent / "termination").read_text() == cell_original_offer.INTERRUPTED


@pytest.mark.parametrize(("change", "code"), [
    ({"kind": "text"}, cell_original_offer.UNSUPPORTED_KIND),
    ({"path": "Knowledge Base/../../host/secret"}, cell_original_offer.INVALID_REQUEST),
])
def test_a_request_that_cannot_be_offered_is_refused_before_the_repository_is_read(archive, change, code):
    _write(archive, ORIGINAL, PAYLOAD)

    assert _offer(archive, _snapshot(archive), **change) != 0

    assert (archive.parent.parent / "termination").read_text() == code
    assert not list(_folder(archive).glob("*.kept"))


def test_a_backup_leaves_kept_copies_out_and_keeps_the_rest_of_fixity_state(archive, monkeypatch):
    # Catches a backup that uploads a pending kept copy, the full bytes of an original that the backup holds already.
    data = archive.parent
    state = data / "host/.local/state/exomem/state/vault-key/original-fixity"
    state.mkdir(parents=True)
    (state / f"{DIGEST}.kept").write_bytes(PAYLOAD)
    (state / "fixity.sqlite").write_bytes(b"the table")
    monkeypatch.setattr(cell_backup, "DATA", data)

    snapshot = cell_backup._take_snapshot(CELL, collects=False, tag=None)

    listed = subprocess.run(["restic", "ls", snapshot], check=True, capture_output=True, text=True).stdout
    assert "fixity.sqlite" in listed and ".kept" not in listed


def test_the_kept_copy_slot_matches_the_exclude_that_the_cell_and_cellctl_keep(archive, monkeypatch):
    # Catches a slot rename in fixity, or a drifted cellctl mirror, that would put kept copies back in backups.
    root = Path(__file__).resolve().parents[1] / "infra"
    monkeypatch.syspath_prepend(str(root / "cellctl" / "src"))
    monkeypatch.syspath_prepend(str(root / "key-custodian" / "src"))
    from cellctl.manifests import ORIGINAL_KEPT_COPY_BACKUP_EXCLUDES, STATE_BACKUP_EXCLUDES

    slot = original_fixity.kept_path(archive, DIGEST).relative_to(state_paths.vault_state_dir(archive)).as_posix()

    assert any(fnmatch.fnmatchcase(slot, name) for name in cell_backup.STATE_EXCLUDES)
    cell_state = "/data/host/.local/state/exomem/state/*/"
    assert ORIGINAL_KEPT_COPY_BACKUP_EXCLUDES == tuple(cell_state + name for name in reserved_paths.ORIGINAL_KEPT_COPY_NAMES)
    assert set(ORIGINAL_KEPT_COPY_BACKUP_EXCLUDES) <= set(STATE_BACKUP_EXCLUDES)


def test_the_offer_command_runs_in_a_job_pod_whose_image_selects_the_service_profile(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The cell image selects the service profile for every process, and a Job pod is not in Cloud mode."""
    from evermatter import __main__ as cli
    from evermatter import cloud_grant

    monkeypatch.setenv("EVERMATTER_CLOUD_RESOURCE_POLICY", "service-v1")
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL", raising=False)
    monkeypatch.setattr(cloud_grant, "check_repository", lambda **kwargs: None)

    assert cli.main(["cell-original-offer", "--request-dir", str(tmp_path / "no-request")]) == 1

    assert capsys.readouterr().out.splitlines() == ["offer refused: invalid_request"]
