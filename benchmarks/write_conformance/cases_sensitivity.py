"""The sensitivity classes of a new note and of a recap: what the caller declares, what the page then holds, and who
reads it.

These cases have a name of their own and not that of a command, because each is about both commands and their later
turns: `--command sensitivity` runs them. They come last, since they change the registry of each vault and, in the
governed one, its policy.

`cases` reads this file at its end, so import `cases` first.
"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from .cases import (
    _PYTHONS,
    GOVERNED,
    READ,
    SAVED,
    TIDE,
    Case,
    Step,
    _create,
    _edit,
    _episode,
    _read,
    _reply,
    _search,
)

_FOUND = "\n\n## Observations\n- [finding] The {} was read twice #harbor"
_UNKNOWN = "SENSITIVITY_CLASS_UNKNOWN"
_PAPERS, _RETIRED = "pilot-papers", "berth-papers"
_SHELL, _LOGBOOK = "Shell doctor bill", "Keeper logbook rules"
_ABSENT = object()
_HULL, _FARES = "Hull scraping hours", "Ferry fare sheet"


def _note(
    title: str, classes: Any = _ABSENT, expect: str = SAVED, *, rests_on: str | None = None, linked: bool = False,
) -> Step:
    """A new note. Without ``classes`` the call says nothing of them, which is another call than one with an empty list."""
    said = {} if classes is _ABSENT else {"sensitivity": classes}
    relation = f"\n\n## Relations\n- derived_from [[{rests_on}]]" if rests_on else ""
    return _create(title, f"Read the {title.lower()}." + _FOUND.format(title.lower()) + relation, expect, linked=linked, **said)


def _turn(subject: str, number: int, classes: Any = _ABSENT, expect: str = SAVED, *, of: int | None = None) -> Step:
    """A turn of the recap. ``of`` is the step that began it."""
    said = {} if classes is _ABSENT else {"sensitivity": classes}
    earlier = {} if of is None else {"episode": _reply(of, "episode")}
    return _episode(subject, f"Went through the {subject.lower()}, round {number}", expect,
                    worked_on=[f"Read page {number}"], **said, **earlier)


def _register(why: str, before: Any, **proposal: Any) -> Step:
    """A save of the registry. The scorer proves a save by a page or a record, and this is neither, so it is no claim."""
    return Step("manage_memory", lambda replies: {"operation": "schema.save", "arguments": {
        "subject": "sensitivity-classes", "why": why, "proposal": proposal,
        "expected_hash": before(replies) if callable(before) else before,
    }}, READ)


def _tagged(title: str, tag: str, mark: str | None = None) -> Step:
    """An edit of the note. ``mark`` says that Python could not read the page when it last derived whom it cites, and has to
    try again. No public call leaves a page of the store like that."""
    step = _edit(title, "set_tags", tags=["harbor", tag])

    def arguments(replies: Any) -> dict[str, Any]:
        from evermatter.collection_store import connection

        with closing(sqlite3.connect(connection.store_path(Path(os.environ["EVERMATTER_VAULT_PATH"])))) as store, store:
            store.execute("INSERT INTO store_meta(key, value) SELECT ? || path, ? FROM store_pages WHERE '/' || path LIKE ?",
                          (f"sensitivity_{mark}:", str(time.time_ns()), f"%/{title}.md"))
        return step.arguments(replies)

    return step if mark is None else step._replace(arguments=arguments)


def _removed(of: int) -> Step:
    """The removal of the page that this earlier step saved, whatever cites it."""
    return Step("manage_memory", lambda replies: {
        "operation": "files.delete", "arguments": {"path": replies[of]["path"], "confirm": True, "force_orphan": True}}, SAVED)


_CLASS_POLICY = {
    "scopes/tar-ledgers.yaml": "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FD0\nname: Tar ledgers\nsensitivity: [financial]\n",
    "rules/tar-ledgers.yaml": "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FD1\n"
                              'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FD0"]\naudience: external\nceiling: 0\n',
}


def _govern_a_class() -> Step:
    """The owner's editor keeps the pages of one class from outside readers, and the owner reads a page.

    No public call does it here: `governance.propose` refuses a scope of a class in this vault, whose attachments have no
    class to go by. An `Edit` adds pages only.
    """
    def arguments(_replies: Any) -> dict[str, Any]:
        from evermatter.governance import policy

        for name, text in _CLASS_POLICY.items():
            file = policy.governance_root(Path(os.environ["EVERMATTER_VAULT_PATH"])) / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")
        return {"page": TIDE}

    return Step("read_page", arguments, READ)


CASES: tuple[Case, ...] = (
    Case("sensitivity/note_none", (
        _note("Net mending hours"), _note("Lamp trimming hours", []), _note("Deck washing hours", None),
        _read("Net mending hours"), _read("Lamp trimming hours"), _read("Deck washing hours"), _search("trimming hours"),
    )),
    Case("sensitivity/recap_none", (
        _turn("Winch greasing", 1), _turn("Hatch painting", 1, []), _turn("Oar carving", 1, None),
        _turn("Winch greasing", 2, [], of=0), _turn("Hatch painting", 2, of=1), _turn("Oar carving", 2, None, of=2),
        _read("Winch greasing"), _read("Hatch painting"), _read("Oar carving", "history"), _search("hatch painting"),
    )),
    Case("sensitivity/note_classes", (
        _note(_SHELL, ["health"]), _note("Pilot passport copy", ["identity", "financial"]),
        _note("Mooring fee list", ["identity", "financial"][::-1]), _note("Tar invoice pile", ["financial", "financial"]),
        _note("Fever watch log", [" Health\n", "FINANCIAL", "health"]),
        _read(_SHELL), _read("Pilot passport copy"), _read("Mooring fee list"), _read("Tar invoice pile"),
        _read("Fever watch log"), _read(_SHELL, external=True), _search("shell doctor"),
    )),
    Case("sensitivity/note_cited", (  # the first page takes the class of the second, which it cites before it is there
        _note("Crane repair story", rests_on="Crane doctor bill"), _note("Crane doctor bill", ["health"]),
        _note("Crane wage story", rests_on="Crane doctor bill", linked=True), _note("Crane rope bill", ["financial"]),
        _read("Crane repair story"), _read("Crane doctor bill"), _read("Crane wage story"),
    )),
    Case("sensitivity/page_marked", (  # the save after the one that Python makes finds no mark any more
        _note(_HULL), _tagged(_HULL, "hull", "unread"), _tagged(_HULL, "paint"), _tagged(_HULL, "tar", "untold"),
        _tagged(_HULL, "rust"), _read(_HULL),
    )),
    Case("sensitivity/page_removed", (  # which a page cites before the removal, after it, and once there is a new page
        _note(_FARES), _note("Ferry crew sheet", rests_on=_FARES, linked=True), _removed(0),
        _note("Ferry rope sheet", rests_on=_FARES), _tagged("Ferry crew sheet", "crew"), _note(_FARES),
        _note("Ferry lamp sheet", rests_on=_FARES, linked=True), _read("Ferry crew sheet"), _read("Ferry rope sheet"),
    )),
    Case("sensitivity/note_unknown", (
        _note("Gull count sheet", ["gull-papers"], _UNKNOWN), _note("Gull count sheet", ["health", ""], _UNKNOWN),
        _note("Gull count sheet", []), _read("Gull count sheet"),
    )),
    Case("sensitivity/recap_classes", (
        _turn("Sick bay round", 1, ["health"]), _turn("Toll book round", 1, ["identity", "financial"]),
        _turn("Sick bay round", 2, ["Health", "health"], of=0), _turn("Sick bay round", 3, of=0),
        _turn("Sick bay round", 4, ["financial"], "EPISODE_INVALID", of=0),
        _turn("Sick bay round", 4, [], "EPISODE_INVALID", of=0),
        _turn("Toll book round", 2, ["financial", "identity"], of=1), _turn("Toll book round", 3, None, of=1),
        _read("Sick bay round"), _read("Toll book round"), _read("Sick bay round", "history"), _search("toll book"),
        _turn("Plain bilge round", 1), _turn("Plain bilge round", 2, ["health"], "EPISODE_INVALID", of=12),
        _turn("Gull colony round", 1, ["gull-papers"], _UNKNOWN), _read("Plain bilge round"),
    )),
    Case("sensitivity/own_and_retired", (
        _register("Invented papers of the pilots.", "none", upsert={
            name: {"label": name.replace("-", " ").capitalize(), "description": f"the invented {name.replace('-', ' ')}"}
            for name in (_PAPERS, _RETIRED)}),
        _note("Pilot roster papers", ["Pilot papers"]), _note("Berth roster papers", ["health", _RETIRED]),
        _turn("Berth paper round", 1, [_RETIRED]),
        Step("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "sensitivity-classes"}}, READ),
        _register("The berth papers are gone.", _reply(4, "content_hash"), deprecate={_RETIRED: None}),
        _note("Late berth papers", [_RETIRED], _UNKNOWN), _turn("Late berth round", 1, [_RETIRED], _UNKNOWN),
        _turn("Berth paper round", 2, of=3), _turn("Berth paper round", 3, [_RETIRED], of=3),
        _read("Berth roster papers"), _read("Berth paper round"), _read("Pilot roster papers"),
    )),
    Case("sensitivity/policy_without_class", (
        _note(_LOGBOOK, ["financial"]), _note("Keeper lantern rules", []), _turn("Keeper rules round", 1, []),
        _turn("Keeper rules round", 2, of=2), _turn("Keeper wages round", 1, ["financial"]),
        _read(_LOGBOOK), _read(_LOGBOOK, external=True), _read("Keeper rules round"),
    ), GOVERNED),
    Case("sensitivity/policy_with_class", (  # a recap waits for its classes before it is in the caller's ledger
        _govern_a_class(),
        _note("Tar ledger summary", ["financial"]), _note("Tar kettle summary", ["health"]), _note("Tar brush summary", []),
        _turn("Tar ledger round", 1, ["financial"]), _turn("Tar brush round", 1), _turn("Tar brush round", 2, of=5),
        _read("Tar ledger summary"), _read("Tar ledger round"),
        _read("Tar ledger summary", external=True, expect="NOT_FOUND"), _read("Tar ledger round", external=True, expect="NOT_FOUND"),
        _read("Tar kettle summary", external=True), _read("Tar brush round"), _search("tar ledger"),
    ), GOVERNED, python=_PYTHONS),
)
