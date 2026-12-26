"""A speaker-scoped search's matched passages, cut to the requested speakers' lines (design D10).

A line's end is the start of the next later line of the transcript, so the passage's last line may need the
text after the passage; that text is read only then. The last line of a transcript, and every merged turn,
which carries no time, read `unknown`.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from . import extraction_parts, speaker_names
from .entity_candidates import identity_key
from .semantic_segments import TIMED_LINE_RE, format_ts, ts_from_match
from .vault import read_guarded_text

UNKNOWN = "unknown"


def scope(vault_root: Path, hits: Iterable[object], speakers: Sequence[str]) -> None:
    """Replace each hit's matched passage with the requested speakers' lines, on the caller's released copies."""
    wanted = {identity_key(name) for name in speakers}
    for hit in hits:
        passage = getattr(hit, "passage", None)
        # A dataset value's passage has no offset into a transcript.
        if not isinstance(passage, dict) or not isinstance(passage.get("text"), str) or "offset" not in passage:
            continue
        after = int(passage.get("offset", 0)) + int(passage.get("length", len(passage["text"])))
        path = str(getattr(hit, "path", ""))
        # A new dict: a released hit may share its passage with a cached candidate.
        hit.passage = lines_of(
            passage, wanted, speakers,
            following=lambda start, path=path, after=after: _next_start(vault_root, path, after, start),
        )


def lines_of(
    passage: dict, wanted: set[str], speakers: Sequence[str],
    *, following: Callable[[float], float | None],
) -> dict:
    """`passage` holding only the lines whose label is in `wanted`, each with its start and end."""
    starts: list[float] = []
    lines: list[tuple[str, float | None]] = []
    for content in passage["text"].splitlines():
        timed = TIMED_LINE_RE.match(content)
        if timed is not None:
            starts.append(ts_from_match(timed))
        span = speaker_names.label_span(content)
        if span is not None and identity_key(content[span[0]:span[1]]) in wanted:
            lines.append((content, starts[-1] if timed is not None else None))
    kept = []
    for content, start in lines:
        end: float | None = None
        if start is not None:
            end = next((later for later in starts if later > start), None)
            if end is None:
                end = following(start)
        kept.append({
            "start": format_ts(start) if start is not None else UNKNOWN,
            "end": format_ts(end) if end is not None else UNKNOWN,
            "text": content,
        })
    scoped = {**passage, "text": "\n".join(line["text"] for line in kept), "lines": kept}
    if not kept:
        scoped["note"] = f"The matched passage holds no line of {' or '.join(speakers)}."
    return scoped


def _next_start(vault_root: Path, path: str, after: int, start: float) -> float | None:
    """The first line start later than `start` past character `after` of the stored text, or None."""
    page = vault_root / path
    try:
        content, _guard = read_guarded_text(vault_root, page)
        base = 0
        for text in extraction_parts.iter_texts(vault_root, page, content):
            if base + len(text) > after:
                for line in text[max(0, after - base):].splitlines():
                    timed = TIMED_LINE_RE.match(line)
                    if timed is not None and ts_from_match(timed) > start:
                        return ts_from_match(timed)
            base += len(text)
    except (OSError, UnicodeError, ValueError):
        return None
    return None
