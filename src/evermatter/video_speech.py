"""The words spoken in a window of a video, for a windowed video read (`keep-every-slide-change`, D2).

The stored transcript only tells where the window starts in it. Everything that is returned comes from the page
reader, so its release, its withheld spans and its record of the release hold here without a second rule.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from . import (
    capabilities,
    extract,
    extraction_parts,
    originals,
    preserve,
    request_budget,
    semantic_segments,
    speech_terms,
    transcript_passages,
)
from .governance import egress
from .vault import markdown_lf, parse_frontmatter, read_guarded_text

log = logging.getLogger(__name__)

#: The most text of one read, as much as one read of the page gives. It only stops a window of hours.
MOST_CHARS = extraction_parts.WINDOW_CHARS
#: The longest line before the window that comes with its text. A longer one comes as the call that reads it.
EARLIER_CHARS = 500
#: Beside every windowed read outside a Cloud cell, the same for every reader and every video, so it tells nobody
#: whether there is a transcript.
ABOUT = ("`spoken` holds the transcript's lines that start in this window, and the last one before it, marked "
         "`before_window`: it may have ended before the window. A long one comes as the call in `read_with`. When not all lines fit, "
         "`spoken_next_sec` is the time from which the next read goes on. The times "
         "are the transcript's own and can differ from the times of the pictures. Without `spoken`, this read found no line; people may still speak "
         "there. If the video has a page that you can open, that page shows the state of its transcript.")


def in_window(vault_root: Path, video: str, start: float | None, end: float | None) -> dict[str, Any]:
    """`spoken` with the transcript's lines, or nothing when no line comes, for a reader with full release of the page.

    Nothing means only that this read has no line to give, never that nobody speaks. The words are an addition to the
    pictures, so no failure of theirs reaches the caller.
    """
    if not request_budget.can_afford(request_budget.DELIVERY_RESERVE_SECONDS):
        return {}  # What is left of the request belongs to the pictures.
    try:
        return _in_window(vault_root, video, start, end)
    except (Exception, request_budget.ReadBudgetExhausted) as failure:  # noqa: BLE001 - whatever failed, the pictures stand
        log.warning("the words of a video window were left out: %s", type(failure).__name__)
        return {}


def _in_window(vault_root: Path, video: str, start: float | None, end: float | None) -> dict[str, Any]:
    page = originals.sidecar_key(video)
    start = start or 0.0
    try:
        if egress.release_level_for(vault_root, page, record=False) != egress.LEVEL_FULL:
            return {}
        stored = markdown_lf(read_guarded_text(vault_root, Path(vault_root) / page)[0])
    except FileNotFoundError:
        return {}  # A video without a page is an ordinary state. A missing part of its transcript is not, and is logged.
    at, own = _places(vault_root, page, stored, start)
    if at is None:
        return {}
    text, whole = _released(vault_root, page, at, own, end)
    lines = [line for line in semantic_segments.parse_timed_lines(text) if line.text]
    first = next((index for index, line in enumerate(lines) if line.ts >= start), len(lines))
    spoken: list[dict[str, Any]] = []
    left, go_on = MOST_CHARS, None
    for line in lines[max(0, first - 1):]:
        if line.text == extract.NO_SPEECH_DETECTED or (line.ts < start and spoken) or (
                end is not None and line.ts >= end):
            continue
        shown = {"timestamp_sec": line.ts, **({"speaker": line.speaker} if line.speaker else {})}
        if line.ts < start:
            # Only the start of a line is stored, so an earlier one may have ended before the window.
            shown["before_window"] = True
        if line.ts < start and len(line.text) > EARLIER_CHARS:
            shown["read_with"] = capabilities.active_call_text(
                "read_memory", {"path": page, **({"offset": at} if at else {})})
        elif left > 0:
            shown["text"] = line.text
            if len(line.text) > left:
                go_on = line.ts
                # Half a password would pass the filter that masks a whole one.
                shown["text"] = preserve.whole_words(line.text, left)
            left -= len(line.text)
            if not shown["text"]:
                break
        else:
            whole, go_on = False, line.ts
            break
        spoken.append(shown)
    if not spoken:
        return {}
    words: dict[str, Any] = {"spoken": spoken}
    if left < 0 or not whole:
        words["spoken_truncated"] = True
        if go_on is not None and go_on > start:  # inside one line that is longer than a read, it would not go on
            words["spoken_next_sec"] = go_on
    return words | speech_terms.beside(vault_root, words)


def _places(vault_root: Path, page: str, stored: str, start: float) -> tuple[int | None, int | None]:
    """Where to read from, and where the first line at or after `start` begins, in the text that the page reader
    counts. The read starts at the line before that one. None where there is no such place."""
    frontmatter, body, _ = parse_frontmatter(stored)
    if extraction_parts.count_of(frontmatter) == 1:
        text = preserve.extracted_text(body)
        if len(text) <= extraction_parts.WINDOW_CHARS:  # The page reader opens this page only as a whole.
            return (0 if transcript_passages.timed_lines(text) else None), None
    before, earlier = 0, None
    for text in extraction_parts.iter_texts(vault_root, Path(vault_root) / page, stored):
        for low, _high, timestamp in transcript_passages.timed_lines(text):
            if timestamp >= start:
                return before + low if earlier is None else earlier, before + low
            earlier = before + low
        before += len(text)
    return earlier, None


def _released(vault_root: Path, page: str, at: int, own: int | None, end: float | None) -> tuple[str, bool]:
    """The text from `at` as the page reader releases it, up to a line at `end` or past what one read shows from
    `own` on, and whether no part of it is missing. Of a line longer than one read it holds the start only."""
    from .commands import read_memory_stored

    text, offset = "", at
    own_starts = 0 if own is None else own - at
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
        if offset is None:
            return text, True
        if own is not None and offset < own:
            text += "\n"
            offset, own_starts = own, len(text)
            continue
        # Withheld text can empty a part, so the length decides only over the words that are left.
        words = sum(len(line.text) for line in semantic_segments.parse_timed_lines(text[own_starts:]))
        if words > MOST_CHARS or (
                end is not None and any(time >= end for _low, _high, time in transcript_passages.timed_lines(text))):
            return text, True
