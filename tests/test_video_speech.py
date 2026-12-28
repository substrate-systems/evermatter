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

from evermatter import (
    extract,
    extraction_parts,
    media_processing,
    originals,
    preserve,
    semantic_segments,
    video_speech,
)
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
        {"timestamp_sec": 730.0, "before_window": True, "speaker": "Speaker A", "text": "This slide shows the shade."},
        {"timestamp_sec": 740.0, "speaker": "Speaker B", "text": "Why is it green?"},
        {"timestamp_sec": 760.0, "speaker": "Speaker A", "text": "The dye was cheap."}]}
    # A line that starts where the window ends belongs to the next window.
    assert _said(video_speech.in_window(vault, VIDEO, None, 730.0)) == [(0.0, "Welcome to the lamp course.")]
    assert _said(video_speech.in_window(vault, VIDEO, 810.0, None)) == [(760.0, "The dye was cheap."), (810.0, "Goodbye.")]


def test_two_lines_of_the_second_at_which_a_window_starts_are_both_in_it(vault: Path) -> None:
    """Defect: times are whole seconds, and the first of two lines at the window's start was left out."""
    _saved(vault, "[12:00] Is it green?\n[12:15] Yes.\n[12:15] It is.\n[12:30] Good.")
    assert _said(video_speech.in_window(vault, VIDEO, 735.0, 745.0)) == [
        (720.0, "Is it green?"), (735.0, "Yes."), (735.0, "It is.")]


def test_a_long_line_before_the_window_leaves_room_for_the_window(vault: Path) -> None:
    _saved(vault, "[0:00] " + "early " * 600 + "end.\n[1:00] The words of the window.")
    earlier, inside = video_speech.in_window(vault, VIDEO, 60.0, 70.0)["spoken"]
    assert earlier["text"].startswith("…") and earlier["text"].endswith("early end.") and len(earlier["text"]) == 500
    assert inside["text"] == "The words of the window."


def test_long_text_under_an_earlier_mark_neither_hides_the_window_nor_answers_for_it(vault: Path) -> None:
    """Defect: the read ended inside the earlier text, so the window looked silent."""
    _saved(vault, "[0:00] " + "chapter " * 5_000 + "\n[1:00] The words of the window.\n[2:00] " + "chapter " * 5_000)
    assert _said(video_speech.in_window(vault, VIDEO, 60.0, 70.0)) == [(60.0, "The words of the window.")]
    assert video_speech.in_window(vault, VIDEO, 600.0, 630.0) == {"spoken": []}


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
        assert [at for at, _text in said] == [*([start - 5.0] if start else []), start, start + 5.0]
        assert said[-2][1].startswith(f"line {int(start)} ")


def test_a_recording_in_which_nobody_speaks_has_no_words_and_not_its_own_marker(vault: Path) -> None:
    """Defect: the text that stands for silence is given as words that somebody said."""
    _saved(vault, extract.NO_SPEECH_DETECTED)
    assert video_speech.in_window(vault, VIDEO, 600.0, 630.0) == {"spoken": []}


def test_times_that_count_from_a_late_sound_say_so(vault: Path) -> None:
    _saved(vault, TALK)
    assert "spoken_note" not in video_speech.in_window(vault, VIDEO, 735.0, 765.0, sound_starts=0.02)
    note = video_speech.in_window(vault, VIDEO, 735.0, 765.0, sound_starts=4.0)["spoken_note"]
    assert note.startswith("The sound starts 4 s into the file")


@pytest.mark.parametrize(("text", "why"), [
    ("Words without any time.", "untimed"), ("", "no_transcript"),
    (extract.ExtractResult(text="", media_type="video", engine="no-audio").sidecar_text, "no_transcript"),
])
def test_a_finished_video_without_timed_words_says_why(vault: Path, text: str, why: str) -> None:
    _saved(vault, text)
    assert video_speech.in_window(vault, VIDEO, 0.0, 30.0) == {"spoken_unavailable": why}


def test_a_video_that_is_still_being_read_does_not_look_silent(vault: Path) -> None:
    _pending(vault)
    assert video_speech.in_window(vault, VIDEO, 0.0, 30.0) == {"spoken_unavailable": "pending"}


def test_a_missing_part_is_named(vault: Path) -> None:
    page = _saved(vault, "\n".join(f"[{n // 60}:{n % 60:02}] " + "word " * 200 for n in range(0, 3_000, 5)))
    extraction_parts.part_path(page, 2).unlink()
    assert video_speech.in_window(vault, VIDEO, 2_900.0, 2_930.0) == {"spoken_unavailable": "unreadable"}
    # A window that the missing part does not reach keeps its words, and one across the gap gives those before it.
    assert [at for at, _text in _said(video_speech.in_window(vault, VIDEO, 10.0, 12.0))] == [5.0, 10.0]
    lines = semantic_segments.parse_timed_lines(preserve.extracted_text(page.read_text(encoding="utf-8")))
    across = video_speech.in_window(vault, VIDEO, lines[-1].ts, 2_930.0)
    assert [line["timestamp_sec"] for line in across["spoken"]] == [lines[-2].ts, lines[-1].ts]
    assert across["spoken_unavailable"] == "unreadable"


@pytest.mark.parametrize("text", [TALK, ""], ids=["with a transcript", "without one"])
@pytest.mark.parametrize("ceiling", [egress.LEVEL_NONE, egress.LEVEL_EXCERPT])
def test_a_reader_below_full_release_cannot_tell_whether_there_are_words(vault: Path, ceiling: int, text: str) -> None:
    _saved(vault, text)
    write_scope(vault, paths="Knowledge Base/Sources/**", name="Sources")
    write_rule(vault, ceiling=ceiling)
    with request_scope(RequestPrincipal(audience_id=EXTERNAL, surface="mcp")):
        assert video_speech.in_window(vault, VIDEO, 735.0, 765.0) == {}
