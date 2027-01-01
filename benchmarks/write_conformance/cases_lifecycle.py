"""The cases of a page that goes to the bin and comes back, as `files.delete` and `files.recover` of `manage_memory` ask."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .cases import (
    ANY,
    GOVERNED,
    READ,
    SAVED,
    Case,
    Edit,
    Replies,
    Step,
    _create,
    _read,
    _recall,
    _search,
    entry,
)
from .cases_supersede import _older, _replaced

_SHED = "Shed papers"
_UNIT = "\n\n## Observations\n- [finding] Oak planks outlast pine #harbor"


def _beside(replies: Replies, name: str) -> str:
    """The path of a page in a folder that holds no compiled pages, below the managed folder of the first reply's note."""
    return f"{replies[0]['path'].partition('Insights/')[0].removesuffix('Notes/')}{_SHED}/{name}.md"


def _paper(name: str, content: str, *, noted: bool = False) -> Step:
    """A page with these bytes and no others, which no rule for compiled pages reads: or, when ``noted``, beside the first note."""
    def arguments(replies: Replies) -> dict[str, Any]:
        path = f"{replies[0]['path'].rpartition('/')[0]}/{name}.md" if noted else _beside(replies, name)
        return {"operation": "files.create", "arguments": {"path": path, "content": content, "parents": True}}

    return Step("manage_memory", arguments, SAVED)


def _bin() -> Step:
    """What lies in the bin, the newest first."""
    return Step("inspect_memory", {"operation": "files.trash", "arguments": {}}, READ)


def _saved(reply: Any) -> str:
    """The page that a step saved: of two, the newer version."""
    return reply["path"] if "path" in reply else reply["paths"][-1]


def _delete(
    step: int, expect: str = SAVED, *, dead: Sequence[int] = (), meanwhile: Sequence[Edit] = (), **more: Any,
) -> Step:
    """Puts the page that this earlier step saved into the bin. ``dead`` names the steps whose pages may lose their link."""
    def arguments(replies: Replies) -> dict[str, Any]:
        expected = {"expected_dead_inbound": [replies[each]["path"] for each in dead]} if dead else {}
        return {"operation": "files.delete", "arguments": {"path": _saved(replies[step]), "confirm": True, **expected, **more}}

    return Step("manage_memory", arguments, expect, meanwhile=meanwhile)


_HEADERS = (
    "seen: 2026-01-02\nmany: 3\nis_new: yes\nnone:", "at: 2026-01-02T03:04:05Z", "at: 2026-01-02 03:04:05.5", "width: 1.50\nfar: 1e-7",
    "tags: [tarp, \"ö\"]", "nested: {b: 1, a: [2, 3], c: {}, d: []}", "2: two", "title: A sheet",
)


def _named(operation: str, path: Any, expect: str, **more: Any) -> Step:
    """An operation on the path that the earlier replies give."""
    return Step("manage_memory", lambda replies: {"operation": operation, "arguments": {"path": path(replies), **more}}, expect)


def _draft(title: str) -> str:
    """The text of a compiled note that is no current one yet."""
    return (f"---\ntype: insight\ntitle: {title}\nstatus: draft\ncreated: 2026-01-02\nupdated: 2026-01-02\n---\n# {title}\n\n"
            "## Observations\n\n- [finding] The invented oar is ash #harbor\n")


def _recover(name: str, expect: str = SAVED, *, number: int = 0, field: str = "trash_path", to: str = "", **more: Any) -> Step:
    """Brings back the entry of the page of this name. ``to`` is a page beside the plain ones."""
    def arguments(replies: Replies) -> dict[str, Any]:
        listed = next(reply for reply in reversed(replies) if "orphan_sidecars" in reply)
        place = {"restore_path": _beside(replies, to)} if to else {}
        return {"operation": "files.recover", "arguments": {field: entry(listed, name, number), **place, **more}}

    return Step("manage_memory", arguments, expect)


#: The first step of most cases is a note, whose reply names the managed folder of the layout. No case ends with a recovery:
#: the listing of the bin's files that this process keeps (`vault._machinery_on_disk`) follows the projector a moment later.
def _note(name: str, text: str = "Kept for the shed.") -> Step:
    return _create(name, text + _UNIT + "\n")


CASES: Sequence[Case] = (
    Case("manage_memory_file/delete_note", (
        _note("Spare anchor method", "Grease the anchor."),
        _delete(0), _bin(), _search("grease the anchor"), _recover("Spare anchor"), _read("Spare anchor method"), _search("grease the anchor"),
    )),
    Case("manage_memory_file/delete_plain", (
        _note("Spare rudder method", "Oil the rudder."),
        _paper("Loose rudder list", "# Loose rudder list\n\nThree rudders in the marl shed.\n"),
        _delete(1), _bin(), _search("marl shed"), _recover("Loose rudder"), _search("marl shed"), _recall("Which rudders are in the marl shed?"),
    )),
    Case("manage_memory_file/delete_linked", (  # three pages link to it: their links die and live again without a save
        _note("Spare winch method"),
        _paper("Winch parts list", "# Winch parts list\n\nTwo cogs and a drum.\n"),
        _create("Winch tar method", "Tar the [[Winch parts list]]." + _UNIT + "\n"),
        _create("Winch rope method", "Wind it after the [[Winch parts list|list]], twice: [[Winch parts list]]." + _UNIT + "\n"),
        _paper("Winch day sheet", "# Winch day sheet\n\nSee [[Winch parts list]].\n"),
        _delete(1, "INBOUND_LINKS"), _delete(1, "INBOUND_LINKS", dead=(2, 4)),
        _delete(1, force_orphan=True, dead=(2,)), _bin(),
        _read("Winch tar method"), _read("Winch parts list", expect="NOT_FOUND"), _search("winch cogs drum"),
        _recover("Winch parts"), _read("Winch parts list"), _read("Winch tar method"), _search("winch cogs drum"),
        _recall("What does the winch need?"),
    )),
    Case("manage_memory_file/delete_expected", (  # every link is one that the caller expects to break
        _note("Spare pulley method"),
        _paper("Pulley list", "# Pulley list\n\nFour pulleys.\n"), _paper("Pulley sheet", "# Pulley sheet\n\nSee [[Pulley list]].\n"),
        _delete(1, dead=(2,)), _bin(), _read("Pulley sheet"), _recover("Pulley list", field="path"), _read("Pulley sheet"),
    )),
    Case("manage_memory_file/delete_linked_meanwhile", (  # a page starts to link while the save runs
        _note("Spare cleat method"),
        _paper("Cleat list", "# Cleat list\n\nFive cleats.\n"), _paper("Cleat sheet", "# Cleat sheet\n\nNothing yet.\n"),
        _delete(1, "INBOUND_LINKS", meanwhile=(Edit("Cleat sheet", "Nothing yet.", "See [[Cleat list]]."),)),
        _read("Cleat list"),
    )),
    Case("manage_memory_file/delete_superseded", (
        _older("Spare bell"), _replaced("Spare bell"),
        _delete(0, "SUPERSEDED_HISTORY", force_orphan=True), _delete(0, force_orphan=True, force_superseded=True),
        _bin(), _read("Spare bell chain method"),
    )),
    Case("manage_memory_file/delete_successor", (
        _older("Spare gong"), _replaced("Spare gong"),
        _delete(1, "INBOUND_LINKS"), _delete(1, force_orphan=True, force_superseded=True), _bin(), _read("Spare gong rope method"),
    )),
    Case("manage_memory_file/recover_twice", (
        _note("Spare lamp method"), _paper("Lamp list", "# Lamp list\n\nSix lamps.\n"),
        _delete(1), _bin(), _recover("Lamp list"), _recover("Lamp list", "NOT_FOUND"), _read("Lamp list"),
    )),
    Case("manage_memory_file/recover_taken", (  # another page stands at the place, and stays as it is
        _note("Spare chain method"), _paper("Chain list", "# Chain list\n\nSeven chains.\n"),
        _delete(1), _paper("Chain list", "# Chain list\n\nEight newer chains.\n"), _bin(),
        # In a vault whose names are each one page's, the page comes back under a name with a number.
        _recover("Chain list", ANY), _search("newer chains"), _bin(),
    )),
    Case("manage_memory_file/recover_elsewhere", (
        _note("Spare plank method"), _paper("Plank list", "# Plank list\n\nNine planks.\n"),
        _delete(1), _bin(), _recover("Plank list", to="Old lists/Plank count"), _read("Plank count"), _search("nine planks"),
        _delete(4), _bin(), _recover("Plank count"), _read("Plank count"),
    )),
    Case("manage_memory_file/delete_same_name", (  # two entries of one name, and each comes back alone
        _note("Spare hook method"), _paper("Hook list", "# Hook list\n\nTen hooks.\n"), _delete(1),
        _paper("Hook list", "# Hook list\n\nEleven hooks.\n"), _delete(3), _bin(),
        _recover("Hook list"), _read("Hook list"), _recover("Hook list", ANY, number=1), _search("hooks"),
    )),
    Case("manage_memory_file/delete_shapes", (  # line ends, one line without an end, a header alone, and none at all
        _note("Spare tarp method"),
        _paper("Tarp list", "# Tarp list\r\n\r\nTwelve tarps.\r\n"), _delete(1), _bin(), _recover("Tarp list"), _read("Tarp list"),
        _paper("Tarp line", "One tarp"), _delete(6), _bin(), _recover("Tarp line"), _read("Tarp line"),
        _paper("Tarp Größe – 港口", "# Tarp Größe\n\nEin „großes“ Tuch 🛶\n"), _delete(11), _bin(), _recover("Tarp Größe"), _search("großes tuch"),
    )),
    Case("manage_memory_file/delete_headers", (  # the side file keeps the header in the forms that JSON has for its values
        _note("Spare sheet method"),
        *(step for number, header in enumerate(_HEADERS) for step in (
            _paper(f"Sheet {number}", f"---\n{header}\n---\n# Sheet {number}\n"), _delete(1 + 4 * number), _bin(), _recover(f"Sheet {number}"))),
        _search("sheet"),
    )),
    Case("manage_memory_file/delete_other_name", (  # the page's name in other letters, composed otherwise, and with other blanks
        _note("Spare gaff method"), _paper("Gaff Größe", "# Gaff Größe\n\nFifteen gaffs.\n"),
        *(_named("files.delete", lambda replies, name=name: _beside(replies, name), ANY, confirm=True)
          for name in ("gaff größe", "Gaff Gro\u0308\u00dfe", " Gaff Größe")),
        _read("Gaff Größe"), _bin(),
        _paper("Gaff Pfla\u0308nze", "# Gaff Pflänze\n\nSixteen gaffs.\n"),
        _named("files.delete", lambda replies: _beside(replies, "Gaff Pfla\u0308nze"), ANY, confirm=True), _bin(), _search("sixteen gaffs"),
    )),
    Case("manage_memory_file/delete_last_of_folder", (
        _note("Spare float method"),
        _paper("Floats/Float list", "# Float list\n\nThirteen floats.\n"), _delete(1), _bin(), _search("thirteen floats"),
        _recover("Float list"), _read("Float list"),
    )),
    Case("manage_memory_file/recover_draft", (  # a compiled note that nobody has reviewed comes back in one commit
        _note("Spare oar method"), _paper("Oar draft", _draft("Oar draft"), noted=True), _delete(1), _bin(), _recover("Oar draft"), _read("Oar draft"),
    )),
    Case("manage_memory_file/delete_unconfirmed", (
        _note("Spare mast method"), _delete(0, "UNCONFIRMED", confirm=False), _read("Spare mast method"),
    )),
    Case("manage_memory_file/delete_folder", (
        _note("Spare keel method"), _paper("Keel box/Keel list", "# Keel list\n\nFourteen keels.\n"),
        Step("manage_memory", lambda replies: {"operation": "files.delete", "arguments": {
            "path": replies[1]["path"].rpartition("/")[0], "confirm": True, "recursive": True}}, SAVED),
        _bin(),
    )),
    Case("manage_memory_file/delete_refused", (  # the pages that a delete never takes, or that it takes by other rules
        _note("Spare net method"),
        Step("save_source", {"title": "Net maker letter", "source_kind": "letter", "content": "The invented net is tarred.\n"}, SAVED),
        _delete(1, "APPEND_ONLY"),
        Step("manage_memory", {"operation": "files.delete", "arguments": {"path": "No such list.md", "confirm": True}}, "NOT_FOUND"),
        Step("manage_memory", {"operation": "files.recover", "arguments": {"trash_path": "No such list.md"}}, ANY),
        Step("manage_memory", lambda replies: {"operation": "files.recover", "arguments": {"trash_path": replies[0]["path"]}}, "NOT_IN_TRASH"),
    )),
    Case("manage_memory_file/delete_entity", (
        _note("Spare capstan method"),
        Step("manage_memory", {"operation": "connections.create_entity", "arguments": {
            "entity_type": "concept", "name": "Spare capstan", "summary": "An invented capstan."}}, SAVED),
        _delete(1), _bin(),
        _paper("Capstan list", "# Capstan list\n\nSeventeen capstans.\n"), _delete(4), _bin(),
    )),
    Case("manage_memory_file/delete_related", (  # the reply tells of the stored links that ended at the page
        _note("Spare buoy method"),
        _create("Spare buoy chain method", "Chain it." + _UNIT + "\n\n## Relations\n- supports [[Spare buoy method]]\n", linked=True),
        _delete(0, force_orphan=True), _bin(), _read("Spare buoy chain method"),
    )),
    Case("manage_memory_file/delete_governed", (_create("Spare sail method", "Fold it." + _UNIT + "\n"), _delete(0), _bin()), GOVERNED, python="An access policy governs the vault."),
)

#: Python lets a root vault lose its index and its log. No source is saved after that, so it comes after every other case.
LAST = Case("manage_memory_file/delete_index", (
    _note("Spare seine method"), _note("Spare seine float method"),  # the first may be Python's, after a page that is gone
    *(Step("manage_memory", {"operation": "files.delete", "arguments": {"path": path, "confirm": True}}, ANY)
      for path in ("index.md", "log.md")),
    _note("Spare seine rope method"), _read("Spare seine rope method"),
))
