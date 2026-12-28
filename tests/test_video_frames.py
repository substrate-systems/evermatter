"""The video read of `read_media`: the frame on screen at a time, and window reads with truthful frame times.

Tests marked `frame_codecs` decode generated clips with PyAV (`--extra frame-codecs -m frame_codecs`). Each
generated frame carries its own index as a row of bars (`scripts/video_frame_probe.py`), so a test identifies
the frame a read returned from its pixels and compares the read's label with that frame's own time.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import json
import sys
import time
import types
from pathlib import Path

import numpy as np
import pytest

from evermatter import commands as commands_module
from evermatter import (
    frame_decode,
    media_processing,
    originals,
    preserve,
    request_budget,
    video_frames,
)
from evermatter import server as server_module
from evermatter.governance.principal import RequestPrincipal, request_scope

VIDEO = "Knowledge Base/Sources/clip.mp4"
codecs = pytest.mark.frame_codecs


def _load_probe():
    path = Path(__file__).resolve().parents[1] / "scripts" / "video_frame_probe.py"
    spec = importlib.util.spec_from_file_location("video_frame_probe", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve the module by name
    spec.loader.exec_module(module)
    return module


clips = _load_probe()


@pytest.fixture
def video_vault(vault):
    (vault / "Knowledge Base" / "Sources").mkdir(parents=True, exist_ok=True)
    return vault


def _write(vault: Path, clip, *, name: str = "clip.mp4", layout: str = "faststart", **container) -> str:
    """Encode `clip` as H.264 into the vault's sources; returns its vault path."""
    clips.write_clip(vault / "Knowledge Base" / "Sources" / name, clip, "h264", layout, **container)
    return f"Knowledge Base/Sources/{name}"


def _unknown_duration(vault: Path, clip) -> str:
    # A live Matroska stream records no duration, as a recording still being written.
    return _write(vault, clip, name="clip.mkv", container_format="matroska", options={"live": "1"})


def _shown(vault: Path, path: str, result) -> list[tuple[float, float]]:
    """(label, the returned frame's own time read from its pixels), per returned frame."""
    from PIL import Image

    reference = clips.truth(vault / path)
    return [(frame.timestamp_sec, round(reference.times[clips.image_index(Image.open(io.BytesIO(frame.jpeg)))], 3))
            for frame in result.frames]


def _code(call) -> str:
    with pytest.raises(video_frames.VideoFramesError) as error:
        call()
    return error.value.code


# ---------------- refusals before any decode ----------------


def test_path_escape_guarded(vault) -> None:
    assert _code(lambda: video_frames.get_frames(vault, "../escape.mp4")) == "INVALID_PATH"


def test_missing_file(vault) -> None:
    assert _code(lambda: video_frames.get_frames(vault, "Knowledge Base/Sources/nope.mp4")) == "NOT_FOUND"


def test_non_video_refused(vault) -> None:
    assert _code(lambda: video_frames.get_frames(vault, "Knowledge Base/index.md")) == "NOT_A_VIDEO"


@pytest.mark.parametrize("arguments, named", [
    ({"start_sec": 2.0}, "start_sec"),
    ({"end_sec": 4.0}, "end_sec"),
    ({"max_frames": 2}, "max_frames=2"),
    ({"max_frames": 8}, "max_frames=8"),
])
def test_an_exact_read_refuses_each_window_argument_by_name(video_vault, arguments, named) -> None:
    """Defect: `at_sec` beside a window or a frame count silently answers one of the two reads."""
    with pytest.raises(video_frames.VideoFramesError) as error:
        video_frames.get_frames(video_vault, VIDEO, at_sec=3.0, **arguments)
    assert error.value.code == "BAD_RANGE" and named in error.value.reason


@pytest.mark.parametrize("arguments", [{"at_sec": -0.5}, {"at_sec": float("nan")}, {"start_sec": -1.0},
                                       {"start_sec": 5.0, "end_sec": 5.0}, {"end_sec": 0.0}])
def test_a_time_no_video_has_is_refused(video_vault, arguments) -> None:
    assert _code(lambda: video_frames.get_frames(video_vault, VIDEO, **arguments)) == "BAD_RANGE"


def test_missing_decoder_names_the_extra(video_vault, monkeypatch) -> None:
    (video_vault / VIDEO).write_bytes(b"\x00fake-mp4")

    def no_decoder(*args, **kwargs):
        raise ImportError("No module named 'av'")

    monkeypatch.setattr(frame_decode, "open_timeline", no_decoder)
    with pytest.raises(video_frames.VideoFramesError) as error:
        video_frames.get_frames(video_vault, VIDEO)
    assert error.value.code == "VIDEO_DEPS_MISSING" and "media" in error.value.reason


def test_a_cloud_cell_refuses_an_exact_read_with_the_window_to_read(video_vault, monkeypatch) -> None:
    """Defect: the Cloud worker, which reads windows only, answers `at_sec` with frames from another time."""
    from evermatter import cloud_cell, video_frames_worker

    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda: True)
    monkeypatch.setattr(video_frames_worker, "get_frames", lambda *a, **k: pytest.fail("the worker was started"))
    with pytest.raises(video_frames.VideoFramesError) as error:
        video_frames.get_frames(video_vault, VIDEO, at_sec=30.0)
    assert error.value.code == "EXACT_FRAME_UNAVAILABLE"
    assert "start_sec=29.0, end_sec=31.0" in error.value.reason


def test_the_audio_read_stays_withheld_on_every_cloud_cell(monkeypatch) -> None:
    """Defect: a Cloud cell lists the audio read, which decodes in its serving process, once an engine is on."""
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "frames,images,previews,speech")
    _reason, lift = commands_module.CLOUD_WITHHELD_ACTIONS[("read_media", "audio")]
    assert lift() is False


# ---------------- the exact frame ----------------


@codecs
def test_the_exact_read_returns_the_frame_on_screen_labelled_with_its_own_time(video_vault) -> None:
    """Defect: the read returns the keyframe before `T`, or labels a frame with `T` instead of its own time."""
    path = _write(video_vault, clips.constant("c", 5, 10))
    result = video_frames.get_frames(video_vault, path, at_sec=3.7)
    on_screen = _shown(video_vault, path, result)
    # Frames are 40 ms apart: 3.68 s is the frame on screen at 3.7 s.
    assert on_screen == [(3.68, 3.68)]
    assert result.requested_sec == 3.7 and result.max_frames_effective == 1
    on_key = video_frames.get_frames(video_vault, path, at_sec=5.0, max_frames=1)
    assert _shown(video_vault, path, on_key) == [(5.0, 5.0)]
    # 3.8 has no exact binary float: the frame presented at 3.8 s is still the one on screen at 3.8 s.
    assert _shown(video_vault, path, video_frames.get_frames(video_vault, path, at_sec=3.8)) == [(3.8, 3.8)]


@codecs
def test_the_exact_read_returns_the_held_slide_of_a_screen_recording(video_vault) -> None:
    """Defect: a slide held for seconds is answered with the next slide's frame, or labelled with `T`."""
    path = _write(video_vault, clips.screen_recording("v"))
    result = video_frames.get_frames(video_vault, path, at_sec=30.0)
    # The third slide changes from 24.0 to 24.4 s and holds until the next starts at 36 s.
    assert _shown(video_vault, path, result) == [(24.4, 24.4)]


@codecs
def test_the_exact_read_counts_time_from_the_file_start(video_vault) -> None:
    """Defect: a recording whose timestamps begin at 10 s answers 10 s off from what a player shows."""
    path = _write(video_vault, clips.constant("c", 2, 4, offset=10.0))
    result = video_frames.get_frames(video_vault, path, at_sec=1.0)
    assert _shown(video_vault, path, result) == [(1.0, 1.0)]


@codecs
def test_the_exact_read_refuses_a_time_past_a_known_end(video_vault) -> None:
    path = _write(video_vault, clips.constant("c", 2, 4))
    assert _code(lambda: video_frames.get_frames(video_vault, path, at_sec=4.0)) == "BAD_RANGE"


@codecs
def test_the_exact_read_of_an_unknown_duration_returns_the_last_frame_up_to_t(video_vault) -> None:
    """Defect: a recording without a duration refuses every exact read, or answers a frame after `T`."""
    path = _unknown_duration(video_vault, clips.constant("c", 2, 4))
    assert _shown(video_vault, path, video_frames.get_frames(video_vault, path, at_sec=2.5)) == [(2.48, 2.48)]
    past = video_frames.get_frames(video_vault, path, at_sec=100.0)
    assert _shown(video_vault, path, past) == [(3.96, 3.96)] and past.duration_sec is None


# ---------------- window reads ----------------


@codecs
def test_a_window_read_labels_every_frame_with_its_own_time_inside_the_window(video_vault) -> None:
    """Defect: frames from the keyframe before each sample come back labelled with the sample's time."""
    path = _write(video_vault, clips.constant("c", 2, 20))
    result = video_frames.get_frames(video_vault, path, max_frames=4, start_sec=3.3, end_sec=9.7)
    shown = _shown(video_vault, path, result)
    assert len(shown) == 4
    assert all(label == own and 3.3 <= own <= 9.7 for label, own in shown)
    assert [own for _label, own in shown] == sorted(own for _label, own in shown)


@codecs
def test_a_window_after_a_distant_keyframe_starts_at_its_first_frame(video_vault) -> None:
    """Defect: a window whose keyframe lies before it returns that keyframe, outside the window."""
    path = _write(video_vault, clips.scene_cut_only("s", [0, 15], 20))
    result = video_frames.get_frames(video_vault, path, max_frames=3, start_sec=6.0, end_sec=6.5)
    shown = _shown(video_vault, path, result)
    assert shown and all(label == own and 6.0 <= own <= 6.5 for label, own in shown)


@codecs
def test_a_window_spaced_at_the_snapping_threshold_takes_one_keyframe_per_sample(video_vault, monkeypatch) -> None:
    """Defect: a wide window decodes forward through every frame between samples, or mislabels the keyframes."""
    monkeypatch.setenv("EVERMATTER_VIDEO_FRAMES_SNAP_SECONDS", "2")
    path = _write(video_vault, clips.constant("c", 2, 20))
    stats = frame_decode.Stats()
    times = [1.0 + 2.5 * k for k in range(8)]
    with (video_vault / path).open("rb") as source, frame_decode.open_timeline(source, stats=stats) as timeline:
        read = frame_decode.window_frames(timeline, 0.0, 20.0, times, convert=lambda frame: frame.key_frame)
    assert [seconds for seconds, _key in read.taken] == [0.0, 2.0, 6.0, 8.0, 10.0, 12.0, 16.0, 18.0]
    assert all(key for _seconds, key in read.taken) and read.stopped is None
    assert stats.decoded == len(times)
    result = video_frames.get_frames(video_vault, path, max_frames=4)
    assert all(label == own and own % 2 == 0 for label, own in _shown(video_vault, path, result))


@codecs
def test_a_read_without_a_window_spans_the_video_with_decoded_times(video_vault) -> None:
    path = _write(video_vault, clips.constant("c", 2, 20))
    result = video_frames.get_frames(video_vault, path)
    shown = _shown(video_vault, path, result)
    assert result.max_frames_effective == 8 and result.candidates == 16 and len(shown) == 8
    assert all(label == own for label, own in shown)
    assert shown[0][1] < 2.0 and shown[-1][1] > 18.0


@codecs
def test_a_read_without_a_window_of_an_unknown_duration_keeps_the_first_frames(video_vault) -> None:
    path = _unknown_duration(video_vault, clips.constant("c", 1, 4))
    result = video_frames.get_frames(video_vault, path)
    shown = _shown(video_vault, path, result)
    assert result.duration_sec is None and shown and all(label == own for label, own in shown)
    assert [own for _label, own in shown] == sorted(own for _label, own in shown)
    assert _code(lambda: video_frames.get_frames(video_vault, path, start_sec=1.0)) == "NO_DECODABLE_FRAMES"


@codecs
def test_a_window_with_no_frame_inside_names_the_exact_read(video_vault) -> None:
    """Defect: a window inside a held slide answers the slide from before it, outside the window."""
    path = _write(video_vault, clips.screen_recording("v"))
    with pytest.raises(video_frames.VideoFramesError) as error:
        video_frames.get_frames(video_vault, path, max_frames=2, start_sec=26.0, end_sec=34.0)
    assert error.value.code == "NO_FRAME_IN_WINDOW" and "at_sec=26.0" in error.value.reason


@codecs
def test_a_slide_held_for_the_whole_window_still_gives_what_was_said_over_it(video_vault) -> None:
    """Defect: no new picture starts in the window, so the read fails and the words are lost with it."""
    path = _write(video_vault, clips.screen_recording("v"))
    media_processing.reconcile_media(video_vault, video_vault / path, explicit=False)
    page = originals.sidecar_path(video_vault / path)

    def read():
        return commands_module._video_frames_result(
            video_vault, path, max_frames=2, start_sec=26.0, end_sec=34.0, max_side=None).structured_content

    preserve.update_sidecar_extraction(video_vault, page, text="[0:20] Before.\n[0:28] Over the slide.", engine="invented")
    held = read()
    assert held["frames"] == [] and "at_sec=26.0" in held["outcome"]
    assert [line["text"] for line in held["spoken"]] == ["Before.", "Over the slide."]

    preserve.update_sidecar_extraction(video_vault, page, text="Words without a time.", engine="invented")
    with pytest.raises(ValueError, match=r"NO_FRAME_IN_WINDOW: .*No words come either: untimed\."):
        read()


@codecs
def test_a_video_of_unknown_length_still_gives_the_words_of_a_window(video_vault) -> None:
    """Defect: the pictures of the window cannot be sampled, and the words are lost with them."""
    path = _unknown_duration(video_vault, clips.constant("c", 1, 4))
    media_processing.reconcile_media(video_vault, video_vault / path, explicit=False)
    page = originals.sidecar_path(video_vault / path)

    def read():
        return commands_module._video_frames_result(
            video_vault, path, max_frames=2, start_sec=1.0, end_sec=3.0, max_side=None).structured_content

    with pytest.raises(ValueError, match="NO_DECODABLE_FRAMES"):
        read()
    preserve.update_sidecar_extraction(video_vault, page, text="[0:00] First.\n[0:02] Second.", engine="invented")
    said = read()
    assert [line["text"] for line in said["spoken"]] == ["First.", "Second."] and "at_sec" in said["outcome"]


@codecs
def test_a_window_that_a_new_slide_falls_into_names_the_one_before_it(video_vault) -> None:
    """Defect: only the new slide is shown, beside words that were said over the old one."""
    clip = clips.screen_recording("v")
    path = _write(video_vault, clip)
    before, change = max(zip(clip.times, clip.times[1:], strict=False), key=lambda pair: pair[1] - pair[0])

    def read(start: float) -> dict:
        return commands_module._video_frames_result(
            video_vault, path, max_frames=2, start_sec=start, end_sec=change + 0.5, max_side=None).structured_content

    held = read(round((before + change) / 2, 1))
    assert held["frames"][0]["timestamp_sec"] >= change - 0.01
    assert "at_sec" in held["pictures_start_late"]
    assert "pictures_start_late" not in read(round(before - 0.05, 2))


@codecs
def test_a_failure_of_the_pictures_leaves_the_words_and_a_wrong_call_does_not(video_vault, monkeypatch) -> None:
    path = _write(video_vault, clips.constant("c", 1, 4))
    media_processing.reconcile_media(video_vault, video_vault / path, explicit=False)
    page = originals.sidecar_path(video_vault / path)
    preserve.update_sidecar_extraction(video_vault, page, text="[0:00] First.\n[0:02] Second.", engine="invented")

    def read():
        return commands_module._video_frames_result(
            video_vault, path, max_frames=2, start_sec=1.0, end_sec=3.0, max_side=None).structured_content

    def fails(code: str):
        def get_frames(*_args, **_kwargs):
            raise video_frames.VideoFramesError(code, "invented", sound_starts_sec=3.0)
        monkeypatch.setattr(video_frames, "get_frames", get_frames)

    fails("MEDIA_STORE_UNAVAILABLE")
    said = read()
    assert [line["text"] for line in said["spoken"]] == ["First.", "Second."] and "3 s" in said["spoken_note"]
    fails("VIDEO_TIMEOUT")
    with pytest.raises(ValueError, match="VIDEO_TIMEOUT"):
        read()


@codecs
@pytest.mark.parametrize("window", [{"start_sec": 4.0}, {"start_sec": 9.0}])
def test_a_window_starting_at_or_past_the_end_is_refused(video_vault, window) -> None:
    path = _write(video_vault, clips.constant("c", 2, 4))
    assert _code(lambda: video_frames.get_frames(video_vault, path, **window)) == "BAD_RANGE"


@codecs
def test_a_window_past_the_end_reads_to_the_end(video_vault) -> None:
    path = _write(video_vault, clips.constant("c", 1, 4))
    shown = _shown(video_vault, path, video_frames.get_frames(video_vault, path, start_sec=2.0, end_sec=50.0))
    assert shown and all(label == own and 2.0 <= own <= 4.0 for label, own in shown)


@codecs
def test_the_frame_count_follows_the_call_and_the_setting(video_vault, monkeypatch) -> None:
    path = _write(video_vault, clips.constant("c", 1, 8))
    assert video_frames.get_frames(video_vault, path, max_frames=999).max_frames_effective == 16
    assert len(video_frames.get_frames(video_vault, path, max_frames=0).frames) == 1
    monkeypatch.setenv("EVERMATTER_VIDEO_FRAMES_TOOL_CAP", "4")
    assert len(video_frames.get_frames(video_vault, path, max_frames=999).frames) == 4
    monkeypatch.setenv("EVERMATTER_VIDEO_FRAMES_TOOL_CAP", "many")
    assert video_frames.get_frames(video_vault, path, max_frames=999).max_frames_effective == 16


def _write_static(path: Path, seconds: int = 4) -> None:
    import av

    with av.open(str(path), "w") as container:
        stream = container.add_stream("mpeg4", rate=8)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv420p"
        pixels = np.full((64, 64, 3), 128, dtype=np.uint8)
        for _ in range(seconds * 8):
            for packet in stream.encode(av.VideoFrame.from_ndarray(pixels, format="rgb24")):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


@codecs
def test_a_static_video_collapses_to_one_frame(video_vault) -> None:
    _write_static(video_vault / VIDEO)
    result = video_frames.get_frames(video_vault, VIDEO)
    assert len(result.frames) == 1 and result.dedup_dropped == result.candidates - 1


@codecs
def test_an_unreadable_container_is_refused(video_vault) -> None:
    (video_vault / VIDEO).write_bytes(b"\x00not a video container")
    assert _code(lambda: video_frames.get_frames(video_vault, VIDEO)) == "NO_DECODABLE_FRAMES"


# ---------------- the forward-decode cap ----------------


@codecs
def test_the_decode_cap_stops_a_read_far_from_its_keyframe(video_vault, monkeypatch) -> None:
    """Defect: a clip with keyframes only at scene cuts makes one read decode for minutes, or returns a frame
    from before the target or the window when it gives up."""
    # 50 frames forward of the keyframe at 0 s: the read stops at the frame at 2.0 s.
    monkeypatch.setenv("EVERMATTER_VIDEO_FRAMES_DECODE_CAP", "50")
    path = _write(video_vault, clips.scene_cut_only("s", [0, 15], 20))
    with pytest.raises(video_frames.VideoFramesError) as exact:
        video_frames.get_frames(video_vault, path, at_sec=5.0)
    assert exact.value.code == "FRAME_DECODE_CAP" and "2.000s" in exact.value.reason
    assert _code(lambda: video_frames.get_frames(video_vault, path, start_sec=3.0, end_sec=8.0)) == "FRAME_DECODE_CAP"
    partial = video_frames.get_frames(video_vault, path, max_frames=8, start_sec=0.5, end_sec=6.0)
    shown = _shown(video_vault, path, partial)
    assert shown and all(label == own and 0.5 <= own <= 2.0 for label, own in shown)
    assert (partial.not_shown_reason, partial.read_until_sec) == (frame_decode.STOPPED_BY_CAP, 2.0)


# ---------------- the request deadline ----------------


def _jobs(vault: Path) -> list[tuple]:
    from evermatter import media_jobs

    with media_jobs.MediaJobStore(vault)._connect() as connection:
        return [tuple(row) for row in connection.execute("SELECT * FROM jobs")]


@codecs
def test_a_read_at_the_request_deadline_fails_in_the_request_and_leaves_no_job(video_vault) -> None:
    """Defect: a read past its deadline keeps decoding, answers a missing frame, or queues work to finish later."""
    import threading

    path = _write(video_vault, clips.constant("c", 2, 6))
    jobs, threads = _jobs(video_vault), set(threading.enumerate())
    token = request_budget.set_current(request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS))
    try:
        assert _code(lambda: video_frames.get_frames(video_vault, path, at_sec=3.0)) == "VIDEO_TIMEOUT"
        assert _code(lambda: video_frames.get_frames(video_vault, path, start_sec=1.0)) == "VIDEO_TIMEOUT"
    finally:
        request_budget.reset_current(token)
    assert _jobs(video_vault) == jobs and set(threading.enumerate()) <= threads


@codecs
def test_a_window_read_that_reaches_the_deadline_returns_the_frames_it_has(video_vault, monkeypatch) -> None:
    """Defect: a slow window read is dropped whole at the deadline, or its partial frames read as the window."""
    path = _write(video_vault, clips.constant("c", 1, 10))
    ticks = iter(range(10**6))
    clock = types.SimpleNamespace(monotonic=lambda: float(next(ticks)))
    # One clock for decoding and encoding: each reading moves it one second, so the deadline falls mid-read.
    monkeypatch.setattr(frame_decode, "time", clock)
    monkeypatch.setattr(video_frames, "time", clock)
    with (video_vault / path).open("rb") as source:
        result = video_frames.sample_stream(source, path, max_frames=8, start_sec=0.0, end_sec=10.0, deadline=60.0)
    shown = _shown(video_vault, path, result)
    assert 0 < len(shown) < 8 and all(label == own for label, own in shown)
    assert result.not_shown_reason == frame_decode.STOPPED_BY_TIME
    assert result.read_until_sec is not None and result.read_until_sec < 10.0


def test_an_original_hash_past_the_deadline_is_a_timeout_not_a_missing_file(video_vault, monkeypatch) -> None:
    """Defect: a cached original whose hash runs out of request time is reported as a path that does not exist."""
    from contextlib import contextmanager

    from evermatter import media_store, reserved_paths

    (video_vault / VIDEO).write_bytes(b"\x00fake-mp4")

    @contextmanager
    def slow_hash(*args, deadline, **kwargs):
        while time.monotonic() < deadline:
            time.sleep(0.01)
        raise reserved_paths.ReservedPathLeafError("IO_REFUSED")
        yield

    monkeypatch.setattr(media_store, "open_original", slow_hash)
    token = request_budget.set_current(request_budget.RequestBudget(
        seconds=request_budget.DELIVERY_RESERVE_SECONDS + 0.05))
    try:
        assert _code(lambda: video_frames.get_frames(video_vault, VIDEO)) == "VIDEO_TIMEOUT"
    finally:
        request_budget.reset_current(token)


# ---------------- frame size and the call's byte limit ----------------


def test_encode_jpeg_bounds_long_edge() -> None:
    PIL_Image = pytest.importorskip("PIL.Image")
    data = video_frames._encode_jpeg(PIL_Image.new("RGB", (2000, 1000), (200, 30, 30)), 768)
    assert data.startswith(b"\xff\xd8")
    assert max(PIL_Image.open(io.BytesIO(data)).size) <= 768


def test_encode_jpeg_handles_alpha() -> None:
    PIL_Image = pytest.importorskip("PIL.Image")
    assert video_frames._encode_jpeg(PIL_Image.new("RGBA", (100, 50), (0, 100, 0, 128)), 768).startswith(b"\xff\xd8")


def _large_clip(vault: Path) -> str:
    return _write(vault, clips.constant("c", 1, 4, size=(1280, 640), noise=True))


def _long_sides(result) -> set[int]:
    from PIL import Image

    return {max(Image.open(io.BytesIO(frame.jpeg)).size) for frame in result.frames}


@codecs
def test_the_caller_and_the_setting_choose_the_frame_size(video_vault, monkeypatch) -> None:
    """Defect: frames stay at 768 px whatever the caller or the machine's setting asks."""
    path = _large_clip(video_vault)
    default = video_frames.get_frames(video_vault, path, max_frames=2)
    assert (_long_sides(default), default.max_side_effective) == ({768}, 768)
    asked = video_frames.get_frames(video_vault, path, max_frames=2, max_side=1200)
    assert (_long_sides(asked), asked.max_side_effective) == ({1200}, 1200)
    original = video_frames.get_frames(video_vault, path, max_frames=2, max_side="original")
    assert (_long_sides(original), original.max_side_effective) == ({1280}, None)
    monkeypatch.setenv("EVERMATTER_VIDEO_FRAMES_MAX_SIDE", "1000")
    assert _long_sides(video_frames.get_frames(video_vault, path, max_frames=2)) == {1000}
    assert _code(lambda: video_frames.get_frames(video_vault, path, max_side=0)) == "IMAGE_MAX_SIDE_INVALID"


@codecs
def test_frames_past_the_call_byte_limit_are_listed_not_shown(video_vault, monkeypatch) -> None:
    """Defect: a large frame size sends more bytes than one call may carry, or drops frames silently."""
    path = _large_clip(video_vault)
    largest = max(len(frame.jpeg) for frame in video_frames.get_frames(
        video_vault, path, max_frames=4, max_side="original").frames)
    # Room for two original-size frames of four, as base64.
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_MAX_CALL_BYTES", str(int(2.2 * 4 * largest / 3)))
    mcp = _build_server(monkeypatch)
    result = asyncio.run(mcp.call_tool(
        "inspect_memory",
        {"operation": "media.video", "arguments": {"path": path, "max_frames": 4, "max_side": "original"}},
        run_middleware=True))
    meta = result.structured_content
    assert meta["frame_count"] == 2 and len(result.content) == 3
    assert meta["max_side_effective"] == "original"
    assert len(meta["not_shown"]) == 2
    assert min(meta["not_shown"]) > max(frame["timestamp_sec"] for frame in meta["frames"])


def test_a_cloud_read_past_the_call_byte_limit_lists_what_it_left_out(video_vault, monkeypatch) -> None:
    """Defect: the Cloud worker cuts frames at the byte limit and the caller never learns of them."""
    from evermatter import cloud_cell, video_frames_worker

    frames = [video_frames.Frame(timestamp_sec=float(t), jpeg=b"\xff\xd8" + bytes(1000)) for t in range(4)]
    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda: True)
    monkeypatch.setattr(video_frames_worker, "get_frames", lambda *a, **k: video_frames.FramesResult(
        VIDEO, 4.0, frames, 4, 0, 4, max_side_effective=video_frames.CLOUD_MAX_SIDE))
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_MAX_CALL_BYTES", "3000")
    result = video_frames.get_frames(video_vault, VIDEO, max_frames=4, max_side="original")
    assert [f.timestamp_sec for f in result.frames] == [0.0, 1.0]
    assert result.not_shown == (2.0, 3.0)
    assert result.max_side_effective == video_frames.CLOUD_MAX_SIDE


@codecs
def test_a_frame_too_large_for_one_call_is_refused_with_the_remedy(video_vault, monkeypatch) -> None:
    """Defect: a size no frame fits answers an empty result instead of saying what to lower."""
    path = _write(video_vault, clips.constant("c", 1, 4))
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_MAX_CALL_BYTES", "4")
    with pytest.raises(video_frames.VideoFramesError) as error:
        video_frames.get_frames(video_vault, path, max_frames=2)
    assert error.value.code == "FRAME_TOO_LARGE" and "max_side" in error.value.reason


# ---------------- MCP surface ----------------


def _build_server(monkeypatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.delenv("EVERMATTER_DISABLE_TIER2", raising=False)
    return server_module.build_server(require_auth=False)


def _canned(monkeypatch, result) -> None:
    class _CannedVideoFramesModule:
        VideoFramesError = video_frames.VideoFramesError

        @staticmethod
        def get_frames(*args, **kwargs):
            return result

    monkeypatch.setattr(commands_module, "_video_frames_module", lambda: _CannedVideoFramesModule)


def test_mcp_tool_returns_metadata_then_images(video_vault, monkeypatch) -> None:
    (video_vault / VIDEO).write_bytes(b"\x00fake-mp4")
    _canned(monkeypatch, video_frames.FramesResult(
        path=VIDEO, duration_sec=42.0,
        frames=[video_frames.Frame(timestamp_sec=1.5, jpeg=b"\xff\xd8AA"),
                video_frames.Frame(timestamp_sec=20.25, jpeg=b"\xff\xd8BB")],
        candidates=4, dedup_dropped=2, max_frames_effective=2, max_side_effective=768))
    mcp = _build_server(monkeypatch)
    result = asyncio.run(mcp.call_tool(
        "inspect_memory", {"operation": "media.video", "arguments": {"path": VIDEO}}, run_middleware=True))
    meta = result.structured_content
    assert (meta["path"], meta["duration_sec"], meta["frame_count"], meta["max_side_effective"]) == (
        VIDEO, 42.0, 2, 768)
    assert meta["frames"] == [{"index": 0, "timestamp_sec": 1.5}, {"index": 1, "timestamp_sec": 20.25}]
    assert "requested_sec" not in meta and "not_shown_reason" not in meta
    blocks = result.content
    assert json.loads(blocks[0].text) == meta
    assert [b.mime_type for b in blocks[1:]] == ["image/jpeg", "image/jpeg"]
    assert [base64.b64decode(b.data) for b in blocks[1:]] == [b"\xff\xd8AA", b"\xff\xd8BB"]


def test_a_stopped_window_read_says_where_it_stopped(video_vault, monkeypatch) -> None:
    """Defect: a window read cut short by time reads to the agent as the whole window."""
    (video_vault / VIDEO).write_bytes(b"\x00fake-mp4")
    _canned(monkeypatch, video_frames.FramesResult(
        path=VIDEO, duration_sec=42.0, frames=[video_frames.Frame(timestamp_sec=1.5, jpeg=b"\xff\xd8AA")],
        candidates=1, dedup_dropped=0, max_frames_effective=8, max_side_effective=768,
        not_shown_reason="time", read_until_sec=1.5))
    mcp = _build_server(monkeypatch)
    result = asyncio.run(mcp.call_tool(
        "inspect_memory", {"operation": "media.video", "arguments": {"path": VIDEO, "start_sec": 0.0,
                                                                      "end_sec": 30.0}}, run_middleware=True))
    meta = result.structured_content
    assert (meta["not_shown_reason"], meta["read_until_sec"]) == ("time", 1.5)
    assert "1.5s" in meta["note"]


@codecs
def test_the_mcp_exact_read_reports_the_frame_time_and_the_time_asked(video_vault, monkeypatch) -> None:
    path = _write(video_vault, clips.constant("c", 5, 10))
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "Archive")
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    mcp = _build_server(monkeypatch)
    result = asyncio.run(mcp.call_tool(
        "inspect_memory", {"operation": "media.video", "arguments": {"path": path, "at_sec": 3.7}},
        run_middleware=True))
    meta = result.structured_content
    assert meta["store"]["label"] == "Archive" and meta["store"]["read_only"] is True
    assert meta["frames"] == [{"index": 0, "timestamp_sec": 3.68}] and meta["requested_sec"] == 3.7
    assert list(meta)[0] == "outcome" and "on screen at 3.7 s" in meta["outcome"]
    text, image = result.content
    assert json.loads(text.text) == meta and image.type == "image"


def test_unresolved_video_is_missing_before_decoder_loads(video_vault, monkeypatch) -> None:
    (video_vault / VIDEO).write_bytes(b"\x00fake-mp4")
    governance = video_vault / "Knowledge Base" / "_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(parents=True, exist_ok=True)
    (governance / "scopes" / "semantic-source.yaml").write_text(
        "governance_version: 1\n"
        "id: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n"
        "name: Semantic sources\n"
        'types: ["source"]\n',
        encoding="utf-8",
    )
    (governance / "rules" / "external.yaml").write_text(
        "governance_version: 1\n"
        "id: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        "audience: external\n"
        "ceiling: 6\n",
        encoding="utf-8",
    )

    def forbidden_module():
        raise AssertionError("unresolved video reached the decoder module")

    monkeypatch.setattr(commands_module, "_video_frames_module", forbidden_module)
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        with pytest.raises(ValueError, match="NOT_FOUND"):
            commands_module.op_get_video_frames(video_vault, VIDEO)
        with pytest.raises(ValueError, match="NOT_FOUND"):
            commands_module.op_read_media(video_vault, media="video", path=VIDEO, at_sec=1.0)


def test_mcp_path_refusal_answers_with_its_code(video_vault, monkeypatch) -> None:
    mcp = _build_server(monkeypatch)
    result = asyncio.run(mcp.call_tool(
        "inspect_memory", {"operation": "media.video", "arguments": {"path": "../escape.mp4"}},
        run_middleware=True))
    assert result.structured_content["error"]["code"] == "INVALID_PATH"


def test_mcp_only_surface() -> None:
    assert "read_media" in {c.name for c in commands_module.product_commands_for("mcp")}
    assert "read_media" not in {c.name for c in commands_module.product_commands_for("rest")}
    assert "read_media" not in {c.name for c in commands_module.product_commands_for("cli")}


def test_mcp_tool_is_read_only_tier2() -> None:
    cmd = next(c for c in commands_module.product_commands_for("mcp") if c.name == "read_media")
    assert cmd.read_only
    assert cmd.tier == 2
