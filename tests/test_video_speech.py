"""The words that a windowed video read returns beside its pictures (`keep-every-slide-change`, D2).

The pages are real ones, written by the real extraction, and the real page reader releases them. Every word is invented.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_governance_egress import (  # noqa: F401
    EXTERNAL,
    _clear_governance_caches,
    write_rule,
    write_scope,
)

from evermatter import extraction_parts, media_processing, originals, preserve, video_speech
from evermatter.governance import egress
from evermatter.governance.principal import RequestPrincipal, request_scope

VIDEO = "Knowledge Base/Sources/talk.mp4"
TALK = (
    "[0:00] [Speaker A]: Welcome to the lamp course.\n[12:10] [Speaker A]: This slide shows the shade.\n"
    "[12:20] [Speaker B]: Why is it green?\n[12:40] [Speaker A]: The dye was cheap.\n[13:30] Goodbye."
)


def _pending(vault: Path) -> Path:
    video = vault / VIDEO
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"\x00invented-mp4")
    media_processing.reconcile_media(vault, video, explicit=False)
    return originals.sidecar_path(video)


def _saved(vault: Path, text: str) -> Path:
    page = _pending(vault)
    preserve.update_sidecar_extraction(vault, page, text=text, engine="whisper:invented")
    return page


def _said(reply: dict) -> list[tuple[float, str]]:
    return [(line["timestamp_sec"], line["text"]) for line in reply["spoken"]]


def test_a_window_returns_its_lines_and_the_one_in_progress_at_its_start(vault: Path) -> None:
    _saved(vault, TALK)
    reply = video_speech.in_window(vault, VIDEO, 735.0, 765.0)
    assert reply == {"spoken": [
        {"timestamp_sec": 730.0, "speaker": "Speaker A", "text": "This slide shows the shade."},
        {"timestamp_sec": 740.0, "speaker": "Speaker B", "text": "Why is it green?"},
        {"timestamp_sec": 760.0, "speaker": "Speaker A", "text": "The dye was cheap."}]}
    # A line that starts where the window ends belongs to the next window.
    assert _said(video_speech.in_window(vault, VIDEO, None, 730.0)) == [(0.0, "Welcome to the lamp course.")]
    assert _said(video_speech.in_window(vault, VIDEO, 810.0, None)) == [(810.0, "Goodbye.")]


def test_a_window_before_the_first_word_is_empty_and_not_unavailable(vault: Path) -> None:
    _saved(vault, "[2:00] First.\n[2:10] Second.")
    assert video_speech.in_window(vault, VIDEO, 0.0, 60.0) == {"spoken": []}


def test_a_long_window_is_cut_and_says_so(vault: Path) -> None:
    _saved(vault, "\n".join(f"[0:{second:02}] " + f"w{second} " * 40 for second in range(59)))
    reply = video_speech.in_window(vault, VIDEO, 0.0, 59.0)
    assert reply["spoken_truncated"] is True
    assert sum(len(line["text"]) for line in reply["spoken"]) == video_speech.MOST_CHARS


def test_a_moment_late_in_a_transcript_with_part_pages_is_found(vault: Path) -> None:
    """Defect: the page itself holds only the first part, so the end of a long video reads as silent."""
    lines = [f"[{n // 3600}:{n % 3600 // 60:02}:{n % 60:02}] line {n} " + "word " * 40 for n in range(0, 14_400, 5)]
    page = _saved(vault, "\n".join(lines))
    assert extraction_parts.part_path(page, 2).is_file()
    for start in (0.0, 7_000.0, 14_390.0):
        said = _said(video_speech.in_window(vault, VIDEO, start, start + 10.0))
        assert [at for at, _text in said] == [start, start + 5.0]
        assert said[0][1].startswith(f"line {int(start)} ")


@pytest.mark.parametrize(("text", "why"), [("Words without any time.", "untimed"), ("", "no_transcript")])
def test_a_finished_video_without_timed_words_says_why(vault: Path, text: str, why: str) -> None:
    _saved(vault, text)
    assert video_speech.in_window(vault, VIDEO, 0.0, 30.0) == {"spoken_unavailable": why}


def test_a_video_that_is_still_being_read_does_not_look_silent(vault: Path) -> None:
    _pending(vault)
    assert video_speech.in_window(vault, VIDEO, 0.0, 30.0) == {"spoken_unavailable": "pending"}


def test_a_missing_part_is_named(vault: Path) -> None:
    page = _saved(vault, "\n".join(f"[{n // 60}:{n % 60:02}] " + "word " * 400 for n in range(0, 3_000, 5)))
    extraction_parts.part_path(page, 2).unlink()
    assert video_speech.in_window(vault, VIDEO, 2_900.0, 2_930.0) == {"spoken_unavailable": "unreadable"}


@pytest.mark.parametrize("text", [TALK, ""], ids=["with a transcript", "without one"])
@pytest.mark.parametrize("ceiling", [egress.LEVEL_NONE, egress.LEVEL_EXCERPT])
def test_a_reader_below_full_release_cannot_tell_whether_there_are_words(vault: Path, ceiling: int, text: str) -> None:
    _saved(vault, text)
    write_scope(vault, paths="Knowledge Base/Sources/**", name="Sources")
    write_rule(vault, ceiling=ceiling)
    with request_scope(RequestPrincipal(audience_id=EXTERNAL, surface="mcp")):
        assert video_speech.in_window(vault, VIDEO, 735.0, 765.0) == {}
