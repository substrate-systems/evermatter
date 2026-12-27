"""The cases of a page put back as it stood before one of its changes."""

from __future__ import annotations

from typing import Any

from .cases import READ, SAVED, Case, Step, _create, _edit, _line, _observe, _read, _unit

_LINES = """

## Observations
- [finding] Two planks were rotten #slipway ^planks
- [finding] Teer schützt das Holz — 港口 #slipway (im Frühjahr) ^tar
- [decision] Oak goes in before the frost #slipway"""


def _page(title: str, text: str = "The loft is dry.", **more: Any) -> Step:
    """The cases run in one vault, one after the other, so each one makes the pages that it changes."""
    return _create(title, text + _LINES, **more)


def _words(note: str, old: str, new: str) -> Step:
    return _edit(note, "replace_text", old_text=old, new_text=new)


def _back(note: str, number: int = 0, expect: str = SAVED, *, step: int = -1, **more: Any) -> Step:
    """Back to before a change, which is ``number`` changes before the last one that this step read."""
    return _edit(note, "revert", expect, **{
        "revision": lambda replies: replies[step]["revision_history"]["revisions"][number]["version"], **more})


CASES = (
    Case("edit_note/revert_last", (
        _page("Rope loft"), _words("Rope loft", "dry", "wet"), _read("Rope loft", "history"), _back("Rope loft"),
        _read("Rope loft"), _read("Rope loft", "history"), _observe("Rope loft", "A line after it"),
    )),
    Case("edit_note/revert_further", (
        _page("Sail loft"), _words("Sail loft", "dry", "wet"), _words("Sail loft", "wet", "cold"),
        _observe("Sail loft", "The roof leaks — 雨"), _read("Sail loft", "history"), _back("Sail loft", 1),
        _read("Sail loft"),
    )),
    Case("edit_note/revert_twice", (
        _page("Net loft"), _words("Net loft", "dry", "wet"), _read("Net loft", "history"), _back("Net loft"),
        _read("Net loft", "history"), _back("Net loft"), _read("Net loft"), _read("Net loft", "history"),
    )),
    Case("edit_note/revert_tags", (
        _page("Tar shed", tags=["slipway"]), _edit("Tar shed", "set_tags", tags=["harbor", "tar"]),
        _read("Tar shed", "history"), _back("Tar shed"), _read("Tar shed"),
    )),
    Case("edit_note/revert_removal", (
        _page("Oar shed"), _read("Oar shed", "units"), _edit("Oar shed", "remove_observation", observation=_unit(0)),
        _read("Oar shed", "history"), _back("Oar shed"), _read("Oar shed"), _read("Oar shed", "units"),
    )),
    # The claim that took the place of the old one goes, and a relation of the store names both.
    Case("edit_note/revert_supersession", (
        _page("Coal shed"), _edit("Coal shed", "supersede_observation", unit="planks", text="One plank was rotten"),
        _read("Coal shed", "history"), _back("Coal shed", expect="REFERENCED_UNIT_CHANGED"), _read("Coal shed"),
    )),
    Case("edit_note/revert_unicode", (
        _page("Köge Boot — 港口", "Das Boot ist naß."), _words("Köge Boot — 港口", "naß", "trocken"),
        _read("Köge Boot — 港口", "history"), _back("Köge Boot — 港口"), _read("Köge Boot — 港口"),
    )),
    Case("edit_note/revert_related", (
        _page("Boat shed"), _create("Boat yard", "Beside the [[Boat shed]] and [[Boat shed#^tar]]." + _LINES),
        _observe("Boat yard", "It stands by the shed", links=[{"relation": "supports", "page": "Boat shed"}]),
        _words("Boat shed", "dry", "wet"), _read("Boat shed", "history"), _back("Boat shed"), _read("Boat shed"),
        _read("Boat yard"),
    )),
    Case("edit_note/revert_meanwhile", (
        _page("Ice house"), _words("Ice house", "dry", "wet"), _read("Ice house", "history"),
        _back("Ice house", meanwhile=[_line("Ice house")]), _read("Ice house"),
    )),
    Case("edit_note/revert_preview", (
        _page("Salt house"), _words("Salt house", "dry", "wet"), _read("Salt house", "history"),
        _back("Salt house", preview=True, expect=READ),
    )),
)
