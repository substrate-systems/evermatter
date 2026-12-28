"""The audio read of `read_media`: a bounded range of a recording, measured for an agent that cannot hear.

Tests marked `frame_codecs` encode generated signals with PyAV (`--extra frame-codecs -m frame_codecs`). A stepped
tone changes its frequency every second, so a test reads which second a decoded sample came from by its pitch, not
by the label the read gives it.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import json
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from evermatter import audio_measure, audio_read, request_budget
from evermatter import commands as commands_module
from evermatter import server as server_module

codecs = pytest.mark.frame_codecs
SOURCES = "Knowledge Base/Sources"
# The stepped tone's pitch in second k.
BASE_HZ, STEP_HZ = 200.0, 50.0
GAP_SEC = 0.1


@pytest.fixture
def audio_vault(vault):
    (vault / SOURCES).mkdir(parents=True, exist_ok=True)
    return vault


def _write(vault: Path, name: str, samples: np.ndarray, rate: int, *, codec: str = "flac",
           container_format: str | None = None) -> str:
    """Encode `samples` (channels, frames; full scale 1.0) into the vault's sources; returns its vault path."""
    import av

    layout = "mono" if samples.shape[0] == 1 else "stereo"
    path = f"{SOURCES}/{name}"
    with av.open(str(vault / path), "w", format=container_format) as container:
        stream = container.add_stream(codec, rate=rate, layout=layout)
        offered = {form.name for form in stream.codec_context.codec.audio_formats}
        sample_format = next(name for name in ("fltp", "flt", "s16p", "s16", "s32p", "s32") if name in offered)
        for at in range(0, samples.shape[1], 1024):
            chunk = samples[:, at:at + 1024]
            if sample_format.startswith("s16"):
                values = np.round(np.clip(chunk, -1.0, 1.0) * 32767).astype(np.int16)
            elif sample_format.startswith("s32"):
                values = np.round(np.clip(chunk, -1.0, 1.0) * (2**31 - 1)).astype(np.int32)
            else:
                values = chunk.astype(np.float32)
            if not sample_format.endswith("p"):
                values = values.T.reshape(1, -1)  # packed: samples interleaved in one plane
            frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(values), format=sample_format, layout=layout)
            frame.sample_rate, frame.pts = rate, at
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return path


def _tone(seconds: float, rate: int, hz: float, *, dbfs: float = -6.0, channels: int = 1) -> np.ndarray:
    t = np.arange(round(seconds * rate)) / rate
    wave = 10 ** (dbfs / 20) * np.sin(2 * np.pi * hz * t)
    return np.tile(wave, (channels, 1))


def _stepped(seconds: int, rate: int) -> np.ndarray:
    """A tone whose pitch in second k is BASE_HZ + k * STEP_HZ, silent for the first GAP_SEC of every second."""
    t = np.arange(seconds * rate) / rate
    pitch = BASE_HZ + STEP_HZ * np.floor(t)
    wave = 0.5 * np.sin(2 * np.pi * np.cumsum(pitch) / rate)
    wave[(t % 1.0) < GAP_SEC] = 0.0
    return wave[None, :]


def _first_gap_sec(decoded) -> float:
    """The labelled time at which the first silent gap starts in the decoded samples, to 10 ms."""
    rate, channel = decoded.track.sample_rate, decoded.samples[0]
    step = rate // 100
    loud = [float(np.sqrt(np.mean(channel[at:at + step] ** 2))) > 0.05 for at in range(0, channel.size - step, step)]
    index = next(at for at in range(1, len(loud)) if loud[at - 1] and not loud[at])
    return decoded.start_sec + index * step / rate


def _second_of(samples: np.ndarray, rate: int) -> int:
    """The second of `_stepped` that `samples` (one channel) came from, read from its pitch."""
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(samples.size)))
    pitch = np.fft.rfftfreq(samples.size, 1 / rate)[int(np.argmax(spectrum))]
    return round((pitch - BASE_HZ) / STEP_HZ)


def _video_probe():
    probe = Path(__file__).resolve().parents[1] / "scripts" / "video_frame_probe.py"
    spec = importlib.util.spec_from_file_location("video_frame_probe", probe)
    clips = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = clips  # dataclasses resolve the module by name
    spec.loader.exec_module(clips)
    return clips


def _write_tracks(vault: Path, clips, clip, video_from: float, audio_from: float, end: float) -> str:
    """An MP4 with `clip` as H.264 from `video_from` and the stepped tone, FLAC, from `audio_from` to `end`.

    The tone's pitch in each second follows the file's clock, so a second of a track that starts late keeps the
    file's second number. FLAC carries no encoder delay, so the audio starts exactly where its timestamps say.
    """
    import av

    rate = 16000
    path = f"{SOURCES}/tracks.mp4"
    tone = _stepped(int(end), rate)[:, round(audio_from * rate):]
    rng = np.random.default_rng(7)
    with av.open(str(vault / path), "w", format="mp4") as container:
        video = container.add_stream("libx264", rate=clips.FPS)
        video.width, video.height = clip.size
        video.pix_fmt = "yuv420p"
        video.time_base = video.codec_context.time_base = Fraction(1, 1000)
        video.options = {"preset": "ultrafast", "x264-params": "keyint=infinite:scenecut=0", "forced-idr": "1"}
        audio = container.add_stream("flac", rate=rate, layout="mono")
        packets = []
        for index, seconds in enumerate(clip.times):
            frame = av.VideoFrame.from_ndarray(clips.frame_pixels(index, clip.size, False, rng), format="rgb24")
            frame.pts, frame.time_base = round((seconds + video_from) * 1000), Fraction(1, 1000)
            frame.pict_type = (av.video.frame.PictureType.I if index in clip.keys
                               else av.video.frame.PictureType.NONE)
            packets.extend(video.encode(frame))
        packets.extend(video.encode())
        for at in range(0, tone.shape[1], 1024):
            values = np.round(tone[:, at:at + 1024] * 32767).astype(np.int16)
            frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(values), format="s16", layout="mono")
            frame.sample_rate, frame.pts, frame.time_base = rate, round(audio_from * rate) + at, Fraction(1, rate)
            packets.extend(audio.encode(frame))
        packets.extend(audio.encode(None))
        for packet in packets:
            container.mux(packet)
    return path


def _code(call) -> str:
    with pytest.raises(audio_read.AudioReadError) as error:
        call()
    return error.value.code


def _band(read, nominal) -> tuple:
    return next(band.dbfs for band in read.bands if band.nominal_hz == nominal)


def _luminance(rgb) -> float:
    red, green, blue = (np.asarray(rgb, dtype=float)[..., index] for index in range(3))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _build_server(monkeypatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.delenv("EVERMATTER_DISABLE_TIER2", raising=False)
    return server_module.build_server(require_auth=False)


# ---------------- refusals before any decode ----------------


@pytest.mark.parametrize("arguments", [{"start_sec": -1.0}, {"start_sec": float("nan")}, {"end_sec": float("inf")},
                                       {"start_sec": 5.0, "end_sec": 5.0}, {"end_sec": 0.0}])
def test_a_range_no_recording_has_is_refused(audio_vault, arguments) -> None:
    """Defect: an impossible range reaches the decoder, or is answered with an empty or reversed excerpt."""
    assert _code(lambda: audio_read.read_audio(audio_vault, f"{SOURCES}/a.flac", **arguments)) == "BAD_RANGE"


def test_the_audio_read_keeps_the_video_reads_path_checks(audio_vault) -> None:
    """Defect: the audio read opens a path outside the vault, or tells a missing file from a page."""
    assert _code(lambda: audio_read.read_audio(audio_vault, "../escape.flac")) == "INVALID_PATH"
    assert _code(lambda: audio_read.read_audio(audio_vault, f"{SOURCES}/nope.flac")) == "NOT_FOUND"
    assert _code(lambda: audio_read.read_audio(audio_vault, "Knowledge Base/index.md")) == "NOT_AUDIO"


def test_a_cloud_cell_never_decodes_audio_in_its_serving_process(audio_vault, monkeypatch) -> None:
    """Defect: a direct call on a Cloud cell decodes a recording where the cell has no audio engine."""
    from evermatter import cloud_cell

    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda: True)
    monkeypatch.setattr(audio_read, "read_audio", lambda *a, **k: pytest.fail("the audio was decoded"))
    with pytest.raises(ValueError, match="AUDIO_UNAVAILABLE"):
        commands_module.op_read_media(audio_vault, media="audio", path=f"{SOURCES}/a.flac")


# ---------------- an install without the media extra ----------------


def test_a_server_without_the_media_extra_names_the_package_and_keeps_its_other_reads(audio_vault,
                                                                                       monkeypatch) -> None:
    """Defect: a lean install fails the audio read with a crash, or the audio read breaks the video read there."""
    from evermatter import video_frames

    (audio_vault / SOURCES / "a.flac").write_bytes(b"fLaC-not-really")
    (audio_vault / SOURCES / "clip.mp4").write_bytes(b"\x00fake-mp4")
    monkeypatch.setitem(sys.modules, "av", None)  # `import av` fails, as on an install without the extra
    with pytest.raises(ValueError, match=r"^AUDIO_DEPS_MISSING: .*\bav\b.*media extra"):
        commands_module.op_read_media(audio_vault, media="audio", path=f"{SOURCES}/a.flac")
    with pytest.raises(video_frames.VideoFramesError) as error:
        video_frames.get_frames(audio_vault, f"{SOURCES}/clip.mp4")
    assert error.value.code == "VIDEO_DEPS_MISSING"


def test_the_image_read_still_shows_a_picture_without_the_media_extra(audio_vault, monkeypatch, tmp_path) -> None:
    """Defect: the audio kind makes the image read depend on the audio decoder."""
    pytest.importorskip("PIL")
    import tempfile

    from test_image_view import _call, _photo, _upload
    from test_upload_endpoint import _ASGIClient

    from evermatter import download_links, server_transfer

    # The image read's own test server (`test_image_view.served`): a picture reaches it through the upload route.
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    async def inline_threadpool(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(server_transfer, "run_in_threadpool", inline_threadpool)
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "transport-secret")
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", "private-authority")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://archive.example")
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setattr(download_links, "_serving", True)
    mcp = server_module.build_server(require_auth=False)
    path = _upload(_ASGIClient(mcp.http_app()), "IMG_0001.jpg", _photo(64, 48), "image/jpeg")
    monkeypatch.setitem(sys.modules, "av", None)
    shown = _call(mcp, {"kind": "image", "path": path})
    assert shown.structured_content["images"][0]["shown_pixels"] == [64, 48]


# ---------------- the range ----------------


@codecs
def test_the_range_defaults_cap_and_end_cut(audio_vault) -> None:
    """Defect: a missing bound, a long range or a range past the end reads the wrong span, or reads past the cap."""
    path = _write(audio_vault, "steps.flac", _stepped(75, 8000), 8000)

    def effective(**arguments):
        read = audio_read.read_audio(audio_vault, path, **arguments)
        return round(read.decoded.start_sec, 3), round(read.decoded.end_sec, 3), read.cut_by_cap

    assert effective() == (0.0, 60.0, False)
    assert effective(start_sec=30.0) == (30.0, 75.0, False)
    assert effective(start_sec=0.0, end_sec=300.0) == (0.0, 60.0, True)
    assert effective(start_sec=70.0, end_sec=80.0) == (70.0, 75.0, False)
    assert _code(lambda: audio_read.read_audio(audio_vault, path, start_sec=75.0)) == "BAD_RANGE"


@codecs
def test_the_cap_is_a_setting(audio_vault, monkeypatch) -> None:
    path = _write(audio_vault, "steps.flac", _stepped(30, 8000), 8000)
    monkeypatch.setenv("EVERMATTER_AUDIO_READ_CAP_SECONDS", "10")
    read = audio_read.read_audio(audio_vault, path, start_sec=5.0, end_sec=25.0)
    assert (read.decoded.start_sec, read.decoded.end_sec, read.cut_by_cap) == (5.0, 15.0, True)


@codecs
@pytest.mark.parametrize("name, codec, container_format", [
    ("steps.flac", "flac", None), ("steps.m4a", "aac", "mp4"), ("steps.mp3", "libmp3lame", None),
])
def test_the_decoded_samples_start_and_end_where_the_range_says(audio_vault, name, codec, container_format) -> None:
    """Defect: the read labels the range it was asked for but returns samples from the packet or seek point before it.

    The pitch of the first and last decoded samples names the second they came from, and the silent gap that opens
    each second must fall at a whole second of the labels.
    """
    rate = 16000
    path = _write(audio_vault, name, _stepped(50, rate), rate, codec=codec, container_format=container_format)
    read = audio_read.read_audio(audio_vault, path, start_sec=30.5, end_sec=40.5)
    decoded = read.decoded
    # Trimmed at the sample: the range starts at the time asked for, not at the packet before it.
    assert abs(decoded.start_sec - 30.5) <= 1 / rate and abs(decoded.end_sec - 40.5) <= 1 / rate
    head, tail = decoded.samples[0, 0:rate // 4], decoded.samples[0, -rate // 4:]
    assert _second_of(head, rate) == 30
    assert _second_of(tail, rate) == 40
    assert abs(_first_gap_sec(decoded) - 31.0) <= 0.05


@codecs
def test_a_video_without_an_audio_track_is_refused(audio_vault) -> None:
    """Defect: a silent video answers an empty measurement as if its audio were silence."""
    clips = _video_probe()
    clips.write_clip(audio_vault / SOURCES / "silent.mp4", clips.constant("c", 1, 2), "h264", "faststart")
    assert _code(lambda: audio_read.read_audio(audio_vault, f"{SOURCES}/silent.mp4")) == "NO_AUDIO_TRACK"


@codecs
@pytest.mark.parametrize("video_from, audio_from", [(2.0, 0.0), (0.0, 1.0)], ids=["audio first", "video first"])
def test_the_picture_and_the_sound_at_a_time_come_from_that_moment_of_the_file(
    audio_vault, video_from, audio_from,
) -> None:
    """Defect: in a file whose tracks start apart, as a stream-copy cut leaves one, each read counts from its own
    track's start, so the picture or the sound at one time comes from a moment seconds away.

    The pictures carry their index in bars and the tone's pitch names the second of the file, so the test checks
    what each read returns against what the file holds at that time, not against the read's own labels.
    """
    from PIL import Image

    from evermatter import video_frames

    clips = _video_probe()
    end = 6.0  # both tracks end at 6 s of the file
    clip = clips.constant("c", 1, end - video_from)
    path = _write_tracks(audio_vault, clips, clip, video_from, audio_from, end)

    for at in (3.5, 5.5):  # inside both tracks, and within the late track's start of the file's end
        (frame,) = video_frames.get_frames(audio_vault, path, at_sec=at).frames
        on_screen = max(index for index, seconds in enumerate(clip.times) if seconds + video_from <= at)
        assert clips.image_index(Image.open(io.BytesIO(frame.jpeg))) == on_screen
        assert frame.timestamp_sec == round(clip.times[on_screen] + video_from, 3)

        decoded = audio_read.read_audio(audio_vault, path, start_sec=at, end_sec=end).decoded
        rate = decoded.track.sample_rate
        assert abs(decoded.start_sec - at) <= 1 / rate
        assert _second_of(decoded.samples[0, :rate // 4], rate) == int(at)


@codecs
def test_a_time_before_the_video_starts_says_nothing_is_on_screen_yet(audio_vault) -> None:
    """Catches an exact read that calls the first frame "the frame on screen" at a time before the video starts."""
    from evermatter import commands

    clips = _video_probe()
    clip = clips.constant("c", 1, 4.0)
    path = _write_tracks(audio_vault, clips, clip, 2.0, 0.0, 6.0)

    meta = commands._video_frames_result(audio_vault, path, max_frames=None, start_sec=None, end_sec=None,
                                         max_side=None, at_sec=1.0).structured_content

    assert meta["frames"] == [{"index": 0, "timestamp_sec": 2.0}]
    assert meta["outcome"].startswith("Nothing is on screen at 1 s") and "appears at 2 s" in meta["outcome"]


@codecs
@pytest.mark.parametrize(("video_from", "audio_from", "gap"), [(0.0, 2.0, 2.0), (2.0, 0.0, 0.0)])
def test_a_window_read_knows_how_late_the_sound_starts(audio_vault, video_from, audio_from, gap) -> None:
    """Defect: a transcript counts from the first sound, and nothing tells how far that lies from the pictures' clock."""
    from evermatter import video_frames

    clips = _video_probe()
    path = _write_tracks(audio_vault, clips, clips.constant("c", 1, 4.0), video_from, audio_from, 6.0)

    assert video_frames.get_frames(audio_vault, path, start_sec=2.0, end_sec=4.0).sound_starts_sec == gap


# ---------------- the measurement ----------------


@codecs
def test_a_tone_lands_in_its_band_at_its_level(audio_vault) -> None:
    """Defect: band energies on the wrong frequencies or the wrong scale, or levels that disagree with them."""
    path = _write(audio_vault, "tone.flac", _tone(4.0, 48000, 1000.0, dbfs=-6.0, channels=2), 48000)
    read = audio_read.read_audio(audio_vault, path)
    left, right = _band(read, 1000)
    assert abs(left + 6.0) <= 0.3 and abs(right + 6.0) <= 0.3
    for neighbour in (800, 1250):
        assert max(_band(read, neighbour)) <= left - 30
    assert all(abs(level + 6.0) <= 0.3 for level in read.levels.peak_dbfs + read.levels.rms_dbfs)
    assert [band.nominal_hz for band in read.bands][:4] == [20, 25, 31.5, 40]
    assert read.bands[-1].nominal_hz == 20000


@codecs
def test_a_low_passed_signal_shows_no_energy_above_its_cut_off(audio_vault) -> None:
    """Defect: the spectrogram or the bands invent energy above a cut-off, or the image's axis stops short of Nyquist.

    This is the question an agent that cannot hear asks of a lossy-looking file.
    """
    from PIL import Image

    rate = 48000
    noise = np.random.default_rng(3).standard_normal(rate * 4) * 0.1
    spectrum = np.fft.rfft(noise)
    spectrum[np.fft.rfftfreq(noise.size, 1 / rate) > 16000] = 0
    path = _write(audio_vault, "lowpass.flac", np.fft.irfft(spectrum, noise.size)[None, :], rate)
    read = audio_read.read_audio(audio_vault, path)
    assert _band(read, 20000)[0] <= -90
    assert _band(read, 12500)[0] >= -45

    image = Image.open(io.BytesIO(read.spectrogram.png)).convert("RGB")
    assert max(image.size) == 1024 and read.spectrogram.nyquist_hz == 24000
    left, top, right, bottom = read.spectrogram.plot
    plot = np.asarray(image)[top:bottom, left:right]

    def row(hz: float) -> int:  # 0 Hz is the bottom row, Nyquist the top
        return round((1 - hz / read.spectrogram.nyquist_hz) * (plot.shape[0] - 1))

    above, below = _luminance(plot[:row(17000)]), _luminance(plot[row(15000):])
    assert above.max() <= _luminance(audio_measure.level_colour(-90))
    assert np.median(below) > _luminance(audio_measure.level_colour(-90))


@codecs
def test_a_mistyped_spectrogram_edge_stays_within_its_bound(audio_vault, monkeypatch) -> None:
    """Defect: an unbounded edge setting, so one extra digit makes every audio read allocate gigabytes."""
    from PIL import Image

    path = _write(audio_vault, "tone.flac", _tone(2.0, 16000, 440.0), 16000)
    monkeypatch.setenv("EVERMATTER_AUDIO_SPECTROGRAM_MAX_SIDE", "40960")
    read = audio_read.read_audio(audio_vault, path)
    assert max(Image.open(io.BytesIO(read.spectrogram.png)).size) <= audio_read.MAX_SPECTROGRAM_EDGE


@codecs
def test_a_file_sampled_at_32_khz_stops_its_bands_below_16_khz(audio_vault) -> None:
    """Defect: a band at or above the Nyquist frequency is reported, as if the file could hold content there."""
    path = _write(audio_vault, "low-rate.flac", _tone(2.0, 32000, 1000.0), 32000)
    read = audio_read.read_audio(audio_vault, path)
    assert read.bands[-1].nominal_hz == 12500
    assert read.spectrogram.nyquist_hz == 16000


@codecs
@pytest.mark.parametrize("name, codec, container_format, lossy, note", [
    ("tone.m4a", "aac", "mp4", True, audio_read.LOSSY_NOTE),
    ("tone.flac", "flac", None, False, audio_read.LOSSLESS_NOTE),
    # WavPack has a lossless and a lossy mode; its descriptor marks both.
    ("tone.mkv", "wavpack", "matroska", "unknown", audio_read.UNKNOWN_LOSS_NOTE),
])
def test_the_reply_says_whether_the_codec_is_lossy(audio_vault, monkeypatch, name, codec, container_format, lossy,
                                                    note) -> None:
    """Defect: a lossy soundtrack's missing high band reads as the recording's own, or a guess passes as a fact."""
    path = _write(audio_vault, name, _tone(2.0, 44100, 1000.0, channels=2), 44100, codec=codec,
                  container_format=container_format)
    mcp = _build_server(monkeypatch)
    result = asyncio.run(mcp.call_tool(
        "inspect_memory", {"operation": "media.audio", "arguments": {"path": path}}, run_middleware=True))
    meta = result.structured_content
    assert (meta["lossy"], meta["lossy_note"]) == (lossy, note)
    assert meta["codec"] == codec and meta["sample_rate"] == 44100 and meta["channels"] == 2


@codecs
def test_the_mcp_audio_read_returns_the_measurement_then_the_spectrogram(audio_vault, monkeypatch) -> None:
    """Defect: the reply hides the effective range, or sends the image in a form a model cannot view."""
    path = _write(audio_vault, "steps.flac", _stepped(90, 8000), 8000)
    monkeypatch.setenv("EVERMATTER_VAULT_LABEL", "Archive")
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    mcp = _build_server(monkeypatch)
    result = asyncio.run(mcp.call_tool(
        "inspect_memory", {"operation": "media.audio", "arguments": {"path": path, "start_sec": 10.0,
                                                                      "end_sec": 200.0}}, run_middleware=True))
    meta = result.structured_content
    assert meta["store"]["label"] == "Archive" and meta["store"]["read_only"] is True
    assert meta["requested"] == {"start_sec": 10.0, "end_sec": 200.0}
    assert meta["effective"] == {"start_sec": 10.0, "end_sec": 70.0}
    assert "first 60 s" in meta["outcome"] and "70" in meta["outcome"]
    assert len(meta["levels"]["peak_dbfs"]) == 1 and all(len(band["dbfs"]) == 1 for band in meta["bands"])
    # This deployment has no signing root: the measurement stays, and the reply says why no link was made.
    assert meta["excerpt"]["status"] == "unavailable" and meta["excerpt"]["reason"]
    text, image = result.content
    assert json.loads(text.text) == meta
    assert image.type == "image" and image.mime_type == "image/png"
    assert base64.b64decode(image.data).startswith(b"\x89PNG")


# ---------------- access and time ----------------


@codecs
def test_a_caller_below_full_release_gets_no_audio(audio_vault, monkeypatch) -> None:
    """Defect: a caller whose access does not cover the original hears it, or learns that it exists."""
    from test_governance_egress import _external, _reset_governance_caches, write_rule, write_scope

    from evermatter.governance.principal import request_scope

    path = _write(audio_vault, "tone.flac", _tone(2.0, 16000, 440.0), 16000)
    write_scope(audio_vault, paths=path.removeprefix("Knowledge Base/"))
    write_rule(audio_vault, ceiling=5)
    _reset_governance_caches()
    with request_scope(_external()), pytest.raises(ValueError, match="^NOT_FOUND"):
        commands_module.op_read_media(audio_vault, media="audio", path=path)

    write_rule(audio_vault, ceiling=6)
    _reset_governance_caches()
    with request_scope(_external()):
        read = commands_module.op_read_media(audio_vault, media="audio", path=path)
    assert read.structured_content["effective"]["end_sec"] == 2.0


@codecs
def test_a_read_at_the_request_deadline_fails_in_the_request_and_leaves_no_thread(audio_vault) -> None:
    """Defect: a read past its deadline keeps decoding, answers a missing file, or leaves work running."""
    import threading

    path = _write(audio_vault, "steps.flac", _stepped(20, 8000), 8000)
    threads = set(threading.enumerate())
    token = request_budget.set_current(request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS))
    try:
        assert _code(lambda: audio_read.read_audio(audio_vault, path)) == "AUDIO_TIMEOUT"
    finally:
        request_budget.reset_current(token)
    assert set(threading.enumerate()) <= threads


# ---------------- an audio hit's move ----------------


def _surface(shape: str):
    from evermatter import capabilities
    from evermatter.public_surface import public_surface

    served = commands_module.product_commands_for("mcp")
    listed = public_surface().listed_names(served) if shape == "public" else tuple(entry.name for entry in served)
    return capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, tool_shape=shape, product_commands=listed,
        contributing_commands=served)


def _audio_move(hit: dict, shape: str = "public") -> dict:
    from evermatter import capabilities, read_next_action

    with capabilities.active_surface(_surface(shape)):
        return read_next_action.move({"hits": [hit]}, search=True)


def _read_arguments(move: dict) -> dict:
    """The `read_media` arguments of a move, in either tool spelling."""
    return move["args"].get("arguments", move["args"])


HIT = {"path": "Podcasts/episode.mp3.md", "media_type": "audio", "media_file": "Podcasts/episode.mp3"}


def test_an_audio_hit_opens_at_its_matched_moment() -> None:
    """Defect: an audio hit with a matched line gets no move, or a move that reads the first minute instead."""
    move = _audio_move({**HIT, "transcript_match_at": "12:30"})

    assert move["state"] == "media_view"
    assert _read_arguments(move) == {"path": HIT["media_file"], "start_sec": 735, "end_sec": 765}
    # It reads, never shows: an agent cannot hear, so the move promises a measurement and a link.
    assert "show" not in move["say"] and "measure" in move["say"]


def test_a_moment_near_the_start_opens_at_zero_and_past_an_hour_reads_its_hours() -> None:
    """Defect: a window that starts before the recording does, or an hour-long match read as minutes."""
    assert {k: v for k, v in _read_arguments(_audio_move({**HIT, "transcript_match_at": "0:05"})).items()
            if k != "path"} == {"start_sec": 0, "end_sec": 20}
    assert _read_arguments(_audio_move({**HIT, "transcript_match_at": "1:02:03"}))["start_sec"] == 3723 - 15


def test_an_audio_hit_without_a_matched_time_keeps_the_plain_call() -> None:
    """Defect: a hit with no moment, or a moment in a form the search never writes, given a window it did not match."""
    for hit in (HIT, {**HIT, "transcript_match_at": "12:75"}):
        assert _read_arguments(_audio_move(hit)) == {"path": HIT["media_file"]}



@pytest.mark.parametrize("shape", ["public", "grouped"])
def test_the_audio_move_keeps_its_say_within_the_bound_in_each_tool_spelling(shape) -> None:
    """Defect: a move over its bound is dropped whole, so the longest spelling would leave audio hits with none."""
    from evermatter import read_next_action

    hit = {**HIT, "media_file": "Podcasts/" + "a" * 200 + ".mp3", "transcript_match_at": "10:00:00"}
    move = _audio_move(hit, shape)

    assert move is not None and len(move["say"]) <= read_next_action.MAX_CHARS
