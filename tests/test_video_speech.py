"""The words that a windowed video read returns beside its pictures (`keep-every-slide-change`, D2).

The pages are real ones, written by the real extraction, and the real page reader releases them. Every word is invented.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_governance_egress import (  # noqa: F401
    EXTERNAL,
    _clear_governance_caches,
    write_rule,
    write_scope,
)

from evermatter import (
    commands,
    extract,
    extraction_parts,
    media_processing,
    originals,
    page_names,
    preserve,
    request_budget,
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


@pytest.mark.parametrize("words", [600, 8_000], ids=["in one read of the page", "longer than one read"])
def test_a_long_line_before_the_window_comes_as_the_call_that_reads_it(vault: Path, words: int) -> None:
    """Defect: the read ended inside the earlier line, or gave its end as if it were said at the window's start."""
    page = _saved(vault, "[0:00] " + "early " * words + "\n[1:00] The words of the window.\n[2:00] " + "later " * 8_000)
    long, inside = video_speech.in_window(vault, VIDEO, 60.0, 70.0)["spoken"]
    assert (long["timestamp_sec"], long["before_window"]) == (0.0, True) and "text" not in long
    assert page.name in long["read_with"] and "offset" not in long["read_with"]
    assert inside == {"timestamp_sec": 60.0, "text": "The words of the window."}
    # A window inside one long turn names the turn, and does not look silent.
    (turn,) = video_speech.in_window(vault, VIDEO, 600.0, 630.0)["spoken"]
    assert turn["timestamp_sec"] == 120.0 and "text" not in turn and "offset=" in turn["read_with"]


def test_without_a_line_the_answer_claims_nothing(vault: Path) -> None:
    """Defect: a recording with one time per speaker turn was reported as one in which nobody speaks."""
    _pending(vault)
    assert video_speech.in_window(vault, VIDEO, 0.0, 30.0) == {}
    for text in ("[2:00] First.\n[2:10] Second.", "Words without any time.", "",
                 f"[0:00] {extract.NO_SPEECH_DETECTED}",
                 extract.ExtractResult(text="", media_type="video", engine="no-audio").sidecar_text):
        _saved(vault, text)
        assert video_speech.in_window(vault, VIDEO, 0.0, 30.0) == {}


def test_a_long_window_is_cut_and_says_so(vault: Path) -> None:
    # Each line holds the same words of its own, and the page's reader would give no more of them in one read.
    _saved(vault, "\n".join(f"[0:{second:02}] " + f"w{second} " * 400 for second in range(59)))
    reply = video_speech.in_window(vault, VIDEO, 0.0, 59.0)
    assert reply["spoken_truncated"] is True
    assert video_speech.MOST_CHARS - 2_500 <= len(json.dumps(reply["spoken"])) <= video_speech.MOST_CHARS + 200
    assert reply["spoken_next_sec"] == reply["spoken"][-1]["timestamp_sec"] + 1
    # Each read goes on at the first line that the one before left out, until every word was given.
    heard = {line["timestamp_sec"]: line["text"] for line in reply["spoken"]}
    while (at := reply.get("spoken_next_sec")) is not None:
        reply = video_speech.in_window(vault, VIDEO, at, 59.0)
        heard |= {line["timestamp_sec"]: line["text"] for line in reply["spoken"] if "text" in line}
    assert "spoken_truncated" not in reply
    assert heard == {float(second): " ".join([f"w{second}"] * 400) for second in range(59)}


@pytest.mark.parametrize("before", ["", "[0:00] Hello.\n"], ids=["at the start", "after a short line"])
def test_a_line_longer_than_a_read_leads_to_the_page_that_goes_on_there(vault: Path, before: str) -> None:
    """Defect: the next read went on at the line after the long one, and nothing said where the rest of it stands."""
    _saved(vault, before + "[1:00] " + "long " * 8_000 + "\n[45:00] The end.")
    reply = video_speech.in_window(vault, VIDEO, 0.0, 3_600.0)
    if before:
        assert _said(reply) == [(0.0, "Hello.")] and reply["spoken_next_sec"] == 60.0
        reply = video_speech.in_window(vault, VIDEO, 60.0, 3_600.0)
    long = reply["spoken"][-1]
    assert reply["spoken_truncated"] is True and "spoken_next_sec" not in reply
    assert long["timestamp_sec"] == 60.0 and long["text"].startswith("long long") and "read_memory" in long["read_with"]
    assert ("offset" in long["read_with"]) is bool(before)
    assert video_speech.in_window(vault, VIDEO, 2_700.0, 3_600.0)["spoken"][-1] == {"timestamp_sec": 2_700.0, "text": "The end."}


def test_the_first_line_of_a_window_comes_whole_when_it_fits_a_read(vault: Path) -> None:
    """Defect: beside the earlier line it did not fit, and the read lost every word."""
    long = "w" + " word" * 6_540  # fits, and leaves no room for the next line
    _saved(vault, f"[0:00] {'early ' * 80}\n[1:00] {long}\n[2:00] The end.")
    reply = video_speech.in_window(vault, VIDEO, 60.0, 180.0)
    assert _said(reply)[1:] == [(60.0, long)] and reply["spoken_next_sec"] == 120.0


def test_more_lines_of_one_second_than_fit_lead_to_the_page(vault: Path) -> None:
    _saved(vault, "\n".join("[0:00] " + f"w{line} " * 400 for line in range(40)))
    reply = video_speech.in_window(vault, VIDEO, 0.0, 30.0)
    assert reply["spoken_truncated"] is True and "spoken_next_sec" not in reply and "read_memory" in reply["read_with"]


def test_a_minute_of_fast_speech_comes_whole(vault: Path) -> None:
    """Defect: the words beside the pictures ended after about two minutes of talk, and nothing said how to go on."""
    _saved(vault, "\n".join(f"[{second // 60}:{second % 60:02}] " + "word " * 15 for second in range(0, 600, 5)))
    reply = video_speech.in_window(vault, VIDEO, 0.0, 600.0)
    assert len(reply["spoken"]) == 120 and "spoken_truncated" not in reply


def test_a_moment_late_in_a_transcript_with_part_pages_is_found(vault: Path) -> None:
    """Defect: the page itself holds only the first part, so the end of a long video reads as silent."""
    lines = [f"[{n // 3600}:{n % 3600 // 60:02}:{n % 60:02}] line {n} " + "word " * 40 for n in range(0, 14_400, 5)]
    page = _saved(vault, "\n".join(lines))
    assert extraction_parts.part_path(page, 2).is_file()
    for start in (0.0, 7_000.0, 14_390.0):
        said = _said(video_speech.in_window(vault, VIDEO, start, start + 10.0))
        assert [at for at, _text in said] == [*([start - 5.0] if start else []), start, start + 5.0]
        assert said[-2][1].startswith(f"line {int(start)} ")


def test_many_short_lines_across_part_pages_are_marked_as_cut(vault: Path) -> None:
    """Defect: the read stopped at a length that counts the times and names, and called the shown lines all of them."""
    page = _saved(vault, "\n".join(
        f"[{n // 3600}:{n % 3600 // 60:02}:{n % 60:02}] [Speaker A]: Yeah, I think so." for n in range(0, 36_000, 2)))
    last = semantic_segments.parse_timed_lines(preserve.extracted_text(page.read_text(encoding="utf-8")))[-1].ts
    for start in (600.0, last - 100.0):
        reply = video_speech.in_window(vault, VIDEO, start, start + 3_600.0)
        # The times and the names count as well, so many short lines do not make a reply that is far longer.
        size = sum(len(json.dumps(line)) for line in reply["spoken"])
        assert video_speech.MOST_CHARS - 200 <= size <= video_speech.MOST_CHARS + 200 and reply["spoken_truncated"] is True
        assert reply["spoken_next_sec"] == reply["spoken"][-1]["timestamp_sec"] + 2
        short = video_speech.in_window(vault, VIDEO, start, start + 180.0)
        assert len(short["spoken"]) == 91 and "spoken_truncated" not in short


@pytest.mark.parametrize("failure", ["time", "stopped", "line"])
def test_no_failure_of_the_words_reaches_the_pictures(vault: Path, monkeypatch, failure: str) -> None:
    """Defect: a page lookup without time left, or a line with an absurd hour, failed the whole read of the video."""
    _saved(vault, TALK if failure != "line" else f"[0:01] Hello.\n[{'9' * 400}:00:00] Goodbye.")
    if failure != "line":
        def late(*_args, **_kwargs):
            raise page_names.PageLookupDeadline() if failure == "time" else request_budget.ReadBudgetExhausted()
        monkeypatch.setattr(commands, "read_memory_stored", late)
    reply = video_speech.in_window(vault, VIDEO, 0.0, 30.0)
    assert reply == {} or [line["text"] for line in reply["spoken"]] == ["Hello."]


def test_the_words_do_not_start_in_the_time_that_the_pictures_need_to_arrive(vault: Path, monkeypatch) -> None:
    _saved(vault, TALK)
    monkeypatch.setattr(video_speech, "_in_window", lambda *_args: {"spoken": [{"timestamp_sec": 0.0, "text": "Hi."}]})
    for seconds, spoken in ((request_budget.DELIVERY_RESERVE_SECONDS - 1, False), (30.0, True)):
        token = request_budget.set_current(request_budget.RequestBudget(seconds=seconds))
        try:
            assert ("spoken" in video_speech.in_window(vault, VIDEO, 0.0, 30.0)) is spoken
        finally:
            request_budget.reset_current(token)


def test_a_missing_part_leaves_no_old_line_and_marks_a_cut(vault: Path) -> None:
    page = _saved(vault, "\n".join(f"[{n // 60}:{n % 60:02}] " + "word " * 80 for n in range(3_000)))
    extraction_parts.part_path(page, 2).unlink()
    assert video_speech.in_window(vault, VIDEO, 2_900.0, 2_930.0) == {}
    assert [at for at, _text in _said(video_speech.in_window(vault, VIDEO, 10.0, 12.0))] == [9.0, 10.0, 11.0]
    lines = semantic_segments.parse_timed_lines(preserve.extracted_text(page.read_text(encoding="utf-8")))
    across = video_speech.in_window(vault, VIDEO, lines[-1].ts, 2_930.0)
    assert [line["timestamp_sec"] for line in across["spoken"]] == [lines[-2].ts, lines[-1].ts]
    assert across["spoken_truncated"] is True


@pytest.mark.parametrize("text", [TALK, ""], ids=["with a transcript", "without one"])
@pytest.mark.parametrize("ceiling", [egress.LEVEL_NONE, egress.LEVEL_EXCERPT])
def test_a_reader_below_full_release_cannot_tell_whether_there_are_words(vault: Path, ceiling: int, text: str) -> None:
    _saved(vault, text)
    write_scope(vault, paths="Knowledge Base/Sources/**", name="Sources")
    write_rule(vault, ceiling=ceiling)
    with request_scope(RequestPrincipal(audience_id=EXTERNAL, surface="mcp")):
        assert video_speech.in_window(vault, VIDEO, 735.0, 765.0) == {}
