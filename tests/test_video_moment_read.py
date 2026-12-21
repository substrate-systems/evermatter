"""A video hit opens at its moment, and a windowed video read returns what was said there (keep-every-slide-change D1, D2).

The recording's page is attached through the door, as an agent does, so the lines and part pages are the stored ones.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from test_audio_read import _read_arguments, _surface
from test_dataset_value_search import _as_external

from evermatter import (
    capabilities,
    cloud_cell,
    commands,
    preserve,
    read_next_action,
    speech_attach,
    video_frames,
)
from evermatter.governance import egress
from evermatter.governance.principal import request_scope

PAYLOAD = b"fake video bytes, no container"
VIDEO = "Knowledge Base/Evidence/Video/standup.mp4"
HIT = {"path": VIDEO + ".md", "media_type": "video", "media_file": VIDEO}


def _video_move(hit: dict, *, picture_search: bool = False, shape: str = "public") -> dict:
    packet = {"hits": [hit], **({"picture_search": True} if picture_search else {})}
    with capabilities.active_surface(_surface(shape)):
        return read_next_action.move(packet, search=True)


def test_a_video_hit_opens_around_its_speech_and_a_picture_search_around_its_picture_match() -> None:
    """Defect: a video hit reads the whole video, or a picture search centers on speech the person never described."""
    hit = {**HIT, "transcript_match_at": "12:30", "clip_match_at": "3:00", "scene_match_at": "2:58"}

    assert _read_arguments(_video_move(hit)) == {"path": VIDEO, "start_sec": 735, "end_sec": 765, "max_frames": 4}
    assert _read_arguments(_video_move(hit, picture_search=True))["start_sec"] == 165
    # A frame match alone names the shown frame's time.
    assert _read_arguments(_video_move({**HIT, "scene_match_at": "0:40"}))["start_sec"] == 25
    assert _read_arguments(_video_move(HIT)) == {"path": VIDEO}


@pytest.mark.parametrize("shape", ["public", "grouped"])
def test_the_video_move_keeps_its_say_within_the_bound_in_each_tool_spelling(shape) -> None:
    """Defect: a move over its bound is dropped whole, so the longest spelling would leave video hits with none."""
    hit = {**HIT, "media_file": "Video/" + "a" * 200 + ".mp4", "transcript_match_at": "10:00:00"}
    move = _video_move(hit, shape=shape)

    assert move is not None and len(move["say"]) <= read_next_action.MAX_CHARS
    assert "each side of its matched time" in move["say"]


def test_a_search_restricted_to_pictures_says_so_also_from_the_hot_cache(vault: Path) -> None:
    """Defect: the move cannot tell a picture search, or a cached answer drops the flag the first one carried."""
    photo = vault / "Knowledge Base/Evidence/Test/whiteboard.jpg"
    photo.parent.mkdir(parents=True, exist_ok=True)
    photo.write_bytes(b"\xff\xd8x")
    photo.with_name("whiteboard.jpg.md").write_text(
        "---\ntype: source\nsource_type: other\ncaptured: 2026-07-01\nmedia_type: image\n"
        "evidence_file: Knowledge Base/Evidence/Test/whiteboard.jpg\nextracted_by: tesseract\n---\n\n"
        "# Evidence: whiteboard.jpg\n\n## Extracted text\n\narchitecture sketch\n",
        encoding="utf-8",
    )
    for _ in range(2):
        restricted = commands.op_find(vault, query="architecture sketch", mode="keyword", file_types=["image"])
        assert isinstance(restricted, dict) and restricted["picture_search"] is True
    assert isinstance(commands.op_find(vault, query="architecture sketch", mode="keyword"), list)


@pytest.fixture(autouse=True)
def _states_its_duration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(speech_attach, "container_duration", lambda _path: 600.0)


def _recording(vault: Path, segments: list[dict] | None) -> Path:
    """A video whose page is queued for processing, and holds `segments` once they are attached."""
    binary = vault / VIDEO
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(PAYLOAD)
    commands.op_process_media(vault, path=VIDEO, operation="process")
    if segments is not None:
        commands.op_process_media(
            vault, path=VIDEO, operation="attach-speech", binary_sha256=hashlib.sha256(PAYLOAD).hexdigest(),
            binary_size=len(PAYLOAD), segments=segments, engine="whisper",
        )
    return binary.with_name(binary.name + ".md")


def _talk(count: int, *, every: float = 3.0, words: str = "of a long talk") -> list[dict]:
    return [{"start": n * every, "end": n * every + 2, "text": f"Line {n} {words}."} for n in range(count)]


def _read(vault: Path, monkeypatch, **window) -> dict:
    frames = video_frames.FramesResult(
        path=VIDEO, duration_sec=600.0, frames=[video_frames.Frame(timestamp_sec=31.0, jpeg=b"\xff\xd8AA")],
        candidates=1, dedup_dropped=0, max_frames_effective=4, max_side_effective=768,
    )

    class _Canned:
        VideoFramesError = video_frames.VideoFramesError

        @staticmethod
        def get_frames(*_args, **_kwargs):
            return frames

    monkeypatch.setattr(commands, "_video_frames_module", lambda: _Canned)
    return commands._video_frames_result(vault, VIDEO, max_frames=4, max_side=None, **window).structured_content


def test_a_windowed_read_returns_the_lines_said_there_from_the_part_page_that_holds_them(vault, monkeypatch):
    """Defect: the read shows the slide without the words said over it, or reads only the page's first part."""
    monkeypatch.setattr(preserve, "_MAX_EXTRACT_BYTES", 600)
    page = _recording(vault, _talk(40))
    assert "Line 31 " not in page.read_text(encoding="utf-8")  # the window's lines sit on a later part page

    meta = _read(vault, monkeypatch, start_sec=91.0, end_sec=100.0)

    # The line in progress at 91 s started at 90 s; the next line after 99 s starts after the window.
    assert [(line["timestamp_sec"], line["text"]) for line in meta["spoken"]] == [
        (90.0, "Line 30 of a long talk."), (93.0, "Line 31 of a long talk."),
        (96.0, "Line 32 of a long talk."), (99.0, "Line 33 of a long talk."),
    ]
    assert "spoken_truncated" not in meta
    # A window that starts on a line takes no line before it, and a read without a window says nothing of speech.
    assert _read(vault, monkeypatch, start_sec=90.0, end_sec=94.0)["spoken"][0]["timestamp_sec"] == 90.0
    assert "spoken" not in _read(vault, monkeypatch, start_sec=None, end_sec=None)
    # A Cloud cell's speech keeps its own contract, so its video read is unchanged.
    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda *_args: True)
    assert "spoken" not in _read(vault, monkeypatch, start_sec=91.0, end_sec=100.0)


def test_a_long_window_is_cut_and_says_so(vault, monkeypatch):
    _recording(vault, _talk(30, words="x" * 200))

    meta = _read(vault, monkeypatch, start_sec=0.0, end_sec=None)

    assert sum(len(line["text"]) for line in meta["spoken"]) == commands.SPOKEN_MAX_CHARS
    assert meta["spoken_truncated"] is True


def test_a_page_without_timed_lines_says_why_it_has_none(vault, monkeypatch):
    """Defect: a recording without a transcript, still processing, failed or untimed reads as a window in which
    nobody spoke."""
    (vault / VIDEO).parent.mkdir(parents=True, exist_ok=True)
    (vault / VIDEO).write_bytes(PAYLOAD)
    assert _read(vault, monkeypatch, start_sec=0.0, end_sec=30.0)["spoken_unavailable"] == "no_transcript"
    (vault / VIDEO).unlink()
    page = _recording(vault, None)
    assert _read(vault, monkeypatch, start_sec=0.0, end_sec=30.0)["spoken_unavailable"] == "pending"
    pending = page.read_text(encoding="utf-8")
    assert "processing_state: pending" in pending
    page.write_text(pending.replace("processing_state: pending", "processing_state: failed"), encoding="utf-8")
    assert _read(vault, monkeypatch, start_sec=0.0, end_sec=30.0)["spoken_unavailable"] == "failed"
    page.unlink()
    (vault / VIDEO).unlink()
    page = _recording(vault, _talk(3))
    untimed = page.read_text(encoding="utf-8")
    for stamp in ("[0:00] ", "[0:03] ", "[0:06] "):
        untimed = untimed.replace(stamp, "")
    page.write_text(untimed, encoding="utf-8")

    assert _read(vault, monkeypatch, start_sec=0.0, end_sec=30.0)["spoken_unavailable"] == "untimed"


@pytest.mark.parametrize("ceiling", [egress.LEVEL_EXCERPT, egress.LEVEL_NONE])
@pytest.mark.parametrize("transcript", [True, False])
def test_a_reader_below_full_release_of_the_page_learns_nothing_of_its_speech(vault, ceiling, transcript):
    """Defect: a window of speech past the excerpt a reader may see, or a field that tells them a transcript exists."""
    _recording(vault, _talk(5) if transcript else None)
    reader = _as_external(vault, selector='paths: ["Evidence/**"]', ceiling=ceiling)

    with request_scope(reader):
        assert commands._spoken_in_window(vault, VIDEO, 0.0, 30.0) == {}


def test_an_exact_v4_vault_gives_its_owner_the_lines_said_in_the_window(tmp_path, monkeypatch):
    """Defect: a vault whose governance store is schema v4 reads speech past another gate, so its owner gets no
    lines, or an error, where the same page in another vault shows them."""
    import time

    from test_governance_active_tuple import _configure_custody, _documents, _write_workspace
    from test_governance_active_tuple import _migrate_with_empty_projection_catalog as migrate

    from evermatter import scene_frames
    from evermatter.governance.principal import owner_principal

    now = int(time.time())
    vault = tmp_path / "vault"
    _write_workspace(vault, _documents(ceiling=2))
    migration = migrate(vault, now=now)
    _configure_custody(
        monkeypatch, tmp_path / "custody", activation_epoch=1,
        activation_state_digest=migration.activation_state_digest, now=now,
    )
    assert scene_frames.picture_sample_capacity(vault, strict=True) is not None  # the vault is exact-v4

    with request_scope(owner_principal()):
        _recording(vault, _talk(5))
        meta = _read(vault, monkeypatch, start_sec=7.0, end_sec=9.0)

    assert [(line["timestamp_sec"], line["text"]) for line in meta["spoken"]] == [(6.0, "Line 2 of a long talk.")]
