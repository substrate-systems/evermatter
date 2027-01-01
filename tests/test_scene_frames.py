"""Scene-frame writer: JPEG + sidecar persistence, naming, lifecycle (PIL faked)."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

import pytest

from evermatter import (
    media_jobs,
    media_processing,
    memory_refs,
    move_file,
    scene_frames,
    source_corrections,
)
from evermatter import vault as vault_module
from evermatter.embeddings import Scene
from evermatter.governance import catalog_publication, companions, projected_retrieval


class _FakeImg:
    """PIL stand-in for the writer: size/resize/convert/save."""

    size = (1920, 1080)

    def __init__(self, fail_save: bool = False) -> None:
        self._fail_save = fail_save

    def resize(self, size: tuple[int, int]) -> _FakeImg:
        assert max(size) <= scene_frames.JPEG_MAX_SIDE
        return self

    def convert(self, mode: str) -> _FakeImg:
        return self

    def save(self, target, format: str | None = None, quality: int | None = None) -> None:
        if self._fail_save:
            raise OSError("disk full")
        payload = b"\xff\xd8fakejpg"
        if hasattr(target, "write"):
            target.write(payload)
        else:
            Path(target).write_bytes(payload)


def _scene(rep: float) -> Scene:
    return Scene(start_ts=rep - 2, end_ts=rep + 2, rep_ts=rep, boundary_score=0.5)


def _video(vault: Path, home: str = "Evidence/Test/clips") -> Path:
    p = vault / f"Knowledge Base/{home}/demo.mp4"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x00video")
    return p


def test_frame_filename_roundtrip() -> None:
    name = scene_frames.frame_filename(3, 734.5)
    assert name == "scene-003-t734500ms.jpg"
    assert scene_frames.parse_frame_ts(name) == 734.5
    assert scene_frames.parse_frame_ts("demo.mp4") is None
    assert scene_frames.parse_frame_ts("scene-003-t734500ms.jpg.md") is None


def test_frame_timestamp_ms_is_derived_once_with_bounded_ties_to_even() -> None:
    assert scene_frames.frame_timestamp_ms(0.0005) == 0
    assert scene_frames.frame_timestamp_ms(0.0015) == 2
    assert scene_frames.frame_filename(1, 0.0015) == "scene-001-t2ms.jpg"
    for invalid in (
        -0.001,
        math.inf,
        -math.inf,
        math.nan,
        4_294_967.296,
    ):
        with pytest.raises(ValueError, match="timestamp"):
            scene_frames.frame_timestamp_ms(invalid)


def test_parent_clip_samples_must_match_the_exact_scene_set(vault: Path) -> None:
    video = _video(vault)
    samples = (projected_retrieval.ProjectionClipSample(9_000, (1.0, 0.0)),)

    with pytest.raises(ValueError, match="do not match"):
        scene_frames.write_scene_frames(
            vault,
            video,
            [(_scene(10.0), _FakeImg())],
            parent_clip_samples=samples,
        )

    assert not scene_frames.frames_dir_for(video).exists()


def test_parent_sidecar_drift_rolls_back_scene_and_clip_publication(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    video = _video(vault)
    sidecar = video.with_name(f"{video.name}.md")
    sidecar.write_text("---\nmedia_type: video\n---\n\nbefore\n", encoding="utf-8")
    samples = (projected_retrieval.ProjectionClipSample(10_000, (1.0, 0.0)),)
    real_batch = scene_frames.batch_atomic_write

    def drift_then_write(*args, **kwargs):
        sidecar.write_text("---\nmedia_type: video\n---\n\nafter\n", encoding="utf-8")
        return real_batch(*args, **kwargs)

    monkeypatch.setattr(scene_frames, "batch_atomic_write", drift_then_write)

    assert scene_frames.write_scene_frames(
        vault,
        video,
        [(_scene(10.0), _FakeImg())],
        parent_clip_samples=samples,
    ) == []
    assert not scene_frames.frames_dir_for(video).exists()


def test_write_creates_jpeg_and_sidecar(vault: Path) -> None:
    video = _video(vault)
    pairs = scene_frames.write_scene_frames(
        vault, video, [(_scene(10.0), _FakeImg()), (_scene(75.0), _FakeImg())]
    )
    assert len(pairs) == 2
    jpg, sidecar = pairs[0]
    assert jpg.exists() and sidecar.exists()
    assert jpg.parent == scene_frames.frames_dir_for(video)
    content = sidecar.read_text(encoding="utf-8")
    assert "media_type: image" in content
    assert "extracted_by: pending" in content
    assert "parent_media: Knowledge Base/Evidence/Test/clips/demo.mp4" in content
    assert "frame_ts: 10.0" in content
    assert "scene-frame" in content  # tag
    assert "evidence_file: Knowledge Base/Evidence/Test/clips/demo.mp4.frames/" in content
    assert "01:15" in pairs[1][1].read_text(encoding="utf-8")  # mm:ss caption for 75s


def test_write_creates_exact_classified_scene_frame_companion(vault: Path) -> None:
    video = _video(vault)

    pairs = scene_frames.write_scene_frames(vault, video, [(_scene(10.0), _FakeImg())])

    assert len(pairs) == 1
    jpg, sidecar = pairs[0]
    jpg_rel = jpg.relative_to(vault).as_posix()
    classified = companions.classify(vault, jpg_rel)
    assert classified.projects == ()
    assert classified.tags == ()
    assert classified.types == ()
    assert classified.classes == ()
    assert {snapshot.role for snapshot in classified.identities} == {
        "artifact",
        "companion",
        "parent",
    }
    content = sidecar.read_text(encoding="utf-8")
    assert "artifact_class: scene_frame" in content
    assert f"artifact_sha256: {hashlib.sha256(jpg.read_bytes()).hexdigest()}" in content
    assert "parent_path: Knowledge Base/Evidence/Test/clips/demo.mp4" in content
    assert f"parent_sha256: {hashlib.sha256(video.read_bytes()).hexdigest()}" in content
    assert "frame_timestamp_ms: 10000" in content


def test_write_rolls_back_jpeg_when_sidecar_publication_fails(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    video = _video(vault)
    real_hook = vault_module._after_batch_destination_published

    def fail_after_sidecar(path: Path) -> None:
        real_hook(path)
        if path.name.endswith(".jpg.md"):
            raise RuntimeError("injected scene sidecar failure")

    monkeypatch.setattr(
        vault_module,
        "_after_batch_destination_published",
        fail_after_sidecar,
    )

    assert scene_frames.write_scene_frames(
        vault, video, [(_scene(10.0), _FakeImg())]
    ) == []
    frame_dir = scene_frames.frames_dir_for(video)
    assert not list(frame_dir.glob("scene-*.jpg"))
    assert not list(frame_dir.glob("scene-*.jpg.md"))


def test_write_refuses_parent_drift_before_any_frame_is_visible(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    video = _video(vault)
    real_batch = scene_frames.batch_atomic_write

    def drift_then_write(*args, **kwargs):
        video.write_bytes(b"changed video")
        return real_batch(*args, **kwargs)

    monkeypatch.setattr(scene_frames, "batch_atomic_write", drift_then_write)

    assert scene_frames.write_scene_frames(
        vault, video, [(_scene(10.0), _FakeImg())]
    ) == []
    frame_dir = scene_frames.frames_dir_for(video)
    assert not list(frame_dir.glob("scene-*.jpg"))
    assert not list(frame_dir.glob("scene-*.jpg.md"))


def test_v4_preflight_refusal_does_not_create_frame_bytes(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    video = _video(vault)

    def refuse(*_args, **_kwargs):
        raise catalog_publication.CatalogPublicationError("model family unavailable")

    monkeypatch.setattr(
        catalog_publication,
        "prepare_planned_markdown_batch",
        refuse,
    )

    with pytest.raises(catalog_publication.CatalogCommitError) as blocked:
        scene_frames.write_scene_frames(vault, video, [(_scene(10.0), _FakeImg())])

    assert blocked.value.code == "GOVERNANCE_CATALOG_PUBLICATION_BLOCKED"
    assert not scene_frames.frames_dir_for(video).exists()


def test_scene_frame_writer_forwards_lazy_graph_replacement_provider(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    video = _video(vault)
    captured: dict[str, object] = {}

    def prepare(
        vault_root,
        *,
        writes,
        clip_replacements,
        graph_replacement_provider,
    ):
        captured.update(
            vault_root=vault_root,
            writes=writes,
            clip_replacements=clip_replacements,
            graph_replacement_provider=graph_replacement_provider,
        )
        return None

    monkeypatch.setattr(
        catalog_publication,
        "prepare_planned_markdown_batch",
        prepare,
    )

    pairs = scene_frames.write_scene_frames(
        vault,
        video,
        [(_scene(10.0), _FakeImg())],
    )

    assert len(pairs) == 1
    assert callable(captured["graph_replacement_provider"])


def test_rewrite_clears_stale_frames(vault: Path) -> None:
    video = _video(vault)
    scene_frames.write_scene_frames(
        vault, video, [(_scene(t), _FakeImg()) for t in (5.0, 15.0, 25.0)]
    )
    d = scene_frames.frames_dir_for(video)
    assert len(list(d.glob("scene-*.jpg"))) == 3
    scene_frames.write_scene_frames(vault, video, [(_scene(40.0), _FakeImg())])
    assert len(list(d.glob("scene-*.jpg"))) == 1
    assert len(list(d.glob("scene-*.jpg.md"))) == 1
    assert scene_frames.parse_frame_ts(next(d.glob("scene-*.jpg")).name) == 40.0


def _saved_video(vault: Path, home: str = "Evidence/Test/clips") -> Path:
    """A video whose transcript is complete, with one scene picture."""
    video = _video(vault, home)
    video.with_name(f"{video.name}.md").write_text(
        f"---\ntype: evidence\nmedia_type: video\nevidence_file: Knowledge Base/{home}/demo.mp4\n"
        "extracted_by: test\n---\n\n# Evidence: demo.mp4\n\n## Extracted text\n\nwords\n", encoding="utf-8")
    scene_frames.write_scene_frames(vault, video, [(_scene(5.0), _FakeImg())])
    return video


def _waits_for_pictures(vault: Path, video: Path) -> bool:
    job = media_jobs.MediaJobStore(vault).get_by_binary(video)
    return job is not None and job.do_clip


@pytest.mark.parametrize("home", ["Notes/talks-in", "Evidence/Test/clips"])
def test_a_moved_video_gets_its_pictures_at_the_new_path_without_a_restart(vault: Path, monkeypatch, home: str) -> None:
    """Defect: a move left the pictures at the old path, and the video had none until the server started again."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    video = _saved_video(vault, home)
    page = next(scene_frames.frames_dir_for(video).glob("scene-*.md"))
    page.write_text(page.read_text(encoding="utf-8") + "\nOur own remark.\n", encoding="utf-8")
    moved = video.parent.parent / "talks" / video.name

    move_file.move_file(
        vault, old_path=video.relative_to(vault).as_posix(), new_path=moved.relative_to(vault).as_posix())

    assert moved.is_file() and not list(scene_frames.frames_dir_for(video).glob("scene-*"))
    assert _waits_for_pictures(vault, moved)
    kept = [path.read_text(encoding="utf-8") for path in (vault / "Knowledge Base/_trash").rglob(page.name)]
    assert ["Our own remark." in text for text in kept] == ([True] if home.startswith("Notes") else []), "nobody edits Evidence"

    move_file.move_file(
        vault, old_path=moved.relative_to(vault).as_posix(), new_path=video.relative_to(vault).as_posix())
    assert scene_frames.write_scene_frames(vault, video, [(_scene(5.0), _FakeImg())]), "the old names are free again"


def test_a_video_back_from_trash_gets_its_pictures_without_a_restart(vault: Path, monkeypatch) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    video = _saved_video(vault)
    frame = next(scene_frames.frames_dir_for(video).glob("scene-*.jpg"))

    media_processing.pictures_follow_recovery(vault, video.parent)

    assert _waits_for_pictures(vault, video)
    assert not _waits_for_pictures(vault, frame), "a scene picture has no rows of its own"


def test_a_frame_pair_moved_after_preparation_keeps_its_old_names_free(vault: Path) -> None:
    """A move that lands while frames are prepared outside the hold must still reserve its old path.

    Otherwise the re-extracted frame takes that path, and with it the moved page's old links.
    """
    video = _video(vault)
    scenes = [(_scene(t), _FakeImg()) for t in (5.0, 15.0)]
    (moved_jpg, moved_sidecar), (kept_jpg, kept_sidecar) = scene_frames.write_scene_frames(vault, video, scenes)
    memory_refs.ReferenceIndex(vault).rebuild_all()
    prepared = scene_frames.prepare_scene_frames(vault, video, scenes)
    assert prepared is not None
    destination = vault / "Knowledge Base/Evidence/Test/kept"
    destination.mkdir(parents=True)

    move_file.move_file(
        vault,
        old_path=moved_sidecar.relative_to(vault).as_posix(),
        new_path=(destination / moved_sidecar.name).relative_to(vault).as_posix(),
        update_wikilinks=False,
    )
    try:
        written, _handoff = scene_frames.commit_scene_frames(prepared)
    finally:
        prepared.close()

    assert (destination / moved_sidecar.name).is_file()
    assert not moved_sidecar.exists()
    assert not moved_jpg.exists()
    assert written == [(kept_jpg, kept_sidecar)]
    assert kept_sidecar.is_file()


def test_failed_save_skips_frame_without_raising(vault: Path) -> None:
    video = _video(vault)
    pairs = scene_frames.write_scene_frames(
        vault, video, [(_scene(10.0), _FakeImg(fail_save=True)), (_scene(20.0), _FakeImg())]
    )
    assert len(pairs) == 1  # bad frame skipped, good frame persisted
    assert scene_frames.parse_frame_ts(pairs[0][0].name) == 20.0


def test_video_outside_vault_is_skipped(vault: Path, tmp_path: Path) -> None:
    stray = tmp_path / "elsewhere" / "clip.mp4"
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"\x00")
    assert scene_frames.write_scene_frames(vault, stray, [(_scene(1.0), _FakeImg())]) == []


def test_nearest_frame_resolves_by_filename(vault: Path) -> None:
    video = _video(vault)
    scene_frames.write_scene_frames(
        vault, video, [(_scene(t), _FakeImg()) for t in (5.0, 60.0, 300.0)]
    )
    rel = "Knowledge Base/Evidence/Test/clips/demo.mp4"
    hit = scene_frames.nearest_frame(vault, rel, 70.0)
    assert hit is not None
    jpg_rel, fts = hit
    assert fts == 60.0
    assert jpg_rel.startswith(rel + scene_frames.FRAMES_DIR_SUFFIX + "/")
    assert scene_frames.nearest_frame(vault, "Knowledge Base/Evidence/nope.mp4", 1.0) is None


def test_nearest_frame_passes_over_a_replaced_frame(vault: Path) -> None:
    """A search hit of a film shows this frame, so a picture that a correction replaced would come back beside the film."""
    pairs = scene_frames.write_scene_frames(vault, _video(vault), [(_scene(t), _FakeImg()) for t in (5.0, 60.0)])
    film = "Knowledge Base/Evidence/Test/clips/demo.mp4"
    before = scene_frames.nearest_frame(vault, film, 70.0)
    assert before is not None and before[1] == 60.0, "control: the nearer frame, while nothing replaced it"
    # The writer gave the page its id, and the correction names that one.
    identity = memory_refs.identity_from_markdown(pairs[1][1].read_text(encoding="utf-8"))
    assert identity is not None
    receipts = source_corrections.receipt_root(vault)
    receipts.mkdir(parents=True)
    (receipts / f"{identity}.json").write_text("{}", encoding="utf-8")

    hit = scene_frames.nearest_frame(vault, film, 70.0)

    assert hit is not None and hit[1] == 5.0


def test_clear_scene_frames_leaves_foreign_files(vault: Path) -> None:
    video = _video(vault)
    scene_frames.write_scene_frames(vault, video, [(_scene(5.0), _FakeImg())])
    d = scene_frames.frames_dir_for(video)
    foreign = d / "notes.md"
    foreign.write_text("mine", encoding="utf-8")
    removed = scene_frames.clear_scene_frames(vault, video)
    assert removed == 2  # jpg + sidecar
    assert foreign.exists()  # only owned scene-* files are touched
