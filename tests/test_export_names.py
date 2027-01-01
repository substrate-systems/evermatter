"""A Cloud export gives an original of shared storage its own file name, and never leaves one out."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from test_vault_portability import _context

from evermatter import (
    cloud_export_steps,
    delete_file,
    export_names,
    media_bindings,
    original_pool,
    originals,
    recover_from_trash,
    vault_portability,
)
from tests.test_pooled_export_fixity import _filed, _pause_and_pack, _pool
from tests.test_pooled_move_trash import _filing

RECORDING = b"Field recording: the tide gauge read 1.1 m at noon.\n"
DIGEST = hashlib.sha256(RECORDING).hexdigest()


def _shared(vault: Path) -> str:
    return original_pool.object_path(vault, DIGEST).relative_to(vault).as_posix()


def _export(vault: Path, staging: Path) -> dict[str, bytes]:
    _paused, archive = _pause_and_pack(vault, staging, media_mode=None)
    with archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _holders(files: dict[str, bytes]) -> set[str]:
    return {name for name, data in files.items() if data == RECORDING}


def _restored(staging: Path, target: Path) -> Path:
    archive = staging / cloud_export_steps.EXPORT_DIR / cloud_export_steps.SPOOL_NAME / "part-00001"
    with zipfile.ZipFile(archive) as opened:
        cell = json.loads(opened.read(vault_portability.MANIFEST_NAME))
    vault_portability.prepare_restore(archive, target, context=_context(
        cell_id=cell["cell_id"], vault_id=cell["vault_id"], lifecycle_state="restore-staging"))
    return target


def test_each_page_that_files_the_same_bytes_gets_its_own_file(vault, tmp_path_factory, monkeypatch) -> None:
    """A person who leaves cannot open a file that is named after its checksum."""
    first, second = _filed(vault, "harbour", RECORDING), _filed(vault, "lighthouse", RECORDING)
    for path in (first, second):
        _pool(vault, monkeypatch, path)

    staging = tmp_path_factory.mktemp("staging")
    files = _export(vault, staging)

    assert _holders(files) == {path.relative_to(vault).as_posix() for path in (first, second)}


def test_a_restored_archive_opens_each_named_original_and_keeps_shared_storage(vault, tmp_path, tmp_path_factory, monkeypatch) -> None:
    path = _filed(vault, "harbour", RECORDING)
    _pool(vault, monkeypatch, path)
    staging = tmp_path_factory.mktemp("staging")
    _export(vault, staging)

    target = _restored(staging, tmp_path / "restored")

    state = originals.original_state(target, path.relative_to(vault).as_posix())
    assert (state.state, state.binary_sha256) == ("local", DIGEST)
    assert state.local_path is None and state.path.read_bytes() == RECORDING  # An ordinary file at its own path.
    assert original_pool.enabled(target)


def test_a_copy_in_trash_keeps_the_stored_object_beside_the_name(vault, tmp_path, tmp_path_factory, monkeypatch) -> None:
    """Without the stored object, a restore from Trash would report success and give no file."""
    live, deleted = _filed(vault, "harbour", RECORDING), vault / _filing(vault, data=RECORDING)[0]
    for path in (live, deleted):
        _pool(vault, monkeypatch, path)
    assert media_bindings.rebuild(vault)
    removed = delete_file.delete_file(
        vault, path=originals.sidecar_path(deleted).relative_to(vault).as_posix(), confirm=True)

    staging = tmp_path_factory.mktemp("staging")
    files = _export(vault, staging)

    assert _holders(files) == {live.relative_to(vault).as_posix(), _shared(vault)}
    target = _restored(staging, tmp_path / "restored")
    recover_from_trash.recover_from_trash(target, trash_path=removed.trash_path)
    assert originals.available(target, deleted.relative_to(vault).as_posix())


@pytest.mark.parametrize("damage", ["moved page", "unreadable page", "access file", "temporary name", "folder in the way"])
def test_an_original_that_cannot_be_named_keeps_its_stored_object(vault, tmp_path_factory, monkeypatch, damage) -> None:
    """An original that the export cannot place must stay in the archive, as before."""
    path = _filed(vault, "harbour", RECORDING)
    _pool(vault, monkeypatch, path)
    page = originals.sidecar_path(path)
    text = page.read_text(encoding="utf-8")
    logical = path.relative_to(vault).as_posix()
    if damage == "moved page":
        archived = vault / "Knowledge Base/_archive" / page.name
        archived.parent.mkdir(parents=True, exist_ok=True)
        page.rename(archived)
    elif damage == "unreadable page":
        page.write_text(text.replace("---\n", "---\n: [\n", 1), encoding="utf-8")
    elif damage == "folder in the way":
        (path / "inside.md").parent.mkdir()
        (path / "inside.md").write_text("# Inside\n", encoding="utf-8")
    else:
        name = "_access.yaml" if damage == "access file" else f"{path.name}.tmp"
        folder = Path("Knowledge Base") if damage == "access file" else Path(logical).parent
        page.unlink()
        (vault / folder / f"{name}.md").write_text(
            text.replace(logical, (folder / name).as_posix()), encoding="utf-8")

    staging = tmp_path_factory.mktemp("staging")
    files = _export(vault, staging)

    assert _holders(files) == {_shared(vault)}


def test_damaged_bytes_never_get_the_name_of_the_original(vault, tmp_path_factory, monkeypatch) -> None:
    path = _filed(vault, "harbour", RECORDING)
    _pool(vault, monkeypatch, path)
    stored = original_pool.object_path(vault, DIGEST)
    stored.chmod(0o600)
    stored.write_bytes(RECORDING.replace(b"1.1", b"7.7"))

    staging = tmp_path_factory.mktemp("staging")
    files = _export(vault, staging)

    assert _shared(vault) in files and path.relative_to(vault).as_posix() not in files


def _member(root: Path, path: str, data: bytes) -> export_names.Member:
    source = root / path
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(data)
    return export_names.Member(path, source, len(data), hashlib.sha256(data).hexdigest())


@pytest.mark.parametrize(("spare_files", "spare_bytes", "is_named"), [(1, len(RECORDING), True), (0, 1 << 30, False),
                                                                    (9, len(RECORDING) - 1, False)])
def test_second_names_never_push_an_export_over_its_limits(tmp_path, spare_files, spare_bytes, is_named) -> None:
    members = [_member(tmp_path, f"Knowledge Base/_Originals/sha256/{DIGEST[:2]}/{DIGEST}.blob", RECORDING)]
    for name in ("a", "b"):
        logical = f"Knowledge Base/Evidence/{name}.txt"
        members.append(_member(tmp_path, f"{logical}.md", (
            f"---\nevidence_file: {logical}\nbinary_sha256: {DIGEST}\nbinary_size: {len(RECORDING)}\n---\n").encode()))

    found = export_names.named(members, others=(), allowed=lambda _path: True,
                               spare_files=spare_files, spare_bytes=spare_bytes)

    assert bool(found) is is_named


@pytest.mark.parametrize("offset", [0, 1, 63, 64, 65])
def test_a_checksum_across_two_reads_is_found(tmp_path, monkeypatch, offset) -> None:
    monkeypatch.setattr(export_names, "_SCAN_BYTES", 128)
    page = _member(tmp_path, "Knowledge Base/Notes/a.md", b"." * (128 - offset) + DIGEST.encode() + b"." * 200)

    assert export_names._mentions(page, frozenset({DIGEST})) == {DIGEST}
