"""A complete, paged list of the units that an owner's exact filter search matches.

A unit search through an exact category, kind or unit filter, with no query or in keyword mode,
orders its hits by a key alone, so a page can continue from the last key shown (a keyset seek).
While the list stays still, every unit appears once. A ranked search (hybrid or
vector) has no such key and gets no list.

A key is `(demoted, updated, parent_path, source_order)`: a demoted (superseded) unit after every
other, then the newest page first, then a page's units in source order. The `more` value is not
signed: it carries only the key of a unit the owner was already shown, so a forged one can only
start the owner's own list at another point. It is bound to one search by a digest of the request,
and carries the revision of the memory it was cut from, so a save between pages is said, never
hidden. It is spelled in lower-case base32, url-safe and without the mixed-case runs that the
egress credential scrubber reads as a secret (as the governed continuation's hex is).

A widened category search (`tiering`) puts the tier in front of every key, so the exact tier
lists before the related tier, counts each tier, and carries the tier of
the last unit shown in its `more` value. An exact `more` value keeps its bytes.
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from . import cli_ops

#: The most units one page shows; a longer list continues through `more`.
PAGE_CAP = 100
#: The date a page without one sorts under, as the catalogue stores it.
UNDATED = "0000-00-00"
#: The most candidates of a widened list that are read whole where the store cannot count and seek its tiers.
WIDENED_WHOLE_MAX = 1000
_VERSION = 1
_PREFIX = "ul1."
#: A payload holds a digest, a revision, a position and one key, or (a ranked page's, in `ranked_paging`) at
#: most 99 hit digests in under 1.3 KiB. A key holds the page's path, whose 4,096 bytes grow to at most three
#: times that as ASCII escapes, for letters of any alphabet: below this.
_MAX_PAYLOAD_BYTES = 16384
#: The longest base32 body of a payload within `_MAX_PAYLOAD_BYTES`, without padding.
_MAX_BODY_CHARS = -(-_MAX_PAYLOAD_BYTES * 8 // 5)
_DIGEST_CHARS = 16

#: `(demoted, updated, parent_path, source_order)`; a widened list puts the tier in front.
Key = tuple[int, str, str, int]
_Item = TypeVar("_Item")


class WidenedListTooLong(RuntimeError):
    """The store cannot page this widened list, and it has more than `WIDENED_WHOLE_MAX` candidates."""

    @staticmethod
    def reason() -> str:
        return (
            f"the search would have to check more than {WIDENED_WHOLE_MAX:,} matches; "
            "narrow it with a project, a page type or fewer categories"
        )


class Tiering(Protocol):
    """How a widened search puts a unit in a tier (`category_ties.Expansion`)."""

    @property
    def asked(self) -> tuple[str, ...]: ...

    def tier(self, categories: Iterable[str]) -> int: ...

    def digest(self) -> str: ...


@dataclass(frozen=True)
class _Request:
    #: The search asked for a widened category search (`widen_categories`).
    widen: bool = False
    #: The list is read whole, so its total is exact on every page.
    whole: bool = False


_REQUESTED: contextvars.ContextVar[_Request | None] = contextvars.ContextVar("unit_listing_requested", default=None)


@contextlib.contextmanager
def requested(*, widen: bool = False, whole: bool = False) -> Iterator[None]:
    """Ask the searches in this block for a complete list (`search_memory` asks; other readers do not).

    `widen` asks for the tied categories too; `whole` reads every page's list whole, for an exact count.
    """
    token = _REQUESTED.set(_Request(widen=widen, whole=whole))
    try:
        yield
    finally:
        _REQUESTED.reset(token)


def is_requested() -> bool:
    return _REQUESTED.get() is not None


def widen_requested() -> bool:
    request = _REQUESTED.get()
    return request is not None and request.widen


def whole_requested() -> bool:
    request = _REQUESTED.get()
    return request is not None and request.whole


def follows(key: Sequence[Any], mark: Sequence[Any]) -> bool:
    """Whether `key` comes after `mark` in the list's order.

    The leading parts (the tier, then the demotion) ascend; then the newest page first, then a
    page's units in source order.
    """
    if tuple(key[:-3]) != tuple(mark[:-3]):
        return tuple(key[:-3]) > tuple(mark[:-3])
    if key[-3] != mark[-3]:
        return key[-3] < mark[-3]
    if key[-2] != mark[-2]:
        return key[-2] < mark[-2]
    return key[-1] > mark[-1]


def ordered(items: Iterable[_Item], key: Callable[[_Item], Sequence[Any]]) -> list[_Item]:
    """`items` in the list's order of their keys."""
    listed = sorted(items, key=lambda item: (key(item)[-3], key(item)[-2], -key(item)[-1]), reverse=True)
    listed.sort(key=lambda item: tuple(key(item)[:-3]))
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
    #: A widened list's tier of the last unit shown; None for an exact list.
    tier: int | None = None

    def mark(self) -> tuple[Any, ...]:
        """The key of the last unit shown, in the list's own key form."""
        return self.after if self.tier is None else (self.tier, *self.after)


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
    #: A widened search's tiers; its keys carry the tier in front.
    tiering: Tiering | None = None
    #: Read the list whole, so the total is exact on every page.
    whole: bool = False
    #: `(exact, related)` counts of a widened list.
    tiers: tuple[int, int] | None = None

    def cache_key(self) -> tuple:
        if self.tiering is None and not self.whole:
            return (self.page_size, self.cursor)
        return (self.page_size, self.cursor, self.whole, None if self.tiering is None else self.tiering.digest())

    def result(self) -> tuple:
        return (self.applied, self.total, self.exact, self.start, self.changed, self.next, self.tiers)

    def restore(self, result: tuple | None) -> None:
        if result is not None:
            self.applied, self.total, self.exact, self.start, self.changed, self.next, self.tiers = result

    def tier_of(self, categories: Iterable[str]) -> int | None:
        """The tier a unit with these categories lists in; None for an exact list."""
        return None if self.tiering is None else self.tiering.tier(categories)

    def observe(self, current: str) -> None:
        """Record the memory's revision now; a cursor cut at another one marks the walk changed.

        A widened list also changes when the ties that decide its tiers do.
        """
        if self.tiering is not None:
            current = revision([current, self.tiering.digest()])
        self.revision = current
        self.changed = self.cursor is not None and (self.cursor.changed or self.cursor.revision != current)

    def seek(self) -> tuple[str, str, int] | None:
        """The `(updated, parent_path, source_order)` after which a store read starts, if any."""
        return None if self.cursor is None else self.cursor.after[1:]

    def place(
        self, keys: Sequence[Sequence[Any]], *, count: int | None = None, exhausted: bool = True,
        tier_counts: tuple[int, int, int] | None = None,
    ) -> list[int]:
        """The indexes of `keys`, in the list's order, that this page shows, recording the list's state.

        Without `count`, `keys` is the whole list: the total and the offset are exact. With `count`,
        `keys` is what a seek read after the cursor and `count` the store's count of the candidates
        (no fewer than the matches): the total is exact only when the read reached the list's end
        (`exhausted`) and the memory did not change since the first page.
        A tier seek provides the exact and related counts and the current number before the seek.
        """
        mark = None if self.cursor is None else self.cursor.mark()
        following = [index for index, key in enumerate(keys) if mark is None or follows(key, mark)]
        shown = following[: self.page_size]
        if tier_counts is not None:
            exact_count, related_count, offset = tier_counts
            total, exact = exact_count + related_count, True
            self.tiers = (exact_count, related_count)
        elif count is None:
            offset, total, exact = len(keys) - len(following), len(keys), True
        else:
            offset = 0 if self.cursor is None else self.cursor.position
            exact = exhausted and not self.changed
            total = offset + len(following) if exact else max(count, offset + len(following))
        self.applied, self.total, self.exact, self.start = True, total, exact, offset
        if self.tiering is not None and tier_counts is None:
            related = sum(1 for key in keys if key[0] != 0)
            self.tiers = (len(keys) - related, related)
        last = keys[shown[-1]] if shown else None
        self.next = (
            Cursor(
                offset + len(shown), self.revision, tuple(last[-4:]), self.changed,  # type: ignore[arg-type]
                None if self.tiering is None else int(last[0]),
            )
            if last is not None and len(following) > len(shown) else None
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
        **({"t": cursor.tier} if cursor.tier is not None else {}),
    }
    return _PREFIX + spell(payload)


def spell(payload: Mapping[str, Any]) -> str:
    """The body of a `more` value: the payload as JSON with sorted keys, the default separators and
    ASCII escapes, in base32, lower case and without padding. Nothing is compressed, so a port writes
    the same bytes."""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("ascii")
    return base64.b32encode(raw).decode("ascii").rstrip("=").lower()


def unspell(token: str, prefix: str) -> Any:
    """The payload of a `more` value that starts with `prefix`; ValueError for one past the size bound, checked
    before the body is decoded. A decoder then requires that the cursor it read encodes back to `token`."""
    body = token.removeprefix(prefix)
    if len(body) > _MAX_BODY_CHARS:
        raise ValueError("payload too large")
    return json.loads(base64.b32decode(body.upper() + "=" * (-len(body) % 8)))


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
        "Send more with the same arguments as the first call of the search that returned it, "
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
    if listing.tiers is not None:
        fields["tiers"] = {"exact": listing.tiers[0], "related": listing.tiers[1]}
    return fields


#: The `next_action` states of a list's reply; `ranked_paging` shares MORE_STATE.
MORE_STATE = "more_results"
CHANGED_STATE = "list_changed"
CHANGED_SUMMARY = "The memory changed since the first page, so matches may repeat or be missing."


def next_state(packet: Mapping[str, Any]) -> str | None:
    """The `next_action` state a page of a complete list asks for, or None when it asks for none."""
    if not isinstance(packet.get("total"), int) or not isinstance(packet.get("total_exact"), bool):
        return None
    if packet.get("continuation") is not None:
        return MORE_STATE
    return CHANGED_STATE if packet.get("list_changed") else None


def next_say(state: str, packet: Mapping[str, Any], search_call: str) -> str:
    """What the agent does next on a page of a complete list, in words that name the call."""
    again = "without more to get the whole list."
    if state == MORE_STATE:
        text = (
            f"More match. Call {search_call} again with the same arguments and more set to this "
            "reply's continuation for the next page."
        )
        return text + f" Search again {again}" if packet.get("list_changed") else text
    return f"The memory changed since the first page. Call {search_call} again {again}"


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def decode(token: object, request: str) -> Cursor:
    """The cursor that `token` carries for this exact search; INVALID_CONTINUATION naming what to change."""
    try:
        if not isinstance(token, str) or not token.startswith(_PREFIX):
            raise ValueError
        payload = unspell(token, _PREFIX)
        after = payload["a"]
        if (payload["v"] != _VERSION or not isinstance(payload["r"], str) or not isinstance(payload["g"], str)
                or not isinstance(after, list) or len(after) != 4
                or not all(isinstance(part, str) for part in after[1:3])
                or not all(_count(n) for n in (after[0], after[3], payload["p"]))
                or ("t" in payload and not (type(payload["t"]) is int and payload["t"] in (0, 1)))):
            raise ValueError
        cursor = Cursor(
            position=payload["p"], revision=payload["g"],
            after=(after[0], after[1], after[2], after[3]), changed=bool(payload.get("c")),
            tier=payload.get("t"),
        )
        # Only the exact bytes that encode writes pass: no other spelling, key order, key or number form.
        if encode(cursor, payload["r"]) != token:
            raise ValueError
    except (ValueError, TypeError, KeyError, IndexError, UnicodeError, RecursionError):
        raise not_returned() from None
    if payload["r"] != request:
        raise different_search()
    return cursor


def for_request(
    fields: Mapping[str, Any], *, limit: int, continuation: str | None, tiering: Tiering | None = None,
) -> UnitListing:
    """The page request of an owner search: its digest, its page size and, when continued, its cursor.

    A widened search passes its `tiering`; a `more` value continues only a list of its own kind. The digest
    tells a widened request from an exact one, so a value without a tier under a widened request continues the
    exact list that `WidenedListTooLong` fell back to, and the page has no `tiering`.
    """
    request = request_digest(fields)
    page_size = min(max(int(limit), 1), PAGE_CAP)
    cursor = decode(continuation, request) if continuation is not None else None
    if cursor is not None and cursor.tier is None:
        tiering = None
    elif cursor is not None and tiering is None:
        raise different_search()
    return UnitListing(
        request=request, page_size=page_size, cursor=cursor, tiering=tiering, whole=whole_requested(),
    )
