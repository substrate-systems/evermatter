"""What a name in a flat query means, when it is not exactly the name of a column.

A wrong reading of a column changes no data, and the reply names it, so a name with one possible meaning is read: through
case, a separator, a plural or one typing slip. Two names whose numbers differ never mean the same. A name with two
meanings is refused, and both are named. A name with none is refused where it decides which rows come back or in what
order. Where it only asks for a column more, the query answers without it and says so.

Only the columns of the caller's own field plan take part, so a withheld column reads exactly as an absent one. A query
whose names are all exact is handed on untouched.
"""

from __future__ import annotations

import difflib
import itertools
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import collection_profiles, collection_refs, page_ids, query_data, record_formats
from . import structured_collections as collections
from .cli_ops import OpError

#: The shortest word in which two neighbouring letters exchanged count as a slip, and in which one letter added or
#: left out does. Two short real names can be one letter apart, as `contact` and `contract` are.
_EXCHANGED_LETTERS = 6
_ONE_LETTER_MORE = 9
#: How alike an unknown name and a column must be for the refusal to name that column as the nearest.
_NEAREST_RATIO = 0.75
_SEPARATORS = re.compile(r"[\s_-]+")
_MAX_SHOWN = 64
#: The most names, or row ids, that one note lists.
_MAX_LISTED = 8
#: The most row ids that one filter takes.
_MAX_IDS = 100


@dataclass(frozen=True, slots=True)
class Reading:
    """A query whose names are the collection's own, and the sentence that says what was read or left out."""

    query: dict[str, Any]
    note: str | None = None
    #: What the refusal of each name that stayed unknown adds, by the name as the query gives it.
    hints: Mapping[str, str] = field(default_factory=dict)


def words(name: str) -> list[str]:
    """The words of `name`, without its case and its separators."""
    return [word for word in _SEPARATORS.split(name.casefold()) if word]


def _plain(name: str) -> str:
    return "".join(words(name))


def _numbers(name: str) -> list[str]:
    """The groups of digits of `name`: `q_1_1` and `q_11` differ in them, and `Quarter 2` and `quarter_2` do not."""
    return ["".join(group) for number, group in itertools.groupby(name, str.isnumeric) if number]


def _singular(name: str) -> str:
    plain = _plain(name)
    return plain[:-1] if len(plain) > 1 and plain.endswith("s") else plain


def _slip(asked: str, word: str) -> bool:
    """Whether `asked` is `word` with two neighbouring letters exchanged, or with one letter more or less."""
    if asked[:1] != word[:1]:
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
    given, real = words(asked), words(column)
    if len(given) != len(real):
        return False
    apart = [(one, other) for one, other in zip(given, real, strict=True) if one != other]
    return len(apart) == 1 and _slip(*apart[0])


def readings(asked: str, columns: Sequence[str]) -> list[str]:
    """The columns that `asked` can mean, by the nearest kind of likeness that finds any."""
    if asked in columns:
        return [asked]
    if not _plain(asked):
        return []
    near = [column for column in columns if _numbers(column) == _numbers(asked)]
    for alike in (lambda column: _plain(column) == _plain(asked),
                  lambda column: _singular(column) == _singular(asked),
                  lambda column: _slipped(asked, column)):
        if found := [column for column in near if alike(column)]:
            return found
    return []


def _nearest(asked: str, columns: Sequence[str]) -> str | None:
    """The one column that an unknown name resembles most, for its refusal; None when none is near."""
    folded = {column.casefold(): column for column in columns}
    found = difflib.get_close_matches(asked.casefold(), folded, n=1, cutoff=_NEAREST_RATIO)
    return folded[found[0]] if found else None


def shown(name: str) -> str:
    """`name`, which the caller wrote, as a sentence quotes it."""
    return repr(name if len(name) <= _MAX_SHOWN else name[:_MAX_SHOWN] + "…")


def _either(names: Sequence[str]) -> str:
    more = f" and {len(names) - _MAX_LISTED} more" if len(names) > _MAX_LISTED else ""
    return " or ".join(map(shown, names[:_MAX_LISTED])) + more


def _ambiguous(asked: str, found: Sequence[str], columns: Sequence[str]) -> collections.CollectionError:
    return collections.CollectionError(
        "INVALID_RECORD_QUERY_FIELD",
        f"query field {shown(asked)} can mean {collections.listed_within(found)}; name one of them; "
        f"readable columns: {collections.listed_within(columns)}")


def row_id_slot(readable: collections.CollectionManifest) -> str | None:
    """The name under which a reply on this collection shows a row's id, where no field can be meant by it.

    None where the collection declares every such name, or has a field of that name in another case: the field wins.
    """
    fields = readable.schema.fields
    slot = next((slot for slot in page_ids.ROW_ID_SLOTS if slot not in fields), None)
    return None if any(name.casefold() == slot for name in fields) else slot


def read(
    readable: collections.CollectionManifest, query: Mapping[str, Any], *, row_ids: bool = True,
    keys_of: Callable[[Sequence[str]], Mapping[str, Sequence[str]]],
) -> Reading:
    """`query` with each name as the collection spells it.

    `row_ids` says whether the rows of this collection carry an id at all. `keys_of` gives, for each of the row ids that
    it is given, the keys of the readable rows that carry it, and it is asked once. A saved view's names are its
    author's, and an expanded child table has names of its own, so neither is read here. A name that stays unknown is
    left as it is, and the query's own check refuses it.
    """
    if query.get("view") is not None or query.get("expand_children") or query.get("expand_child") is not None:
        return Reading(dict(query))
    profile = collection_profiles.profile_for(readable.semantic_profile)
    columns = record_formats.query_columns(readable)
    key = profile.item_id_property
    slot = row_id_slot(readable) if row_ids else None
    read_as: dict[str, str] = {}
    unknown: list[str] = []

    def named(asked: Any) -> Any:
        if type(asked) is not str or not asked:
            return asked
        root, dot, rest = asked.partition(".")
        found = [] if root == slot else readings(root, columns)
        if len(found) > 1:
            raise _ambiguous(root, found, columns)
        if not found:
            unknown.append(asked)
            return asked
        if found[0] == root:
            return asked
        read_as[root] = found[0]
        return found[0] + dot + rest

    shaped = dict(query)
    ids: dict[int, list[str]] = {}
    if isinstance(filters := shaped.get("filters"), list):
        shaped["filters"] = list(filters)
        for at, item in enumerate(filters):
            if not isinstance(item, Mapping) or "column" not in item:
                continue
            if slot is not None and item["column"] == slot and (asked_ids := _ids(item, readable.semantic_profile)):
                ids[at] = asked_ids
            elif (column := named(item["column"])) != item["column"]:
                shaped["filters"][at] = {**item, "column": column}
    absent: list[str] = []
    if isinstance(asked_for := shaped.get("columns"), list) and asked_for:
        before = len(unknown)
        kept = [(asked, named(asked)) for asked in asked_for if slot is None or asked != slot]
        absent = unknown[before:]
        del unknown[before:]
        present = [column for asked, column in kept if asked not in absent]
        # The identity of a row is no answer to a question about other columns, and a tool can add it by itself.
        if absent and all(column in (key, collection_refs.ITEM_VERSION_COLUMN) for column in present):
            shaped["columns"], unknown, absent = absent, unknown + absent, []
        else:
            shaped["columns"] = present or [key]  # Each returned row carries its id beside the columns.
    for name in ("sort_by", "date_column"):
        if name in shaped:
            shaped[name] = named(shaped[name])
    if isinstance(aggregate := shaped.get("aggregate"), str) and (column := aggregate.partition(":")[2].strip()):
        if (found := named(column)) != column:
            function, _, given = aggregate.partition(":")
            shaped["aggregate"] = f"{function}:{given.replace(column, found, 1)}"
    missing: list[str] = []
    if ids:
        rows = keys_of(list(dict.fromkeys(one for asked_ids in ids.values() for one in asked_ids)))
        for at, asked_ids in ids.items():
            keys = list(dict.fromkeys(found for one in asked_ids for found in rows.get(one, ())))
            missing += [one for one in asked_ids if not rows.get(one)]
            # No key is empty, so a filter on an empty one matches no row.
            shaped["filters"][at] = {**filters[at], "column": key, "op": "in", "value": keys or [""]}
    return Reading(shaped, _note(read_as, absent, list(dict.fromkeys(missing)), columns),
                   {asked: hint for asked in unknown if (hint := _hint(asked, slot, columns))})


def _ids(item: Mapping[str, Any], profile: str) -> list[str] | None:
    """The row ids that a filter on a row's id names, or None where it asks anything but equality with row ids.

    The id is no stored value, so only equality reads it. Another value, such as a key, a title or a number, can be no
    row's id, so the query refuses it instead of finding nothing.
    """
    op, value = item.get("op", query_data.DEFAULT_OP), item.get("value")
    asked = [value] if op == "eq" else value if op == "in" else None
    if not isinstance(asked, list) or not 0 < len(asked) <= _MAX_IDS or not all(type(one) is str for one in asked):
        return None
    try:
        found = [collection_refs.row_reference(one, profile=profile) for one in asked]
    except OpError:
        return None
    return found if all(map(page_ids.is_page_id, found)) else None


def _hint(asked: str, slot: str | None, columns: Sequence[str]) -> str | None:
    """What the refusal of an unknown name adds: how a filter names a row, or the column that resembles the name most."""
    root = asked.partition(".")[0]
    if slot is not None and root == slot:
        return (f"{slot!r} is the id of a row, which only a filter reads: "
                f"eq and one id, or in and a list of at most {_MAX_IDS} ids")
    nearest = _nearest(root, columns)
    return None if nearest is None else f"the nearest is {nearest!r}"


def _note(read_as: Mapping[str, str], absent: Sequence[str], missing: Sequence[str], columns: Sequence[str]) -> str | None:
    parts = [f"Column {shown(asked)} was read as {shown(column)}." for asked, column in read_as.items()]
    # A withheld column or row reads as an absent one, so each sentence speaks of what the caller can read.
    if absent:
        parts.append(f"There is no column {_either(absent)} that you can read, so the rows leave "
                     f"{'them' if len(absent) > 1 else 'it'} out. Columns: {collections.listed_within(columns)}.")
    if missing:
        parts.append(f"No row that you can read has the id {_either(missing)}.")
    return " ".join(parts) or None
