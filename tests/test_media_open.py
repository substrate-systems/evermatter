"""Opening a media file to read: the file itself is read, and nothing that its text names is opened."""

from __future__ import annotations

import ast
import io
from pathlib import Path

import pytest

import evermatter
from evermatter import audio_read

av = pytest.importorskip("av")

SESSION = (b"v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=clip\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
           b"m=audio 40560 RTP/AVP 0\r\n")
PACKAGE = Path(evermatter.__file__).parent


def _tone(path: Path) -> Path:
    with av.open(str(path), "w", format="wav") as container:
        stream = container.add_stream("pcm_s16le", rate=8000, layout="mono")
        frame = av.AudioFrame(format="s16", layout="mono", samples=8000)
        frame.rate, frame.pts = 8000, 0
        frame.planes[0].update(bytes(16000))
        container.mux(stream.encode(frame))
    return path


def _playlist(folder: Path) -> Path:
    """A text file with a video's name, whose text names the recording beside it."""
    _tone(folder / "beside.wav")
    path = folder / "clip.mp4"
    path.write_bytes(b"ffconcat version 1.0\nfile beside.wav\n")
    return path


@pytest.mark.parametrize("held", [False, True], ids=["path", "open file"])
def test_an_ordinary_file_opens(tmp_path, held):
    from evermatter import media_open

    path = _tone(tmp_path / "a tone: 100%d.wav")
    with open(path, "rb") as stream, media_open.open_media(stream if held else path) as container:
        assert sum(frame.samples for frame in container.decode(audio=0)) == 8000


def test_a_session_description_with_a_video_name_is_refused_and_starts_no_protocol(tmp_path, request):
    from evermatter import media_open

    level = av.logging.get_level()
    request.addfinalizer(lambda: av.logging.set_level(level))
    av.logging.set_level(av.logging.ERROR)

    path = tmp_path / "clip.mp4"
    path.write_bytes(SESSION)
    for source in (path, io.BytesIO(SESSION)):
        with pytest.raises(av.error.FFmpegError) as refused:
            with media_open.open_media(source):
                pass
        # FFmpeg names the protocol that it did not start, before it makes that protocol's socket.
        assert "not on whitelist" in str(refused.value.log)


def _openers():
    from evermatter import (
        capture_metadata,
        embeddings,
        extract,
        frame_decode,
        link_save,
        media_preview_child,
        onnx_asr_runtime,
        speech_attach,
        speech_tracks,
        transcript_match,
    )

    def timeline(path):
        with path.open("rb") as stream, frame_decode.open_timeline(stream):
            pass

    def held(read, *args):
        def call(path):
            with path.open("rb") as stream:
                return read(stream, *args)
        return call

    return {
        "audio_read": (held(audio_read.decode_range, 0.0, 0.5), "raises"),
        "capture_metadata": (capture_metadata._read_video, "raises"),
        "embeddings sample": (embeddings._sample_video_keyframes, "raises"),
        "embeddings scenes": (embeddings._iter_iframe_metrics, "raises"),
        "embeddings frames": (lambda path: embeddings._decode_frames_at(path, [0.0]), "raises"),
        "extract probe": (extract._diarizer_timeout, 900.0),
        "frame_decode": (timeline, "raises"),
        "link_save": (lambda path: link_save._remux_to_mp4(path, path.with_name("out.mp4")), "raises"),
        "media_preview_child": (held(media_preview_child._video_poster, 100_000), "raises"),
        "onnx_asr_runtime": (lambda path: onnx_asr_runtime.decode_audio(path, 16000), "raises"),
        "speech_attach": (speech_attach.container_duration, None),
        "speech_tracks": (speech_tracks._container_facts, ([], {}, None)),
        "transcript_match": (lambda path: transcript_match._read_windows(path, 0.0), "raises"),
    }


@pytest.mark.parametrize("name", [
    "audio_read", "capture_metadata", "embeddings sample", "embeddings scenes", "embeddings frames", "extract probe",
    "frame_decode", "link_save", "media_preview_child", "onnx_asr_runtime", "speech_attach", "speech_tracks",
    "transcript_match",
])
def test_every_reader_opens_only_the_file_it_was_given(tmp_path, monkeypatch, name):
    if name == "link_save":
        pytest.importorskip("yt_dlp")
    read, expected = _openers()[name]
    path = _playlist(tmp_path)
    if expected == "raises":
        with pytest.raises((av.error.FFmpegError, audio_read.AudioReadError)):
            read(path)
    else:
        assert read(path) == expected


def test_no_module_opens_a_media_file_past_the_shared_reader():
    """A new reader that called PyAV itself, or a library that does, would open what the file's text names."""
    found = []
    for module in PACKAGE.rglob("*.py"):
        # The sidecar runs in its own environment without this package, on a file the service opened before it.
        if module.name == "media_open.py" or "_sidecars" in module.parts:
            continue
        for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "open"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "av"
                    and not any(isinstance(arg, ast.Constant) and arg.value == "w" for arg in node.args)):
                found.append(f"{module.name}:{node.lineno}")
            if isinstance(node, ast.ImportFrom) and node.module == "faster_whisper.audio":
                found.append(f"{module.name}:{node.lineno}")
    assert found == []
