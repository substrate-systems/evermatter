"""Saves whose text a reader of YAML takes for something else than was meant, and saves that cite a page as a person's
editor leaves it: a time in another spelling, an empty line at the end of the header, a tab in it.

`cases.py` takes these cases in, so import that module first. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import (
    _ROSTER,
    READ,
    SAVED,
    TIDE,
    Case,
    Step,
    _create,
    _edit,
    _letter,
    _observe,
    _read,
    _reply,
    _shown,
)
from .cases_links import _LAST, _call, _made
from .cases_supersede import _supersede

_LOST = "UNREPRESENTABLE_RECORD_VALUE"
_TALLY, _LAMPS, _LIGHTS, _DATES = "Quay tally", "Quay lamps", "Quay switches", "Quay dates"
_LISTS = "".join(f"    {name}: {{type: array, items: {{type: {kind}}}}}\n" for name, kind in {
    "counts": "integer", "weights": "number", "lit": "boolean"}.items())
_SWITCH = '    "on": {type: string}\n'
_FOUND = "\n\n## Observations\n- [finding] {} #harbor"


def _cites(title: str, *letters: str) -> tuple[Step, ...]:
    """A new note that cites the letters, and what it and they say then."""
    note = _create(title, f"As they wrote.{_FOUND.format(f'The {title.lower()} was agreed')}",
                   sources=[f"[[Ice letters/{letter}]]" for letter in letters])
    return note, _read(title), *(_read(letter) for letter in letters)


def _filed(filler: str, first: int, headers: dict[str, str]) -> tuple[Step, ...]:
    """Another writer leaves letters with these lines in their headers. The index pages do not count them yet, so Python
    makes the next page and does."""
    letters = tuple(_letter(title, number, header) for number, (title, header) in enumerate(headers.items(), first))
    return _observe(_ROSTER, f"The {filler.lower()} was agreed", meanwhile=letters), _create(filler, f"By the pier.{_FOUND.format('By the pier')}")


def _dated(field: str, time: str) -> str:
    return f"{field}: {time}\ningested_into: []\n"


def _listed(end: str, dash: str = "  - ") -> str:
    return f'ingested_into:\n{dash}"[[{TIDE}]]"\n{end}'


def _taken_in(title: str, number: str, fields: str) -> tuple[Step, Step, Step]:
    """A collection of a vault from before the store, whose rows had files. The store holds its rows now, and Python still
    asks whether the header of a file would give each value back. It makes no such collection any more, so the first step
    takes that rule away for the call, and the next one gives it back."""
    look, create, first = _made(title, number, fields=fields, strategy="markdown-items", more="view_mode: summary\n")
    kept: list[Any] = []

    def freely(replies: Any) -> Any:
        from evermatter import records

        kept.append(records.require_store_storage)
        records.require_store_storage = lambda _manifest: None
        return create.arguments(replies)

    def bound(_replies: Any) -> Any:
        from evermatter import records

        records.require_store_storage = kept.pop()
        return first.arguments

    return look, create._replace(arguments=freely), first._replace(arguments=bound)


def _add(title: str, expect: str = SAVED, **values: Any) -> Step:
    return _call("add_record", title, "item", values, expect)


def _change(title: str, record: Any, expect: str = SAVED, **values: Any) -> Step:
    return _call("edit_record", title, "changes", values, expect, record=record)


def _rows(title: str) -> Step:
    return Step("query_records", {"collection": title}, READ)


CASES: tuple[Case, ...] = (
    # Python reads a moment with any one character before the offset, and keeps the moment, not the text.
    Case("create_note/cites_a_time_of_another_spelling", (
        *_filed("Ice clock shelf", 0x400, {
            "Letter at dawn": _dated("captured", "2026-10-24 09:30:05 +0200"),
            "Letter at noon": _dated("updated", "2026-10-24 09:30 +02:00"),
            "Letter at dusk": _dated("captured", "2026-10-24T18:30:05.5x+02:00"),
            "Letter at night": _dated("captured", "'2026-10-24T23:30:05+02:00:00.5'"),
            "Letter of no hour": _dated("captured", "2026-10-24 or later"),
            "Letter in time": _dated("captured", "2026-10-24T10:30:05+02:00"),
        }),
        *_cites("Ice dawn method", "Letter at dawn"), *_cites("Ice noon method", "Letter at noon"),
        *_cites("Ice dusk method", "Letter at dusk"), *_cites("Ice night method", "Letter at night"),
        *_cites("Ice hour method", "Letter of no hour"), *_cites("Ice time method", "Letter in time"),
    )),
    Case("create_note/cites_a_header_with_an_empty_end", (
        *_filed("Ice ink shelf", 0x410, {
            "Letter with a gap": _listed("\n"),
            "Letter with two gaps": _listed("\n\n", "- "),
            "Letter with a remark": _listed("# so far\n\n"),
            "Letter without a list": "ingested_into:\n\n",
            "Letter with a tab": "keeper: two\twords\ningested_into: []\n",
            "Letter with a close end": _listed(""),
        }),
        *_cites("Ice gap method", "Letter with a gap"), *_cites("Ice gaps method", "Letter with two gaps", "Letter with a gap"),
        *_cites("Ice remark method", "Letter with a remark"), *_cites("Ice list method", "Letter without a list"),
        *_cites("Ice tab method", "Letter with a tab"), *_cites("Ice end method", "Letter with a close end"),
    )),
    Case("create_note/tabs", (
        _create("Rope\tstore count", f"Nine coils.{_FOUND.format('Nine coils are left')}", tags=["low\ttide", "harbor"]), _shown(0),
        _edit(_reply(0, "path"), "set_tags", tags=["harbor", "ebb\ttide"]), _shown(0),
        _edit(_reply(0, "path"), "set_fields", fields={"keeper": "two\twords"}), _shown(0),
        _supersede(_reply(0, "path"), "Rope\tstore recount", "Ten coils.", tags=["high\ttide"]),
        Step("read_page", lambda replies: {"page": replies[-1].get("path") or replies[-1]["paths"][-1]}, READ), _shown(0),
    )),
    # A text whose own reading fails in YAML: a day that no calendar has, a number without digits, a bare tag.
    Case("create_note/texts_that_yaml_cannot_read", (
        _create("2023-02-29", f"No such day.{_FOUND.format('The day was left out')}", tags=["2023-02-29", "harbor"]), _shown(0),
        _create("0b_", f"No such number.{_FOUND.format('The number was left out')}"), _shown(2),
        _create("!!int x", f"No such type.{_FOUND.format('The type was left out')}", tags=["!!int"]), _shown(4),
        _edit(_reply(0, "path"), "set_fields", fields={"keeper": "!!bool x"}), _shown(0),
    )),
    # In a header the line of a list holds texts: a number or a truth in it comes back as a text. Python puts a text with a
    # `?` in quotes, since the mark could open a key.
    Case("add_record/filed_list_values", (
        *_taken_in(_TALLY, "f5", _LISTS),
        _add(_TALLY, _LOST, bird="tern", counts=[1, 2]), _add(_TALLY, _LOST, bird="tern", weights=[1.5]),
        _add(_TALLY, _LOST, bird="tern", lit=[True]), _add(_TALLY, bird="plover", tags=["?ebb"]),
        _add(_TALLY, _LOST, bird="tern", tags=["ebb", None]),
        _add(_TALLY, bird="gull", counts=[], lit=[], tags=["7", "true", "ebb?", "a ?b"]), _add(_TALLY, bird="tern", weights=[]),
        _rows(_TALLY),
    )),
    Case("edit_record/filed_list_values", (
        *_taken_in(_LAMPS, "f6", _LISTS), _add(_LAMPS, bird="tern", tags=["ebb"]),
        _change(_LAMPS, _reply(3, "id"), _LOST, counts=[1, 2]), _change(_LAMPS, _reply(3, "id"), tags=["ebb", "?low"]),
        _change(_LAMPS, _reply(5, "id"), tags=["ebb", "low"]), _rows(_LAMPS),
    )),
    # The name of a field stands in a header without quotes, and YAML takes this one for a truth.
    Case("add_record/a_filed_field_that_yaml_renames", (
        *_taken_in(_LIGHTS, "f7", _SWITCH), _add(_LIGHTS, _LOST, bird="tern", on="noon"), _add(_LIGHTS, bird="tern"), _rows(_LIGHTS),
    )),
    # A collection that the store made has no headers, so each of these values is kept.
    Case("add_record/list_values", (
        *_made("Pier tally", "f9", fields=_LISTS + _SWITCH), _add("Pier tally", bird="tern", counts=[1, 2], on="noon"),
        _add("Pier tally", bird="gull", weights=[1.5, 2], lit=[True, False], tags=["?ebb", "7"]),
        _change("Pier tally", _LAST, counts=[], tags=["ebb", "?low"]), _rows("Pier tally"),
    )),
    Case("add_record/texts_that_yaml_cannot_read", (
        *_taken_in(_DATES, "f8", "    seen: {type: string}\n"),
        *(_add(_DATES, bird=f"tern {number}", seen=text, tags=[text, "ebb"]) for number, text in enumerate((
            "2023-02-29T03:04:05", "2026-01-02T23:59:60", "2023-02-29", "!!int ", "!!int x", "!!bool x", "!!timestamp x", "0b_"))),
        _add(_DATES, bird="2023-02-29"), _change(_DATES, _LAST, seen="!!float x"), _rows(_DATES),
    )),
)
