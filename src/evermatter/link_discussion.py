"""The discussion file that `evermatter save --file` builds from the comments in a post's metadata file.

The person's own downloader wrote the metadata file, and it may hold more than the person means to share: author ids,
avatar and profile addresses, signed addresses. This module keeps a short allow-list of comment keys and nothing
else, so a field that upstream adds later stays out until someone adds it here. It reads no network and imports no
downloader, so it runs wherever the command runs and its tests need no extra install.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: What the file records when the metadata states no `comment_count`. It is not 0: the post may have comments.
UNKNOWN = "unknown"

# Comment keys that the file keeps, by the key the downloader's documented comment record uses. This is the closed
# set of that record's fields we choose to keep, not a vocabulary of the vault; `date` and `time_text` are derived below.
# nosemgrep: ep-word-set -- the downloader's documented comment fields that the file keeps, not vocabulary.
_TEXT_KEYS = ("id", "parent", "author", "text")
# nosemgrep: ep-word-set -- the downloader's documented comment fields that the file keeps, not vocabulary.
_FLAG_KEYS = ("author_is_uploader", "is_pinned", "is_favorited")
_COUNT_KEYS = ("like_count",)
#: The relative time as the page showed it, kept under its own name in the file.
_TIME_TEXT_SOURCE = "_time_text"
_TIME_TEXT_KEY = "time_text"
_DATE_KEY = "date"
#: Every key a comment in the file can hold, in file order; `absent_keys` lists the ones no kept comment held.
ALLOWED_KEYS = (*_TEXT_KEYS, *_FLAG_KEYS, *_COUNT_KEYS, _TIME_TEXT_KEY, _DATE_KEY)


@dataclass(frozen=True, slots=True)
class Discussion:
    """The reduced comments of one post: the file's document, and the counts the command reports."""

    document: dict[str, Any]
    #: How many comments the file keeps.
    kept: int
    #: How many comments the metadata held.
    held: int
    #: The comment count that the site states, or None when the metadata has none.
    stated: int | None

    def to_bytes(self) -> bytes:
        return json.dumps(self.document, ensure_ascii=False, indent=1).encode("utf-8") + b"\n"


def reduce(
    metadata: Mapping[str, Any],
    *,
    provider: str,
    provider_id: str | None,
    page_url: str,
    max_comments: int,
    now: dt.datetime,
) -> Discussion:
    """The discussion file for `metadata`: the first `max_comments` comments in the order the file lists them.

    No sort and no filter: a reply follows its parent in the downloader's order, so a kept reply keeps its parent.
    """
    listed = metadata.get("comments")
    comments = [c for c in listed if isinstance(c, Mapping)] if isinstance(listed, list) else []
    kept = [_reduce_comment(comment) for comment in comments[:max_comments]]
    held_keys = {key for comment in kept for key in comment}
    stated = _count(metadata.get("comment_count"))
    captured, captured_from = _captured(metadata.get("epoch"), now)
    document = {
        "provider": provider,
        "provider_id": provider_id,
        "page_url": page_url,
        "captured": captured,
        "captured_from": captured_from,
        "comment_count": UNKNOWN if stated is None else stated,
        "comments_in_metadata": len(comments),
        "comments_kept": len(kept),
        "absent_keys": [key for key in ALLOWED_KEYS if key not in held_keys],
        "comments": kept,
    }
    return Discussion(document=document, kept=len(kept), held=len(comments), stated=stated)


def _reduce_comment(comment: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in _TEXT_KEYS:
        if isinstance(comment.get(key), str):
            out[key] = comment[key]
    for key in _FLAG_KEYS:
        if isinstance(comment.get(key), bool):
            out[key] = comment[key]
    for key in _COUNT_KEYS:
        if _count(comment.get(key)) is not None:
            out[key] = comment[key]
    relative = comment.get(_TIME_TEXT_SOURCE)
    if isinstance(relative, str) and relative:
        # A relative text ("3 months ago") makes `timestamp` an estimate, so the file keeps the text and no date.
        out[_TIME_TEXT_KEY] = relative
    else:
        date = _date(comment.get("timestamp"))
        if date is not None:
            out[_DATE_KEY] = date
    return {key: out[key] for key in ALLOWED_KEYS if key in out}


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _utc(seconds: object) -> dt.datetime | None:
    if isinstance(seconds, bool) or not isinstance(seconds, int | float) or not math.isfinite(seconds):
        return None
    try:
        return dt.datetime.fromtimestamp(seconds, dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _date(timestamp: object) -> str | None:
    moment = _utc(timestamp)
    return None if moment is None else moment.date().isoformat()


def _captured(epoch: object, now: dt.datetime) -> tuple[str, str]:
    """The time the relative texts are relative to: the metadata's `epoch`, else the moment of this reduction."""
    moment = _utc(epoch)
    if moment is not None:
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ"), "metadata"
    return now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "command"
