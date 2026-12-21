"""Pure scene-detection core — hash/histogram boundary logic, no PyAV/PIL/torch."""

from __future__ import annotations

import sys
import types
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from evermatter import embeddings, mode
from evermatter.embeddings import detect_scenes
from evermatter.scene_frames import frame_timestamp_ms

FLAT = np.full(32, 1 / 32, dtype=np.float32)  # uniform histogram — no luminance signal


def _hist(peak: int) -> np.ndarray:
    h = np.zeros(32, dtype=np.float32)
    h[peak] = 1.0
    return h


def _bits(n: int) -> int:
    """Hash with the low n bits set — hamming(0, _bits(n)) == n."""
    return (1 << n) - 1


def _hrange(lo: int, hi: int) -> int:
    v = 0
    for i in range(lo, hi):
        v |= 1 << i
    return v


def test_static_jitter_is_one_scene() -> None:
    # Talking-head: near-dup hashes wobbling a few bits never open a scene.
    series = [(float(t), _bits(3) if (t // 8) % 2 else 0, FLAT) for t in range(0, 160, 8)]
    scenes = detect_scenes(series)
    assert len(scenes) == 1
    mid = (series[0][0] + series[-1][0]) / 2
    assert abs(scenes[0].rep_ts - mid) <= 8  # representative near the temporal midpoint


def test_distinct_blocks_become_scenes() -> None:
    a, b, c = 0, _bits(20), _bits(40)
    series = (
        [(float(t), a, FLAT) for t in range(0, 30, 2)]
        + [(float(t), b, FLAT) for t in range(30, 60, 2)]
        + [(float(t), c, FLAT) for t in range(60, 90, 2)]
    )
    scenes = detect_scenes(series)
    assert len(scenes) == 3
    assert scenes[1].start_ts == 30.0
    assert scenes[2].start_ts == 60.0
    assert 30.0 <= scenes[1].rep_ts < 60.0  # rep drawn from inside the scene


def test_flicker_merges_within_min_scene_secs() -> None:
    # A → B → A within min_scene_secs: one boundary, not three scenes.
    a, b = 0, _bits(20)
    series = (
        [(float(t), a, FLAT) for t in range(0, 10)]
        + [(10.5, b, FLAT)]
        + [(11.0 + float(t), a, FLAT) for t in range(0, 10)]
    )
    scenes = detect_scenes(series, min_scene_secs=4.0)
    assert len(scenes) == 2


def test_cap_merges_weakest_boundary() -> None:
    # Boundary strengths: B=30 bits, C=12 bits (weakest), D=52 bits.
    a, b, c, d = 0, _hrange(0, 30), _hrange(0, 42), _hrange(30, 64)
    series = (
        [(float(t), a, FLAT) for t in range(0, 20, 2)]
        + [(float(t), b, FLAT) for t in range(20, 40, 2)]
        + [(float(t), c, FLAT) for t in range(40, 60, 2)]
        + [(float(t), d, FLAT) for t in range(60, 80, 2)]
    )
    assert len(detect_scenes(series)) == 4  # sanity: uncapped
    scenes = detect_scenes(series, max_scenes=3)
    assert [s.start_ts for s in scenes] == [0.0, 20.0, 60.0]  # weak C boundary merged away


def test_histogram_change_detected_when_hash_blind() -> None:
    # Two flat frames hash identically — the histogram lane must catch the shift.
    series = (
        [(float(t), 0, _hist(2)) for t in range(0, 30, 2)]
        + [(float(t), 0, _hist(20)) for t in range(30, 60, 2)]
    )
    scenes = detect_scenes(series)
    assert len(scenes) == 2
    assert scenes[1].start_ts == 30.0


def test_empty_and_single_candidate() -> None:
    assert detect_scenes([]) == []
    scenes = detect_scenes([(7.0, 0, FLAT)])
    assert len(scenes) == 1
    assert scenes[0].rep_ts == 7.0


def test_detect_scenes_uses_env_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_THRESHOLD", "25")
    series = [(0.0, 0, FLAT), (10.0, _bits(20), FLAT)]
    assert len(detect_scenes(series)) == 1  # 20 ≤ 25 → no boundary


@pytest.mark.parametrize(
    ("setting", "read", "default", "in_file", "in_env", "bad"),
    [
        ("video_scene_threshold", embeddings._scene_hash_threshold, 10, 20, "15", ("chunky", "0", "65")),
        ("video_scene_hist_threshold", embeddings._scene_hist_threshold, 0.35, 0.2, "0.5", ("nah", "-1", "2.5", "nan")),
        ("video_scene_min_secs", embeddings._scene_min_secs, 4.0, 3, "6", ("nah", "-1", "inf")),
    ],
)
def test_detection_settings_read_environment_then_file_then_default(
    monkeypatch: pytest.MonkeyPatch, setting, read, default, in_file, in_env, bad
) -> None:
    variable = f"EVERMATTER_{setting.upper()}"
    monkeypatch.delenv(variable, raising=False)
    assert read() == default
    monkeypatch.setattr(mode, "read_config", lambda: {setting: in_file})
    assert read() == in_file
    monkeypatch.setattr(mode, "read_config", lambda: {setting: float("inf")})  # JSON `Infinity`
    assert read() == default
    monkeypatch.setenv(variable, in_env)
    assert read() == float(in_env)
    for value in bad:
        monkeypatch.setenv(variable, value)
        assert read() == default, value


def test_detect_scenes_uses_the_configured_histogram_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    half = (_hist(2) + _hist(20)) / 2  # L1 distance 1.0 from _hist(2)
    series = [(0.0, 0, _hist(2)), (10.0, 0, half)]
    assert len(detect_scenes(series)) == 2
    monkeypatch.setattr(mode, "read_config", lambda: {"video_scene_hist_threshold": 1.5})
    assert len(detect_scenes(series)) == 1


def test_hash_bits_matches_avg_hash_semantics() -> None:
    arr = np.arange(64, dtype=np.float32).reshape(8, 8)
    v = embeddings._hash_bits(arr)
    assert v.bit_length() <= 64
    assert bin(v).count("1") == 32  # exactly the brighter-than-mean half


def test_gray_hist_normalized() -> None:
    arr = np.full((64, 64), 128, dtype=np.uint8)
    h = embeddings._gray_hist(arr)
    assert h.shape == (32,)
    assert float(h.sum()) == pytest.approx(1.0)
    assert h[16] == 1.0  # 128 lands in bin 16 of 32 over [0, 256)


def test_pool_gray_shrinks_to_hash_grid() -> None:
    arr = np.arange(64 * 64, dtype=np.float32).reshape(64, 64)
    pooled = embeddings._pool_gray(arr)
    assert pooled.shape == (8, 8)
    assert pooled[0, 0] == pytest.approx(arr[:8, :8].mean())


# --- Sampling layer (PyAV faked / skipped) -----------------------------------


class _FakeImg:
    """Minimal PIL stand-in: convert/resize chain + array protocol."""

    def __init__(self, arr: np.ndarray) -> None:
        self._arr = arr

    def convert(self, mode: str) -> _FakeImg:
        return self

    def resize(self, size: tuple[int, int]) -> _FakeImg:
        return _FakeImg(np.resize(self._arr, (size[1], size[0])))

    def __array__(self, dtype=None, copy=None) -> np.ndarray:
        return self._arr.astype(dtype) if dtype is not None else self._arr


class _FakeClip:
    def encode(self, images, **kwargs) -> np.ndarray:
        return np.ones((len(images), embeddings.CLIP_DIM), dtype=np.float32)


_GRAY = np.zeros((64, 64), dtype=np.uint8)
_GRAD = (np.arange(64 * 64, dtype=np.uint8) % 251).reshape(64, 64)


def _fake_pil(monkeypatch: pytest.MonkeyPatch) -> None:
    """Satisfy `from PIL import Image` without Pillow installed."""
    monkeypatch.setitem(sys.modules, "PIL", types.SimpleNamespace(Image=object))


def _scene_frames(path: Path, *, capacity: int | None = None) -> list[tuple[embeddings.Scene, object]]:
    """Each scene that the picture step embeds, with its frame, as a job reads them batch by batch."""
    return [pair for batch in embeddings.detect_video_scenes(path, capacity=capacity).batches() for pair in batch]


def _decode_landing_on_each_time(path, ts_list, *, landed_out=None, **_):
    """A fake exact read: each read lands on the time it asked for."""
    if landed_out is not None:
        landed_out.extend(ts_list)
    return [_FakeImg(_GRAY) for _ in ts_list]


def test_gate_off_uses_uniform_sampler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_VIDEO_SCENE_FRAMES", raising=False)
    _fake_pil(monkeypatch)
    frames = [(float(t), _FakeImg(_GRAD)) for t in range(0, 40, 8)]
    called: dict[str, object] = {}
    monkeypatch.setattr(
        embeddings, "_sample_video_keyframes", lambda p, **_: called.setdefault("uniform", frames)
    )
    monkeypatch.setattr(
        embeddings,
        "detect_video_scenes",
        lambda p, **_: (_ for _ in ()).throw(AssertionError("scene path used with gate off")),
    )
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: _FakeClip())
    out = embeddings.embed_video_frames(Path("v.mp4"))
    assert "uniform" in called
    assert len(out) == 1  # identical frames → pHash dedup keeps the first
    assert out[0][0] == 0.0


def test_gate_on_embed_video_frames_returns_scene_vectors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_FRAMES", "1")
    _fake_pil(monkeypatch)
    series = [(float(t), 0 if t < 30 else _bits(20), FLAT) for t in range(0, 60, 2)]
    monkeypatch.setattr(embeddings, "_iter_iframe_metrics", lambda p, **_: series)
    monkeypatch.setattr(
        embeddings, "_decode_frames_at", _decode_landing_on_each_time
    )
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: _FakeClip())
    out = embeddings.embed_video_frames(Path("v.mp4"))
    assert [ts for ts, _ in out] == [14.0, 44.0]  # scene midpoints, not uniform ticks
    assert all(v.shape == (embeddings.CLIP_DIM,) for _, v in out)


def test_scene_sampling_falls_back_when_pass1_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        embeddings,
        "_iter_iframe_metrics",
        lambda p, **_: (_ for _ in ()).throw(RuntimeError("codec exploded")),
    )
    frames = [(float(t), _FakeImg(_GRAD)) for t in range(0, 40, 8)]
    monkeypatch.setattr(embeddings, "_sample_video_keyframes", lambda p, **_: frames)
    pairs = _scene_frames(Path("v.mp4"))
    assert len(pairs) == 1  # identical frames → one scene
    assert pairs[0][0].rep_ts in {ts for ts, _ in frames}


def test_scene_sampling_falls_back_on_too_few_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        embeddings, "_iter_iframe_metrics", lambda p, **_: [(0.0, 0, FLAT)]
    )  # < MIN_VIDEO_KEYFRAMES
    frames = [(float(t), _FakeImg(_GRAD)) for t in range(0, 40, 8)]
    called: dict[str, object] = {}
    monkeypatch.setattr(
        embeddings, "_sample_video_keyframes", lambda p, **_: called.setdefault("uniform", frames)
    )
    pairs = _scene_frames(Path("v.mp4"))
    assert "uniform" in called
    assert len(pairs) == 1


@pytest.mark.parametrize(
    ("name", "codec", "options", "first_frame"),
    [
        # 29.97 fps: a keyframe's time can fall just under its whole timestamp, so a truncated
        # seek shows the slide before.
        ("slides.mp4", "mpeg4", {}, 0),
        # No index, B-frames and a late start: the seek lands on the slide after, and the file's
        # start rounds up to a microsecond past its first frame.
        ("slides.m2ts", "libx264", {"sc_threshold": "0"}, 30_001),
    ],
)
def test_frames_show_the_time_they_name(tmp_path: Path, name, codec, options, first_frame) -> None:
    av = pytest.importorskip("av")
    pytest.importorskip("PIL")
    path, rate = tmp_path / name, Fraction(30000, 1001)
    with av.open(str(path), "w", format="mpegts" if name.endswith("m2ts") else None) as container:
        stream = container.add_stream(codec, rate=rate)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv420p"
        stream.gop_size = 32
        stream.options = options
        for i in range(32 * 24):  # 24 slides, each a distinct gray for one keyframe interval
            shade = np.full((64, 64, 3), 10 * (i // 32), dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(shade, format="rgb24")
            frame.pts, frame.time_base = first_frame + i, 1 / rate
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)

    def shade_of(image) -> int:
        return int(np.asarray(image.convert("L")).mean())

    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        shown = {
            embeddings._seconds(stream, frame.pts): shade_of(frame.to_image())
            for frame in container.decode(stream)
            if frame.key_frame
        }
    assert len(shown) >= 24 and min(shown) == pytest.approx(0.0, abs=0.001)

    stored = [frame_timestamp_ms(ts) / 1000 for ts in shown]  # a frame file names whole milliseconds
    for times in (list(shown), stored):
        shades = [shade_of(image) for image in embeddings._decode_frames_at(path, times, exact=True)]
        assert shades == pytest.approx(list(shown.values()), abs=3)

    assert embeddings._iter_iframe_metrics(path)[0][0] == min(shown)
    sampled = embeddings._sample_video_keyframes(path)
    assert [shown[ts] for ts, _ in sampled] == pytest.approx([shade_of(i) for _, i in sampled], abs=3)


def test_pictures_keep_the_clock_of_sound_that_starts_first(tmp_path: Path) -> None:
    """A clip cut without re-encoding starts its sound at the cut and its picture at the next keyframe."""
    av = pytest.importorskip("av")
    pytest.importorskip("PIL")
    path = tmp_path / "late_picture.mkv"
    with av.open(str(path), "w") as container:
        video = container.add_stream("mpeg4", rate=10)
        video.width = video.height = 64
        video.pix_fmt = "yuv420p"
        video.gop_size = 20
        sound = container.add_stream("pcm_s16le", rate=8000, layout="mono")
        for second in range(12):
            block = av.AudioFrame.from_ndarray(np.zeros((1, 8000), np.int16), format="s16", layout="mono")
            block.sample_rate, block.pts, block.time_base = 8000, second * 8000, Fraction(1, 8000)
            for packet in sound.encode(block):
                container.mux(packet)
        for i in range(80):
            frame = av.VideoFrame.from_ndarray(np.zeros((64, 64, 3), np.uint8), format="rgb24")
            frame.pts, frame.time_base = 40 + i, Fraction(1, 10)  # the picture starts at 4 s
            for packet in video.encode(frame):
                container.mux(packet)
        for stream in (video, sound):
            for packet in stream.encode():
                container.mux(packet)
    assert [ts for ts, _, _ in embeddings._iter_iframe_metrics(path)] == pytest.approx([4, 6, 8, 10], abs=0.01)
    sampled = [ts for ts, _ in embeddings._sample_video_keyframes(path)]
    assert sampled and min(sampled) >= 3.99


def test_a_clip_trimmed_without_re_encoding_shows_the_right_frames(tmp_path: Path) -> None:
    """Its first keyframe lies before the cut and never shows, so a keyframe-only read loses the
    start; and with reordered frames a seek to a later keyframe lands on the one before it."""
    av = pytest.importorskip("av")
    pytest.importorskip("PIL")
    full, trimmed = tmp_path / "full.mp4", tmp_path / "trimmed.mp4"
    with av.open(str(full), "w") as container:
        stream = container.add_stream("libx264", rate=30)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv420p"
        stream.gop_size = 150
        stream.options = {"sc_threshold": "0", "keyint_min": "150", "bf": "3"}
        for i in range(750):  # one slide per 5 seconds
            shade = np.full((64, 64, 3), 40 * (i // 150) + 10, dtype=np.uint8)
            for packet in stream.encode(av.VideoFrame.from_ndarray(shade, format="rgb24")):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    with (
        av.open(str(full)) as source,
        av.open(str(trimmed), "w", options={"avoid_negative_ts": "disabled"}) as target,
    ):
        stream = source.streams.video[0]
        copy = target.add_stream_from_template(stream)
        cut = round(3 / float(stream.time_base))
        for packet in source.demux(stream):
            if packet.dts is not None:
                packet.pts, packet.dts, packet.stream = packet.pts - cut, packet.dts - cut, copy
                target.mux(packet)

    def shades(images) -> list[int]:
        return [int(np.asarray(image.convert("L")).mean()) for image in images]

    times = [0.0] + [ts for ts, _, _ in embeddings._iter_iframe_metrics(trimmed)]
    assert times == pytest.approx([0, 2, 7, 12, 17], abs=0.01)
    assert shades(embeddings._decode_frames_at(trimmed, times, exact=True)) == pytest.approx([10, 50, 90, 130, 170], abs=4)


def test_samples_that_share_a_keyframe_yield_one_frame(tmp_path: Path) -> None:
    """The picture index holds one row per video and time, so a repeated time would collide."""
    av = pytest.importorskip("av")
    pytest.importorskip("PIL")
    path = tmp_path / "one_keyframe.mp4"
    with av.open(str(path), "w") as container:
        stream = container.add_stream("mpeg4", rate=8)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv420p"
        stream.codec_context.gop_size = 400
        for _ in range(160):
            for packet in stream.encode(av.VideoFrame.from_ndarray(np.zeros((64, 64, 3), np.uint8), format="rgb24")):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    hashes: list[int | None] = []
    assert [ts for ts, _ in embeddings._sample_video_keyframes(path, hashes=hashes)] == [0.0]
    assert len(hashes) == 1


def test_real_two_scene_video_end_to_end(tmp_path: Path) -> None:
    """Integration (skipped without the media extra): encode a two-scene synthetic
    video and assert one boundary lands near the content switch."""
    av = pytest.importorskip("av")
    pytest.importorskip("PIL")
    path = tmp_path / "two_scene.mp4"
    stripes = ((np.indices((64, 64)).sum(axis=0) % 16) * 4).astype(np.uint8)
    scene_a = np.stack([stripes] * 3, axis=-1)
    scene_b = np.stack([(255 - stripes * 2).astype(np.uint8)] * 3, axis=-1)
    with av.open(str(path), "w") as container:
        stream = container.add_stream("mpeg4", rate=8)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv420p"
        stream.codec_context.gop_size = 8  # I-frame every second at 8 fps
        for i in range(96):  # 12s: 6s of scene A, 6s of scene B
            frame = av.VideoFrame.from_ndarray(scene_a if i < 48 else scene_b, format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    metrics = embeddings._iter_iframe_metrics(path)
    assert len(metrics) >= embeddings.MIN_VIDEO_KEYFRAMES
    scenes = detect_scenes(metrics)
    assert len(scenes) == 2
    assert 4.0 <= scenes[1].start_ts <= 8.0  # boundary near the 6s switch
    pairs = _scene_frames(path)
    assert len(pairs) == 2
    assert all(img is not None for _, img in pairs)


def test_a_scene_whose_read_lands_elsewhere_gets_no_vector_or_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    """A frame names its scene's time, so a read that landed on a neighbour would store the wrong picture there."""
    series = [(float(t), 0 if t < 30 else _bits(20), FLAT) for t in range(0, 60, 2)]
    monkeypatch.setattr(embeddings, "_iter_iframe_metrics", lambda p, **_: series)

    def decode(path, ts_list, *, landed_out=None, **_):
        # The first scene's read lands 2 s early; the second lands on its own time.
        landed_out.extend([ts_list[0] - 2.0, ts_list[1]])
        return [_FakeImg(_GRAY) for _ in ts_list]

    monkeypatch.setattr(embeddings, "_decode_frames_at", decode)
    pairs = _scene_frames(Path("v.mp4"))
    assert [scene.rep_ts for scene, _ in pairs] == [44.0]


def test_a_read_without_a_time_counts_as_a_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    series = [(float(t), 0 if t < 30 else _bits(20), FLAT) for t in range(0, 60, 2)]
    monkeypatch.setattr(embeddings, "_iter_iframe_metrics", lambda p, **_: series)

    def decode(path, ts_list, *, landed_out=None, **_):
        landed_out.extend([None, ts_list[1]])
        return [_FakeImg(_GRAY) for _ in ts_list]

    monkeypatch.setattr(embeddings, "_decode_frames_at", decode)
    assert [scene.rep_ts for scene, _ in _scene_frames(Path("v.mp4"))] == [44.0]


# --- Scene budget (keep-every-slide-change D4) --------------------------------


_SETTINGS = (
    "MAX_VIDEO_KEYFRAMES", "VIDEO_SCENE_MAX_FRAMES", "VIDEO_SCENE_FRAMES_PER_MINUTE", "VIDEO_SCENE_MAX_GAP_SECS",
    "VIDEO_SCENE_TILE_GRID", "VIDEO_SCENE_TILE_THRESHOLD", "VIDEO_SCENE_TILE_STILL_STEPS",
)


@pytest.fixture
def budget_settings(monkeypatch: pytest.MonkeyPatch):
    """Isolate the scene settings from this machine's config file and environment."""
    monkeypatch.setattr(mode, "read_config", lambda: {})
    for name in _SETTINGS:
        monkeypatch.delenv(f"EVERMATTER_{name}", raising=False)

    def configure(**env: str) -> None:
        for name, value in env.items():
            monkeypatch.setenv(f"EVERMATTER_{name.upper()}", value)

    return configure


@pytest.mark.parametrize(
    ("minutes", "env", "capacity", "budget"),
    [
        (60, {}, None, 120),  # a long presentation keeps two scenes a minute
        (15, {}, None, 40),  # a short video keeps the keyframe cap
        (600, {}, None, 1000),  # a very long video stops at the default ceiling
        (600, {"video_scene_max_frames": "200"}, None, 200),
        (600, {"video_scene_max_frames": "39"}, None, 1000),  # a ceiling below its range reads as the default
        (600, {"video_scene_max_frames": "20001"}, None, 1000),  # and so does one above it
        (10, {"max_video_keyframes": "300"}, None, 300),  # an override above the ceiling keeps its budget
        (30, {"video_scene_frames_per_minute": "15"}, None, 450),
        (30, {"video_scene_frames_per_minute": "600"}, None, 60),  # a density above its range reads as 2
        (600, {}, 40, 40),  # exact-v4 keeps the catalog's capacity
        (None, {}, None, 40),  # an unknown length keeps the keyframe cap
    ],
)
def test_the_scene_budget_follows_the_video_length(budget_settings, minutes, env, capacity, budget) -> None:
    budget_settings(**env)
    duration = minutes * 60.0 if minutes is not None else None
    assert embeddings.scene_budget(duration, capacity=capacity) == budget


@pytest.mark.parametrize(("ceiling", "cap"), [(None, 2000), ("200", 900), ("20000", 40000)])
def test_the_candidate_cap_keeps_two_candidates_per_frame_the_ceiling_allows(budget_settings, ceiling, cap) -> None:
    """Too few candidates would merge boundaries that the ceiling has room for."""
    budget_settings(**({"video_scene_max_frames": ceiling} if ceiling else {}))
    assert embeddings.scene_candidate_cap() == cap


def _metrics_of(series, seconds: float):
    def metrics(path, *, duration_out=None, **_):
        if duration_out is not None:
            duration_out.append(seconds)
        return series

    return metrics


def test_a_long_presentation_keeps_a_scene_per_slide(budget_settings, monkeypatch: pytest.MonkeyPatch) -> None:
    budget_settings(video_scene_max_frames="120")
    # 80 slides of 20 s each in a 60-minute recording; consecutive slides differ in their hash.
    series = [(20.0 * i, 0 if i % 2 else _bits(20), FLAT) for i in range(80)]
    monkeypatch.setattr(embeddings, "_iter_iframe_metrics", _metrics_of(series, 3600.0))
    monkeypatch.setattr(embeddings, "_decode_frames_at", _decode_landing_on_each_time)
    assert len(_scene_frames(Path("talk.mp4"))) == 80
    assert len(_scene_frames(Path("talk.mp4"), capacity=40)) == 40


# --- Gap frames (keep-every-slide-change D13) ----------------------------------


def _still(seconds: float, *, every: float = 2.0, hole: tuple[float, float] | None = None):
    """A still video's keyframe metrics: one candidate every `every` seconds, none inside `hole`."""
    times = [i * every for i in range(int(seconds / every))]
    return [(t, 0, FLAT) for t in times if hole is None or not hole[0] < t < hole[1]]


def _detected(path: str = "still.mp4", *, capacity: int | None = None) -> list[float]:
    return [scene.rep_ts for scene in embeddings.detect_video_scenes(Path(path), capacity=capacity).scenes]


def _longest(times: list[float], end: float) -> float:
    points = [0.0, *times, end]
    return max(b - a for a, b in zip(points, points[1:], strict=False))


def test_a_still_stretch_gains_frames_so_no_stretch_exceeds_the_gap(budget_settings, monkeypatch) -> None:
    budget_settings()
    monkeypatch.setattr(embeddings, "_iter_iframe_metrics", _metrics_of(_still(600), 600.0))
    times = _detected()
    assert len(times) > 1
    assert _longest(times, 600.0) <= 60.0 + 2.0  # the nearest keyframe is at most one candidate step away
    assert _detected() == times  # a re-detection at unchanged settings finds the same times


def test_a_video_over_an_hour_gets_at_most_sixty_gap_frames_spread_evenly(budget_settings, monkeypatch) -> None:
    budget_settings()
    monkeypatch.setattr(embeddings, "_iter_iframe_metrics", _metrics_of(_still(3 * 3600, every=4.0), 3 * 3600.0))
    times = _detected()
    assert len(times) - 1 <= embeddings.VIDEO_SCENE_GAP_FRAMES  # one detected scene, the rest gap frames
    assert _longest(times, 3 * 3600.0) <= 3 * 3600 / embeddings.VIDEO_SCENE_GAP_FRAMES + 4.0


def test_gap_frames_spend_no_budget_but_stay_within_the_ceiling(budget_settings, monkeypatch) -> None:
    # 20 minutes: 50 slides of 12 s, then 10 still minutes. The budget is 40 scenes.
    slides = [(12.0 * i + k, 0 if i % 2 else _bits(20), FLAT) for i in range(50) for k in (0.0, 6.0)]
    series = slides + [(600.0 + 2 * i, 0, FLAT) for i in range(300)]
    monkeypatch.setattr(embeddings, "_iter_iframe_metrics", _metrics_of(series, 1200.0))
    budget_settings()
    times = _detected()
    assert len([t for t in times if t < 600]) == 40  # the budget merged the slides
    assert len(times) > 40 and _longest(times, 1200.0) <= 62.0  # the still minutes gained gap frames
    budget_settings(video_scene_max_frames="42")
    assert len(_detected()) == 42
    budget_settings(video_scene_max_frames="1000")
    assert len(_detected(capacity=40)) == 40  # exact-v4 capacity bounds them too


def test_a_gap_of_zero_adds_no_frame_and_a_stretch_without_keyframes_stays(budget_settings, monkeypatch) -> None:
    budget_settings()
    monkeypatch.setattr(embeddings, "_iter_iframe_metrics", _metrics_of(_still(600, hole=(100.0, 500.0)), 600.0))
    times = _detected()
    assert not [t for t in times if 100.0 < t < 500.0]  # no keyframe there, so no frame either
    assert _longest([t for t in times if t <= 100.0], 100.0) <= 62.0
    budget_settings(video_scene_max_gap_secs="0")
    assert len(_detected()) == 1


def test_each_gap_scene_gets_a_picture(budget_settings, monkeypatch) -> None:
    budget_settings()
    monkeypatch.setattr(embeddings, "_iter_iframe_metrics", _metrics_of(_still(600), 600.0))
    monkeypatch.setattr(embeddings, "_decode_frames_at", _decode_landing_on_each_time)
    pairs = _scene_frames(Path("still.mp4"))
    assert len(pairs) == len(_detected()) > 1 and all(image is not None for _scene, image in pairs)


# --- Tile rule (keep-every-slide-change D12) -----------------------------------


def _layout_video(path: Path, seconds: int, picture) -> Path:
    """A 128-pixel video with a keyframe every 2 s; `picture(second)` gives each second's RGB frame."""
    av = pytest.importorskip("av")
    pytest.importorskip("PIL")
    with av.open(str(path), "w") as container:
        stream = container.add_stream("mpeg4", rate=1)
        stream.width = stream.height = 128
        stream.pix_fmt = "yuv420p"
        stream.codec_context.gop_size = 2
        stream.bit_rate = 20_000_000  # rate control would otherwise blur the whole frame around the inset
        for second in range(seconds):
            for packet in stream.encode(av.VideoFrame.from_ndarray(picture(second), format="rgb24")):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


# A checker of 16-pixel cells far from its mean, so a change in one tile flips no other hash bit.
_BACKDROP = np.where((np.indices((128, 128)) // 16).sum(axis=0) % 2, 30, 220).astype(np.uint8)


def _frame(*, box: int | None = None, inset: tuple[int, int] | None = None, second: int = 0) -> np.ndarray:
    """The backdrop with a slide box in the top-left tile and a moving camera inset in the tile at `inset`."""
    gray = _BACKDROP.copy()
    if box is not None:
        gray[:32, :32] = box
    if inset is not None:
        row, col = inset
        gray[row:row + 32, col:col + 32] = np.random.default_rng(second).integers(0, 256, (32, 32), dtype=np.uint8)
    return np.stack([gray] * 3, axis=-1)


def _starts(path: Path) -> list[float]:
    return [scene.start_ts for scene in embeddings.detect_video_scenes(path).scenes]


def test_a_small_slide_beside_a_moving_inset_cuts_at_each_change(budget_settings, tmp_path: Path) -> None:
    """A slide box changes three times beside a camera inset; the whole frame barely changes."""
    shades = {0: 0, 20: 200, 40: 60, 60: 250}

    def picture(second: int) -> np.ndarray:
        return _frame(box=shades[max(t for t in shades if t <= second)], inset=(96, 96), second=second)

    path = _layout_video(tmp_path / "talk.mp4", 80, picture)
    budget_settings(video_scene_max_gap_secs="0")
    assert _starts(path) == pytest.approx([0, 20, 40, 60], abs=1)
    budget_settings(video_scene_max_gap_secs="0", video_scene_tile_grid="1")
    assert _starts(path) == [0.0]  # the whole-frame rule alone misses every change


def test_a_moving_inset_alone_cuts_nothing(budget_settings, tmp_path: Path) -> None:
    path = _layout_video(tmp_path / "camera.mp4", 80, lambda second: _frame(inset=(96, 96), second=second))
    budget_settings(video_scene_max_gap_secs="0")
    assert _starts(path) == [0.0]


def test_a_still_tile_cuts_after_the_inset_moved(budget_settings, tmp_path: Path) -> None:
    def picture(second: int) -> np.ndarray:
        inset = (96, 96) if second < 30 else (96, 0)
        return _frame(box=0 if second < 50 else 200, inset=inset, second=second)

    path = _layout_video(tmp_path / "moved.mp4", 80, picture)
    budget_settings(video_scene_max_gap_secs="0")
    starts = _starts(path)
    assert any(abs(start - 50) <= 1 for start in starts)


def test_a_full_frame_slide_deck_keeps_its_boundaries(budget_settings, tmp_path: Path) -> None:
    def picture(second: int) -> np.ndarray:
        return _frame() if second // 10 % 2 == 0 else np.stack([255 - _BACKDROP] * 3, axis=-1)

    path = _layout_video(tmp_path / "deck.mp4", 80, picture)
    budget_settings(video_scene_max_gap_secs="0", video_scene_tile_grid="1")
    whole = _starts(path)
    budget_settings(video_scene_max_gap_secs="0")
    assert _starts(path) == whole == pytest.approx([0, 10, 20, 30, 40, 50, 60, 70], abs=1)


@pytest.mark.parametrize(
    ("stored", "capacity"),
    [(4, 40), (3, None), (None, None), ("unreadable", 40)],
)
def test_the_picture_sample_capacity_binds_only_exact_v4(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored, capacity) -> None:
    from evermatter import scene_frames
    from evermatter.governance import store

    def version(vault_root):
        if stored == "unreadable":
            raise store.GovernanceStoreUnreadable
        return stored

    monkeypatch.setattr(store, "authorization_session_schema_version", version)
    assert scene_frames.picture_sample_capacity(tmp_path) == capacity
