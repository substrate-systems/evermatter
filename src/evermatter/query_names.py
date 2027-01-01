"""What a name in a flat query means, when it is not exactly the name of a column.

A wrong reading of a column changes no data, and the reply names it, so a name with one possible meaning is read: through
case, a separator, a plural or one typing slip. A name with two meanings is refused, and both are named. A name with
none is refused where it decides which rows come back or in what order. Where it only asks for a column more, the
query answers without it and says so.

Only the columns of the caller's own field plan take part, so a withheld column reads exactly as an absent one.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import collection_profiles, page_ids, record_formats
from . import structured_collections as collections

#: The shortest word in which two neighbouring letters exchanged count as a slip, and in which one letter added or
#: left out does. Two short real names can be one letter apart, as `contact` and `contract` are.
_EXCHANGED_LETTERS = 6
_ONE_LETTER_MORE = 9
#: How alike an unknown name and a column must be for the refusal to name that column as the nearest.
_NEAREST_RATIO = 0.75
_SEPARATORS = re.compile(r"[\s_-]+")
_MAX_SHOWN = 64
#: The most row ids that one filter takes.
_MAX_IDS = 100


@dataclass(frozen=True, slots=True)
class Reading:
    """A query whose names are the collection's own, and the sentence that says what was read or left out."""

    query: dict[str, Any]
    note: str | None = None
    #: The column that the first unknown name resembles most, for the refusal of the query.
    nearest: str | None = None


def _words(name: str) -> list[str]:
    return [word for word in _SEPARATORS.split(name.casefold()) if word]


def _plain(name: str) -> str:
    return "".join(_words(name))


def _singular(name: str) -> str:
    plain = _plain(name)
    return plain[:-1] if plain.endswith("s") else plain


def _slip(asked: str, word: str) -> bool:
    """Whether `asked` is `word` with two neighbouring letters exchanged, or with one letter more or less."""
    if asked[:1] != word[:1] or [c for c in asked if c.isdigit()] != [c for c in word if c.isdigit()]:
        return False
    if len(asked) == len(word):
        apart = [at for at, (one, other) in enumerate(zip(asked, word, strict=True)) if one != other]
        return (len(word) >= _EXCHANGED_LETTERS and len(apart) == 2 and apart[1] == apart[0] + 1
                and asked[apart[0]] == word[apart[1]] and asked[apart[1]] == word[apart[0]])
    short, long = sorted((asked, word), key=len)
    return (len(long) == len(short) + 1 and len(short) >= _ONE_LETTER_MORE
            and any(long[:at] + long[at + 1:] == short for at in range(len(long))))


def _slipped(asked: str, column: str) -> bool:
    """Whether exactly one word of `asked` is a slip of the same word of `column`, and the rest are equal."""
    given, real = _words(asked), _words(column)
    if len(given) != len(real):
        return False
    apart = [(one, other) for one, other in zip(given, real, strict=True) if one != other]
    return len(apart) == 1 and _slip(*apart[0])


def _read(asked: str, columns: Sequence[str]) -> list[str]:
    """The columns that `asked` can mean, by the nearest kind of likeness that finds any."""
    if asked in columns:
        return [asked]
    for alike in (lambda column: _plain(column) == _plain(asked),
                  lambda column: _singular(column) == _singular(asked),
                  lambda column: _slipped(asked, column)):
        if found := [column for column in columns if alike(column)]:
            return found
    return []


def _nearest(asked: str, columns: Sequence[str]) -> str | None:
    """The one column that an unknown name resembles most, for its refusal; None when none is near."""
    found = difflib.get_close_matches(asked.casefold(), columns, n=1, cutoff=_NEAREST_RATIO)
    return found[0] if found else None


def _shown(name: str) -> str:
    return repr(name if len(name) <= _MAX_SHOWN else name[:_MAX_SHOWN] + "…")


def _ambiguous(asked: str, found: Sequence[str]) -> collections.CollectionError:
    return collections.CollectionError(
        "INVALID_RECORD_QUERY_FIELD",
        f"query field {_shown(asked)} can mean {collections.listed_within(found)}; name one of them")


def row_id_slot(manifest: collections.CollectionManifest) -> str | None:
    """The name under which a reply on this collection shows a row's id; None where the collection declares both."""
    return next((slot for slot in page_ids.ROW_ID_SLOTS if slot not in manifest.schema.fields), None)


def read(
    readable: collections.CollectionManifest, query: Mapping[str, Any], *,
    keys_of: Callable[[str], list[str]],
) -> Reading:
    """`query` with each name as the collection spells it.

    `keys_of` gives the keys of the readable rows that carry the id it is given. A saved view's names are its author's,
    and an expanded child table has names of its own, so neither is read here. A name that stays unknown is left as it
    is, and the query's own check refuses it.
    """
    if query.get("view") is not None or query.get("expand_children") or query.get("expand_child") is not None:
        return Reading(dict(query))
    columns = record_formats.query_columns(readable)
    key = collection_profiles.profile_for(readable.semantic_profile).item_id_property
    slot = row_id_slot(readable)
    read_as: dict[str, str] = {}
    unknown: list[str] = []

    def is_id(asked: Any) -> bool:
        return slot is not None and asked == slot

    def named(asked: Any) -> Any:
        if type(asked) is not str or not asked:
            return asked
        root, dot, rest = asked.partition(".")
        found = _read(root, columns)
        if len(found) > 1:
            raise _ambiguous(root, found)
        if not found:
            unknown.append(root)
        if not found or found[0] == root:
            return asked
        read_as[root] = found[0]
        return found[0] + dot + rest

    shaped = dict(query)
    for name in ("sort_by", "date_column"):
        if name in shaped:
            shaped[name] = named(shaped[name])
    if isinstance(aggregate := shaped.get("aggregate"), str) and ":" in aggregate:
        function, _, column = aggregate.partition(":")
        shaped["aggregate"] = f"{function}:{named(column.strip())}"
    if isinstance(filters := shaped.get("filters"), list):
        shaped["filters"] = [
            _filter_on_id(item, key, keys_of) if isinstance(item, Mapping) and is_id(item.get("column"))
            else {**item, "column": named(item["column"])} if isinstance(item, Mapping) and "column" in item else item
            for item in filters
        ]
    absent: list[str] = []
    if isinstance(asked_for := shaped.get("columns"), list) and asked_for:
        kept: list[Any] = []
        for asked in asked_for:
            if is_id(asked):
                continue  # Each returned row carries its id beside the columns.
            column = named(asked)
            if type(column) is str and column and column.split(".", 1)[0] not in columns:
                absent.append(column)
            elif column not in kept:
                kept.append(column)
        if kept:
            shaped["columns"] = kept
        elif not absent:
            shaped["columns"] = [key]
        else:
            absent = []  # Nothing that was asked for exists, so the query's own check refuses it.
    return Reading(shaped, _note(read_as, absent, columns), _nearest(unknown[0], columns) if unknown else None)


def _filter_on_id(item: Mapping[str, Any], key: str, keys_of: Callable[[str], list[str]]) -> dict[str, Any]:
    """A filter on a row's id as the same filter on its key. The id is no stored value, so only equality reads it."""
    op, value = item.get("op", "eq"), item.get("value")
    ids = [value] if op == "eq" else value if op == "in" else None
    if not isinstance(ids, list) or not ids or not all(type(one) is str for one in ids) or len(ids) > _MAX_IDS:
        raise collections.CollectionError(
            "INVALID_RECORD_QUERY_FIELD",
            f"query field {item.get('column')!r} is the id of a row; filter on it with eq and one id, or in and a list of ids")
    found = [found for one in ids for found in keys_of(one)]
    # No key is empty, so a filter on an empty one matches no row.
    return {"column": key, "op": "in", "value": list(dict.fromkeys(found)) or [""]}


def _note(read_as: Mapping[str, str], absent: Sequence[str], columns: Sequence[str]) -> str | None:
    parts = [f"Column {_shown(asked)} was read as {_shown(column)}." for asked, column in read_as.items()
             if _plain(asked) != _plain(column)]
    if absent:
        # A withheld column reads as an absent one, so the sentence speaks of what the caller can read.
        parts.append(f"There is no column {' or '.join(map(_shown, absent[:8]))} that you can read, so the rows leave "
                     f"{'them' if len(absent) > 1 else 'it'} out. Columns: {collections.listed_within(columns)}.")
    return " ".join(parts) or None
