"""A complete, paged list of the units that an owner's exact filter search matches.

A unit search through an exact category, kind or unit filter, with no query or in keyword mode,
orders its hits by a key alone, so a page can continue from the last key shown (a keyset seek):
no page repeats a unit, and no page reads the units before it. A ranked search (hybrid or
vector) has no such key and gets no list.

A key is `(demoted, updated, parent_path, source_order)`: a demoted (superseded) unit after every
other, then the newest page first, then a page's units in source order. The `more` value is not
signed: it carries only the key of a unit the owner was already shown, so a forged one can only
start the owner's own list at another point. It is bound to one search by a digest of the request,
and carries the revision of the memory it was cut from, so a save between pages is said, never
hidden. It is spelled in lower-case base32, url-safe and without the mixed-case runs that the
egress credential scrubber reads as a secret (as the governed continuation's hex is).
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import json
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from . import cli_ops

#: The most units one page shows; a longer list continues through `more`.
PAGE_CAP = 100
#: The date a page without one sorts under, as the catalogue stores it.
UNDATED = "0000-00-00"
_VERSION = 1
_PREFIX = "ul1."
_MAX_TOKEN_CHARS = 4096
#: A payload holds a digest, a revision, a position and one key, or (a ranked page's, in
#: `ranked_paging`) at most 99 hit digests in under 2 KiB: far below this once inflated.
_MAX_PAYLOAD_BYTES = 8192
_DIGEST_CHARS = 16

Key = tuple[int, str, str, int]
_Item = TypeVar("_Item")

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


def follows(key: Key, mark: Key) -> bool:
    """Whether `key` comes after `mark` in the list's order."""
    if key[0] != mark[0]:
        return key[0] > mark[0]
    if key[1] != mark[1]:
        return key[1] < mark[1]
    if key[2] != mark[2]:
        return key[2] < mark[2]
    return key[3] > mark[3]


def ordered(items: Iterable[_Item], key: Callable[[_Item], Key]) -> list[_Item]:
    """`items` in the list's order of their keys."""
    listed = sorted(items, key=lambda item: (key(item)[1], key(item)[2], -key(item)[3]), reverse=True)
    listed.sort(key=lambda item: key(item)[0])
    return listed


def revision(freshness: object) -> str:
    """A short digest of the memory's revision, which moves with every save in the searched scope."""
    raw = json.dumps(freshness, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:_DIGEST_CHARS]


@dataclass(frozen=True)
class Cursor:
    """Where the next page starts: after `after`, the `position`-th unit of the list at `revision`."""

    position: int
    revision: str
    after: Key
    #: The memory had already changed under an earlier page of this walk.
    changed: bool = False


@dataclass
class UnitListing:
    """One page request of a complete list, and what the search found for it."""

    request: str
    page_size: int
    cursor: Cursor | None = None
    revision: str = ""
    applied: bool = False
    total: int = 0
    exact: bool = True
    start: int = 0
    changed: bool = False
    next: Cursor | None = None

    def cache_key(self) -> tuple:
        return (self.page_size, self.cursor)

    def result(self) -> tuple:
        return (self.applied, self.total, self.exact, self.start, self.changed, self.next)

    def restore(self, result: tuple | None) -> None:
        if result is not None:
            self.applied, self.total, self.exact, self.start, self.changed, self.next = result

    def observe(self, current: str) -> None:
        """Record the memory's revision now; a cursor cut at another one marks the walk changed."""
        self.revision = current
        self.changed = self.cursor is not None and (self.cursor.changed or self.cursor.revision != current)

    def seek(self) -> tuple[str, str, int] | None:
        """The `(updated, parent_path, source_order)` after which a store read starts, if any."""
        return None if self.cursor is None else self.cursor.after[1:]

    def place(self, keys: Sequence[Key], *, count: int | None = None, exhausted: bool = True) -> list[int]:
        """The indexes of `keys`, in the list's order, that this page shows, recording the list's state.

        Without `count`, `keys` is the whole list: the total and the offset are exact. With `count`,
        `keys` is what a seek read after the cursor and `count` the store's count of the candidates
        (no fewer than the matches): the total is exact only when the read reached the list's end
        (`exhausted`) and the memory did not change since the first page.
        """
        mark = None if self.cursor is None else self.cursor.after
        following = [index for index, key in enumerate(keys) if mark is None or follows(key, mark)]
        shown = following[: self.page_size]
        if count is None:
            offset, total, exact = len(keys) - len(following), len(keys), True
        else:
            offset = 0 if self.cursor is None else self.cursor.position
            exact = exhausted and not self.changed
            total = offset + len(following) if exact else max(count, offset + len(following))
        self.applied, self.total, self.exact, self.start = True, total, exact, offset
        self.next = (
            Cursor(offset + len(shown), self.revision, keys[shown[-1]], self.changed)
            if len(following) > len(shown) else None
        )
        return shown


def request_digest(fields: Mapping[str, Any]) -> str:
    """A digest of everything that decides the list, so a `more` value continues only its own search."""
    raw = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:_DIGEST_CHARS]


def encode(cursor: Cursor, request: str) -> str:
    payload = {
        "v": _VERSION, "r": request, "p": cursor.position, "g": cursor.revision,
        "a": list(cursor.after), **({"c": 1} if cursor.changed else {}),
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


def not_returned() -> cli_ops.OpError:
    """The refusal of a `more` value that is edited, cut short or was never returned by a search."""
    return _refusal(
        "more is not a value that search_memory returned.",
        "Copy the continuation value of the previous reply unchanged into more, "
        "or leave out more to start from the first page.",
    )


def different_search() -> cli_ops.OpError:
    """The refusal of a `more` value that another search returned."""
    return _refusal(
        "This more value continues a different search.",
        "Send more with the same query, filters, scope and limit as the search that returned it, "
        "or leave out more to start this search from the first page.",
    )


def reply_fields(listing: UnitListing | None) -> dict[str, Any]:
    """The reply's `total` and `total_exact`, and `offset`, `continuation` and `list_changed` when they apply."""
    if listing is None or not listing.applied:
        return {}
    fields: dict[str, Any] = {"total": listing.total, "total_exact": listing.exact}
    if listing.start:
        fields["offset"] = listing.start
    if listing.next is not None:
        fields["continuation"] = encode(listing.next, listing.request)
    if listing.changed:
        fields["list_changed"] = True
    return fields


#: The `next_action` states of a list's reply; `ranked_paging` shares MORE_STATE.
MORE_STATE = "more_results"
CHANGED_STATE = "list_changed"


def next_state(packet: Mapping[str, Any]) -> str | None:
    """The `next_action` state a page of a complete list asks for, or None when it asks for none."""
    if not isinstance(packet.get("total"), int) or not isinstance(packet.get("total_exact"), bool):
        return None
    if packet.get("continuation") is not None:
        return MORE_STATE
    return CHANGED_STATE if packet.get("list_changed") else None


def next_say(state: str, packet: Mapping[str, Any], search_call: str) -> str:
    """What the agent does next on a page of a complete list, in words that name the call."""
    again = "To include a match saved or edited since the first page, "
    if state == MORE_STATE:
        text = (
            f"More match. Call {search_call} again with the same arguments and more set to this "
            "reply's continuation for the next page."
        )
        return text + f" {again}search again without more." if packet.get("list_changed") else text
    return f"The memory changed since the first page. {again}call {search_call} again without more."


def inflate(data: bytes) -> bytes:
    """A `more` payload, inflated no further than any minted one: a larger one raises ValueError."""
    inflater = zlib.decompressobj()
    raw = inflater.decompress(data, _MAX_PAYLOAD_BYTES)
    if inflater.unconsumed_tail or not inflater.eof:
        raise ValueError("payload too large or truncated")
    return raw


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def decode(token: object, request: str) -> Cursor:
    """The cursor that `token` carries for this exact search; INVALID_CONTINUATION naming what to change."""
    try:
        if not isinstance(token, str) or not token.startswith(_PREFIX) or len(token) > _MAX_TOKEN_CHARS:
            raise ValueError
        body = token.removeprefix(_PREFIX).upper()
        payload = json.loads(inflate(base64.b32decode(body + "=" * (-len(body) % 8))))
        after = payload["a"]
        if (payload["v"] != _VERSION or not isinstance(payload["r"], str) or not isinstance(payload["g"], str)
                or not isinstance(after, list) or len(after) != 4
                or not all(isinstance(part, str) for part in after[1:3])
                or not all(_count(n) for n in (after[0], after[3], payload["p"]))):
            raise ValueError
        cursor = Cursor(
            position=payload["p"], revision=payload["g"],
            after=(after[0], after[1], after[2], after[3]), changed=bool(payload.get("c")),
        )
    except (ValueError, TypeError, KeyError, IndexError, UnicodeError, RecursionError, zlib.error):
        raise not_returned() from None
    if payload["r"] != request:
        raise different_search()
    return cursor


def for_request(fields: Mapping[str, Any], *, limit: int, continuation: str | None) -> UnitListing:
    """The page request of an owner search: its digest, its page size and, when continued, its cursor."""
    request = request_digest(fields)
    page_size = min(max(int(limit), 1), PAGE_CAP)
    cursor = decode(continuation, request) if continuation is not None else None
    return UnitListing(request=request, page_size=page_size, cursor=cursor)
