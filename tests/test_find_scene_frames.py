"""find grouping for scene frames: one video = one hit, frame text as the why."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_vault_store_embeddings import install_encoder

from evermatter import (
    embeddings,
    extract,
    find_candidates,
    lexstore,
    preserve,
    scene_frames,
    semantic_contract,
)
from evermatter import find as find_mod
from evermatter.embeddings import Scene
from evermatter.find import find
from evermatter.find_types import ParsedPage


class _FakeImg:
    size = (640, 360)

    def resize(self, size):
        return self

    def convert(self, mode):
        return self

    def save(self, path, format=None, quality=None):
        Path(path).write_bytes(b"\xff\xd8x")


VIDEO_REL = "Knowledge Base/Evidence/Test/clips/demo.mp4"


def _setup_video_with_frames(vault: Path) -> Path:
    """A video sidecar (transcript) + two OCR'd scene frames via the real writer."""
    video = vault / VIDEO_REL
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"\x00video")
    (vault / (VIDEO_REL + ".md")).write_text(
        "---\n"
        "type: source\n"
        "source_type: other\n"
        "captured: 2026-07-01\n"
        "media_type: video\n"
        f"evidence_file: {VIDEO_REL}\n"
        "extracted_by: whisper\n"
        "tags: [evidence]\n"
        "---\n\n# Evidence: demo.mp4\n\n## Extracted text\n\n"
        "welcome to the quarterly planning walkthrough\n",
        encoding="utf-8",
    )
    pairs = scene_frames.write_scene_frames(
        vault,
        video,
        [
            (Scene(start_ts=0.0, end_ts=10.0, rep_ts=5.0, boundary_score=0.0), _FakeImg()),
            (Scene(start_ts=10.0, end_ts=90.0, rep_ts=75.0, boundary_score=0.6), _FakeImg()),
        ],
    )
    assert len(pairs) == 2
    # Fill frame OCR through the real seam (worker path).
    preserve.update_sidecar_extraction(
        vault, pairs[0][1], text="dashboard shows unobtainium flux levels", engine="tesseract"
    )
    preserve.update_sidecar_extraction(
        vault, pairs[1][1], text="stack trace NullPointerException in FluxService",
        engine="tesseract",
    )
    return video


def test_frame_ocr_match_groups_into_one_video_hit(vault: Path) -> None:
    _setup_video_with_frames(vault)
    hits = find(vault, query="unobtainium flux", mode="hybrid")
    assert len(hits) == 1
    h = hits[0].as_dict()
    assert h["path"] == VIDEO_REL + ".md"
    assert h["media_type"] == "video"
    assert h["scene_frame"].startswith(VIDEO_REL + ".frames/scene-000")
    assert h["scene_match_at"] == "0:05"
    assert "unobtainium" in h["excerpt"]  # the frame's OCR text is the why


def test_multiple_matching_frames_still_one_hit(vault: Path) -> None:
    _setup_video_with_frames(vault)
    # "flux" appears in BOTH frames' OCR text.
    hits = find(vault, query="flux", mode="hybrid")
    paths = [h.path for h in hits]
    assert paths.count(VIDEO_REL + ".md") == 1
    assert not any(".frames/" in p for p in paths)


def test_parent_and_frame_match_fuse_as_one(vault: Path) -> None:
    _setup_video_with_frames(vault)
    # "walkthrough" in the video transcript; "unobtainium" in a frame. A query
    # hitting both must still yield one candidate for the video.
    hits = find(vault, query="quarterly planning walkthrough", mode="hybrid")
    paths = [h.path for h in hits]
    assert paths.count(VIDEO_REL + ".md") == 1


def test_file_types_video_matches_via_frame_text(vault: Path) -> None:
    _setup_video_with_frames(vault)
    hits = find(vault, query="unobtainium flux", mode="hybrid", file_types=["video"])
    assert [h.path for h in hits] == [VIDEO_REL + ".md"]


def test_orphan_frame_surfaces_standalone(vault: Path) -> None:
    _setup_video_with_frames(vault)
    (vault / (VIDEO_REL + ".md")).unlink()  # parent sidecar gone → orphan frames
    hits = find(vault, query="unobtainium flux", mode="hybrid")
    assert len(hits) == 1
    assert ".frames/scene-000" in hits[0].path  # the frame's own sidecar


def test_keyword_mode_groups_frames_too(vault: Path) -> None:
    _setup_video_with_frames(vault)
    hits = find(vault, query="unobtainium", mode="keyword")
    assert len(hits) == 1
    h = hits[0].as_dict()
    assert h["path"] == VIDEO_REL + ".md"
    assert h["scene_frame"].startswith(VIDEO_REL + ".frames/scene-000")


def test_plain_images_unaffected(vault: Path) -> None:
    _setup_video_with_frames(vault)
    photo = vault / "Knowledge Base/Evidence/Test/clips/whiteboard.jpg"
    photo.write_bytes(b"\xff\xd8x")
    sidecar = photo.with_name("whiteboard.jpg.md")
    sidecar.write_text(
        "---\ntype: source\nsource_type: other\ncaptured: 2026-07-01\n"
        "media_type: image\n"
        "evidence_file: Knowledge Base/Evidence/Test/clips/whiteboard.jpg\n"
        "extracted_by: tesseract\ntags: [evidence]\n---\n\n"
        "# Evidence: whiteboard.jpg\n\n## Extracted text\n\n"
        "architecture sketch for the ingestion pipeline\n",
        encoding="utf-8",
    )
    # This test writes out of band while the suite watcher is disabled. Publish
    # the same corpus event a real watcher/self-write path would emit so the
    # warmed recall checkpoint admits the new sidecar.
    semantic_contract.publish_corpus_files_changed(vault, changed=(sidecar,))
    hits = find(vault, query="architecture sketch ingestion", mode="hybrid")
    assert len(hits) == 1
    h = hits[0].as_dict()
    assert h["path"].endswith("whiteboard.jpg.md")
    assert "scene_frame" not in h


def test_collapse_keeps_parent_best_rank(vault: Path) -> None:
    """When both the parent and a frame rank in a lane, the parent keeps its
    better (earlier) position and the frame's aux values don't clobber it."""
    _setup_video_with_frames(vault)
    attribution: dict = {}
    scores = {VIDEO_REL + ".md": 0.9}
    frame_sidecar = None
    frames_dir = vault / (VIDEO_REL + ".frames")
    for f in frames_dir.glob("scene-000-*.jpg.md"):
        frame_sidecar = f.relative_to(vault).as_posix()
    assert frame_sidecar is not None
    scores[frame_sidecar] = 0.4
    ranking = [VIDEO_REL + ".md", frame_sidecar]
    collapsed = find_mod._collapse_frame_children(ranking, vault, attribution, scores)
    assert collapsed == [VIDEO_REL + ".md"]
    assert scores[VIDEO_REL + ".md"] == 0.9  # parent's own score kept (keep-best)
    assert (VIDEO_REL + ".md") in attribution  # frame still attributed for enrichment


def _frame_page(vault: Path, rel: str, parent_media: str | None) -> ParsedPage:
    return ParsedPage(
        path=vault / rel,
        rel_path=rel,
        frontmatter={
            "type": "source",
            **({"parent_media": parent_media} if parent_media else {}),
            "evidence_file": rel.removesuffix(".md"),
            "frame_ts": 5.0,
        },
        body="frame",
        title="frame",
        mtime=0.0,
    )


def test_collapse_hints_skip_ordinary_hydration_and_keep_child_authoritative(vault: Path) -> None:
    parent = "Knowledge Base/video.mp4.md"
    child = "Knowledge Base/video.mp4.frames/scene-000-005.000.jpg.md"
    ordinary = "Knowledge Base/ordinary.md"
    for rel in (parent, child, ordinary):
        path = vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\ntype: insight\n---\n# page\n", encoding="utf-8")

    calls: list[str] = []

    def page_of(rel: str) -> ParsedPage | None:
        calls.append(rel)
        return _frame_page(vault, rel, "Knowledge Base/video.mp4") if rel == child else None

    attribution: dict[str, tuple[str, float | None]] = {}
    collapsed = find_candidates.collapse_frame_children(
        [ordinary, child],
        vault,
        page_of,
        attribution,
        parent_hints={ordinary: None, child: parent},
        recall_paths={ordinary, child, parent},
    )

    assert collapsed == [ordinary, parent]
    assert calls == [child]
    assert attribution == {parent: (child.removesuffix(".md"), 5.0)}


def test_collapse_large_hints_match_legacy_and_hydrate_only_child(vault: Path) -> None:
    parent = "Knowledge Base/video.mp4.md"
    child = "Knowledge Base/video.mp4.frames/scene-000-005.000.jpg.md"
    ordinary = [f"Knowledge Base/ordinary-{number:03d}.md" for number in range(449)]
    for rel in [parent, child, *ordinary]:
        path = vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\ntype: insight\n---\n# page\n", encoding="utf-8")
    ranking = [*ordinary, child]
    recall_paths = set(ranking) | {parent}

    def page_of(rel: str) -> ParsedPage | None:
        return _frame_page(vault, rel, "Knowledge Base/video.mp4") if rel == child else None

    legacy_attribution: dict[str, tuple[str, float | None]] = {}
    legacy_aux = {child: 0.4, ordinary[0]: 0.9}
    legacy = find_candidates.collapse_frame_children(
        ranking, vault, page_of, legacy_attribution, legacy_aux, recall_paths=recall_paths
    )

    calls: list[str] = []

    def counting_page_of(rel: str) -> ParsedPage | None:
        calls.append(rel)
        return page_of(rel)

    hinted_attribution: dict[str, tuple[str, float | None]] = {}
    hinted_aux = {child: 0.4, ordinary[0]: 0.9}
    hinted = find_candidates.collapse_frame_children(
        ranking,
        vault,
        counting_page_of,
        hinted_attribution,
        hinted_aux,
        parent_hints={**{rel: None for rel in ordinary}, child: parent},
        recall_paths=recall_paths,
    )

    assert calls == [child]
    assert hinted == legacy
    assert hinted_attribution == legacy_attribution
    assert hinted_aux == legacy_aux


def test_collapse_hinted_child_stays_standalone_when_parent_disappears(vault: Path) -> None:
    parent = "Knowledge Base/video.mp4.md"
    child = "Knowledge Base/video.mp4.frames/scene-000-005.000.jpg.md"
    child_path = vault / child
    child_path.parent.mkdir(parents=True, exist_ok=True)
    child_path.write_text("---\ntype: source\n---\n# frame\n", encoding="utf-8")

    collapsed = find_candidates.collapse_frame_children(
        [child],
        vault,
        lambda rel: _frame_page(vault, rel, None),
        {},
        parent_hints={child: parent},
        recall_paths={child, parent},
    )

    assert collapsed == [child]


def test_incomplete_parent_hints_fall_back_to_legacy_hydration(
    vault: Path, monkeypatch
) -> None:
    _setup_video_with_frames(vault)
    calls = 0

    def incomplete(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return lexstore.CatalogQueryResult(
            None, lexstore.CatalogReadiness("stale", False, lexstore.backend())
        )

    monkeypatch.setattr(lexstore, "emitted_parent_hints_result", incomplete)
    hits = find(vault, query="unobtainium flux", mode="hybrid")

    assert [hit.path for hit in hits] == [VIDEO_REL + ".md"]
    assert calls == 1


def test_the_text_index_skips_a_frame_without_text_and_keeps_frames_with_words(vault: Path, monkeypatch) -> None:
    """Catches chunk vectors spent on frames that hold only the no-text placeholder, and a rule so wide that a
    slide's words, or an old frame's tag line, lose their chunk vectors."""
    encoder = install_encoder(monkeypatch)
    video = vault / VIDEO_REL
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"\x00video")
    scenes = [Scene(start_ts=10.0 * n, end_ts=10.0 * n + 10, rep_ts=10.0 * n + 5, boundary_score=0.5) for n in range(3)]
    pairs = scene_frames.write_scene_frames(vault, video, [(scene, _FakeImg()) for scene in scenes])
    texts = [extract.NO_TEXT_DETECTED, "Harbour tonnage by quarter", "Tags: lighthouse, breakwater"]
    for (_jpg, sidecar), text in zip(pairs, texts, strict=True):
        preserve.update_sidecar_extraction(vault, sidecar, text=text, engine="tesseract")
    find_mod.clear_cache()

    embeddings.index_incremental(vault, log_fn=lambda _message: None)

    encoded = " ".join(encoder.texts)
    assert "Harbour tonnage" in encoded and "lighthouse, breakwater" in encoded
    # The placeholder reaches no encoder: neither a chunk nor a semantic unit of the frame holds it.
    assert extract.NO_TEXT_DETECTED not in encoded
    indexed = {path for path, *_rest in embeddings.get_embedding_index(vault).all_vectors()[0]}
    assert pairs[0][1].relative_to(vault).as_posix() not in indexed
    assert {sidecar.relative_to(vault).as_posix() for _jpg, sidecar in pairs[1:]} <= indexed


# ---- the frame a video hit shows (keep-every-slide-change D10) --------------------------------------------------


def _video_with_frames(vault: Path, transcript: str, frames: list[tuple[float, str]]) -> list[tuple[Path, Path]]:
    """A video sidecar with `transcript`, and one OCR'd scene frame per `(seconds, text)`, through the real writers."""
    video = vault / VIDEO_REL
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"\x00video")
    (vault / (VIDEO_REL + ".md")).write_text(
        "---\ntype: source\nsource_type: other\ncaptured: 2026-07-01\nmedia_type: video\n"
        f"evidence_file: {VIDEO_REL}\nextracted_by: faster-whisper:large-v3+timed\ntags: [evidence]\n---\n\n"
        f"# Evidence: demo.mp4\n\n## Extracted text\n\n{transcript}\n",
        encoding="utf-8",
    )
    scenes = [(Scene(start_ts=at, end_ts=at + 1, rep_ts=at, boundary_score=0.5), _FakeImg()) for at, _text in frames]
    pairs = scene_frames.write_scene_frames(vault, video, scenes)
    for (_jpg, sidecar), (_at, text) in zip(pairs, frames, strict=True):
        preserve.update_sidecar_extraction(vault, sidecar, text=text, engine="tesseract")
    find_mod.clear_cache()
    return pairs


def _picture_match_at(vault: Path, monkeypatch, seconds: float) -> None:
    """The picture lane matches the video at `seconds` and nowhere else; the text vectors match nothing."""
    import numpy as np

    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)

    def unit(i: int) -> np.ndarray:
        vector = np.zeros(embeddings.CLIP_DIM, dtype=np.float32)
        vector[i] = 1.0
        return vector

    embeddings.ClipIndex(vault).upsert_frames(VIDEO_REL, [(0.0, unit(1)), (seconds, unit(3))], 1.0)
    monkeypatch.setattr(embeddings, "embed_clip_text", lambda _query: unit(3))
    monkeypatch.setattr(
        embeddings, "embed_texts", lambda texts, **_kw: np.zeros((len(texts), embeddings.VECTOR_DIM), dtype=np.float32),
    )


def _shown(hit) -> tuple[str, str]:
    shown = hit.as_dict()
    return shown["scene_frame"].rsplit("/", 1)[-1], shown["scene_match_at"]


def test_a_picture_search_shows_the_picture_match_over_a_frame_that_holds_only_some_words(vault, monkeypatch) -> None:
    """Catches a video hit that shows the frame whose words matched part of the query, a picture nobody matched,
    while the picture lane found the moment elsewhere in the video."""
    _video_with_frames(vault, "[0:05] opening remarks", [(5.0, "harbour schedule"), (42.0, ""), (120.0, "closing")])
    _picture_match_at(vault, monkeypatch, 42.0)

    hits = find(vault, query="harbour crane at dusk", mode="hybrid", file_types=["video"])

    assert [hit.path for hit in hits] == [VIDEO_REL + ".md"]
    assert _shown(hits[0]) == ("scene-001-t42000ms.jpg", "0:42")


def test_a_frame_that_shows_every_query_word_keeps_its_place_over_the_picture_match(vault, monkeypatch) -> None:
    """Catches a whole-word test that splits a web address on screen into words it then cannot find, so the
    frame that shows the searched words gives way to the picture match."""
    _video_with_frames(
        vault, "[0:05] opening remarks",
        [(5.0, "agenda"), (42.0, "Prices at example.org/pricing from today"), (120.0, "closing")],
    )
    _picture_match_at(vault, monkeypatch, 120.0)

    hits = find(vault, query="example.org/pricing", mode="hybrid", file_types=["video"])

    assert _shown(hits[0]) == ("scene-001-t42000ms.jpg", "0:42")


def test_a_picture_search_gives_a_retired_tag_paragraph_no_vote_while_its_picture_lane_runs(vault, monkeypatch) -> None:
    """Catches tag words of the retired image tagger that pick the frame a picture search shows (D11): the frame
    holds the words only in its tag paragraph, while the picture lane found the moment elsewhere."""
    pairs = _video_with_frames(vault, "[0:05] opening remarks", [(5.0, "agenda"), (42.0, ""), (120.0, "closing")])
    preserve.update_sidecar_extraction(
        vault, pairs[0][1], text="agenda\n\nTags: whiteboard, marker", engine="tesseract+blip-image-captioning-base+tags",
    )
    find_mod.clear_cache()

    # No picture lane runs, so the tag paragraph keeps its vote.
    hits = find(vault, query="whiteboard marker", mode="hybrid", file_types=["video"])
    assert _shown(hits[0])[1] == "0:05"

    _picture_match_at(vault, monkeypatch, 42.0)
    find_mod.clear_cache()
    hits = find(vault, query="whiteboard marker", mode="hybrid", file_types=["video"])
    assert [hit.path for hit in hits] == [VIDEO_REL + ".md"]
    assert _shown(hits[0])[1] == "0:42"


def test_a_frame_that_holds_only_some_words_still_shows_when_nothing_else_matched(vault) -> None:
    """Catches a whole-word rule that leaves a video found only by a partly matching frame without a picture."""
    _video_with_frames(vault, "opening remarks without times", [(5.0, "agenda"), (42.0, "harbour schedule")])

    hits = find(vault, query="harbour crane", mode="keyword")

    assert _shown(hits[0]) == ("scene-001-t42000ms.jpg", "0:42")


def test_a_word_found_only_inside_another_word_chooses_no_frame(vault) -> None:
    """Catches a frame chosen by the time of a substring, which shows a moment where the word was never said."""
    video = vault / VIDEO_REL
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"\x00video")
    scene_frames.write_scene_frames(vault, video, [(Scene(85.0, 95.0, 90.0, 0.5), _FakeImg())])
    # A page that is no Source gets no passage match, so only the substring gives the hit a time.
    note = vault / "Knowledge Base/Notes/warehouse-tour.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(
        f"---\ntype: note\nmedia_type: video\nevidence_file: {VIDEO_REL}\nupdated: 2026-07-03\n---\n\n"
        "# Site tour\n\n[0:05] opening remarks\n[1:30] the warehouse opens at noon\n",
        encoding="utf-8",
    )
    find_mod.clear_cache()

    hits = find(vault, query="ware", mode="keyword", scope="kb-only")

    shown = next(hit for hit in hits if hit.path.endswith("warehouse-tour.md")).as_dict()
    assert shown["transcript_match_at"] == "1:30"
    assert "scene_frame" not in shown


@pytest.mark.parametrize("managed", [True, False], ids=["catalogue", "frames-folder"])
def test_one_catalogue_read_gives_every_video_hit_its_frame(vault, warm_managed_cell, monkeypatch, managed) -> None:
    """Catches a frames-folder listing per video hit on the request path, and a tie that shows the older frame
    where two frames share a time."""
    _video_with_frames(
        vault, "[0:05] the tidal survey begins\n[1:00] wrap up", [(5.0, "agenda"), (5.0, "agenda"), (60.0, "wrap")],
    )
    other = "Knowledge Base/Evidence/Test/clips/second.mp4"
    (vault / other).write_bytes(b"\x00video")
    (vault / (other + ".md")).write_text(
        "---\ntype: source\nsource_type: other\ncaptured: 2026-07-02\nmedia_type: video\n"
        f"evidence_file: {other}\nextracted_by: faster-whisper:large-v3+timed\ntags: [evidence]\n---\n\n"
        "# Evidence: second.mp4\n\n## Extracted text\n\n[0:30] another tidal survey\n",
        encoding="utf-8",
    )
    scene_frames.write_scene_frames(vault, vault / other, [(Scene(25.0, 35.0, 31.0, 0.5), _FakeImg())])
    warm_managed_cell(vault)
    reads, listings = [], []
    real_read, real_listing = lexstore.video_frames_result, scene_frames.nearest_frame

    def read(*args, **kwargs):
        reads.append(1)
        if managed:
            return real_read(*args, **kwargs)
        return lexstore.CatalogQueryResult(None, lexstore.CatalogReadiness("rebuilding", False, lexstore.backend()))

    monkeypatch.setattr(lexstore, "video_frames_result", read)
    monkeypatch.setattr(scene_frames, "nearest_frame", lambda *a, **k: listings.append(1) or real_listing(*a, **k))
    find_mod.clear_cache()

    hits = {hit.path: hit for hit in find(vault, query="tidal survey", mode="keyword", scope="kb-only")}

    assert _shown(hits[VIDEO_REL + ".md"]) == ("scene-001-t5000ms.jpg", "0:05")
    assert _shown(hits[other + ".md"]) == ("scene-000-t31000ms.jpg", "0:31")
    assert len(reads) == 1
    assert (len(listings) == 0) if managed else (len(listings) == 2)
