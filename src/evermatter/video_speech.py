"""The words spoken in a window of a video, for a windowed video read (`keep-every-slide-change`, D2).

The stored transcript only tells where the window starts in it. Everything that is returned comes from the page
reader, so its release, its withheld spans and its record of the release hold here without a second rule.
"""

from __future__ import annotations

import json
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

#: The most characters of `spoken` in one reply, times and names included: as much as one read of the page gives. It only
#: stops a window of hours, and the reply then says how to go on.
MOST_CHARS = extraction_parts.WINDOW_CHARS
#: The longest line before the window that comes with its text. A longer one comes as the call that reads it.
EARLIER_CHARS = 500
#: Beside every windowed read outside a Cloud cell, the same for every reader and every video, so it tells nobody
#: whether there is a transcript.
ABOUT = ("`spoken` holds the transcript's lines that start in this window, and the last one before it, marked "
         "`before_window`: it may have ended before the window. Where a line holds `read_with`, that call gives its words, or the rest of them and what follows. "
         "When not all lines fit, `spoken_next_sec` is the time from which the next read goes on. `spoken_truncated` with neither of the two means that a part of the stored transcript is missing. The times "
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
    left, go_on, inside, cut = MOST_CHARS, None, False, False
    for line in lines[max(0, first - 1):]:
        if line.text == extract.NO_SPEECH_DETECTED or (line.ts < start and spoken) or (
                end is not None and line.ts >= end):
            continue
        shown = _shown(line)
        if line.ts < start:
            # Only the start of a line is stored, so an earlier one may have ended before the window.
            shown["before_window"] = True
            if len(line.text) > EARLIER_CHARS:
                del shown["text"]
                shown["read_with"] = _page_read(page, at)
        elif (size := _size(line)) <= (left if inside else MOST_CHARS):
            left -= size
        elif inside:
            cut, go_on = True, line.ts
            break
        else:
            # The window's first line is longer than a read, so only the page holds the rest of it, and what follows.
            # Half a password would pass the filter that masks a whole one.
            shown["text"] = preserve.whole_words(line.text, max(0, MOST_CHARS - (size - len(line.text))))
            shown["read_with"], cut = _page_read(page, own), True
            spoken.append(shown)
            break
        inside = inside or line.ts >= start
        spoken.append(shown)
    if not spoken:
        return {}
    words: dict[str, Any] = {"spoken": spoken}
    if cut or not whole:
        words["spoken_truncated"] = True
        if go_on is not None and go_on > start:
            words["spoken_next_sec"] = go_on
        elif go_on is not None:  # more lines than fit carry the one time at which the window starts
            words["read_with"] = _page_read(page, own)
    return words | speech_terms.beside(vault_root, words)


def _shown(line: semantic_segments.TimedLine) -> dict[str, Any]:
    """A line as the reply holds it."""
    return {"timestamp_sec": line.ts, **({"speaker": line.speaker} if line.speaker else {}), "text": line.text}


def _size(line: semantic_segments.TimedLine) -> int:
    """How many characters the line takes in the reply, with its time and its speaker."""
    return len(json.dumps(_shown(line), ensure_ascii=False))


def _page_read(page: str, offset: int | None) -> str:
    """The call that reads the transcript's page from `offset` on."""
    return capabilities.active_call_text("read_memory", {"path": page, **({"offset": offset} if offset else {})})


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
        words = sum(map(_size, semantic_segments.parse_timed_lines(text[own_starts:])))
        if words > MOST_CHARS or (
                end is not None and any(time >= end for _low, _high, time in transcript_passages.timed_lines(text))):
            return text, True
