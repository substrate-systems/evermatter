"""Semantic segments — timestamp codec, timed-line parsing, transcript rendering.

Pure logic: no torch, no whisper, no PyAV. The segmenter's embedding calls are
covered separately via the injected embed_fn seam.
"""

from __future__ import annotations

import contextlib
import gc
import os
import tracemalloc
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import embeddings, file_watcher, index_sync, runtime_resources
from evermatter import find as find_mod
from evermatter import semantic_segments as ss
from evermatter.embedding_index import StoreStamp

# --- format_ts ----------------------------------------------------------------


def test_format_ts_minutes_and_hours() -> None:
    assert ss.format_ts(5) == "0:05"
    assert ss.format_ts(80) == "1:20"
    assert ss.format_ts(3080) == "51:20"
    assert ss.format_ts(3785) == "1:03:05"
    assert ss.format_ts(3785.4) == "1:03:05"  # rounds like the find formatter


def test_format_ts_matches_find_formatter() -> None:
    for secs in (0, 5, 59.6, 61, 3599, 3600, 3785.4, 7322):
        assert ss.format_ts(secs) == find_mod._format_timestamp(secs)


# --- parse_timed_lines ---------------------------------------------------------


def test_parse_plain_and_diarized_lines() -> None:
    block = "\n".join(
        [
            "[0:05] welcome to the incident review",
            "[51:20] [Alice]: we will start using interaction data",
            "[1:03:05] [Speaker B]: any questions",
        ]
    )
    lines = ss.parse_timed_lines(block)
    assert [round(line.ts, 2) for line in lines] == [5.0, 3080.0, 3785.0]
    assert [line.speaker for line in lines] == [None, "Alice", "Speaker B"]
    assert lines[1].text == "we will start using interaction data"


def test_parse_folds_unmatched_lines_into_previous() -> None:
    block = "\n".join(
        [
            "[0:05] first line",
            "a continuation without a marker",
            "[0:20] second line",
        ]
    )
    lines = ss.parse_timed_lines(block)
    assert len(lines) == 2
    assert lines[0].text == "first line a continuation without a marker"
    assert lines[1].ts == 20.0


def test_parse_skips_leading_unmatched_and_empty() -> None:
    assert ss.parse_timed_lines("no markers here\nat all") == []
    assert ss.parse_timed_lines("") == []


def test_roundtrip_render_then_parse() -> None:
    segs = [(5.0, 9.0, "hello there", None), (3080.0, 3085.0, "topic two", "Alice")]
    block = ss.render_timed_lines(segs)
    lines = ss.parse_timed_lines(block)
    assert [line.speaker for line in lines] == [None, "Alice"]
    assert [line.text for line in lines] == ["hello there", "topic two"]
    assert [line.ts for line in lines] == [5.0, 3080.0]


# --- render_timed_lines ---------------------------------------------------------


def test_render_plain_lines() -> None:
    segs = [(5.2, 9.0, " welcome ", None), (12.0, 15.0, "to the review", None)]
    assert ss.render_timed_lines(segs) == "[0:05] welcome\n[0:12] to the review"


def test_render_diarized_repeats_label_per_segment() -> None:
    segs = [
        (5.0, 9.0, "point one", "Alice"),
        (9.0, 14.0, "point two", "Alice"),
        (14.0, 20.0, "reply", "Speaker B"),
    ]
    out = ss.render_timed_lines(segs)
    assert out.splitlines() == [
        "[0:05] [Alice]: point one",
        "[0:09] [Alice]: point two",
        "[0:14] [Speaker B]: reply",
    ]


def test_render_skips_empty_segments() -> None:
    segs = [(1.0, 2.0, "   ", None), (3.0, 4.0, "kept", None)]
    assert ss.render_timed_lines(segs) == "[0:03] kept"


# --- segmenter (embedding calls faked via the injected embed_fn) ----------------

import numpy as np  # noqa: E402


def _topic_embed(texts: list[str]) -> np.ndarray:
    """Deterministic fake: 'alpha' windows → e0, 'beta' → e1, mixed → normalized blend."""
    out = np.zeros((len(texts), 2), dtype=np.float32)
    for i, t in enumerate(texts):
        a = t.count("alpha")
        b = t.count("beta")
        v = np.array([a + 1e-6, b + 1e-6], dtype=np.float32)
        out[i] = v / np.linalg.norm(v)
    return out


def _timed_block(topic_words: list[str], step: float = 10.0, speakers: list | None = None) -> str:
    lines = []
    for i, w in enumerate(topic_words):
        spk = speakers[i] if speakers else None
        prefix = f"[{ss.format_ts(i * step)}]"
        body = f"[{spk}]: {w} filler words here" if spk else f"{w} filler words here"
        lines.append(f"{prefix} {body}")
    return "\n".join(lines)


def test_two_topics_split_at_the_seam() -> None:
    block = _timed_block(["alpha"] * 8 + ["beta"] * 8)
    segs = ss.segment_transcript(block, embed_fn=_topic_embed)
    assert segs is not None and len(segs) == 2
    assert "alpha" in segs[0] and "beta" not in segs[0]
    assert segs[1].startswith("[1:20]")  # line 8 at 80s opens segment two


def test_uniform_topic_is_one_segment() -> None:
    block = _timed_block(["alpha"] * 12)
    segs = ss.segment_transcript(block, embed_fn=_topic_embed)
    assert segs is not None and len(segs) == 1


def test_too_few_lines_returns_none() -> None:
    block = _timed_block(["alpha"] * 5)
    assert ss.segment_transcript(block, embed_fn=_topic_embed) is None


def test_events_only_when_embed_fails() -> None:
    def boom(texts):
        raise RuntimeError("no model")

    # Speaker change + scene event at the same gap: 0.35 + 0.5 >= 0.55 → boundary.
    speakers = ["A"] * 6 + ["B"] * 6
    block = _timed_block(["alpha"] * 12, speakers=speakers)
    events = ss.Events(scene_ts=[60.0], ocr_ts=[])
    segs = ss.segment_transcript(block, events=events, embed_fn=boom)
    assert segs is not None and len(segs) == 2
    assert segs[1].startswith("[1:00]")


def test_speaker_change_alone_is_not_enough() -> None:
    def boom(texts):
        raise RuntimeError("no model")

    speakers = ["A"] * 6 + ["B"] * 6
    block = _timed_block(["alpha"] * 12, speakers=speakers)
    segs = ss.segment_transcript(block, events=ss.Events([], []), embed_fn=boom)
    assert segs is not None and len(segs) == 1  # 0.35 < 0.55


def test_min_seg_secs_keeps_stronger_boundary() -> None:
    def boom(texts):
        raise RuntimeError("no model")

    # Two candidate gaps 10s apart (< MIN_SEG_SECS): scene+ocr+speaker at 60s
    # (score 1.25) vs scene-only at 70s (0.5 — below threshold anyway); use
    # speaker changes at both to make both viable: A..A|B..B|C..C
    speakers = ["A"] * 6 + ["B"] * 1 + ["C"] * 5
    block = _timed_block(["alpha"] * 12, speakers=speakers)
    events = ss.Events(scene_ts=[60.0, 70.0], ocr_ts=[60.0])
    segs = ss.segment_transcript(block, events=events, embed_fn=boom)
    # gap@60s scores 0.5+0.4+0.35=1.25; gap@70s scores 0.5+0.35=0.85 but is
    # within MIN_SEG_SECS of the stronger accepted boundary → dropped.
    assert segs is not None and len(segs) == 2
    assert segs[1].startswith("[1:00]")


def test_max_words_force_splits() -> None:
    long_words = " ".join(["word"] * 60)
    block = "\n".join(
        f"[{ss.format_ts(i * 40)}] alpha {long_words}" for i in range(10)
    )  # ~610 words per line-pairing, far over the chunk cap
    segs = ss.segment_transcript(block, embed_fn=_topic_embed)
    assert segs is not None and len(segs) >= 2
    from evermatter.embeddings import MAX_WORDS_PER_CHUNK

    assert all(len(s.split()) <= MAX_WORDS_PER_CHUNK for s in segs)


def test_short_lines_on_one_topic_stay_one_segment() -> None:
    """The word budget counts the words spoken. With the timestamps counted too, sixty short lines
    pass it, and pages already indexed would be cut anew and lose the lines that belong together."""
    block = "\n".join(f"[{ss.format_ts(number * 10)}] alpha talk goes on here" for number in range(60))

    assert ss.segment_transcript(block, embed_fn=_topic_embed) == [block]


def _scattered_embed(texts: list[str]) -> np.ndarray:
    """An unrelated vector for each text, so a window taken for another one changes the scores."""
    return np.stack([
        np.random.default_rng(zlib.crc32(text.encode())).standard_normal(48, dtype=np.float32) for text in texts
    ])


def _lines(count: int, distinct: int | None = None) -> list[ss.TimedLine]:
    return [ss.TimedLine(number * 5.0, None, f"mark {number % (distinct or count)}") for number in range(count)]


def _depths_by_definition(lines: list[ss.TimedLine]) -> list[float]:
    """The scores from one vector pair for each gap, with nothing shared or kept between gaps."""
    spoken = [line.text for line in lines]
    sims = []
    for gap in range(len(lines) - 1):
        sides = [" ".join(spoken[max(0, gap - 3) : gap + 1]), " ".join(spoken[gap + 1 : gap + 5])]
        left, right = _scattered_embed(sides)
        sims.append(float(left @ right / (np.linalg.norm(left) * np.linalg.norm(right))))
    return [
        ((max(sims[: gap + 1]) - sim) + (max(sims[gap:]) - sim)) / 2.0 / ss.DEPTH_NORM for gap, sim in enumerate(sims)
    ]


@pytest.mark.parametrize("distinct", [None, 1, 3, 9])
@pytest.mark.parametrize("count", [8, 9, 13, 64, 65, 66, 69, 70, 128, 129, 133, 200])
def test_topic_scores_do_not_depend_on_how_many_gaps_are_scored_at_once(count: int, distinct: int | None) -> None:
    """A batch that loses a window at its border puts a false change of topic there."""
    lines = _lines(count, distinct)
    whole = ss._topic_scores(lines, _scattered_embed)

    assert whole == pytest.approx(_depths_by_definition(lines), abs=1e-5)
    for batch in (1, 3, 4, 5, 64, 65):
        assert ss._topic_scores(lines, _scattered_embed, batch) == whole


def test_a_transcript_whose_vectors_fit_is_scored_by_one_encode_of_its_sorted_windows() -> None:
    """An encoder that pads its batches can move a vector with its neighbours, so the call that
    published today's rows must stay as it is."""
    lines = _lines(70, distinct=30)
    calls: list[list[str]] = []

    ss._topic_scores(lines, lambda texts: calls.append(list(texts)) or _scattered_embed(texts))

    spoken = [line.text for line in lines]
    lefts = {" ".join(spoken[max(0, gap - 3) : gap + 1]) for gap in range(69)}
    rights = {" ".join(spoken[gap + 1 : gap + 5]) for gap in range(69)}
    assert calls == [sorted(lefts | rights)]


@pytest.mark.parametrize(("words", "at_the_end"), [(8, 8), (400, 400), (8, 4_000)])
def test_a_batch_of_topic_scores_holds_no_more_than_it_is_charged(words: int, at_the_end: int) -> None:
    """A charge below what the batch holds lets several pages pass the memory limit together. The
    widest lines can be the last ones, so a charge for the first batch says nothing about them."""
    model = SimpleNamespace(device="cpu", encode=lambda texts, **_options: np.ones((len(texts), 1024), dtype=np.float32))

    def encode(texts: list[str]) -> np.ndarray:
        prefixed = ["passage: " + text for text in texts]
        return embeddings._encode_in_turns(
            model, prefixed, admission=contextlib.nullcontext, execution=contextlib.nullcontext
        )

    spoken = [" ".join(["\u2003wide"] * (words if number < 500 else at_the_end)) for number in range(600)]
    body = "\n".join(
        f"[{ss.format_ts(number)}] {number} {text}\nand a folded line" for number, text in enumerate(spoken)
    )
    lines = ss.parse_timed_lines(body)
    windows, characters = ss.topic_batch_size(body)
    encode(["warm"])
    gc.collect()
    tracemalloc.start()
    try:
        ss._topic_scores(lines, encode, ss.TOPIC_BATCH_GAPS)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    # The scores themselves are part of the charge for each line of the page.
    assert peak <= runtime_resources._window_vectors_bytes(windows, 1024) + 8 * characters + len(lines) * 1024


def test_segmenter_is_deterministic() -> None:
    block = _timed_block(["alpha"] * 8 + ["beta"] * 8)
    a = ss.segment_transcript(block, embed_fn=_topic_embed)
    b = ss.segment_transcript(block, embed_fn=_topic_embed)
    assert a == b


# --- gather_events on a real (tmp) vault ---------------------------------------


class _FakeImg:
    size = (640, 360)

    def resize(self, size):
        return self

    def convert(self, mode):
        return self

    def save(self, path, format=None, quality=None):
        from pathlib import Path as _P

        _P(path).write_bytes(b"\xff\xd8x")


def test_gather_events_from_frames(vault) -> None:

    from evermatter import preserve, scene_frames
    from evermatter.embeddings import Scene

    rel = "Knowledge Base/Evidence/Test/clips/demo.mp4"
    video = vault / rel
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"\x00video")
    pairs = scene_frames.write_scene_frames(
        vault,
        video,
        [
            (Scene(0.0, 100.0, 50.0, 0.0), _FakeImg()),
            (Scene(100.0, 200.0, 150.0, 0.6), _FakeImg()),
            (Scene(200.0, 300.0, 250.0, 0.5), _FakeImg()),
        ],
    )
    # OCR: frame 1 and 2 share text (no event); frame 3 differs (event).
    preserve.update_sidecar_extraction(vault, pairs[0][1], text="quarterly revenue chart", engine="tesseract")
    preserve.update_sidecar_extraction(vault, pairs[1][1], text="quarterly revenue chart details", engine="tesseract")
    preserve.update_sidecar_extraction(vault, pairs[2][1], text="incident timeline postmortem", engine="tesseract")
    ev = ss.gather_events(vault, rel)
    assert ev.scene_ts == [100.0, 200.0]  # midpoints between rep timestamps
    assert ev.ocr_ts == [200.0]  # only the low-Jaccard transition


def test_gather_events_missing_frames_dir_is_empty(vault) -> None:
    ev = ss.gather_events(vault, "Knowledge Base/Evidence/nope.mp4")
    assert ev.scene_ts == [] and ev.ocr_ts == []


# --- _chunks_for_page routing seam ----------------------------------------------


def _page(title: str, body: str, media_type=None, media_file=None) -> SimpleNamespace:
    # Chunks read the page's search body (origin carriers withheld); these bodies have none.
    return SimpleNamespace(
        title=title, body=body, search_body=body, media_type=media_type, media_file=media_file
    )


def test_seam_non_media_page_identical_to_chunk_text(vault, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    page = _page("A note", "First paragraph.\n\nSecond paragraph.")
    assert embeddings._chunks_for_page(vault, page) == embeddings.chunk_text(
        page.title, page.body
    )


@pytest.mark.parametrize("cloud", [False, True], ids=["at home", "on Cloud"])
def test_a_recording_is_cut_by_topic_at_home_and_by_line_on_cloud(monkeypatch, cloud: bool) -> None:
    monkeypatch.delenv("EVERMATTER_SEMANTIC_SEGMENTS", raising=False)
    monkeypatch.setattr("evermatter.cloud_cell.cloud_mode_enabled", lambda *_args: cloud)
    assert ss.semantic_segments_enabled() is not cloud
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1" if cloud else "off")
    assert ss.semantic_segments_enabled() is cloud


def test_seam_gate_off_identical_for_timed_media(vault, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
    body = "## Extracted text\n\n" + _timed_block(["alpha"] * 10)
    page = _page("A video", body, media_type="video")
    assert embeddings._chunks_for_page(vault, page) == embeddings.chunk_text(
        page.title, page.body
    )


def test_seam_flat_transcript_falls_back(vault, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    body = "## Extracted text\n\njust flat prose with no markers at all"
    page = _page("A video", body, media_type="video")
    assert embeddings._chunks_for_page(vault, page) == embeddings.chunk_text(
        page.title, page.body
    )


def test_seam_timed_video_gets_segment_chunks(vault, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    monkeypatch.setattr(
        embeddings, "embed_texts", lambda texts, is_query=False: _topic_embed(texts)
    )
    transcript = _timed_block(["alpha"] * 8 + ["beta"] * 8)
    body = f"# Evidence: demo.mp4\n\nPreserved under Evidence.\n\n## Extracted text\n\n{transcript}\n"
    page = _page("Evidence: demo.mp4", body, media_type="video")
    chunks = embeddings._chunks_for_page(vault, page)
    # Head section chunks first, then one chunk per semantic segment.
    assert any("Preserved under Evidence" in c for c in chunks[:2])
    seg_chunks = [c for c in chunks if "[0:00]" in c or "[1:20]" in c]
    assert len(seg_chunks) == 2
    assert all(c.startswith("Evidence: demo.mp4\n\n") for c in chunks)
    assert "[1:20]" in seg_chunks[1] and "beta" in seg_chunks[1]


def _stored_recording(
    vault, monkeypatch: pytest.MonkeyPatch, folder: str = "Evidence", page_type: str = "evidence",
) -> tuple[Path, list[str]]:
    """A page with a timed transcript, and the list that each topic cut adds its transcript to."""
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts, is_query=False: _topic_embed(texts))
    monkeypatch.setattr(embeddings, "get_model", lambda: object())
    monkeypatch.setattr(embeddings, "_IMPORT_FAILED", False)
    cuts: list[str] = []
    cut = ss.segment_transcript
    monkeypatch.setattr(ss, "segment_transcript", lambda text, **rest: cuts.append(text) or cut(text, **rest))
    page = vault / "Knowledge Base" / folder / "demo.mp4.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    transcript = _timed_block(["alpha"] * 8 + ["beta"] * 8)
    page.write_text(
        f"---\ntype: {page_type}\nmedia_type: video\nevidence_file: Evidence/demo.mp4\n---\n\n# Evidence: demo.mp4\n\n"
        f"## Extracted text\n\n{transcript}\n", encoding="utf-8")
    return page, cuts


def test_an_index_run_cuts_a_recording_once_and_then_only_when_its_page_changes(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: each run of `evermatter index`, a dry run too, sent every stored recording through the model again."""
    page, cuts = _stored_recording(vault, monkeypatch)

    def run(**options) -> dict:
        cuts.clear()
        find_mod.clear_cache()
        return embeddings.index_incremental(vault, log_fn=lambda _message: None, **options)

    assert run(dry_run=True)["files_to_embed"] >= 1 and cuts == []
    assert run()["files_to_embed"] >= 1 and len(cuts) == 1
    assert run()["files_to_embed"] == 0 and cuts == []
    os.utime(page, (page.stat().st_atime, page.stat().st_mtime + 60))
    assert run()["files_to_embed"] == 1 and len(cuts) == 1


def test_an_edit_or_a_move_of_a_recording_does_not_wait_for_its_topic_cut(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: the call that moved or edited a long recording ran its whole topic cut before it answered."""
    page, cuts = _stored_recording(vault, monkeypatch)
    rel = page.relative_to(vault).as_posix()
    index = embeddings.get_embedding_index(vault)
    monkeypatch.setattr(file_watcher, "reconciling", lambda _vault: True)

    report = index_sync.upsert_after_write(vault, [page])

    assert cuts == [] and not index.stored_chunks_for(rel)[0]
    assert [part.outcome for part in report.components if part.component == "embeddings"] == ["deferred"]
    index_sync.drain_deferred_work(vault)
    assert len(cuts) == 1 and index.stored_chunks_for(rel)[0]


def test_a_process_without_the_pass_cuts_the_recording_itself(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: an edit by the command line queued the cut, and with no server nothing ever took it."""
    page, cuts = _stored_recording(vault, monkeypatch)

    index_sync.upsert_after_write(vault, [page])

    assert len(cuts) == 1


def test_the_first_pass_of_the_store_keeps_the_parts_of_an_unchanged_recording(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: after the move into the store, notes had no search by meaning until every old recording was cut again."""
    page, cuts = _stored_recording(vault, monkeypatch)
    rel = page.relative_to(vault).as_posix()
    embeddings.index_incremental(vault, log_fn=lambda _message: None)
    index = embeddings.get_embedding_index(vault)
    before = index.stored_chunks_for(rel)[0]
    cuts.clear()

    def prepared(mtime: float):
        content = page.read_bytes()
        with runtime_resources.parser_preparation(len(content)) as preparation:
            preparation.reserve_source(len(content))
            preparation.hold(content, vectors=True)
            return embeddings.parent_rows_from_source(
                vault, index, rel, content, mtime=mtime, preparation=preparation)

    assert prepared(page.stat().st_mtime).replacement[1] == before and cuts == []
    prepared(page.stat().st_mtime + 60)
    assert len(cuts) == 1
    index.record_store_stamps({rel: StoreStamp("a" * 64, 1, owed=True)})
    prepared(page.stat().st_mtime)
    assert len(cuts) == 2


def test_seam_declines_a_timed_video_rather_than_encode_when_asked(vault, monkeypatch) -> None:
    """`allow_encode=False` is the read path's contract with the seam.

    The segmenter ENCODES (TextTiling windows over every timed line), so a caller
    that must not pay an encode gets None for a timed transcript, and the plain
    chunking for everything else -- never a silent fallback to a different
    chunking that would no longer match the rows the embedding pass published.
    """
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")

    def refuse(*args, **kwargs):
        raise AssertionError("the seam encoded")

    monkeypatch.setattr(embeddings, "embed_texts", refuse)
    transcript = _timed_block(["alpha"] * 8 + ["beta"] * 8)
    timed = _page("A video", f"## Extracted text\n\n{transcript}\n", media_type="video")
    assert embeddings._chunks_for_page(vault, timed, allow_encode=False) is None

    note = _page("A note", "First paragraph.\n\nSecond paragraph.")
    assert embeddings._chunks_for_page(vault, note, allow_encode=False) == embeddings.chunk_text(
        note.title, note.body
    )
    flat = _page("A video", "## Extracted text\n\njust flat prose", media_type="video")
    assert embeddings._chunks_for_page(vault, flat, allow_encode=False) == embeddings.chunk_text(
        flat.title, flat.body
    )
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
    assert embeddings._chunks_for_page(vault, timed, allow_encode=False) == embeddings.chunk_text(
        timed.title, timed.body
    )
