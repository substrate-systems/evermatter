"""Upkeep and explicit recovery at the hidden-folder boundary."""

from pathlib import Path

import pytest
import conftest
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_hidden_folders_stay_out_of_search import found, save_page
from test_managed_collections_migration import coordinator_url as coordinator_url
from test_original_fixity import DAMAGED, _offer, _stored
from test_vault_store_mode import _record_id, _set_mode, _store

from evermatter import (
    audit_fix, backfill, lexstore, media_store, media_worker, move_file, original_fixity, reconcile,
    scene_frames,
)
from evermatter.collection_store import preview
from evermatter.collection_store.writer import CollectionWriter
from evermatter.kbdir import managed_join, managed_root
from evermatter.vault_store import migrate, read, rederive

vault, stored, writer, served = read_write.vault, read_write.stored, read_write.writer, write_path.served
plain_vault = conftest.vault


@pytest.fixture(params=["file", "store"])
def upkeep_vault(request) -> Path:
    return request.getfixturevalue("served" if request.param == "store" else "plain_vault")


def test_audit_fix_leaves_hidden_pages(upkeep_vault):
    root = upkeep_vault
    content = "---\ntype: insight\ntitle: Splice\ncreated: 2026-01-01\n---\n# Splice\n"
    hidden = "Notes/.backup/Splice.md"
    page = managed_root(root) / hidden
    page.parent.mkdir(parents=True)
    page.write_text(content, encoding="utf-8")
    report = audit_fix.audit_fix(root, dry_run=True)
    audit_fix.audit_fix(root)
    assert (managed_join(hidden) in {item.path for item in report.fixed}, page.read_text(encoding="utf-8")) == (
        False, content,
    )


def test_reconcile_keeps_hidden_frames(upkeep_vault):
    root = upkeep_vault
    frames = managed_root(root) / "Notes/.backup/clip.mp4.frames"
    frames.mkdir(parents=True)
    picture = frames / "scene-001-t1000ms.jpg"
    page = frames / "scene-001-t1000ms.jpg.md"
    picture.write_bytes(b"frame")
    page.write_text("# Frame\n", encoding="utf-8")

    report = reconcile.reconcile(root)

    assert report.frame_orphans_removed == 0
    assert picture.read_bytes() == b"frame"
    assert page.read_text(encoding="utf-8") == "# Frame\n"


@pytest.mark.parametrize("kind", ["artifact", "media"])
def test_backfill_leaves_hidden_files(upkeep_vault, kind):
    root = upkeep_vault
    media = kind == "media"
    folder = managed_root(root) / ("Evidence" if media else "Sources")
    name = "picture.png" if media else "data.csv"
    hidden = folder / ".backup" / name
    visible = folder / ("Samples" if media else "Articles") / name
    for path in (hidden, visible):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"sample")

    if media:
        backfill.backfill_media(root, do_ocr=False, do_clip=False)
    else:
        backfill.backfill_artifact_pages(root)

    assert not hidden.with_name(name + ".md").exists()
    visible_page = visible.with_name(name + ".md")
    assert read_write.read.page_exists(root, visible_page.relative_to(root).as_posix())
    assert hidden in set(backfill.iter_kb_files(managed_root(root)))


def test_move_out_of_hidden_folder(plain_vault):
    vault = plain_vault
    old, new = map(managed_join, ("Notes/.backup/Splice.md", "Notes/Insights/Splice.md"))
    save_page(vault, old)

    move_file.move_file(vault, old_path=old, new_path=new)

    assert not (vault / old).exists()
    assert (vault / new).is_file()
    assert new in found(vault, "strand")


@pytest.fixture
def dot_named_wrapper(plain_vault, monkeypatch) -> Path:
    wrapper = managed_root(plain_vault)
    wrapper.rename(plain_vault / ".brain")
    monkeypatch.setenv("EVERMATTER_KB_DIRNAME", ".brain")
    return plain_vault


@pytest.fixture
def dot_named_store(dot_named_wrapper):
    root = dot_named_wrapper
    with _store(root) as handle:
        _set_mode(handle, "store")
        with handle.transaction() as tx:
            migrate.create_owner_schema(tx)
            lexstore.stamp_catalogue_schema(tx)
            rederive.record_derived_from_files(tx, 1)
        _record_id(root)
        token = preview._BOUND.set((root, CollectionWriter(root, handle), False))
        try:
            yield root
        finally:
            preview._BOUND.reset(token)


@pytest.mark.parametrize("fixture", ["dot_named_wrapper", "dot_named_store"], ids=["file", "store"])
def test_dot_named_wrapper_search(request, fixture):
    root = request.getfixturevalue(fixture)
    page = managed_join("Notes/Insights/Splice.md")
    hidden = root / managed_join("Notes/.brain/Copy.md")
    hidden.parent.mkdir()
    hidden.write_text("# Copy\n\nA strand.\n", encoding="utf-8")
    if read.serves(root, page):
        save_page(root, page)
    else:
        (root / page).write_text("# Splice\n\nA strand.\n", encoding="utf-8")
        assert lexstore.get_store(root).rebuild_atomic()

    for scope in ("kb", "vault"):
        assert found(root, "strand", scope) == {page}


def test_scene_cleanup_keeps_a_hidden_frame_directory(plain_vault):
    video = managed_root(plain_vault) / "Notes/.clip.mp4"
    frames = scene_frames.frames_dir_for(video)
    frames.mkdir()
    picture = frames / "scene-001-t1000ms.jpg"
    picture.write_bytes(b"frame")

    scene_frames.clear_scene_frames(plain_vault, video)

    assert picture.read_bytes() == b"frame"


def test_startup_media_scan_skips_hidden_sidecars(plain_vault, monkeypatch):
    root = plain_vault
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    worker = media_worker.MediaWorker(root)
    queued = []
    monkeypatch.setattr(worker, "enqueue", lambda **job: queued.append(job["binary_path"]))
    evidence = managed_root(root) / "Evidence"
    for folder in (evidence, evidence / ".backup"):
        folder.mkdir(exist_ok=True)
        (folder / "picture.png").write_bytes(b"picture")
        (folder / "picture.png.md").write_text("# Picture\n", encoding="utf-8")

    worker._scan_unindexed_images()

    assert queued == [evidence / "picture.png"]


def test_original_fixity_checks_hidden_bytes_without_repairing_them(plain_vault):
    root = plain_vault
    original = _stored(root, "Recordings")
    _stored(root, "Spares")
    hidden = original.parent / ".backup" / original.name
    hidden.parent.mkdir()
    companion = original.with_name(original.name + ".md")
    hidden_companion = hidden.with_name(companion.name)
    hidden_companion.write_text(
        companion.read_text(encoding="utf-8").replace(
            original.relative_to(root).as_posix(), hidden.relative_to(root).as_posix()
        ),
        encoding="utf-8",
    )
    companion.unlink()
    original.rename(hidden)
    original_fixity.walk(root)
    assert original_fixity.run_pass(root).outcomes == {"verified": 2}

    hidden.write_bytes(DAMAGED)
    original_fixity.run_pass(root, budget=0)

    assert hidden.read_bytes() == DAMAGED
    hidden.unlink()
    _offer(root)
    original_fixity.run_pass(root, budget=0)
    assert not hidden.exists()


def test_media_storage_does_not_queue_or_evict_a_hidden_original(plain_vault, monkeypatch):
    root = plain_vault
    path = managed_root(root) / "Evidence/.backup/picture.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"picture")

    def outside_custody(*args, **kwargs):
        pytest.fail("hidden originals must stay on disk without offload or eviction")

    monkeypatch.setattr(media_store.originals, "configuration", outside_custody)
    monkeypatch.setattr(media_store, "_settings", outside_custody)

    assert media_store._queueable_original(root, path) is None
    assert media_store._offload_member(root, path, None, direct=False, job=object()) is None
    assert not media_store.evict(root, path)
    assert path.read_bytes() == b"picture"
