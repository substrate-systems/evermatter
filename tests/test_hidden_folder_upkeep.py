"""Upkeep and explicit recovery at the hidden-folder boundary."""

import base64
import hashlib
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import conftest
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_hidden_folders_stay_out_of_search import before_the_rule, found, save_page
from test_managed_collections_migration import coordinator_url as coordinator_url
from test_media_deletion_propagation import _FakeImg, _scene
from test_media_publication_batch import _prime_graph
from test_original_fixity import DAMAGED, TRANSCRIPT, _offer, _stored
from test_vault_store_mode import _record_id, _set_mode, _store

from evermatter import (
    audit, audit_fix, backfill, create_file, deferred_index, delete_file, embeddings, epistemic_graph, eval_report,
    extract, get_page, graph_drain, graph_sync, index_sync, lexstore, media_jobs, media_previews,
    media_worker, memory_refs, move_file, original_fixity, page_names,
    preserve, reconcile, scene_frames,
)
from evermatter.collection_store import preview
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import catalog_publication
from evermatter.kbdir import managed_join, managed_root
from evermatter import vault as vault_module
from evermatter.vault import PlannedWrite
from evermatter.vault_store import importer, migrate, read, rederive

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


def _settle_graph(root: Path) -> None:
    """Join each rebuild that a write started, and run the service's drain passes until no graph work is left."""
    for _ in range(12):
        assert graph_sync.drain_active_rebuilds(timeout=60.0)
        queued = deferred_index.list_graph_paths(root), deferred_index.graph_full_rebuild_pending(root)
        if queued == ([], None) and epistemic_graph.EpistemicGraphIndex(root).available():
            return
        graph_drain._work_once(root)
    raise AssertionError(f"the graph did not settle: {queued}")


def test_a_page_moved_out_of_a_hidden_folder_reaches_the_graph_like_any_moved_page(plain_vault):
    """A move queues the graph work of its page; the drain that a service runs by itself makes the row."""
    root = plain_vault
    moves = {
        managed_join("Notes/.backup/Splice.md"): managed_join("Notes/Insights/Splice.md"),
        managed_join("Notes/Insights/Knots.md"): managed_join("Notes/Insights/Tied.md"),
    }
    hidden, visible = moves
    save_page(root, hidden)
    create_file.create_file(
        root, path=visible, content="# Knots\n\n## Observations\n\n- [constraint] Wet the cord first.\n",
        frontmatter={"type": "insight", "title": "Knots", "status": "active"},
        relation_disposition="reviewed_none", relation_review_reason="A standalone test page.",
    )
    assert graph_sync.drain_active_rebuilds(timeout=60.0)  # each save above may have started a rebuild
    _prime_graph(root)

    for old, new in moves.items():
        move_file.move_file(root, old_path=old, new_path=new)
    _settle_graph(root)

    graph = epistemic_graph.EpistemicGraphIndex(root)
    assert graph.indexed_paths([*moves, *moves.values()]) == set(moves.values())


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


def _pictured(root: Path, rel: str, *seconds: float) -> tuple[Path, Path]:
    """A video at `rel` with a picture and its page for each of `seconds`, and the folder that holds them."""
    video = managed_root(root) / rel
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"video")
    scene_frames.write_scene_frames(root, video, [(_scene(at), _FakeImg()) for at in seconds])
    return video, scene_frames.frames_dir_for(video)


HIDDEN_VIDEOS = ("Notes/.private/clip.mp4", "Notes/Clips/.clip.mp4")


@pytest.mark.parametrize("rel", HIDDEN_VIDEOS)
def test_deleting_a_video_takes_its_pictures(plain_vault, rel):
    video, frames = _pictured(plain_vault, rel, 5.0, 75.0)
    assert len(list(frames.iterdir())) == 4

    delete_file.delete_file(plain_vault, path=managed_join(rel), confirm=True, allow_curated=True, force_orphan=True)

    assert not video.exists()
    assert not frames.exists() or not list(frames.iterdir())


def _saved_medium(root: Path, category: str, filename: str, data: bytes, **options) -> media_worker._Job:
    """Save a medium as a person does, and return the job that reads it."""
    saved = preserve.preserve_bytes(root, scope="Field", category=category, filename=filename, data=data, **options)
    assert f"/{category}/" in saved.path
    return media_worker._Job(
        binary_path=root / saved.path, sidecar_path=root / saved.sidecar_path,
        media_type=extract.media_type_for(root / saved.path),
    )


@pytest.mark.parametrize("category", [".private", "Clips"])
def test_processing_a_video_again_replaces_its_pictures(upkeep_vault, monkeypatch, category):
    """The worker runs to its result: new pictures in any folder, but vectors only where search may look."""
    root = upkeep_vault
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_FRAMES", "1")
    vector = np.ones(embeddings.CLIP_DIM, dtype=np.float32)
    monkeypatch.setattr(
        embeddings, "embed_video_scenes", lambda _path: ([(9.0, vector)], [(_scene(9.0), _FakeImg())]),
    )
    job = _saved_medium(root, category, "clip.mp4", b"video", text="A spoken line.")
    job = replace(job, do_ocr=False, do_clip=True)
    scene_frames.write_scene_frames(root, job.binary_path, [(_scene(at), _FakeImg()) for at in (5.0, 75.0)])
    frames = scene_frames.frames_dir_for(job.binary_path)
    assert len(list(frames.glob("*.jpg"))) == 2

    media_worker.MediaWorker(root, execution_mode="inline")._process(job)

    assert [picture.name for picture in frames.glob("*.jpg")] == ["scene-000-t9000ms.jpg"]
    indexed = embeddings.ClipIndex(root).has(job.binary_path.relative_to(root).as_posix())
    assert indexed is (category == "Clips")


def test_a_dot_named_videos_frame_pages_are_searched(upkeep_vault, request):
    """`.clip.mp4.frames` is Evermatter's own folder, like a part folder: its pages stay in search."""
    root = upkeep_vault
    pages = [
        managed_root(root) / "Notes/Clips" / folder / "scene-001-t5000ms.jpg.md"
        for folder in (".clip.mp4.frames", ".tool-backups/clip.mp4.frames")
    ]
    for page in pages:
        page.parent.mkdir(parents=True)
        page.write_text("---\ntitle: Frame\n---\n# Frame\n\nA quernstone.\n", encoding="utf-8")
    if read.serves(root, managed_join("Notes/x.md")):
        writer = request.getfixturevalue("writer")
        importer.Importer(root, run=lambda work: work(writer)).sweep()
    else:
        index_sync.upsert_after_write(root, pages)

    assert found(root, "quernstone") == {pages[0].relative_to(root).as_posix()}


def test_a_dot_named_videos_orphan_pictures_leave_at_a_reconcile(plain_vault):
    video, frames = _pictured(plain_vault, "Notes/Clips/.clip.mp4", 5.0)
    video.unlink()

    reconcile.reconcile(plain_vault)

    assert not frames.exists() or not list(frames.iterdir())


@pytest.mark.parametrize("category", [".private", "Memos"])
def test_a_medium_that_somebody_saves_in_a_hidden_folder_is_processed(upkeep_vault, monkeypatch, category):
    """The start-up scans stay out of a hidden folder; a job that a save asks for runs to its transcript."""
    root = upkeep_vault
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.setattr(extract, "extract_text", lambda *_args, **_options: extract.ExtractResult(
        text="The quernstone turns.", media_type="audio", engine="faster-whisper:test",
    ))
    job = _saved_medium(root, category, "memo.mp3", b"recording")

    media_worker.MediaWorker(root, execution_mode="inline")._process(job)

    page = get_page.get_page(root, path=job.sidecar_path.relative_to(root).as_posix())
    assert "The quernstone turns." in page.content
    assert page.frontmatter["extracted_by"] == "faster-whisper:test"
    assert bool(found(root, "quernstone")) is (category == "Memos")


def test_a_page_that_the_owner_excluded_is_still_not_processed(plain_vault, monkeypatch):
    """Only the hidden folder's own refusal is lifted for processing."""
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.setattr(extract, "extract_text", lambda *_args, **_options: pytest.fail("an excluded file was read"))
    job = _saved_medium(plain_vault, ".private", "memo.mp3", b"recording")
    before = job.sidecar_path.read_bytes()
    (managed_root(plain_vault) / "_access.yaml").write_text("excluded:\n  - Evidence/Field\n", encoding="utf-8")

    media_worker.MediaWorker(plain_vault, execution_mode="inline")._process(job)

    assert job.sidecar_path.read_bytes() == before


#: An 8 x 8 grey picture, so that this file needs no Pillow.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5"
    "PTgyPC4zNDL/wAALCAAIAAgBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAAAP/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AP//Z"
)


def test_a_picture_that_somebody_saves_in_a_hidden_folder_gets_its_preview(plain_vault, monkeypatch):
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    job = _saved_medium(plain_vault, ".private", "picture.jpg", JPEG)
    digest = hashlib.sha256(JPEG).hexdigest()

    assert media_previews.enqueue(plain_vault, job.binary_path, expected_sha256=digest)

    claimed = media_jobs.MediaJobStore(plain_vault).claim_next()
    assert claimed is not None
    assert (claimed.binary_path, claimed.media_type) == (job.binary_path, media_jobs.PREVIEW_MEDIA_TYPE)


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


@pytest.mark.parametrize("harm", ["damaged", "damaged and offered", "missing and offered"])
def test_original_fixity_restores_an_original_in_a_hidden_folder(plain_vault, monkeypatch, tmp_path, harm):
    """The product files an original there itself, and a restore puts back the person's own bytes."""
    root = plain_vault
    monkeypatch.delenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", raising=False)
    monkeypatch.setattr("evermatter.machine_paths.journal_home", lambda name: tmp_path / "user-state")
    original = _stored(root, ".private")
    assert original.parent.name == ".private"
    if "offered" not in harm:
        _stored(root, "Spares")
    original_fixity.walk(root)
    original_fixity.run_pass(root)

    if harm.startswith("missing"):
        original.unlink()
    else:
        original.write_bytes(DAMAGED)
    if "offered" in harm:
        original_fixity.run_pass(root, budget=0)
        _offer(root)
    original_fixity.run_pass(root, budget=0)

    assert original.read_bytes() == TRANSCRIPT


@pytest.mark.parametrize("fixture", ["dot_named_wrapper", "dot_named_store"], ids=["file", "store"])
def test_the_managed_folders_own_name_is_not_judged(request, fixture):
    root = request.getfixturevalue(fixture)
    page, hidden = managed_join("Notes/Insights/Splice.md"), managed_join("Notes/.brain/Copy.md")

    def published(rel: str) -> bool:
        write = PlannedWrite(path=root / rel, content="# Splice\n", create_only=True)
        return catalog_publication.mutation_from_planned_write(root, write) is not None

    assert (published(page), published(hidden)) == (True, False)
    (root / hidden).parent.mkdir(parents=True)
    for name in range(10):
        (root / page).with_name(f"{name}.md").write_text("# Page\n", encoding="utf-8")
        (root / hidden).with_name(f"{name}.md").write_text("# Copy\n", encoding="utf-8")
    counts = eval_report.count_corpus_stats(root)
    assert counts["files"] >= counts["notes"] >= 10


def test_only_its_path_opens_a_page_in_a_hidden_folder(upkeep_vault, request):
    """Its id and its title opened it in the release before the rule, and a link to it counted as resolved.

    A save stores a title that resolves as the path, which still works. Only a file that holds the bare title is left.
    """
    root = upkeep_vault
    hidden = managed_join("Notes/.backup/Splice.md")
    link, by_title = managed_join("Notes/Insights/Knots.md"), managed_join("Notes/Insights/Hitches.md")

    def opened(name: str) -> str | None:
        try:
            return get_page.get_page(root, path=page_names.resolve_page(root, name)).path
        except (ValueError, get_page.GetError):
            return None

    def unresolved() -> list[str]:
        report = audit.audit(root, categories=["broken_wikilink", "forward_reference"])
        return [finding.path for finding in report.findings if finding.path in (link, by_title)]

    with before_the_rule(root):
        save_page(root, hidden)
        create_file.create_file(
            root, path=link, content="# Knots\n\n## Observations\n\n- [constraint] As in [[Splice]].\n",
            frontmatter={"type": "insight", "title": "Knots", "status": "active"},
            relation_disposition="reviewed_none", relation_review_reason="A standalone test page.",
        )
        ref = memory_refs.ref_from_markdown((root / hidden).read_text(encoding="utf-8"))
        assert ref
        before = [opened(name) for name in (hidden, "Splice", ref)], unresolved()
        (root / by_title).write_text(
            "---\ntype: insight\ntitle: Hitches\nstatus: active\ncreated: 2026-05-24\n---\n"
            "# Hitches\n\n## Observations\n\n- [constraint] As in [[Splice]].\n", encoding="utf-8",
        )
    if read.serves(root, link):
        writer = request.getfixturevalue("writer")
        importer.Importer(root, run=lambda work: work(writer)).sweep()  # it drops the old row and takes in the new file
    after = [opened(name) for name in (hidden, "Splice", ref)], unresolved()

    assert before == ([hidden, hidden, hidden], [])
    assert after == ([hidden, None, None], [by_title])


@pytest.mark.parametrize(("target", "resolves"), [
    ("{root}Notes/.backup/Splice", True),
    ("Notes/.backup/Splice.md#observations", True),
    ("{root}Notes/.backup/Missing", False),
    ("{root}Notes/.backup/../.backup/Splice", False),
    ("Splice", False),
], ids=["full-path", "path-below-the-managed-folder", "missing-file", "path-with-a-step-up", "title"])
def test_a_link_by_path_to_a_page_in_a_hidden_folder_resolves(upkeep_vault, target, resolves):
    """Its path still opens the page, so a warning would make an agent repair a link that works."""
    root = upkeep_vault
    link = managed_join("Notes/Insights/Knots.md")
    save_page(root, managed_join("Notes/.backup/Splice.md"))

    saved = create_file.create_file(
        root, path=link, frontmatter={"type": "insight", "title": "Knots", "status": "active"},
        content=f"# Knots\n\n## Observations\n\n- [constraint] As in [[{target.format(root=managed_join(''))}]].\n",
        relation_disposition="reviewed_none", relation_review_reason="A standalone test page.",
    )
    report = audit.audit(root, categories=["broken_wikilink", "forward_reference"])

    warned = any("does not resolve" in warning for warning in saved.warnings)
    reported = any(finding.path == link for finding in report.findings)
    assert (warned, reported) == (not resolves, not resolves)


def test_a_reader_without_the_right_learns_nothing_from_a_link_into_a_hidden_folder(plain_vault):
    hidden = managed_join("Notes/.backup/Splice.md")
    save_page(plain_vault, hidden)
    page = hidden.removesuffix(".md")

    def judged(visible) -> tuple[str, str | None]:
        return vault_module.normalize_wikilink(page, plain_vault, visible=visible)

    assert judged(None) == (page, None)
    denied = judged(lambda path: path != hidden)
    (plain_vault / hidden).unlink()
    assert denied == judged(None) and denied[1]
