"""A complete, paged list of the units that an owner's filter search matches.

A unit search through an exact category, kind or unit filter knows every eligible unit in its
final order before it cuts a page. This module keeps the keys of that order, says how many
there are, cuts one page from it and mints the `more` value that continues it.

A key is `(updated, parent_path, source_order, unit_ref)`. The `more` value is not signed: it
carries only keys of units the owner was already shown, so a forged one can only start the
owner's own list at another point. It is bound to one search by a digest of the request, and
to one list by a digest of every key, so a save between pages is noticed, never hidden. It is
spelled in lower-case base32, url-safe and without the mixed-case runs that the egress
credential scrubber reads as a secret (as the governed continuation's hex is).
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import json
import zlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import cli_ops

#: The most units one page shows; a longer list continues through `more`.
PAGE_CAP = 100
_VERSION = 1
_PREFIX = "ul1."
_MAX_TOKEN_CHARS = 4096
_DIGEST_CHARS = 16

Key = tuple[str, str, int, str]

_REQUESTED: contextvars.ContextVar[bool] = contextvars.ContextVar("unit_listing_requested", default=False)


@contextlib.contextmanager
def requested() -> Iterator[None]:
    """Ask the searches in this block for a complete list (`search_memory` asks; other readers do not)."""
    token = _REQUESTED.set(True)
    try:
        yield
    finally:
        _REQUESTED.reset(token)


def is_requested() -> bool:
    return _REQUESTED.get()


@dataclass(frozen=True)
class Cursor:
    """Where the next page starts: after `after`, at `position` of a list of `total` keys."""

    position: int
    total: int
    fingerprint: str
    after: Key
    #: The list had already changed under an earlier page of this walk.
    changed: bool = False


@dataclass
class UnitListing:
    """One page request of a complete list, and what the search found for it."""

    request: str
    page_size: int
    cursor: Cursor | None = None
    applied: bool = False
    total: int = 0
    start: int = 0
    changed: bool = False
    next: Cursor | None = None

    def cache_key(self) -> tuple:
        return (self.page_size, self.cursor)

    def result(self) -> tuple:
        return (self.applied, self.total, self.start, self.changed, self.next)

    def restore(self, result: tuple | None) -> None:
        if result is not None:
            self.applied, self.total, self.start, self.changed, self.next = result

    def place(self, keys: Sequence[Key], *, recency: bool) -> tuple[int, int]:
        """The `[start, stop)` slice of `keys` that this page shows, recording the list's state.

        With an unchanged list the page is exactly the next slice. A changed list resumes after
        the cursor's key: in recency order by comparing keys, in a ranked order at the cursor's
        unit, else at its position.
        """
        current = fingerprint(keys)
        cursor = self.cursor
        if cursor is None:
            start = 0
        elif cursor.fingerprint == current and cursor.total == len(keys):
            start = min(cursor.position, len(keys))
            self.changed = cursor.changed
        else:
            self.changed = True
            start = _resume(keys, cursor, recency=recency)
        stop = min(start + self.page_size, len(keys))
        self.applied = True
        self.total = len(keys)
        self.start = start
        self.next = (
            Cursor(stop, len(keys), current, keys[stop - 1], self.changed)
            if stop < len(keys)
            else None
        )
        return start, stop


def _order(key: Key) -> tuple[str, str, int]:
    # The recency order sorts this descending: newest page first, a page's units in source order.
    return (key[0], key[1], -key[2])


def _resume(keys: Sequence[Key], cursor: Cursor, *, recency: bool) -> int:
    if recency:
        mark = _order(cursor.after)
        return next((index for index, key in enumerate(keys) if _order(key) < mark), len(keys))
    for index, key in enumerate(keys):
        if key[3] == cursor.after[3]:
            return index + 1
    return min(cursor.position, len(keys))


def fingerprint(keys: Sequence[Key]) -> str:
    """A digest of the whole ordered list: any added, removed or moved unit changes it."""
    digest = hashlib.sha256()
    for key in keys:
        digest.update(json.dumps(list(key), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()[:_DIGEST_CHARS]


def request_digest(fields: Mapping[str, Any]) -> str:
    """A digest of everything that decides the list, so a `more` value continues only its own search."""
    raw = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:_DIGEST_CHARS]


def encode(cursor: Cursor, request: str) -> str:
    payload = {
        "v": _VERSION, "r": request, "p": cursor.position, "t": cursor.total,
        "f": cursor.fingerprint, "a": list(cursor.after), **({"c": 1} if cursor.changed else {}),
    }
    raw = zlib.compress(json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii"), 9)
    return _PREFIX + base64.b32encode(raw).decode("ascii").rstrip("=").lower()


def _refusal(message: str, remediation: str) -> cli_ops.OpError:
    return cli_ops.OpError("INVALID_CONTINUATION", message, remediation)


def not_continuable() -> cli_ops.OpError:
    """The refusal of a `more` value that this search, as it runs now, cannot continue."""
    return _refusal(
        "This search cannot continue from this more value.",
        "Leave out more to start this search from the first page.",
    )


def reply_fields(listing: UnitListing | None) -> dict[str, Any]:
    """The reply's `total`, and `offset`, `continuation` and `list_changed` when they apply."""
    if listing is None or not listing.applied:
        return {}
    fields: dict[str, Any] = {"total": listing.total}
    if listing.start:
        fields["offset"] = listing.start
    if listing.next is not None:
        fields["continuation"] = encode(listing.next, listing.request)
    if listing.changed:
        fields["list_changed"] = True
    return fields


def decode(token: object, request: str) -> Cursor:
    """The cursor that `token` carries for this exact search; INVALID_CONTINUATION naming what to change."""
    try:
        if not isinstance(token, str) or not token.startswith(_PREFIX) or len(token) > _MAX_TOKEN_CHARS:
            raise ValueError
        body = token.removeprefix(_PREFIX).upper()
        payload = json.loads(zlib.decompress(base64.b32decode(body + "=" * (-len(body) % 8))))
        after = payload["a"]
        cursor = Cursor(
            position=payload["p"], total=payload["t"], fingerprint=payload["f"],
            after=(after[0], after[1], after[2], after[3]), changed=bool(payload.get("c")),
        )
        if (payload["v"] != _VERSION or not isinstance(payload["r"], str) or len(after) != 4
                or not all(isinstance(part, str) for part in (after[0], after[1], after[3], cursor.fingerprint))
                or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0
                           for n in (after[2], cursor.position, cursor.total))):
            raise ValueError
    except (ValueError, TypeError, KeyError, IndexError, UnicodeError, zlib.error):
        raise _refusal(
            "more is not a value that search_memory returned.",
            "Copy the continuation value of the previous reply unchanged into more, "
            "or leave out more to start from the first page.",
        ) from None
    if payload["r"] != request:
        raise _refusal(
            "This more value continues a different search.",
            "Send more with the same query, filters, scope and limit as the search that returned it, "
            "or leave out more to start this search from the first page.",
        )
    return cursor


def for_request(fields: Mapping[str, Any], *, limit: int, continuation: str | None) -> UnitListing:
    """The page request of an owner search: its digest, its page size and, when continued, its cursor."""
    request = request_digest(fields)
    page_size = min(max(int(limit), 1), PAGE_CAP)
    cursor = decode(continuation, request) if continuation is not None else None
    return UnitListing(request=request, page_size=page_size, cursor=cursor)
