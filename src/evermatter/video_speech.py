"""The words spoken in a window of a video, for a windowed video read (`keep-every-slide-change`, D2).

The stored transcript only tells where the window starts in it. Every character that is returned comes from the page
reader, so its release, its withheld spans and its record of the release hold here without a second rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import (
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


def in_window(vault_root: Path, video: str, start: float | None, end: float | None) -> dict[str, Any]:
    """`spoken`, or `spoken_unavailable` with the reason, for a reader with full release of the video's page.

    Every other reader gets neither, so the answer does not show whether there is a transcript.
    """
    page = originals.sidecar_key(video)
    if egress.release_level_for(vault_root, page, record=False) != egress.LEVEL_FULL:
        return {}
    try:
        stored = markdown_lf(read_guarded_text(vault_root, Path(vault_root) / page)[0])
        at, timed = _position(vault_root, page, stored, start or 0.0)
        if not timed:
            return {"spoken_unavailable": _why_not(stored)}
        lines = semantic_segments.parse_timed_lines(_released(vault_root, page, at, end))
    except OSError:
        return {"spoken_unavailable": "unreadable"}
    except ValueError as refused:
        # The page reader's refusal names no reason here: a page that it withholds reads as one without an answer.
        return {"spoken_unavailable": "unreadable"} if str(refused).startswith("PART_MISSING") else {}
    current = max((index for index, line in enumerate(lines) if line.ts <= (start or 0.0)), default=0)
    return _shown([line for line in lines[current:] if end is None or line.ts < end])


def _position(vault_root: Path, page: str, stored: str, start: float) -> tuple[int, bool]:
    """Where the line in progress at `start` begins in the text that the page reader counts, and whether any line has a time."""
    frontmatter, body, _ = parse_frontmatter(stored)
    texts = extraction_parts.iter_texts(vault_root, Path(vault_root) / page, stored)
    if extraction_parts.count_of(frontmatter) == 1:
        whole = preserve.extracted_text(body)
        one = transcript_passages.source_text(body, media_sidecar=True)
        if transcript_passages.is_transcript(one):
            texts = iter([one])
        elif len(whole) <= extraction_parts.WINDOW_CHARS:  # The page reader opens this page only as a whole.
            return 0, bool(transcript_passages.timed_lines(whole))
    before, first, position = 0, None, None
    for text in texts:
        for low, _high, timestamp in transcript_passages.timed_lines(text):
            first = before + low if first is None else first
            if timestamp > start:
                return first if position is None else position, True
            position = before + low
        before += len(text)
    return position or 0, position is not None


def _released(vault_root: Path, page: str, at: int, end: float | None) -> str:
    """The text from `at` as the page reader releases it, up to a line at `end` or past what one read shows."""
    from .commands import read_memory_stored

    text, offset = "", at
    while True:
        read = read_memory_stored(vault_root, page, offset=offset, follow_corrections=False)
        window = read.get("window")
        body = read.get("body") or ""
        text += body if window else preserve.extracted_text(body)
        offset = window["next_offset"] if window else None
        # Withheld text can empty a part, so the length decides only over what is left.
        if offset is None or len(text) > 2 * MOST_CHARS or (
                end is not None and any(time >= end for _low, _high, time in transcript_passages.timed_lines(text))):
            return text


def _shown(lines: list[semantic_segments.TimedLine]) -> dict[str, Any]:
    spoken: list[dict[str, Any]] = []
    left = MOST_CHARS
    for line in lines:
        if line.text and left <= 0:
            return {"spoken": spoken, "spoken_truncated": True}
        if line.text:
            spoken.append({"timestamp_sec": line.ts, **({"speaker": line.speaker} if line.speaker else {}), "text": line.text[:left]})
        left -= len(line.text)
    return {"spoken": spoken, **({"spoken_truncated": True} if left < 0 else {})}


def _why_not(stored: str) -> str:
    """The page's own state. The processing status calls a finished video without speech unknown."""
    words = preserve.extracted_text(stored).strip()
    # A page from before processing states were recorded holds none beside its text.
    state = str(parse_frontmatter(stored)[0].get("processing_state") or ("completed" if words else "unknown"))
    if state != "completed":
        return state
    return "untimed" if words else "no_transcript"
