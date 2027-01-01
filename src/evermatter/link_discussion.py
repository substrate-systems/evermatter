"""The discussion file that `evermatter save --file` builds from the comments in a post's metadata file.

The person's own downloader wrote the metadata file, and it may hold more than the person means to share: author ids,
avatar and profile addresses, signed addresses. This module keeps a short allow-list of comment keys and nothing
else, so a field that upstream adds later stays out until someone adds it here. It reads no network and imports no
downloader, so it runs wherever the command runs and its tests need no extra install.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .link_values import moment as _utc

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
#: The downloader's own keys that `reduce` reads from a comment, so a process that only fetches comments can drop the rest first.
SOURCE_KEYS = (*_TEXT_KEYS, *_FLAG_KEYS, *_COUNT_KEYS, _TIME_TEXT_SOURCE, "timestamp")
#: Every key a comment in the file can hold, in file order; `absent_keys` lists the ones no kept comment held.
ALLOWED_KEYS = (*_TEXT_KEYS, *_FLAG_KEYS, *_COUNT_KEYS, _TIME_TEXT_KEY, _DATE_KEY)


@dataclass(frozen=True, slots=True)
class Numbers:
    """What a discussion file says of itself. A value that the file does not hold, or that is of another form, is None."""

    #: How many comments the file keeps, and how many of them are no reply.
    kept: int | None = None
    top_level: int = 0
    #: The comment count that the site stated at that read.
    stated: int | None = None
    #: The time of that read.
    read_at: dt.datetime | None = None
    #: Whether the read kept only the first replies of each thread.
    replies_limited: bool = False
    #: Whether it was a read of all comments, so a later read can bring newer comments but no more of them.
    all_comments: bool = False

    def far_more_than(self, new: Numbers) -> bool:
        """Whether `new` holds fewer than half of these comments, so the site ended its lists early.

        A read that limits replies holds fewer of them than a file without that limit, so then only comments that
        are no reply are compared. A file without a number of its own is compared with nothing.
        """
        if self.kept is None or new.kept is None:
            return False
        old, now = (self.kept, new.kept) if self.replies_limited else (self.top_level, new.top_level)
        return now * 2 < old


def numbers_in(document: object) -> Numbers:
    """The numbers of a discussion file, read as data: an owner may point a Source at any file."""
    if not isinstance(document, Mapping):
        return Numbers()
    listed = document.get("comments")
    try:
        read_at = dt.datetime.fromisoformat(str(document.get("captured")))
    except ValueError:
        read_at = None
    return Numbers(
        kept=_count(document.get("comments_kept")),
        top_level=sum(1 for comment in listed if isinstance(comment, Mapping) and not _is_reply(comment))
        if isinstance(listed, list) else 0,
        stated=_count(document.get("comment_count")),
        read_at=read_at if read_at is not None and read_at.tzinfo is not None else None,
        replies_limited=_count(document.get("max_replies_per_thread")) is not None,
        all_comments=document.get("all_comments") is True,
    )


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
    #: True when the byte bound, not the comment limit, stopped the file: more comments would make it unreadable.
    bounded: bool = False

    @property
    def numbers(self) -> Numbers:
        return numbers_in(self.document)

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
    max_bytes: int | None = None,
    max_replies: int | None = None,
    all_comments: bool = False,
) -> Discussion:
    """The discussion file for `metadata`: the first `max_comments` comments in the order the file lists them.

    No sort: a reply follows its parent in the downloader's order, so a kept reply keeps its parent.
    With `max_bytes`, the file keeps the longest such prefix whose bytes fit, because a comment's text has no length
    bound and a file above the bound that reads it could be kept but never read.
    With `max_replies`, a thread keeps its first `max_replies` replies, and the file states both limits so that a
    reader knows why a thread ends. Beside the limits it states whether this was a read of all comments. Without
    `max_replies` the file states none of these, as `evermatter save --file` writes it.
    """
    listed = metadata.get("comments")
    comments = [c for c in listed if isinstance(c, Mapping)] if isinstance(listed, list) else []
    candidates = comments if max_replies is None else _within_reply_limit(comments, max_replies)
    kept = [_reduce_comment(comment) for comment in candidates[:max_comments]]
    limits = None if max_replies is None else {
        "max_comments": max_comments, "max_replies_per_thread": max_replies, "all_comments": all_comments}
    stated = _count(metadata.get("comment_count"))
    captured, captured_from = _captured(metadata.get("epoch"), now)

    def build(count: int) -> Discussion:
        chosen = kept[:count]
        held_keys = {key for comment in chosen for key in comment}
        return Discussion(
            document=_document(provider, provider_id, page_url, captured, captured_from, stated, len(comments), chosen,
                               held_keys, limits),
            kept=count, held=len(comments), stated=stated,
        )

    if max_bytes is None:
        return build(len(kept))
    # Sum each comment's encoded size instead of encoding growing prefixes: a long thread of long comments would
    # otherwise encode the whole file many times over. The final encode corrects the estimate by a few comments.
    budget = max_bytes - len(build(0).to_bytes())
    count = 0
    for comment in kept:
        budget -= _encoded_size(comment)
        if budget < 0:
            break
        count += 1
    result = build(count)
    while count and len(result.to_bytes()) > max_bytes:
        count -= 1
        result = build(count)
    while count < len(kept) and len((larger := build(count + 1)).to_bytes()) <= max_bytes:
        count, result = count + 1, larger
    if count == len(kept):
        return result
    return Discussion(
        document={**result.document, "stopped_by_size": True}, kept=count, held=result.held, stated=stated, bounded=True
    )


def stated_count(metadata: Mapping[str, Any]) -> int | None:
    """The comment count that the metadata says the site states, or None when it states none."""
    return _count(metadata.get("comment_count"))


def _encoded_size(comment: dict[str, Any]) -> int:
    """About the bytes one comment adds to the file: its indented lines at list depth, and the separator."""
    text = json.dumps(comment, ensure_ascii=False, indent=1)
    return len(text.encode("utf-8")) + 2 * (text.count("\n") + 1) + 2


def _within_reply_limit(comments: list[Mapping[str, Any]], max_replies: int) -> list[Mapping[str, Any]]:
    """The comments with each thread cut to its first `max_replies` replies; a top-level comment has parent "root"."""
    seen: dict[object, int] = {}
    chosen: list[Mapping[str, Any]] = []
    for comment in comments:
        if _is_reply(comment):
            parent = comment["parent"]
            seen[parent] = seen.get(parent, 0) + 1
            if seen[parent] > max_replies:
                continue
        chosen.append(comment)
    return chosen


def _is_reply(comment: Mapping[str, Any]) -> bool:
    return comment.get("parent") not in (None, "root")


def _document(
    provider: str, provider_id: str | None, page_url: str, captured: str, captured_from: str, stated: int | None,
    in_metadata: int, kept: list[dict[str, Any]], held_keys: set[str], limits: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    return {
        "provider": provider,
        "provider_id": provider_id,
        "page_url": page_url,
        "captured": captured,
        "captured_from": captured_from,
        "comment_count": UNKNOWN if stated is None else stated,
        "comments_in_metadata": in_metadata,
        "comments_kept": len(kept),
        **(limits or {}),
        "absent_keys": [key for key in ALLOWED_KEYS if key not in held_keys],
        "comments": kept,
        # True when the bytes one query reads, not the comment maximum, stopped the file; a rerun reports it from here.
        "stopped_by_size": False,
    }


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


def _date(timestamp: object) -> str | None:
    moment = _utc(timestamp)
    return None if moment is None else moment.date().isoformat()


def _captured(epoch: object, now: dt.datetime) -> tuple[str, str]:
    """The time the relative texts are relative to: the metadata's `epoch`, else the moment of this reduction."""
    moment = _utc(epoch)
    if moment is not None:
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ"), "metadata"
    return now.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "command"
