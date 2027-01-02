"""The saves that find the log past its bound, so that its oldest entries move to an archive page.

Every save names its archive by a token of its own, so each way to save has a case. The cases of a run share one vault, and
a save that begins an archive leaves a short log behind, so each one fills the log again right before the save.
"""

from __future__ import annotations

from typing import Any

from .cases import (
    _ROSTER,
    _UNICODE,
    ANOTHER,
    READ,
    SAVED,
    Case,
    Edit,
    Step,
    _create,
    _edit,
    _episode,
    _observe,
    _read,
    _search,
)
from .cases_append import _UNIT, _append
from .cases_evidence_files import _keep as _evidence_file
from .cases_revert import _back, _words
from .cases_small_edits import _LINES, _link, _remove
from .cases_source_files import _keep as _source_file
from .cases_sources import _keep as _source
from .cases_supersede import _older, _replaced

_SEPARATOR = "\n---\n"
#: One entry in another alphabet, and one that opens in the way of an entry but on a quoted line.
_SHORT = ("\n## [2026-01-02] observe | Invented tide marks\n\n> The mark at pier {0} was read.\n",
          "\n## [2026-01-02] note | 港の印 — {0}\n\n> Größe gemessen\n> ## [not an entry]\n")
#: So long that the entries which every rotation keeps fit in half of the bound, and not in a quarter of it.
_ENTRIES = tuple(form + "> " + "Nine marks — 九つの印. " * 38 + "\n" for form in _SHORT)
#: So long that half of the bound holds a few alone.
_LONG_ENTRY = "\n## [2026-01-02] append | Invented tide table {0}\n\n> " + "Nine marks — 九つの印. " * 300 + "\n"


def _full(count: int = 120, forms: tuple[str, ...] = _ENTRIES) -> Step:
    """Another writer's entries on top of the log. So many take any log past its bound, unless ``count`` says fewer."""
    entries = "".join(forms[number % len(forms)].format(number) for number in range(count))
    return Step(ANOTHER, {}, READ, meanwhile=(Edit("log", _SEPARATOR, _SEPARATOR + entries),))


def _entry(number: int) -> Edit:
    """Another writer's entry, which comes between the plan of a save and its commit."""
    return Edit("log", _SEPARATOR, f"{_SEPARATOR}\n## [2026-01-03] note | Entry {number} of another hand\n\n> In between.\n")


def _text(words: str) -> dict[str, Any]:
    return {"content": f"{words}\n\n## Observations\n- [finding] {words} #harbor\n"}


CASES: tuple[Case, ...] = (
    Case("create_note/full_log", (
        _full(), _create("Mark reading method", **_text("Read the mark at dawn.")), _read("Mark reading method"),
        # The log is short now.
        _create("Mark painting method", **_text("Paint the mark in May.")), _search("Invented tide marks"),
        _full(20, (_LONG_ENTRY,)), _create("Mark cleaning method", **_text("Clean the mark in June.")),
        # So many of the short ones stay that a quarter of the bound is full.
        _full(1700, _SHORT), _create("Mark counting method", **_text("Count the mark at noon.")),
        _full(), _create("Mark hiring method", **_text("Hire the mark in July."), meanwhile=(_entry(1),)),
        # The save above left 50 entries. With 300 short ones it is within its bound, so nothing moves.
        _full(300, _SHORT), _create("Mark lending method", **_text("Lend the mark in May.")), _full(60),
        _create("Mark selling method", **_text("Sell it.")),
    )),
    Case("add_observation/full_log", (
        _full(), _observe(_ROSTER, "The marks were read by two keepers"),
        _full(20, (_LONG_ENTRY,)), _observe(_UNICODE, "Die Marke wurde gelesen — 印"), _read(_UNICODE, "history"),
    )),
    # The rows of a long log stand from the save before, and no other writer comes between, until the log rotates.
    Case("add_observation/long_log", (
        _full(300, _SHORT), _observe(_ROSTER, "The marks were painted at dawn"), _observe(_UNICODE, "Die Marke ist trocken — 印"),
        _create("Mark drying method", "The marks dry in the sun.\n\n## Observations\n- [finding] A mark was dried #harbor\n"),
        _words("Mark drying method", "sun", "wind"), _observe(_ROSTER, "The marks were painted at dusk"),
        _search("Invented tide marks"),
        _full(), _observe(_ROSTER, "The marks were painted at noon"), _observe(_ROSTER, "The marks were painted at night"),
    )),
    Case("edit_note/full_log", (
        _create("Mark ledger", "The marks are dry.\n\n## Observations\n- [finding] A mark was read #harbor\n" + _LINES),
        _full(), _words("Mark ledger", "dry", "wet"),
        _full(), _edit("Mark ledger", "replace_text", edits=[
            {"old_text": "The marks", "new_text": "All marks"}, {"old_text": "are wet", "new_text": "are cold"}]),
        _full(), _edit("Mark ledger", "set_tags", tags=["harbor", "marks"]),
        _full(), _edit("Mark ledger", "set_fields", fields={"depth": "two feet"}),
        _full(), _link("Mark ledger", _ROSTER, unit="planks"),
        _full(), _read("Mark ledger", "units"), _remove("Mark ledger", "Teer"),
        _words("Mark ledger", "cold", "warm"), _full(), _read("Mark ledger", "history"), _back("Mark ledger"),
        _read("Mark ledger"),
    )),
    Case("supersede_note/full_log", (
        _older("Mark"), _full(), _replaced("Mark"), _older("Post"), _full(20, (_LONG_ENTRY,)), _replaced("Post"),
    )),
    Case("manage_memory_file/full_log", (
        _create("Mark paint method", "Two coats." + _UNIT + "\n"), _full(), _append("A third coat.\n"), _append("A fourth coat.\n"),
    )),
    Case("save_episode/full_log", (
        _full(), _episode("Mark count", "The marks were counted twice.", worked_on=["Counted the marks"]),
        _full(), _episode("Mark count", "They were counted again.", worked_on=["Counted them again"]),
    )),
    Case("save_source/full_log", (
        _full(), _source("Letter about the marks", "The marks are nine.\n"),
        _full(20, (_LONG_ENTRY,)), _source("Letter about the piers", "The piers are ten.\n"),
    )),
    Case("save_source_file/full_log", (
        _full(), _source_file("Mark sheet", "mark-sheet.csv", b"mark,depth\n1,2\n"),
    )),
    Case("save_evidence/full_log", (
        _full(), Step("save_evidence", {"scope": "Harbor watch", "category": "Mark logs", "name": "marks.txt", "text": "Nine marks\n"}, SAVED),
    )),
    Case("save_evidence_file/full_log", (
        _full(), _evidence_file("mark-list.csv", b"mark,depth\n3,4\n"),
    )),
)
