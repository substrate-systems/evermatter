"""The two spellings an internal ``x-exomem-*`` HTTP header travels under.

While the product renames from Exomem to Evermatter every header that crosses
a process boundary carries two spellings: ``x-exomem-*``, the original name,
and ``x-evermatter-*``, the renamed one. Readers accept either spelling and
writers emit both with the same value, so installed clients, the gateway and
other readers that only know the old spelling keep working. A later release
drops the old spelling once every reader is deployed.

A few headers keep one spelling, each with its reason at the writer: a header
that an intermediary rewrites, consumes or allows by exact name (the upload
secret, the cell refusal mark, the trusted-ingress header), and a request
credential whose reader refuses two values (the authorization session, CSRF).
Each still needs its own flip before the old spelling can go.

Every reader and writer goes through this module so the rule lives in one
place: equal values under both spellings are one header, and a conflicting
pair is refused the way that reader already refuses a malformed value. No
spelling silently wins a header that can carry authorization or integrity
data.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, MutableMapping
from typing import TypeVar

_T = TypeVar("_T", str, bytes)

#: The spelling writers have always emitted, and the spelling they now also
#: emit; readers accept either.
LEGACY_PREFIX = "x-exomem-"
RENAMED_PREFIX = "x-evermatter-"
#: The one legacy header that drops the `x-` marker entirely.
LEGACY_BARE_PREFIX = "exomem-"
RENAMED_BARE_PREFIX = "evermatter-"


def alias(name: str) -> str | None:
    """The other spelling of an internal header name, else None."""
    lowered = name.lower()
    if lowered.startswith(LEGACY_PREFIX):
        return RENAMED_PREFIX + lowered[len(LEGACY_PREFIX):]
    if lowered.startswith(RENAMED_PREFIX):
        return LEGACY_PREFIX + lowered[len(RENAMED_PREFIX):]
    if lowered.startswith(LEGACY_BARE_PREFIX):
        return RENAMED_BARE_PREFIX + lowered[len(LEGACY_BARE_PREFIX):]
    if lowered.startswith(RENAMED_BARE_PREFIX):
        return LEGACY_BARE_PREFIX + lowered[len(RENAMED_BARE_PREFIX):]
    return None


def spellings(name: str) -> tuple[str, ...]:
    """Every accepted spelling of a header name, the caller's spelling first."""
    alternate = alias(name)
    return (name, alternate) if alternate is not None else (name,)


def read(get: Callable[[str], str | None], name: str) -> str | None:
    """The merged value of a header a request may spell either way.

    `get` is a `mapping.get`-style lookup of one header name. Equal values
    under both spellings are one header. A conflicting pair reads as an empty
    value, which every caller refuses on its usual malformed-value path.
    """
    first, *rest = spellings(name)
    value = get(first)
    for other in rest:
        alternate = get(other)
        if alternate is not None:
            if value is not None and value != alternate:
                return ""
            value = alternate
    return value


def present(headers: Mapping[str, object], name: str) -> bool:
    """Whether the header arrived under either accepted spelling."""
    return any(spelling in headers for spelling in spellings(name))


def _first(headers: Iterable[tuple[bytes, bytes]], name: bytes) -> bytes | None:
    for key, value in headers:
        if key.lower() == name:
            return value
    return None


def _all(headers: Iterable[tuple[bytes, bytes]], name: bytes) -> list[bytes]:
    return [value for key, value in headers if key.lower() == name]


def raw_value(headers: Iterable[tuple[bytes, bytes]], name: bytes) -> str | None:
    """`read` over a raw header list: the first value, latin-1 decoded.

    A conflicting pair of spellings reads as an empty value, so the caller
    treats it as malformed rather than absent.
    """
    first, *rest = spellings(name.decode("latin-1"))
    found = _first(headers, first.encode("latin-1"))
    for other in rest:
        alternate = _first(headers, other.encode("latin-1"))
        if alternate is not None:
            if found is not None and found != alternate:
                return ""
            found = alternate
    return found.decode("latin-1") if found is not None else None


def raw_values(headers: Iterable[tuple[bytes, bytes]], name: bytes) -> list[bytes]:
    """Every value under either accepted spelling of a raw header name.

    Identical lists collapse into one; a conflicting pair concatenates, so a
    caller that requires exactly one value refuses it on its usual path.
    """
    first, *rest = spellings(name.decode("latin-1"))
    merged = _all(headers, first.encode("latin-1"))
    for other in rest:
        alternate = _all(headers, other.encode("latin-1"))
        if alternate and alternate != merged:
            merged = [*merged, *alternate] if merged else alternate
    return merged


def write(headers: MutableMapping[str, str], name: str, value: str) -> None:
    """Set `name` under every spelling a writer emits.

    The pair is derived from `name` by `spellings`, never a second hand-kept
    table: a name without an alias is set exactly once.
    """
    for spelling in spellings(name):
        headers[spelling] = value


def write_pairs(pairs: Iterable[tuple[_T, _T]]) -> list[tuple[_T, _T]]:
    """The header pair list with every internal name set under both spellings.

    A pair whose name has no alias passes through unchanged, so a mixed list
    is safe to expand whole.
    """
    expanded: list[tuple[_T, _T]] = []
    for name, value in pairs:
        if isinstance(name, bytes):
            emitted: Iterable[_T] = (
                s.encode("latin-1") for s in spellings(name.decode("latin-1"))  # type: ignore[misc]
            )
        else:
            emitted = spellings(name)  # type: ignore[arg-type]
        expanded.extend((spelling, value) for spelling in emitted)
    return expanded
