"""The next page of an owner's ranked search, and an honest first line for a cut page.

A ranked search (a text or meaning search, or any search that the complete unit list in
`unit_listing` does not serve) has no true total: a deeper pool can always rank one more page.
So a full page says that more may match and mints a `more` value instead of a count.

Page one is the search as it runs today. Every later page runs the same request at one fixed
depth, `POOL_DEPTH`, the deepest page that a single search may ask for, and cuts its page from
that ranking with the page-one hits taken out. The `more` value carries short digests of the
page-one hits, the position in the deep ranking, a digest of that ranking and the last hit shown:

- page two never repeats a page-one hit, even when the shallow and the deep rankings disagree;
- later pages are cuts of one ranking, served from the find cache while the vault is unchanged;
- a ranking that moved between pages resumes after the last hit shown and is marked
  `list_changed`, never served as if it had stood still;
- the work per page is bounded: the depth is a constant, never read from the value.

The value is not signed: it holds only digests of hits the owner was shown and a position in the
owner's own ranking, so a forged one can only start that ranking at another point. It is bound to
one search by a digest of the request and spelled in lower-case base32, url-safe and without the
mixed-case runs that the egress credential scrubber reads as a secret.
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import unit_listing as unit_listing_module

#: The deepest ranking a continued page reads: the largest limit one search may ask for (`find`
#: caps its limit at 100). A page whose size reaches it has no deeper pool to continue into.
POOL_DEPTH = 100
_VERSION = 1
_PREFIX = "rp1."
_MAX_TOKEN_CHARS = 4096
#: Hex characters of one hit's digest: 48 bits, so a page of 99 hits collides with odds near 2**-35.
_HIT_DIGEST_CHARS = 12


def is_token(continuation: object) -> bool:
    """Whether `continuation` is a ranked page's `more` value, not a complete list's."""
    return isinstance(continuation, str) and continuation.startswith(_PREFIX)


def identity(hit: Any) -> str:
    """One hit's identity in a ranking: a unit by its ref, a dataset value or a page by its path."""
    unit_ref = getattr(hit, "unit_ref", None)
    if unit_ref:
        return f"u\0{unit_ref}"
    return f"{'v' if getattr(hit, 'dataset_value', False) else 'p'}\0{getattr(hit, 'path', '')}"


def _hit_digest(hit: Any) -> str:
    return hashlib.sha256(identity(hit).encode("utf-8")).hexdigest()[:_HIT_DIGEST_CHARS]


def _fingerprint(digests: Sequence[str]) -> str:
    """A digest of the ordered ranking: any added, removed or moved hit changes it."""
    return hashlib.sha256("\n".join(digests).encode("ascii")).hexdigest()[:16]


@dataclass(frozen=True)
class Cursor:
    """Where a continued page starts in the deep ranking with the page-one hits taken out."""

    seen: tuple[str, ...]
    position: int = 0
    #: The fingerprint of that ranking when the previous page was cut; empty before page two.
    fingerprint: str = ""
    #: The digest of the last hit the previous continued page showed; empty before page two.
    after: str = ""
    changed: bool = False


@dataclass
class RankedPage:
    """One page request of an owner's ranked search, and what the search found for it."""

    request: str
    page_size: int
    cursor: Cursor | None = None
    applied: bool = False
    offset: int = 0
    more_may_match: bool = False
    changed: bool = False
    next: Cursor | None = None
    pool_full: bool = field(default=False, repr=False)

    def find_limit(self, limit: int) -> int:
        """The limit the search runs at: the caller's on page one, the fixed depth after it."""
        return limit if self.cursor is None else POOL_DEPTH

    def rerank_bound(self, requested: int | None) -> int | None:
        """A caller's scorer bound, raised to the deep ranking's depth on a continued page.

        `find` refuses a bound below its limit; the deep ranking needs at least one score per hit.
        """
        if self.cursor is None or requested is None or isinstance(requested, bool) or not isinstance(requested, int):
            return requested
        return max(requested, POOL_DEPTH)

    def note_pool(self, ranked: int) -> None:
        """How many hits the deep ranking held before other lanes joined it."""
        self.pool_full = ranked >= POOL_DEPTH

    def first_page(self, hits: Sequence[Any]) -> None:
        """Record page one as released: a full page may hold more, and continues when a deeper pool exists."""
        self.applied = len(hits) >= self.page_size
        if not self.applied:
            return
        self.more_may_match = True
        if self.page_size < POOL_DEPTH:
            self.next = Cursor(seen=tuple(_hit_digest(hit) for hit in hits))

    def page_of(self, hits: Sequence[Any], *, incomplete: bool = False) -> list[Any]:
        """Cut a continued page from the deep ranking `hits`, recording where the next one starts.

        `incomplete` says the deep run lost part of its ranking (a lane warming or failed, a deadline):
        its end is then no proof that nothing more matches, so the page says more may match.
        """
        cursor = self.cursor
        if cursor is None:
            raise ValueError("only a continued page is cut from the deep ranking")
        seen = set(cursor.seen)
        rest: list[Any] = []
        digests: list[str] = []
        for hit in hits:
            digest = _hit_digest(hit)
            if digest not in seen:
                seen.add(digest)
                rest.append(hit)
                digests.append(digest)
        current = _fingerprint(digests)
        self.changed = cursor.changed
        if not cursor.fingerprint:
            start = 0
        elif cursor.fingerprint == current:
            start = min(cursor.position, len(rest))
        else:
            self.changed = True
            start = next(
                (index + 1 for index, digest in enumerate(digests) if digest == cursor.after),
                min(cursor.position, len(rest)),
            )
        stop = min(start + self.page_size, len(rest))
        self.applied = True
        self.offset = len(cursor.seen) + start
        self.next = (
            Cursor(cursor.seen, stop, current, digests[stop - 1], self.changed) if stop < len(rest) else None
        )
        self.more_may_match = self.next is not None or self.pool_full or incomplete
        return rest[start:stop]


def request_digest(fields: Mapping[str, Any], *, pack: bool, **ranking: Any) -> str:
    """A digest of everything that decides the ranking, kept apart from a complete list's digest.

    `ranking` holds the ranking switches a complete list does not read (graph, rerank and its bound).
    """
    return unit_listing_module.request_digest({**fields, **ranking, "pack": bool(pack), "paging": "ranked"})


def encode(cursor: Cursor, request: str) -> str:
    payload = {
        "v": _VERSION, "r": request, "s": "".join(cursor.seen), "p": cursor.position,
        "f": cursor.fingerprint, "a": cursor.after, **({"c": 1} if cursor.changed else {}),
    }
    raw = zlib.compress(json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii"), 9)
    return _PREFIX + base64.b32encode(raw).decode("ascii").rstrip("=").lower()


def _is_hex(text: object, *, length: int | None = None) -> bool:
    return (
        isinstance(text, str)
        and (length is None or len(text) == length)
        and all(char in "0123456789abcdef" for char in text)
    )


def decode(token: object, request: str) -> Cursor:
    """The cursor that `token` carries for this exact search; INVALID_CONTINUATION naming what to change."""
    try:
        if not is_token(token) or len(str(token)) > _MAX_TOKEN_CHARS:
            raise ValueError
        body = str(token).removeprefix(_PREFIX).upper()
        # A value that inflates past the bound was not minted here: refuse it without inflating it whole.
        payload = json.loads(unit_listing_module.inflate(base64.b32decode(body + "=" * (-len(body) % 8))))
        seen, position = payload["s"], payload["p"]
        fingerprint, after = payload["f"], payload["a"]
        if (
            payload["v"] != _VERSION or not isinstance(payload["r"], str)
            or not _is_hex(seen) or len(seen) % _HIT_DIGEST_CHARS
            or not isinstance(position, int) or isinstance(position, bool) or position < 0
            or not (fingerprint == "" or _is_hex(fingerprint, length=16))
            or not (after == "" or _is_hex(after, length=_HIT_DIGEST_CHARS))
        ):
            raise ValueError
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, zlib.error):
        raise unit_listing_module.not_returned() from None
    if payload["r"] != request:
        raise unit_listing_module.different_search()
    return Cursor(
        seen=tuple(seen[index:index + _HIT_DIGEST_CHARS] for index in range(0, len(seen), _HIT_DIGEST_CHARS)),
        position=position, fingerprint=fingerprint, after=after, changed=bool(payload.get("c")),
    )


def for_request(request: str, *, limit: int, continuation: str | None) -> RankedPage:
    """The page request of an owner's ranked search: its page size and, when continued, its cursor."""
    page_size = min(max(int(limit), 1), POOL_DEPTH)
    cursor = decode(continuation, request) if continuation is not None else None
    return RankedPage(request=request, page_size=page_size, cursor=cursor)


def reply_fields(page: RankedPage | None) -> dict[str, Any]:
    """`more_may_match`, and `offset`, `continuation` and `list_changed` when they apply.

    A page one that is not full gets none of them: its reply stays as it was.
    """
    if page is None or not page.applied:
        return {}
    fields: dict[str, Any] = {"more_may_match": page.more_may_match}
    if page.offset:
        fields["offset"] = page.offset
    if page.next is not None:
        fields["continuation"] = encode(page.next, page.request)
    if page.changed:
        fields["list_changed"] = True
    return fields


def summary(shown: int, envelope: Mapping[str, Any]) -> str:
    """The first line of a ranked page that was cut or continued: an outcome to repeat, never a total.

    The call that fetches the next page, or the advice to narrow, is the reply's `next_action`.
    """
    offset = int(envelope.get("offset") or 0)
    more = envelope.get("more_may_match") is True
    pool_end = more and envelope.get("continuation") is None
    if not offset:
        text = f"Found {shown} {'match' if shown == 1 else 'matches'}"
    elif shown:
        span = f"{offset + 1}" if shown == 1 else f"{offset + 1} to {offset + shown}"
        text = f"Found {shown} more {'match' if shown == 1 else 'matches'}, {span}"
    else:
        text = f"Found no more matches after the first {offset}"
    if pool_end:
        text += "; more may match, but this search cannot show more of them."
    elif more:
        text += "; more may match."
    elif shown:
        text += "; these are the last."
    else:
        text += "."
    if envelope.get("list_changed"):
        text = "The ranking changed since the previous page, so a match may repeat or be missing. " + text
    return text


#: The `next_action` states of a ranked page: fetch the next page, or narrow the search.
MORE_STATE = unit_listing_module.MORE_STATE
NARROW_STATE = "narrow_search"


def next_state(packet: Mapping[str, Any]) -> str | None:
    """The `next_action` state a ranked page's reply asks for, or None when it asks for none."""
    if not isinstance(packet.get("more_may_match"), bool):
        return None
    if packet.get("continuation") is not None:
        return MORE_STATE
    return NARROW_STATE if packet["more_may_match"] else None


def next_say(state: str, packet: Mapping[str, Any], search_call: str) -> str:
    """What the agent does next on a ranked page, in words that name the call."""
    if state == MORE_STATE:
        shown = len(packet.get("hits") or ())
        text = (
            f"More may match. Call {search_call} again with the same arguments and more set to this "
            f"reply's continuation for the next {max(shown, 1)}."
        )
        if packet.get("list_changed"):
            text += " To start over, search again without more."
        return text
    return f"This search cannot show more matches. Narrow the query or add a filter, then call {search_call} again."
