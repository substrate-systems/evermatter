"""The cases of an append to a stored page, as `files.append` of `manage_memory` asks for it.

A page is named by its path, which differs by layout, so each step takes it from an earlier reply of its case.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .cases import (
    _LONG,
    _REFUSED,
    _ROSTER,
    _TIDE,
    GOVERNED,
    SAVED,
    Case,
    Edit,
    Replies,
    Step,
    _create,
    _edit,
    _line,
    _observe,
    _page,
    _read,
    _search,
)

_UNIT = "\n\n## Observations\n- [finding] Oak planks outlast pine #harbor"


def _append(content: str, expect: str = SAVED, *, to: int = 0, beside: str = "", external: bool = False,
            meanwhile: Sequence[Edit] = (), **more: Any) -> Step:
    """``to`` is the step whose reply names the page, or the page that the one ``beside`` stands next to."""
    def arguments(replies: Replies) -> dict[str, Any]:
        path = replies[to]["path"]
        path = f"{path.rpartition('/')[0]}/{beside}.md" if beside else path
        return {"operation": "files.append", "arguments": {"path": path, "content": content, **more}}

    return Step("manage_memory", arguments, expect, external, meanwhile)


def _to(path: str, expect: str = SAVED) -> Step:
    return Step("manage_memory", {"operation": "files.append", "arguments": {"path": path, "content": "One line.\n"}}, expect)


def _file(name: str, content: str) -> Step:
    """A page beside the one that the step before saved, with these bytes and no others."""
    def arguments(replies: Replies) -> dict[str, Any]:
        folder = replies[-1]["path"].rpartition("/")[0]
        return {"operation": "files.create", "arguments": {"path": f"{folder}/{name}.md", "content": content}}

    return Step("manage_memory", arguments, SAVED)


def _header(title: str) -> str:
    return f"---\ntype: insight\ntitle: {title}\nstatus: active\ncreated: 2026-01-02\nupdated: 2026-01-02\n---\n# {title}\n\n"


#: Python refuses an append while nothing says why the page has no relation. It comes before all others: the page belongs to
#: the fixture, and a later case that edits it stores the reason.
FIRST = Case("manage_memory_file/append_undecided", (
    _read(_TIDE), _append("No reason yet.\n", "RELATION_DISPOSITION_STALE"), _read(_TIDE),
), python=_REFUSED)

CASES: Sequence[Case] = (
    Case("manage_memory_file/append", (  # to a page that others cite, twice in a row, and the readers see it
        _create("Buoy paint method", f"Paint it as [[{_TIDE}]] says." + _UNIT + "\n", linked=True),
        _create("Buoy rope method", "Tie it after the [[Buoy paint method]]." + _UNIT + "\n", linked=True),
        _append("\n## Moorings\n\nThe zinnober buoy hangs low.\n"),
        _append("- [finding] Größe zählt: ein Tau hält 🛶 #harbor ^tau\n"),
        _read("Buoy paint method"), _read("Buoy paint method", "units"), _read("Buoy paint method", "history"),
        _read("Buoy rope method"), _search("zinnober buoy"),
    )),
    Case("manage_memory_file/append_joined", (  # the page's last line has no end, and then it has none again
        _create("Plank store method", "Stack them dry." + _UNIT),
        _append("- [finding] Pine warps in the shed #harbor"), _append(" and a line that starts with a blank"),
        _append("\n\n\nThree ends above.\n"), _read("Plank store method"), _read("Plank store method", "units"),
        _edit("Plank store method", "set_tags", tags=["harbor", "planks"]), _append("After an edit.\n"),
        _read("Plank store method"), _read("Plank store method", "history"),
    )),
    Case("manage_memory_file/append_twice", (  # the log has the day alone, so it takes one line of two that are alike
        _create("Rope store method", "Coil it." + _UNIT + "\n"),
        _append("The same words.\n"), _append("The same words.\n"), _append("The very same words.\n"),
        _read("Rope store method"), _read("Rope store method", "history"),
    )),
    Case("manage_memory_file/append_long", (
        _create("Sail loft method", "Hang it high." + _UNIT + "\n"),
        _append("".join(f"- [finding] Sail {number} dried in {number + 2} hours #harbor\n" for number in range(1, 61))),
        _read("Sail loft method"), _read("Sail loft method", "units"), _search("Sail 41 dried"),
    )),
    Case("manage_memory_file/append_open_fence", (  # what stands below the fence is text of the fence, until it ends
        _create("Knot chart method", "Tie it twice." + _UNIT + "\n\n```text\nbowline"),
        _append("- [finding] A line in the fence #harbor\n"), _read("Knot chart method", "units"),
        _append("```\n\n- [finding] A line below the fence #harbor\n"),
        _read("Knot chart method"), _read("Knot chart method", "units"),
    )),
    Case("manage_memory_file/append_list", (
        _create("Tool rack method", "Hang them by size." + _UNIT + "\n\n## Rack\n\n1. Mallet\n2. Adze"),
        _append("3. Chisel\n   with a second line\n\n   - below it"), _append("| Tool | Peg |\n| --- | --- |\n| Rasp | 4 |"),
        _append("| Awl | 5 |\n"), _read("Tool rack method"), _read("Tool rack method", "units"),
    )),
    Case("manage_memory_file/append_linked", (  # a link is kept as it was written, with a page or without one
        _create("Oar bench method", "Plane it slowly." + _UNIT + "\n"),
        _append(f"As [[{_TIDE}]] says.\n"), _append(f"Not as [[{_ROSTER.lower()}|the crew]] or [[No such bench]] say.\n"),
        _read("Oar bench method"), _read(_TIDE),
    )),
    Case("manage_memory_file/append_windows", (  # the text takes the page's own line ends; a page without a header is Python's
        _create("Tar pot method", "Warm it slowly." + _UNIT + "\n"), _append("One line,\r\nand another.\r\n"),
        _file("Tar kettle", (_header("Tar kettle") + f"Boil it as [[{_TIDE}]] says." + _UNIT).replace("\n", "\r\n")),
        _append("Two lines\nmore.", to=2), _append("", to=2),
        _append("Another hand leaves a page.\n", meanwhile=(Edit("Tar bucket", None, f"Nothing but a line of [[{_TIDE}]].\n"),)),
        _append("And one more.\n", "COMPILED_TYPE_MISMATCH", beside="Tar bucket"),
        _read("Tar pot method"), _read("Tar kettle"),
    )),
    Case("manage_memory_file/append_nothing", (  # it ends the last line, and Python refuses a save that changes nothing
        _create("Caulk iron method", "Tap it lightly." + _UNIT + "\n"), _append("", "LIFECYCLE_TRANSITION_STALE"),
        _append("No end here"), _append(""), _append("", "LIFECYCLE_TRANSITION_MISMATCH"), _read("Caulk iron method"),
    )),
    Case("manage_memory_file/append_decided", (  # an edit stored why the page has no relation, and the append keeps that
        _read(_TIDE), _edit(_TIDE, "set_tags", tags=["harbor", "ropes"]), _append("The last rope is dry.\n"),
        _append("- [finding] A page by itself #harbor"), _append("No more.\n"), _read(_TIDE), _read(_TIDE, "history"),
    )),
    Case("manage_memory_file/append_archived", (  # a page that left the current notes takes no review
        _create("Old slip method", "Grease the rails." + _UNIT + "\n"), _edit("Old slip method", "set_tags", tags=["harbor", "ropes"]),
        _edit("Old slip method", "set_fields", fields={"status": "archived"}, unlinked_reason=None),
        _append("The slip is gone"), _append("- [finding] No boat needs it #harbor\n"),
        _read("Old slip method"), _read("Old slip method", "units"), _read("Old slip method", "history"),
    )),
    Case("manage_memory_file/meanwhile_same_page", (
        _read(_LONG), _append("\nThe long watch ends.\n", meanwhile=(_line(_LONG),)), _read(_LONG),
    )),
    Case("manage_memory_file/meanwhile_linked_page", (  # the link led to no page
        _create("Ice hook method", "Swing it low." + _UNIT + "\n"),
        _append("Told in [[Ice hook notes]].\n", meanwhile=(_page("Ice hook notes", 0xFA),)),
        _read("Ice hook method"), _read("Ice hook notes"),
    )),
    Case("manage_memory_file/append_after_other", (  # the edit of another page stands in the history between the two
        _create("Keel block method", "Level them." + _UNIT + "\n"), _append("First.\n"),
        _observe(_ROSTER, "The keel is level"),
        _append("Second one.\n"), _read("Keel block method", "history"),
    )),
    Case("manage_memory_file/append_governed", (
        _create("Beacon lamp method", "Trim the wick." + _UNIT + "\n"), _append("Every evening.\n"), _read("Beacon lamp method"),
    ), GOVERNED, python="the engine gives an append back in a vault with an access policy"),
    Case("manage_memory_file/append_back", (  # the last case, because the index page is not as it was after it
        _create("Bilge pump method", "Prime it first." + _UNIT + "\n"), _append("One more.\n"),
        _append("One of a guest.\n", external=True), _append("One for the curator.\n", allow_curated=True),
        _append("One for a draft.\n", "INVALID_FILE_OPERATION", draft_id="no-such-draft"),
        _to("No such page.md", "NOT_FOUND"), _to("Bilge pump method", "NOT_FOUND"),
        Step("save_source", {"title": "Bilge pump letter", "source_kind": "letter", "content": "Prime it.\n"}, SAVED),
        _append("Not in a source.\n", "APPEND_ONLY", to=7), _append("One end\rof its own.\n"), _append("The page has that end now.\n"),
        _to("index.md"), _read("Bilge pump method"),
    )),
)
