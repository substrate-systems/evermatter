"""The cases of a page that moves with everything that links to it, as `files.move` of `manage_memory` asks for it.

A page is named by its path, which differs by layout, so each step takes it from an earlier reply of its case.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from read_conformance.fixtures import NESTED

from .cases import (
    _PYTHONS,
    _TIDE,
    ANY,
    GOVERNED,
    READ,
    SAVED,
    Case,
    Edit,
    Replies,
    Step,
    _create,
    _edit,
    _line,
    _page,
    _read,
    _recall,
    _search,
)

_UNIT = "\n\n## Observations\n- [finding] Elm bends before it breaks #harbor\n"


def _path(reply: Any) -> str:
    """Where the page of this reply stands. A move names the place that the page left, and then this one."""
    return reply["paths"][-1] if "paths" in reply else reply["path"]


def _place(path: str, to: str) -> str:
    """``to`` beside the page at ``path``, or from its parent folder when it starts with `../`."""
    folder = path.rpartition("/")[0]
    while to.startswith("../"):
        folder, to = folder.rpartition("/")[0], to[3:]
    return f"{folder}/{to}"


def _move(to: str, expect: str = SAVED, *, of: int = 0, digest: int | None = None, meanwhile: Sequence[Edit] = (),
          external: bool = False, back: bool = False, **more: Any) -> Step:
    """Move the page that the step ``of`` saved to ``to``, a place seen from its own folder, or with ``back`` to the place
    that this step's reply says it left. ``digest`` is the step whose preview the caller accepts."""
    def arguments(replies: Replies) -> dict[str, Any]:
        old = _path(replies[of])
        given = {"old_path": old, "new_path": replies[of]["paths"][0] if back else _place(old, to), **more}
        if digest is not None:
            given["preview_digest"] = replies[digest]["preview_digest"]
        return {"operation": "files.move", "arguments": given}

    return Step("manage_memory", arguments, expect, external, meanwhile)


def _shown(to: str, *, of: int = 0, **more: Any) -> Step:
    """The preview of a move, which the door for reads gives."""
    return _move(to, READ, of=of, **more)._replace(tool="inspect_memory")


def _at(of: int, part: str | None = None, *, old: bool = False) -> Step:
    """Read the page of an earlier step by its path, or by the one that a move took from it."""
    def arguments(replies: Replies) -> dict[str, Any]:
        page = replies[of]["paths"][0] if old else _path(replies[of])
        return {"page": page, **({"part": part} if part else {})}

    return Step("read_page", arguments, READ)


def _by(title: str, text: Any, *, of: int = 0, **more: Any) -> Step:
    """A note whose ``text`` holds the path of the page of step ``of``: `{full}`, with `{bare}` for the one without its
    ending, and `{below}` and `{short}` for the two below the managed folder."""
    def arguments(replies: Replies) -> dict[str, Any]:
        full = _path(replies[of])
        below = full.removeprefix("Knowledge Base/")
        names = {"full": full, "bare": full.removesuffix(".md"), "below": below, "short": below.removesuffix(".md")}
        made = text
        for name, value in names.items():
            made = made.replace("{" + name + "}", value)
        return {"title": title, "type": "insight", "content": made + _UNIT, **more}

    return Step("create_note", arguments, SAVED)


CASES: Sequence[Case] = (
    Case("manage_memory_file/move", (  # nobody links; into a new folder, and the readers find it by both paths
        _create("Anchor stone method", "Drill the zirkon stone twice." + _UNIT),
        _move("Stones/Anchor stone method.md"), _at(1), _at(1, old=True), _at(1, "history"), _search("zirkon stone"),
        _recall("Where is the anchor stone method?"), _edit("Anchor stone method", "set_tags", tags=["harbor", "stone"]),
        _at(1), _at(1, "units"),
    )),
    Case("manage_memory_file/move_name", (  # only the name changes, and the bare name in another page follows
        _create("Winch oil method", "Oil it weekly." + _UNIT),
        _create("Winch log method", "Done as the [[Winch oil method]] says." + _UNIT, linked=True),
        _move("Winch grease method.md"), _at(2), _at(1), _at(2, old=True), _search("winch"),
    )),
    Case("manage_memory_file/move_folder", (  # a bare name stays as it is
        _create("Sluice gate method", "Open it slowly." + _UNIT),
        _create("Sluice log method", "Done as the [[Sluice gate method]] says." + _UNIT, linked=True),
        _move("Gates/Sluice gate method.md"), _at(1), _at(2), _at(2, old=True),
    )),
    Case("manage_memory_file/move_linked", (  # each form of a link by the path, and code and an address that stay
        _create("Tiller fit method", "Fit it cold." + _UNIT),
        _by("Tiller whole path", "See [[{bare}]] and [[{full}|the fit]] and [[ {bare} #Observations | there ]]."),
        _by("Tiller short path", "See [[{short}]] and [[{below}#Observations]]; not `[[{bare}]]`.\n\n```text\n[[{bare}]]\n```"),
        _by("Tiller in prose", "It stands in `{full}` and in {below}, not at https://example.org/{below}.", unlinked_reason="It stands alone."),
        _move("Fittings/Tiller fit method.md"), _at(1), _at(2), _at(3), _at(4), _at(1, "history"), _search("tiller"),
    )),
    Case("manage_memory_file/move_related", (  # a typed relation is one of three pages that follow
        _create("Rudder pin method", "Grease the pin." + _UNIT),
        _by("Rudder claim", "The pin holds.\n\n## Relations\n- supports [[{short}]]"),
        _by("Rudder doubt", "Or not, as [[{bare}|this]] says."),
        _by("Rudder echo", "Again [[Rudder pin method]]."),
        _move("Pins/Rudder brass method.md"), _at(1), _at(2), _at(3), _at(4),
        _edit("Rudder claim", "set_tags", tags=["harbor", "pins"]),
    )),
    Case("manage_memory_file/move_kept_links", (  # nothing is rewritten, and the old path leads to the page
        _create("Pulley wax method", "Wax it." + _UNIT),
        _by("Pulley log method", "Done as [[{bare}]] says."),
        _move("Pulleys/Pulley wax method.md", update_wikilinks=False), _at(1), _at(2), _at(2, old=True),
    )),
    Case("manage_memory_file/move_self", (  # the page links to itself
        _create("Fender hang method", "Hang it low." + _UNIT),
        Step("edit_note", lambda replies: {
            "note": _path(replies[0]), "action": "replace_text", "old_text": "Hang it low.",
            "new_text": f"Hang it low, as [[{_path(replies[0]).removesuffix('.md')}#Observations]] says.",
            "why": "An invented correction.", "unlinked_reason": "It stands alone."}, SAVED),
        _move("Fenders/Fender hang method.md"), _at(2), _at(2, "units"),
    )),
    Case("manage_memory_file/move_there_and_back", (
        _create("Mast step method", "Step it at slack tide." + _UNIT), _by("Mast log method", "Done as [[{bare}]] says."),
        _move("Masts/Mast step method.md"), _at(1), _move("", of=2, back=True), _at(4), _at(1),
        _move("Masts/Mast step method.md", of=4), _at(7),
    )),
    Case("manage_memory_file/move_twice", (
        _create("Cleat bolt method", "Bolt it through." + _UNIT), _by("Cleat log method", "Done as [[{short}]] says."),
        _move("Cleats/Cleat bolt method.md"), _move("Brass cleat method.md", of=2), _at(1), _at(3), _at(2, old=True), _at(3, old=True),
    )),
    Case("manage_memory_file/move_names", (  # an umlaut in both forms, a space, a dot
        _create("Knot size method", "Measure it." + _UNIT),
        _move("Große Knoten.md"), _move("Kno\u0308tchen.md", of=1), _move("Knots v1.2 list.md", of=2), _move("  Knot  size .md", of=3),
        _at(4),
    )),
    Case("manage_memory_file/move_shown", (  # a preview, and then the move that accepts it
        _create("Oakum pack method", "Pack it tight." + _UNIT), _by("Oakum log method", "Done as [[{bare}]] says, in {full}."),
        _shown("Packs/Oakum pack method.md"), _move("Packs/Oakum pack method.md", digest=2), _at(1), _at(3),
        _shown("Oakum roll method.md", of=3, update_wikilinks=False), _shown("Alone/Oakum log method.md", of=1),
    )),
    Case("manage_memory_file/move_shown_and_changed", (
        _create("Shackle key method", "Tie the key on." + _UNIT), _by("Shackle log method", "Done as [[{bare}]] says."),
        _shown("Keys/Shackle key method.md"), _edit("Shackle log method", "set_tags", tags=["harbor", "keys"], unlinked_reason=None),
        # The digest of a move binds the captured pages that it changes, and no other page.
        _move("Keys/Shackle key method.md", digest=2), _at(1), _at(4),
    )),
    Case("manage_memory_file/meanwhile_linking_page", (
        _create("Grommet set method", "Set it hot." + _UNIT), _by("Grommet log method", "Done as [[{bare}]] says."),
        _move("Sets/Grommet set method.md", meanwhile=(_line("Grommet log method"),)), _at(1), _at(2),
    )),
    Case("manage_memory_file/move_in_index", (  # a page without a header, which has no contract of its own
        _create("Thimble size method", "Take the wide one." + _UNIT)._replace(meanwhile=(
            Edit("Entities/index", "# Entities — Index\n", "# Entities — Index\n\nStart at [[Thimble size method]].\n"),)),
        _move("Thimble width method.md"), _at(1), _read("Entities/index.md"), _at(1, old=True),
    )),
    Case("manage_memory_file/move_in_header", (  # a link in a field of another page's header
        _create("Bollard paint method", "Paint it twice." + _UNIT)._replace(meanwhile=(
            _page("Bollard log method", 0xD21, front='seen_at: "[[Bollard paint method]]"\n', text=f"It follows [[{_TIDE}]]."),)),
        _move("Bollard brush method.md"), _at(1), _read("Bollard log method"),
    )),
    Case("manage_memory_file/move_stands", (  # into a folder that stands, and then only the case of the name changes
        _create("Chafe guard method", "Wrap it." + _UNIT), _by("Chafe log method", "Done as [[{bare}]] says."),
        _move("../Patterns/Chafe guard method.md"), _at(1), _at(2), _move("CHAFE guard method.md", ANY, of=2), _at(1),
    )),
    # A file beside the store links to the page, and its review from the time when it stood alone holds no longer.
    # It goes back, because the other cases look for it at its place. A root vault has no file beside its store, so the engine
    # makes both moves there.
    Case("manage_memory_file/move_linked_beside", (
        _read(_TIDE), _move("Tides/Harbor tide log.md"), _at(1), _move("", of=1, back=True), _at(3),
    ), python=_PYTHONS, python_in=(NESTED,)),
    Case("manage_memory_file/move_governed", (
        _create("Beacon glass method", "Wipe it dry." + _UNIT), _move("Glass/Beacon glass method.md"), _at(1),
    ), GOVERNED, python="the engine gives a move back in a vault with an access policy"),
    Case("manage_memory_file/move_refused", (
        _create("Bung hole method", "Plug it." + _UNIT), _create("Bung size method", "Size it." + _UNIT),
        _move("Bung size method.md", "DEST_EXISTS"), _move("bung size method.md", "DEST_EXISTS"),
        _move("Bungs/Bung hole method.txt", "VAULT_STORE_KIND_CHANGE"),
        _move("../../Sources/Bung hole method.md", "APPEND_ONLY"), _move("../../_Governance/Bung hole method.md", "RESERVED_PATH"),
        _move("Bungs/Bung hole method.md"), _at(7),
    )),
)
