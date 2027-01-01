"""The form of the plain values that a site states about an item: one definition for the resolver child and its parent.

The child cleans with these and the parent cleans again, because a child that read a hostile page is not trusted. One
definition keeps the second pass from dropping what the first one kept. This module imports neither yt-dlp nor the service.
"""

from __future__ import annotations

import datetime as dt

MAX_LINE_CHARS = 512
MAX_CHAPTER_CHARS = 200
MAX_CHAPTERS = 500
#: The longest duration or chapter start in seconds. A larger number is a broken value.
MAX_SECONDS = 10**7


def line(value: object, limit: int = MAX_LINE_CHARS) -> str | None:
    """One short printable line, or None: the service refuses anything else in a single-line key."""
    if not isinstance(value, str):
        return None
    text = "".join(c if c.isprintable() else " " for c in value)
    return " ".join(text.split())[:limit].rstrip() or None


def seconds(value: object) -> int | None:
    """Whole seconds from a number the site states, or None."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < MAX_SECONDS:
        return None
    return int(value)


def moment(value: object) -> dt.datetime | None:
    """The UTC time of epoch seconds, or None for anything that is no time (nan, 1e30, a text)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return dt.datetime.fromtimestamp(value, dt.UTC)
    except (OverflowError, OSError, ValueError):
        return None
