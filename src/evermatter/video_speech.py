"""The words spoken in a window of a video, for a windowed video read (`keep-every-slide-change`, D2).

The stored transcript only tells where the window starts in it. Every character that is returned comes from the page
reader, so its release, its withheld spans and its record of the release hold here without a second rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import (
    extract,
    extraction_parts,
    originals,
    preserve,
    semantic_segments,
    transcript_passages,
)
from .governance import egress
from .vault import markdown_lf, parse_frontmatter, read_guarded_text

#: The most text of one read.
MOST_CHARS = 2_000
#: The most of it for the end of the line before the window, so that a long one leaves room for the window itself.
_EARLIER_CHARS = 500
#: A longer line before the window is text under a chapter mark, and its time says nothing about the window.
_LONGEST_EARLIER = 4_000
#: A sound that starts this much after the file puts the words visibly out of step with the pictures.
_CLOCK_GAP_SECONDS = 0.5


def in_window(vault_root: Path, video: str, start: float | None, end: float | None, *,
              sound_starts: float = 0.0) -> dict[str, Any]:
    """`spoken`, or `spoken_unavailable` with the reason, for a reader with full release of the video's page.

    Both come when a part of the transcript that the window needs is missing: the lines before it, and the reason.
    A transcript counts from the first sound, so `sound_starts` seconds into the file its times get a note. Every
    other reader gets neither, so the answer does not show whether there is a transcript.
    """
    page = originals.sidecar_key(video)
    if egress.release_level_for(vault_root, page, record=False) != egress.LEVEL_FULL:
        return {}
    try:
        stored = markdown_lf(read_guarded_text(vault_root, Path(vault_root) / page)[0])
        at, timed = _position(vault_root, page, stored, start or 0.0)
        if not timed:
            return {"spoken_unavailable": _why_not(stored)}
        if at is None or preserve.extracted_text(stored).strip() == extract.NO_SPEECH_DETECTED:
            return {"spoken": []}
        text, whole = _released(vault_root, page, at, end)
        lines = semantic_segments.parse_timed_lines(text)
    except OSError:
        return {"spoken_unavailable": "unreadable"}
    except ValueError as refused:
        # The page reader's refusal names no reason here: a page that it withholds reads as one without an answer.
        return {"spoken_unavailable": "unreadable"} if str(refused).startswith("PART_MISSING") else {}
    current = max((index for index, line in enumerate(lines) if line.ts < (start or 0.0)), default=0)
    shown = _shown([line for line in lines[current:] if end is None or line.ts < end], start or 0.0)
    if not whole and not shown.get("spoken_truncated"):
        shown = {**(shown if shown["spoken"] else {}), "spoken_unavailable": "unreadable"}
    if shown.get("spoken") and sound_starts >= _CLOCK_GAP_SECONDS:
        shown["spoken_note"] = (f"The sound starts {sound_starts:g} s into the file, and these times count from the "
                                "sound: each line is heard that much later than its time says.")
    return shown


def _position(vault_root: Path, page: str, stored: str, start: float) -> tuple[int | None, bool]:
    """Where the words for a window from `start` begin in the text that the page reader counts, and whether any line has
    a time. They begin at the line before the window or at its own first line; None when neither comes."""
    frontmatter, body, _ = parse_frontmatter(stored)
    texts = extraction_parts.iter_texts(vault_root, Path(vault_root) / page, stored)
    if extraction_parts.count_of(frontmatter) == 1:
        whole = preserve.extracted_text(body)
        one = transcript_passages.source_text(body, media_sidecar=True)
        if transcript_passages.is_transcript(one):
            texts = iter([one])
        elif len(whole) <= extraction_parts.WINDOW_CHARS:  # The page reader opens this page only as a whole.
            return 0, bool(transcript_passages.timed_lines(whole))
    before, earlier = 0, None
    for text in texts:
        for low, _high, timestamp in transcript_passages.timed_lines(text):
            if timestamp >= start:
                own = before + low
                return own if earlier is None or own - earlier > _LONGEST_EARLIER else earlier, True
            earlier = before + low
        before += len(text)
    if earlier is None:
        return None, False
    return None if before - earlier > _LONGEST_EARLIER else earlier, True


def _released(vault_root: Path, page: str, at: int, end: float | None) -> tuple[str, bool]:
    """The text from `at` as the page reader releases it, up to a line at `end` or past what one read shows, and
    whether no part of it is missing."""
    from .commands import read_memory_stored

    text, offset = "", at
    while True:
        try:
            read = read_memory_stored(vault_root, page, offset=offset, follow_corrections=False)
        except ValueError as refused:
            if text and str(refused).startswith("PART_MISSING"):
                return text, False
            raise
        window = read.get("window")
        body = read.get("body") or ""
        text += body if window else preserve.extracted_text(body)
        offset = window["next_offset"] if window else None
        # Withheld text can empty a part, so the length decides only over what is left.
        if offset is None or len(text) > _LONGEST_EARLIER + 2 * MOST_CHARS or (
                end is not None and any(time >= end for _low, _high, time in transcript_passages.timed_lines(text))):
            return text, True


def _shown(lines: list[semantic_segments.TimedLine], start: float) -> dict[str, Any]:
    spoken: list[dict[str, Any]] = []
    left = MOST_CHARS
    for line in lines:
        text = line.text
        if text and left <= 0:
            return {"spoken": spoken, "spoken_truncated": True}
        earlier = line.ts < start
        if earlier and len(text) > _LONGEST_EARLIER:
            continue
        if earlier and len(text) > _EARLIER_CHARS:
            text = "…" + text[1 - _EARLIER_CHARS:]
        if text:
            # Only the start of a line is stored, so an earlier one may have ended before the window.
            spoken.append({"timestamp_sec": line.ts, **({"before_window": True} if earlier else {}),
                           **({"speaker": line.speaker} if line.speaker else {}), "text": text[:left]})
        left -= len(text)
    return {"spoken": spoken, **({"spoken_truncated": True} if left < 0 else {})}


def _why_not(stored: str) -> str:
    """The page's own state. The processing status calls a finished video without speech unknown."""
    words = preserve.extracted_text(stored).strip()
    # A page from before processing states were recorded holds none beside its text.
    state = str(parse_frontmatter(stored)[0].get("processing_state") or ("completed" if words else "unknown"))
    if state != "completed":
        return state
    return "untimed" if words and words != extract.NO_TEXT_DETECTED else "no_transcript"
