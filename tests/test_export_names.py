"""A Cloud export gives an original of shared storage its own file name, and never leaves one out."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import uuid
import zipfile
from pathlib import Path

import pytest
from test_vault_portability import _context

from evermatter import (
    cloud_export_steps,
    delete_file,
    export_names,
    init,
    kbdir,
    media_bindings,
    original_pool,
    originals,
    recover_from_trash,
    vault_portability,
)
from tests.test_cloud_export import CELL
from tests.test_cloud_export_steps import PLENTY, _owner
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


@pytest.mark.parametrize("damage", ["moved page", "unreadable page", "access file", "refused name", "folder in the way"])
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
        name = "_access.yaml" if damage == "access file" else "thumbs.db"
        folder = Path("Knowledge Base") if damage == "access file" else Path(logical).parent
        page.unlink()
        (vault / folder / f"{name}.md").write_text(
            text.replace(logical, (folder / name).as_posix()), encoding="utf-8")

    staging = tmp_path_factory.mktemp("staging")
    files = _export(vault, staging)

    assert _holders(files) == {_shared(vault)}


def test_the_size_that_the_pause_plans_leaves_room_for_second_copies(vault, tmp_path_factory, monkeypatch) -> None:
    """The Cloud runs the pack with the planned size as its limit, so a plan without room names nothing twice."""
    data = RECORDING * 20_000
    paths = [_filed(vault, category, data) for category in ("harbour", "lighthouse")]
    for path in paths:
        _pool(vault, monkeypatch, path)
    staging, export_id = tmp_path_factory.mktemp("staging"), str(uuid.uuid4())
    with _owner():
        paused = cloud_export_steps.pause(vault, staging, export_id=export_id, cell_id=CELL, media_mode=None,
                                          max_bytes=PLENTY)
        cloud_export_steps.pack(vault, staging, export_id=export_id, cell_id=CELL, part_bytes=64 * 1024**2,
                                max_parts=10, max_bytes=paused.planned_bytes)

    spool = staging / cloud_export_steps.EXPORT_DIR / cloud_export_steps.SPOOL_NAME
    with zipfile.ZipFile(spool / "part-00001") as archive:
        assert {path.relative_to(vault).as_posix() for path in paths} <= set(archive.namelist())
    assert (spool / "part-00001").stat().st_size <= paused.planned_bytes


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


def _page(root: Path, logical: str, digest: str = DIGEST, extra: str = "") -> export_names.Member:
    return _member(root, f"{logical}.md", (
        f"---\nevidence_file: {logical}\nbinary_sha256: {digest}\nbinary_size: {len(RECORDING)}\n{extra}---\n").encode())


def _named(members, *, spare_files: int = 9, spare_bytes: int = 1 << 30) -> dict[str, tuple[str, ...]]:
    return export_names.named(members, others=(), allowed=lambda _path: True,
                              spare_files=spare_files, spare_bytes=spare_bytes, cost=lambda _path, size: size)


STORED = f"Knowledge Base/_Originals/sha256/{DIGEST[:2]}/{DIGEST}.blob"
LIVE = "Knowledge Base/Evidence/a.txt"


@pytest.mark.parametrize("wrapper", ["Knowledge Base/", ""])
def test_the_pack_reads_the_folder_layout_from_the_staged_copies(tmp_path, wrapper) -> None:
    staged = tmp_path / cloud_export_steps.MEMBERS_NAME
    init.init_vault(tmp_path / "vault", vault_layout=kbdir.Layout.NESTED if wrapper else kbdir.Layout.ROOT)
    shutil.copytree(tmp_path / "vault", staged)
    _member(staged, f"{wrapper}_Originals/sha256/{DIGEST[:2]}/{DIGEST}.blob", RECORDING)
    _page(staged, f"{wrapper}Evidence/a.txt")
    plan = {"v": cloud_export_steps.PLAN_VERSION, "export_id": "e", "cell_id": CELL, "armed_requirement": None,
            "evicted": [], "members": [[path.relative_to(staged).as_posix(), path.stat().st_size, "canonical"]
                                       for path in staged.rglob("*") if path.is_file()]}
    (tmp_path / cloud_export_steps.PLAN_NAME).write_text(json.dumps(plan))
    kbdir.unbind()

    sink = io.BytesIO()
    cloud_export_steps.stream_staged_export(tmp_path / "vault", tmp_path, sink, export_id="e", cell_id=CELL,
                                            max_bytes=PLENTY)

    with zipfile.ZipFile(sink) as archive:
        assert _holders({name: archive.read(name) for name in archive.namelist()}) == {f"{wrapper}Evidence/a.txt"}


@pytest.mark.parametrize(("spare_files", "spare_bytes", "is_named"), [(1, len(RECORDING), True), (0, 1 << 30, False),
                                                                    (9, len(RECORDING) - 1, False)])
def test_second_names_never_push_an_export_over_its_limits(tmp_path, spare_files, spare_bytes, is_named) -> None:
    members = [_member(tmp_path, STORED, RECORDING), _page(tmp_path, LIVE),
               _page(tmp_path, "Knowledge Base/Evidence/b.txt")]

    assert bool(_named(members, spare_files=spare_files, spare_bytes=spare_bytes)) is is_named


def _staged_export(root: Path, pages: dict[str, bytes], *, layout: kbdir.Layout = kbdir.Layout.NESTED) -> tuple[set[str], int, int]:
    """The names in the archive of staged `pages`, its size, and the size that the pause would plan for it."""
    staged = root / cloud_export_steps.MEMBERS_NAME
    init.init_vault(root / "vault", vault_layout=layout)
    shutil.copytree(root / "vault", staged)
    for path, data in pages.items():
        _member(staged, path, data)
    members = [[member, (staged / member).stat().st_size, "canonical"]
               for member in sorted(path.relative_to(staged).as_posix() for path in staged.rglob("*") if path.is_file())
               if vault_portability.classify_artifact(member).artifact_class is vault_portability.ArtifactClass.CANONICAL]
    (root / cloud_export_steps.PLAN_NAME).write_text(json.dumps({
        "v": cloud_export_steps.PLAN_VERSION, "export_id": "e", "cell_id": CELL, "armed_requirement": None,
        "evicted": [], "members": members}))
    planned = (vault_portability.planned_archive_bytes((path, size) for path, size, _class in members)
               + cloud_export_steps._naming_room(members))
    kbdir.unbind()
    sink = io.BytesIO()
    cloud_export_steps.stream_staged_export(root / "vault", root, sink, export_id="e", cell_id=CELL, max_bytes=planned)
    kbdir.unbind()
    target = root / "export.zip"
    target.write_bytes(sink.getvalue())
    vault_portability.verify_export_archive(target)
    with zipfile.ZipFile(sink) as archive:
        return set(archive.namelist()), len(sink.getvalue()), planned


def _filing_page(logical: str, data: bytes) -> bytes:
    return (f"---\nevidence_file: {logical}\nbinary_sha256: {hashlib.sha256(data).hexdigest()}\n"
            f"binary_size: {len(data)}\n---\n").encode()


@pytest.mark.parametrize("filings", [2, 3, 40])
def test_an_archive_with_names_stays_inside_its_planned_size(tmp_path, filings) -> None:
    """A logo that arrives with every mail is filed by many pages, and the upload refuses an archive over its plan."""
    logo = b"L" * 4000
    digest = hashlib.sha256(logo).hexdigest()
    stored = f"Knowledge Base/_Originals/sha256/{digest[:2]}/{digest}.blob"
    names = [f"Knowledge Base/Evidence/mail-{number}/logo.bin" for number in range(filings)]
    pages = {f"Knowledge Base/Notes/{number}.md": b"note\n" for number in range(200)}

    archived, size, planned = _staged_export(
        tmp_path, pages | {stored: logo} | {f"{name}.md": _filing_page(name, logo) for name in names})

    assert size <= planned
    kept = archived & {stored, *names}
    # A name that the archive has no room for leaves its bytes at the storage path, and another name always fits.
    assert kept == set(names) or (filings > 2 and stored in kept and len(kept) > 1)


def test_a_large_original_that_three_pages_file_gets_a_name(tmp_path) -> None:
    """The plan has room for one more copy: a name, and the stored bytes for the pages whose name does not fit."""
    names = [f"Knowledge Base/Evidence/{number}/tide.bin" for number in range(3)]
    recording = b"R" * 100_000
    digest = hashlib.sha256(recording).hexdigest()
    stored = f"Knowledge Base/_Originals/sha256/{digest[:2]}/{digest}.blob"

    archived, size, planned = _staged_export(
        tmp_path, {stored: recording} | {f"{name}.md": _filing_page(name, recording) for name in names})

    assert size <= planned
    assert stored in archived
    assert len(archived & set(names)) == 1


def test_names_never_take_an_archive_over_the_limit_of_the_documented_restore(tmp_path, monkeypatch) -> None:
    """The restore in the guide takes the default limits, so names must leave an archive inside them that fits without."""
    names = ["Knowledge Base/Evidence/a.bin", "Knowledge Base/Evidence/b.bin"]
    recording = b"R" * 100_000
    digest = hashlib.sha256(recording).hexdigest()
    stored = f"Knowledge Base/_Originals/sha256/{digest[:2]}/{digest}.blob"
    pages = {stored: recording} | {f"{name}.md": _filing_page(name, recording) for name in names}
    (tmp_path / "roomy").mkdir()
    archived, _size, _planned = _staged_export(tmp_path / "roomy", pages)
    assert archived & {stored, *names} == set(names)
    with zipfile.ZipFile(tmp_path / "roomy" / "export.zip") as archive:
        total = sum(info.file_size for info in archive.infolist() if info.filename != vault_portability.MANIFEST_NAME)

    class Default(vault_portability.PortabilityLimits):
        def __init__(self, **given) -> None:
            super().__init__(**{"max_total_bytes": total - 1} | given)

    monkeypatch.setattr(vault_portability, "PortabilityLimits", Default)
    (tmp_path / "tight").mkdir()
    # `_staged_export` checks the archive with the default limits, as the documented restore does.
    archived, _size, _planned = _staged_export(tmp_path / "tight", pages)

    assert archived & {stored, *names} == {stored}


def test_names_never_push_the_manifest_over_its_limit(tmp_path, monkeypatch) -> None:
    """A vault with very many files is near this limit, and a check after the upload refuses a longer manifest."""
    names = ["Knowledge Base/Evidence/a.txt", "Knowledge Base/Evidence/b.txt"]
    pages = {STORED: RECORDING} | {f"{name}.md": _filing_page(name, RECORDING) for name in names}
    (tmp_path / "roomy").mkdir()
    archived, _size, _planned = _staged_export(tmp_path / "roomy", pages)
    assert archived & {STORED, *names} == set(names)
    with zipfile.ZipFile(tmp_path / "roomy" / "export.zip") as archive:
        longest = archive.getinfo(vault_portability.MANIFEST_NAME).file_size

    class Tight(vault_portability.PortabilityLimits):
        def __init__(self, **given) -> None:
            super().__init__(**{"max_manifest_bytes": longest - 1} | given)

    monkeypatch.setattr(vault_portability, "PortabilityLimits", Tight)
    (tmp_path / "tight").mkdir()
    archived, _size, _planned = _staged_export(tmp_path / "tight", pages)

    assert archived & {STORED, *names} == {STORED}


@pytest.mark.parametrize("fill", [b"R", b"S", b"T", b"U"])
def test_an_often_filed_logo_leaves_a_recording_that_two_pages_file_its_names(tmp_path, fill) -> None:
    """The plan keeps room for one more copy of each original. Several fills put the recording before and after the logo."""
    logo, recording = b"L" * 4000, fill * 100_000
    stored = {data: f"Knowledge Base/_Originals/sha256/{digest[:2]}/{digest}.blob"
              for data in (logo, recording) for digest in [hashlib.sha256(data).hexdigest()]}
    logos = [f"Knowledge Base/Evidence/mail-{number}/logo.bin" for number in range(20)]
    recordings = [f"Knowledge Base/Evidence/tape-{number}/side.bin" for number in range(2)]
    pages = {f"{name}.md": _filing_page(name, data) for names, data in ((logos, logo), (recordings, recording)) for name in names}

    archived, size, planned = _staged_export(tmp_path, {path: data for data, path in stored.items()} | pages)

    assert size <= planned
    assert archived & {stored[recording], *recordings} == set(recordings)


@pytest.mark.parametrize(("layout", "name"), [
    (kbdir.Layout.NESTED, "Exomem-Manifest.JSON"),
    (kbdir.Layout.ROOT, "Knowledge Base/collections.sqlite"),
    (kbdir.Layout.NESTED, "Knowledge Base/_acc\u200cess.yaml"),
    (kbdir.Layout.NESTED, "Knowledge Base/Evidence/notes.md"),
])
def test_a_name_that_a_later_check_of_the_archive_refuses_is_not_given(tmp_path, layout, name) -> None:
    wrapper = "Knowledge Base/" if layout is kbdir.Layout.NESTED else ""
    stored = f"{wrapper}_Originals/sha256/{DIGEST[:2]}/{DIGEST}.blob"

    archived, _size, _planned = _staged_export(
        tmp_path, {stored: RECORDING, f"{name}.md": _filing_page(name, RECORDING)}, layout=layout)

    assert archived & {stored, name} == {stored}


def test_a_deleted_original_does_not_come_back_under_its_name(tmp_path) -> None:
    """The page of a deleted original still names it, and a file at that path would count as restored."""
    members = [_member(tmp_path, STORED, RECORDING), _page(tmp_path, LIVE), _page(
        tmp_path, "Knowledge Base/Evidence/deleted.txt", extra="original_retirement_meta: a.json\n")]

    assert _named(members) == {STORED: (LIVE, STORED)}


def test_a_page_with_an_old_mark_of_a_delete_that_holds_a_stored_copy_keeps_its_name(tmp_path) -> None:
    """A delete takes the stored-copy reference off the page, so a page that holds one files a live original."""
    members = [_member(tmp_path, STORED, RECORDING),
               _page(tmp_path, LIVE, extra="original_retirement_meta: a.json\nstored_object: o/1\n")]

    assert _named(members) == {STORED: (LIVE,)}


def test_a_page_of_another_original_that_refers_to_this_one_costs_no_second_copy(tmp_path) -> None:
    """Each page of a video's frames holds the video's checksum."""
    members = [_member(tmp_path, STORED, RECORDING), _page(tmp_path, LIVE), _page(
        tmp_path, "Knowledge Base/Evidence/frame.png", digest="b" * 64, extra=f"parent_sha256: {DIGEST}\n")]

    assert _named(members, spare_files=0, spare_bytes=0) == {STORED: (LIVE,)}


@pytest.mark.parametrize("offset", [0, 1, 63, 64, 65])
def test_a_checksum_across_two_reads_is_found(tmp_path, monkeypatch, offset) -> None:
    monkeypatch.setattr(export_names, "_SCAN_BYTES", 128)
    page = _member(tmp_path, "Knowledge Base/Notes/a.md", b"." * (128 - offset) + DIGEST.encode() + b"." * 200)

    assert export_names._mentions(page, frozenset({DIGEST})) == {DIGEST}
