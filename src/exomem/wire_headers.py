"""The two spellings an internal ``x-exomem-*`` HTTP header is read under.

While the product renames from Exomem to Evermatter every header that crosses
a process boundary carries two spellings: ``x-exomem-*``, which writers still
emit, and ``x-evermatter-*``, which readers in this release also accept. A
later release flips the writers once these readers are deployed everywhere, so
nothing here emits the new spelling.

Every reader goes through this module so the rule lives in one place: equal
values under both spellings are one header, and a conflicting pair is refused
the way that reader already refuses a malformed value. No spelling silently
wins a header that can carry authorization or integrity data.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

#: The spelling writers still emit, and the spelling readers also accept.
LEGACY_PREFIX = "x-exomem-"
RENAMED_PREFIX = "x-evermatter-"


def alias(name: str) -> str | None:
    """The renamed spelling of an internal header name, else None."""
    lowered = name.lower()
    if not lowered.startswith(LEGACY_PREFIX):
        return None
    return RENAMED_PREFIX + lowered[len(LEGACY_PREFIX):]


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

    A conflicting pair of spellings reads as absent, so the caller refuses it
    on its usual malformed-value path.
    """
    first, *rest = spellings(name.decode("latin-1"))
    found = _first(headers, first.encode("latin-1"))
    for other in rest:
        alternate = _first(headers, other.encode("latin-1"))
        if alternate is not None:
            if found is not None and found != alternate:
                return None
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


#: The internal-only header prefix under both spellings: a caller may never
#: supply either, so a listener strips both before they reach an author.
INTERNAL_HEADER_PREFIXES: tuple[bytes, ...] = tuple(
    spelling.encode("latin-1") for spelling in spellings(f"{LEGACY_PREFIX}internal-")
)
