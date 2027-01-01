"""The save sequences that both twins run, each through the public tools and each followed by the reads that see it.

A case is a list of public calls on one of the read oracle's fixture vaults. Its cases run in order on one vault,
so a later case also runs on what the earlier ones stored. Each step says what Python must do with it: `SAVED`,
`READ`, or the code of the refusal. A case whose reference does something else tests nothing, and the run fails.
Everything here is invented.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from functools import partial, reduce
from operator import getitem
from pathlib import Path
from typing import Any, NamedTuple

from read_conformance.fixtures import FOLDERS, LAYOUTS, NESTED

SAVED = "saved"
READ = "read"
#: A step of a drawn case: whatever Python answers, the engine has to answer too.
ANY = "any"
#: The tool of a step that is no call: another writer's commit between two saves, made alike in both twins.
ANOTHER = "another_writer"
OPEN, GOVERNED = "open", "governed"
_ALONE = "Invented standalone page for the conformance cases."
TIDE = _TIDE = "Harbor tide log"
_ROSTER, _UNICODE, _LONG, _CHECKLIST = (
    "Lighthouse keeper roster", "Naïve café — 港口 notes", "Long fog watch journal", "Dockside mooring checklist",
)
_DELIVERIES = "Harbor deliveries"
_DREDGING = "Dredging season"
_BUOY = "Bell buoy watch"
_SPAN = "The chain was oiled from the hook up to the wheel, and then the wheel from the axle down to the hook, on each invented day of the winter"
_AGREED = {"status": "planned", "commitment": "committed", "horizon": "quarter"}

KEPT_ORIGINAL = "bell-count.csv"

Replies = list[Any]


class CaseError(ValueError):
    """A line of a private case file that cannot be run as it stands."""


BACK = "as it was"


class Edit(NamedTuple):
    """What another writer does to the page of this name: ``old`` becomes ``new``, and the page gets the file name ``to``.

    Without ``old``, ``new`` is a page that it adds, and without ``new`` it removes the page. A name is a file name, as
    `LIKE` reads it, or a path below the managed folder. It has no ending, but for a file that is no Markdown page. A new
    page without a path comes beside the tide log. With ``BACK`` for ``new``, the page that an earlier edit of this name
    removed comes back as it was.
    """

    page: str
    old: str | None = None
    new: str | None = None
    to: str | None = None


class Row(NamedTuple):
    """What another writer saves in the collection of this title: a new row, or new ``values`` of the row that ``of`` names.

    ``of`` is a part of that row's natural key that no other row of the collection has.
    """

    collection: str
    values: dict[str, Any]
    of: str | None = None


class Step(NamedTuple):
    """One public call. ``arguments`` may be a function of the case's earlier replies: a revert names a version."""

    tool: str
    arguments: dict[str, Any] | Callable[[Replies], dict[str, Any]]
    expect: str
    external: bool = False
    #: What another writer commits between the core's plan for this save and its commit (`between`).
    meanwhile: Sequence[Edit | Row] = ()


class Case(NamedTuple):
    id: str
    steps: Sequence[Step]
    fixture: str = OPEN
    #: Why Python makes every save of this case in the engine's twin too, so that the case compares none (`score.unheard`).
    python: str = ""
    #: The layouts in which that is so.
    python_in: Sequence[str] = LAYOUTS

    @property
    def command(self) -> str:
        return self.id.partition("/")[0]


def _shown(step: int) -> Step:
    """A read of the page that this earlier step saved."""
    return Step("read_page", lambda replies: {"page": replies[step]["path"]}, READ)


def _corrected(step: int, title: str) -> Step:
    """Another source takes the place of the page that this earlier step read."""
    def arguments(replies: Replies) -> dict[str, Any]:
        named = {"supersedes": replies[step]["ref"], "expected_hash": replies[step]["content_hash"], "reason": "A wrong day."}
        return {"title": title, "content": "Not that day, but Friday.\n", "source_kind": "letter", "options": {"correction": named}}

    return Step("save_source", arguments, SAVED)


def _read(page: str, part: str | None = None, *, expect: str = READ, external: bool = False) -> Step:
    return Step("read_page", {"page": page, **({"part": part} if part else {})}, expect, external)


def _search(query: str) -> Step:
    return Step("search_memory", {"query": query}, READ)


def _recall(turn: str) -> Step:
    return Step("recall_context", {"turn": turn}, READ)


def plans(layout: str) -> tuple[str, dict[str, Any]]:
    """What a build adds to the shared fixture: a plan collection, with a due day."""
    folder = f"{FOLDERS[layout].records.removesuffix('Records')}Planning/{_DREDGING}"
    return "manage_memory", {"operation": "plans.create", "arguments": {
        "manifest_path": f"{folder}/_collection.md", "why": "An invented season.",
        "manifest_text": f"---\ntype: collection\nexomem_id: 00000000-0000-4000-8000-0000000000d5\ntitle: {_DREDGING}\n"
                         "semantic_profile: planning\ncollection_version: 1\nschema_version: 1\nlifecycle: active\n"
                         "storage: {strategy: sqlite, source: Items, format_version: 1}\ndated: {due: due}\n"
                         "item_schema:\n  natural_key: [title]\n  fields:\n    title: {type: string, required: true}\n"
                         + "".join(f"    {name}: {{type: string}}\n" for name in (
                             "kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "area", "parent"))
                         + "    due: {type: date}\n---\n",
    }}


def _rows() -> Step:
    return Step("query_records", {"collection": _DELIVERIES}, READ)


def _plans() -> Step:
    return Step("query_plan_items", {"collection": _DREDGING}, READ)


def _observe(
    note: str, text: str, expect: str = SAVED, *, external: bool = False, meanwhile: Sequence[Edit] = (), **more: Any,
) -> Step:
    category = more.pop("category", "finding")
    return Step("add_observation", {
        "note": note, "category": category, "text": text, "unlinked_reason": _ALONE, **more,
    }, expect, external, meanwhile)


def _edit(
    note: Any, action: str, expect: str = SAVED, *, external: bool = False, meanwhile: Sequence[Edit] = (), **more: Any,
) -> Step:
    """``note`` and any other value may be a function of the earlier replies."""
    def arguments(replies: Replies) -> dict[str, Any]:
        given = {"note": note, "action": action, "why": "An invented correction.", "unlinked_reason": _ALONE, **more}
        return {name: value(replies) if callable(value) else value for name, value in given.items()}

    return Step("edit_note", arguments, expect, external, meanwhile)


def _create(
    title: str, content: str, expect: str = SAVED, *, type: str = "insight", linked: bool = False,
    meanwhile: Sequence[Edit] = (), **more: Any,
) -> Step:
    alone = {} if linked else {"unlinked_reason": _ALONE}
    return Step("create_note", {"title": title, "type": type, "content": content, **alone, **more}, expect, meanwhile=meanwhile)


def _episode(subject: str, summary: str, expect: str = SAVED, *, meanwhile: Sequence[Edit] = (), **more: Any) -> Step:
    def arguments(replies: Replies) -> dict[str, Any]:
        given = {"subject": subject, "summary": summary, **more}
        return {name: value(replies) if callable(value) else value for name, value in given.items()}

    return Step("save_episode", arguments, expect, meanwhile=meanwhile)


def _deliver(
    item: str, date: str, quantity: Any, expect: str = SAVED, *, meanwhile: Sequence[Edit | Row] = (), **more: Any,
) -> Step:
    return Step("add_record", {
        "collection": _DELIVERIES, "item": {"item": item, "date": date, "quantity": quantity},
        "why": "An invented delivery.", **more,
    }, expect, meanwhile=meanwhile)


def _amend(record: Any, changes: dict[str, Any], expect: str = SAVED, *, meanwhile: Sequence[Edit | Row] = ()) -> Step:
    return Step("edit_record", lambda replies: {
        "collection": _DELIVERIES, "record": record(replies) if callable(record) else record, "changes": changes,
        "why": "An invented miscount.",
    }, expect, meanwhile=meanwhile)


def _plan(
    title: str, expect: str = SAVED, *, body: str | None = None, meanwhile: Sequence[Edit | Row] = (), **item: Any,
) -> Step:
    return Step("add_plan_item", lambda replies: {
        "collection": _DREDGING, "why": "An invented aim.", **({"body": body} if body else {}),
        "item": {name: value(replies) if callable(value) else value for name, value in {"title": title, **item}.items()},
    }, expect, meanwhile=meanwhile)


def _replan(**more: Any) -> Step:
    """A change of the item that the step before saved."""
    return Step("edit_plan_item", lambda replies: {
        "collection": _DREDGING, "plan_item": replies[-1]["id"], "why": "An invented turn of the weather.", **more}, SAVED)


def _unit(position: int, step: int = -1) -> Callable[[Replies], str]:
    """The reference of a page's observation, from a `read_page` of its units."""
    return lambda replies: replies[step]["units"][position]["unit_ref"]


def _reply(step: int, field: str) -> Callable[[Replies], Any]:
    return lambda replies: replies[step][field]


def saves(file: Path) -> list[Case]:
    """The cases of a private JSONL file, for a run on a copy of a real store.

    A line is `{"id": "<command>/<name>", "steps": [{"tool", "arguments", "expect", "external"}]}`, where an argument
    `{"$reply": [<step>, "<field>", ...]}` stands for a field of an earlier reply, `{"$entry": [<step>, "<name>"]}` for the
    place of the newest page of this name in the list of the bin that this earlier step read, and
    `{"$upload": ["<lane>", "<name>", "<text>"]}` for the handle of a file with this text, which the step uploads first.
    """
    cases = []
    for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            steps = [
                Step(step["tool"], partial(_filled, step["arguments"]), step.get("expect", SAVED), step.get("external", False))
                for step in row["steps"]
            ]
            cases.append(Case(row["id"], steps, "copy"))
        except (ValueError, KeyError, TypeError) as error:
            raise CaseError(f"line {number} of the case file: {type(error).__name__}: {error}") from None
    return cases


def entry(listed: Any, name: str, number: int = 0) -> str:
    """Where the page of this name lies in the bin, as a list of the bin says. The list knows a page that the store alone
    holds by its side file. ``number`` counts from the entry that came first."""
    files = sorted({*listed["orphan_sidecars"], *(held["meta_path"] for held in listed["entries"])})
    return [file for file in files if name in file][number].removesuffix(".meta.json")


def _filled(value: Any, replies: Replies) -> Any:
    if isinstance(value, list):
        return [_filled(item, replies) for item in value]
    if not isinstance(value, dict):
        return value
    if value.keys() == {"$entry"}:
        step, name = value["$entry"]
        return entry(replies[step], name, -1)
    if value.keys() == {"$upload"}:
        from .cases_source_files import _held

        lane, name, text = value["$upload"]
        kind = "text/csv" if name.endswith(".csv") else "text/plain"
        return _held(name, text.encode(), "a drawn file", kind, lane=lane)
    if value.keys() == {"$reply"}:
        step, *path = value["$reply"]
        return reduce(getitem, path, replies[step])
    return {name: _filled(item, replies) for name, item in value.items()}


_SEASON, _MOORING, _LETTER = "Harbor season review", "Winter mooring plan", "Letter from the pilot"

# A page as people keep them: several sections, some forty observations, a table, a fence and links of each form.
_SEASON_PAGE = "\n\n".join((
    f"The season in the invented harbor, after [[{_TIDE}]] and [[{_ROSTER}|the roster]].",
    "## Background",
    *(f"In week {week} the harbor took {week + 3} boats. The pilot asked for a second lamp, and the crew moved the "
      f"buoys by {week} fathoms before the evening tide." for week in range(1, 13)),
    "| Week | Boats | Lamp |\n| --- | --- | --- |\n" + "\n".join(f"| {week} | {week + 3} | lit |" for week in range(1, 13)),
    "```text\n[[A name in a fence]] is no link\n- [finding] and this is no observation\n```",
    "## Observations",
    "\n".join(f"- [{'decision' if number % 5 == 0 else 'finding'}] Boat {number} came in on watch {number % 7} "
              f"#harbor #boats (season log)" for number in range(1, 41)),
    "## Open ends\n\n1. Who pays for the lamp?\n2. Where does the tar go?",
))


#: The pages of the larger vault around a nested knowledge folder. A link reaches them, and the store holds no row of them.
OUTSIDE = {
    "Boatyard papers/Harbor budget.md": f"# Harbor budget\n\nThe lamp in [[{_TIDE}]] costs four coins a week.\n",
    "Boatyard papers/Boat shed inventory.md": "---\ntitle: Boat shed inventory\n---\nNine oars.\n",
}

_OBSERVATIONS = "\n## Observations\n"
_SAW, _ICE_LINKS = "Ice saw notes", "Ice link notes"
#: A note without a typed relation that names a source, and the source.
_SOURCED, _PILOT = "Ice pilot notes", "Letter from the ice pilot"


def _line(page: str) -> Edit:
    """Another writer's observation on ``page``."""
    return Edit(page, _OBSERVATIONS, f"{_OBSERVATIONS}- [finding] Another hand wrote this line #harbor\n")


def _page(title: str, number: int, name: str | None = None, *, front: str = "", text: str = "Another hand wrote this page.") -> Edit:
    """Another writer's new page, whose file name is its title unless ``name`` says another."""
    return Edit(name or title, None,
                f"---\ntype: insight\ntitle: {title}\nevermatter_id: 00000000-0000-4000-8000-{number:012x}\n{front}---\n"
                f"# {title}\n\n{text}\n{_OBSERVATIONS}- [finding] The ice came late #harbor\n")


def _letter(title: str, number: int, front: str = "") -> Edit:
    """Another writer's new source, in a folder of its own that no index page names yet."""
    return Edit(f"Sources/Ice letters/{title}", None,
                f"---\ntype: source\nsource_type: letter\ntitle: {title}\n"
                f"evermatter_id: 00000000-0000-4000-8000-{number:012x}\n{front}---\n# {title}\n\nThe ice is a foot thick.\n")


def _renamed(page: str, to: str) -> Edit:
    return Edit(page, "", "", to)


#: Another writer's line on top of the lists that each save writes to.
_RECENT = Edit("index", "Cap: 50. -->\n\n", "Cap: 50. -->\n\n- 2026-03-01 — another hand wrote here\n")
_CAPTURED = Edit("Sources/index", "## Recent captures\n\n", "## Recent captures\n\n- 2026-03-01 — `another letter`\n")


def _recap(turn: int) -> dict[str, Any]:
    """The lists of a recap as a long conversation leaves them."""
    return {
        "worked_on": [f"Measured pier {number} for the winter, round {turn}" for number in range(1, 7)],
        "decided": [f"Pier {number} takes {number + turn} ropes, because the ice comes late" for number in range(1, 5)],
        "open": [f"Who checks pier {number} after storm {turn}?" for number in range(1, 4)],
        "said": ["The keeper is away in January", f"The budget is {turn} hundred coins — not more"],
    }


#: Why the core compares nothing in a case (`Case.python`).
_REFUSED = "Python refuses the call or only shows what it would save, and the core gives every such call back."
_OVERTAKEN = "The core sees what the other writer changed and gives the save back, so that Python judges it anew."
_PYTHONS = "The core does not take on such a save, so Python makes it."


CASES: tuple[Case, ...] = (
    # add_observation
    Case("add_observation/plain", (
        _observe(_TIDE, "The tide turned early at the invented pier", tags=["harbor"]),
        _read(_TIDE), _read(_TIDE, "units"), _read(_TIDE, "history"), _search("tide turned early"),
        _recall("When did the tide turn at the harbor?"),
    )),
    Case("add_observation/unicode", (
        _observe(_UNICODE, "Café 港口 größer — naïve “quotes” ½ 🌊", context="Überblick"), _read(_UNICODE), _search("港口"),
    )),
    Case("add_observation/linked", (
        _observe(_ROSTER, "The rota follows the tide", kind="hypothesis", verdict="confirmed", as_of="2026-02-01",
                 links=[{"relation": "supports", "page": _TIDE}]),
        _read(_ROSTER, "units"), _read(_TIDE),
    )),
    Case("add_observation/linked_unit", (
        _read(_TIDE, "units"),
        Step("add_observation", lambda replies: {
            "note": _ROSTER, "category": "finding", "text": "The rota waits for the noon tide",
            "links": [{"relation": "supports", "page": _unit(0)(replies)}],
        }, SAVED),
        _read(_TIDE), _read(_ROSTER, "units"),
    ), python=_PYTHONS),
    Case("add_observation/twice", (
        _observe(_TIDE, "A first bell rang", category=["finding", "decision"]),
        _observe(_TIDE, "A second bell rang"), _read(_TIDE, "history"),
    )),
    # Of equal lines only those without a name are counted, to tell one from another.
    Case("add_observation/equal_to_a_named_line", (
        _create("Twin bell buoy", "Two buoys ring.\n\n## Observations\n- [finding] One bell rang #harbor ^one"),
        _observe("Twin bell buoy", "One bell rang", tags=["harbor"]),
        _read("Twin bell buoy", "units"), _read("Twin bell buoy", "history"),
    )),
    Case("add_observation/standing", (  # the second reply names the first rule, whose page the last step opens
        _observe(_TIDE, "The harbor bell rings at noon", category="decision"),
        _observe(_ROSTER, "The harbor bell rings at dusk", category="decision"),
        Step("read_page", lambda replies: {"page": replies[1]["possible_supersedes"][0]["page"]}, READ),
    )),
    Case("add_observation/preview", (_observe(_TIDE, "A bell that nobody rang", preview=True, expect=READ), _read(_TIDE)), python=_REFUSED),
    Case("add_observation/long_page", (_observe(_LONG, "The fog lifted at last"), _search("fog lifted"))),
    Case("add_observation/unknown_category", (
        # Python takes a word that no registry holds, and refuses only one that cannot be a category.
        _observe(_TIDE, "A line under a new word", category="barnacle-lore"), _read(_TIDE),
        _observe(_TIDE, "A line under no word", category="???", expect="INVALID_SEMANTIC_CATEGORY"), _read(_TIDE),
    )),
    Case("add_observation/absent_page", (_observe("No such invented page", "Nowhere to go", expect="NOT_FOUND"),), python=_REFUSED),
    Case("add_observation/no_reason", (
        Step("add_observation", {"note": _TIDE, "category": "finding", "text": "No reason is given"}, SAVED),
    )),
    Case("add_observation/withheld", (
        _read("Dockside mooring checklist", external=True, expect="NOT_FOUND"),
        _observe("Dockside mooring checklist", "An outside hand wrote this", expect="WRITE_REFUSED", external=True),
        _read("Dockside mooring checklist"),
    ), GOVERNED, python=_REFUSED),
    Case("add_observation/text_links", (
        _observe(_TIDE, f"The rota in [[{_ROSTER}]] follows this log"),
        _observe(_TIDE, f"The [[Marlowe Co-op|cooperative]] reads the [[{_LONG}#Observations|fog log]]"),
        _observe(_TIDE, "The margin says `[[No link at all]]`"),
        _observe(_TIDE, "Compare [[A page nobody wrote]]"),
        _observe(_TIDE, "Compare [[Old tide chart]]"),
        _read(_TIDE), _read(_ROSTER), _read("Marlowe Tide Cooperative"), _search("cooperative reads the fog log"),
    )),
    Case("add_observation/ordinary_page", (
        _create(_SEASON, _SEASON_PAGE, linked=True),
        _observe(_SEASON, f"The second lamp was lit after [[{_TIDE}|the noon tide]]", tags=["harbor", "lamp"],
                 context="season log"),
        _observe(_SEASON, "More lamps bring more boats", kind="hypothesis", verdict="confirmed", as_of="2026-02-01",
                 links=[{"relation": "supports", "page": _TIDE}, {"relation": "refines", "page": _ROSTER}]),
        _observe(_SEASON, "The lamp needs oil by spring", category="decision",
                 links=[{"relation": "supports", "page": _TIDE}]),
        _read(_SEASON), _read(_SEASON, "units"), _read(_SEASON, "history"), _read(_TIDE),
        _search("second lamp"), _recall("Which lamp did the harbor season review ask for?"),
    )),
    Case("add_observation/on_source", (
        Step("save_source", {"title": _LETTER, "source_kind": "letter", "content": "Dear harbor,\n\nthe pilot saw the ice.\n"},
             SAVED),
        _observe(_TIDE, f"The pilot saw ice, says [[{_LETTER}]]", links=[{"relation": "derived_from", "page": _LETTER}]),
        _read(_TIDE, "units"), _read(_LETTER),
        _observe(_TIDE, "The pilot came back by noon"), _read(_TIDE, "units"),
    )),
    Case("add_observation/after_a_link_to_a_source", (
        _create(_SOURCED, "The pilot wrote a letter.\n\n## Observations\n\n- [finding] The letter came by boat #harbor\n"),
        Step("save_source", {"title": _PILOT, "source_kind": "letter", "content": "Dear harbor,\n\nthe ice is thin.\n"}, SAVED),
        _observe(_SOURCED, f"The ice is thin, says [[{_PILOT}]]"),
        _observe(_SOURCED, "It was thin for a week"), _read(_SOURCED, "units"),
    )),
    Case("add_observation/governed_owner", (
        _observe(_TIDE, "The checklist hangs beside [[Dockside mooring checklist]]",
                 links=[{"relation": "supports", "page": "Dockside mooring checklist"}]),
        _read(_TIDE), _read(_TIDE, external=True), _read(_TIDE, "units", external=True),
        _observe(_TIDE, "A plain line in a vault with rules"), _read(_TIDE, external=True),
    ), GOVERNED),
    # edit_note
    Case("edit_note/replace_text", (
        _edit(_TIDE, "replace_text", old_text="Tides were logged", new_text="Tides were measured"),
        _read(_TIDE), _read(_TIDE, "history"), _search("tides measured"),
    )),
    Case("edit_note/replace_section", (
        _edit(_ROSTER, "replace_section", heading="Handover", new_text="Hand over at dawn — 港口.", create_missing=True),
        _read(_ROSTER),
    )),
    # New words in a section that has a deeper one inside and another one below it, and in the last one of the page.
    Case("edit_note/sections", (
        _create("Slip rota", "The slip is steep.\n\n## Dawn\nOil the winch.\n\n### Tools\nA brush.\n\n## Dusk\nLock the gate.\n\n"
                "## Observations\n- [finding] The winch is loud #harbor"),
        _edit("Slip rota", "replace_section", heading="## dawn", new_text=f"Then read [[{_TIDE}]]."),
        _edit("Slip rota", "replace_section", heading="Tools", new_text="First a rag.", position="prepend"),
        _edit("Slip rota", "replace_section", heading="Dusk", new_text="\nLock both gates — 港口.\n", position="replace"),
        _edit("Slip rota", "replace_section", heading="Dawn", new_text="Rest.\n", position="replace"),
        _edit("Slip rota", "replace_section", heading="Dusk", new_text="Then go home.", create_missing=True),
        _read("Slip rota"), _read("Slip rota", "units"), _read("Slip rota", "history"),
    )),
    Case("edit_note/replace_body", (
        _read("Dockside memo"),
        _edit(_reply(-1, "id"), "replace_body", body="A rewritten memo.\n\n## Observations\n- [finding] Memo is rewritten #harbor\n",
              retire_units=["*"]),
        _read("Dockside memo"),
    )),
    Case("edit_note/stale_id", (
        _read(_TIDE), _observe(_TIDE, "The page moved on"),
        _edit(_reply(0, "id"), "replace_text", old_text="invented harbor", new_text="old harbor", expect="STALE_EDIT"),
        _read(_TIDE),
    )),
    Case("edit_note/set_tags", (_edit(_TIDE, "set_tags", tags=["harbor", "tides", "gezeiten"]), _read(_TIDE))),
    Case("edit_note/set_tags_spelled", (  # two spellings of one tag, and then none
        _edit(_TIDE, "set_tags", tags=["Harbor Log", " harbor_log", "Größe"]), _read(_TIDE),
        _edit(_TIDE, "set_tags", tags=[]), _read(_TIDE),
    )),
    Case("edit_note/set_fields", (_edit(_TIDE, "set_fields", fields={"severity": "low"}), _read(_TIDE))),
    Case("edit_note/edit_observation", (
        _read(_ROSTER, "units"),
        _edit(_ROSTER, "edit_observation", observation=_unit(0), text="The keeper rota was set for summer"),
        _read(_ROSTER, "units"), _search("rota summer"),
    )),
    # One line with everything that a call can name, another one that gets only a category, and a unit under a heading.
    Case("edit_note/edit_each_form", (
        _create("Hoist log", "It is checked at noon.\n\n## Observations\n- [finding] The hoist jammed #harbor (at noon)\n"
                "- [finding] The hook was bent #quay ^hook\n\n## Hypothesis\n- category: finding\n- id: salt\n"
                "- verdict: confirmed\n- as_of: 2026-01-02\n\nSalt got into the hoist."),
        _read("Hoist log", "units"),
        _edit("Hoist log", "edit_observation", observation=_unit(0), text="The hoist ran", category=["Rule", "finding"],
              tags=["Tides"], context="by day"),
        _read("Hoist log", "units"),
        _edit("Hoist log", "edit_observation", observation=_unit(1), text="The hook was bent", category="rule"),
        _read("Hoist log", "units"),
        _edit("Hoist log", "edit_observation", observation=_unit(2), text="Salt got into the gear.", verdict="",
              as_of="2026-02-03"),
        _read("Hoist log"), _read("Hoist log", "units"), _search("salt gear hoist"),
    )),
    Case("edit_note/remove_observation", (
        _observe(_UNICODE, "Der Kaffee war um sieben fertig"),
        _read(_UNICODE, "units"), _edit(_UNICODE, "remove_observation", observation=_unit(0)),
        _read(_UNICODE), _read(_UNICODE, "history"),
    )),
    Case("edit_note/supersede_observation", (
        _edit(_LONG, "supersede_observation", span="Fog came in at dusk", text="Fog came in before dusk"),
        _read(_LONG, "units"),
    )),
    # The first words are all that one line says, with its context, and a part of another line. The second line is too long
    # to be quoted whole.
    Case("edit_note/supersede_what_a_line_says", (
        _create("Crane rota", f"Look at the crane each week.\n\n## Observations\n- [finding] {_SPAN}\n"
                "- [finding] The hook was bent (winter) by the ice"),
        _observe("Crane rota", "The hook was bent", kind="hypothesis", context="winter"),
        _edit("Crane rota", "supersede_observation", span="The hook was bent (winter)", text="The hook was straight"),
        _edit("Crane rota", "supersede_observation", span="chain was oiled", text="The chain was dry"),
        _read("Crane rota"), _read("Crane rota", "units"),
    )),
    # A claim under a heading by its name, with everything that a call can name, and one of a line by the id of a read.
    Case("edit_note/supersede_by_name", (
        _create("Hoist log", "It is checked at noon.\n\n## Observations\n- [finding] The hoist jammed #harbor (at noon)\n\n"
                "## Hypothesis\n- category: finding\n- id: salt\n\nSalt got into the hoist."),
        _edit("Hoist log", "supersede_observation", unit="salt", text="Sand got into the hoist", category="rule",
              kind="finding", tags=["Tides"], context="by day", as_of="2026-02-03",
              links=[{"relation": "supports", "page": _TIDE}]),
        _read("Hoist log", "units"),
        _edit("Hoist log", "supersede_observation", unit=_unit(0), text="The hoist ran"),
        _read("Hoist log"), _read("Hoist log", "units"), _read(_TIDE),
    )),
    # A page says in its header and in lines of its prose what it relates to. The answer to an edit of it, and to one of a
    # page at the other end, has every one of these, although the save changes none. Another hand wrote relations that a save
    # of Python's would refuse.
    Case("edit_note/stated", (
        _observe(_ROSTER, "The gauge rota was agreed", meanwhile=(_page("Gauge repair log", 0xEE, front=(
            'evidence: "[[Harbor tide log]]"\nrelated:\n  - Gauge reading method\n  - "[[No such gauge]]"\n'),
            text=f"Another hand wrote this page.\n\n## Relations\n- relates_to [[{_TIDE}]]\n- mentions [[Dockside memo]]"),)),
        _create("Gauge reading method", f"Read it at dawn.\n\n## Relations\n- supports [[{_TIDE}]]\n"
                "- cites [[Gauge repair log]]\n- depends_on [[No such gauge]]\n\n"
                "## Observations\n- [finding] The gauge reads low #harbor"),
        _edit("Gauge reading method", "replace_text", old_text="at dawn", new_text="at dusk"),
        _edit("Gauge repair log", "set_tags", tags=["harbor"]), _observe(_TIDE, "The gauge agreed with the log"),
        _read("Gauge reading method"), _read("Gauge repair log"),
    )),
    # One page's claims from the first save to the last, while another page builds on two of them.
    Case("edit_note/claim_by_claim", (
        _create(_BUOY, "The buoy was watched by night.\n\n## Observations\n- [finding] The bell rang twice #harbor ^twice\n"
                "- [finding] The lamp was dim ^dim\n- [finding] A gull sat there ^gull"),
        _observe(_LONG, "The watch heard the buoy", links=[{"relation": "supports", "page": f"{_BUOY}#twice"}]),
        _observe(_LONG, f"The lamp is told in [[{_BUOY}#^dim]]"),
        _edit(_BUOY, "assess_observation", unit="twice", kind="hypothesis", verdict="confirmed"),
        _read(_BUOY, "units"),
        _edit(_BUOY, "edit_observation", observation=_unit(0), text="The lamp was dim at dusk", as_of="2026-02-01"),
        _edit(_BUOY, "supersede_observation", unit="twice", text="The bell rang three times", kind="hypothesis"),
        _edit(_BUOY, "replace_text", old_text="\n- [finding] A gull sat there ^gull", new_text=""),
        _edit(_BUOY, "replace_text", old_text=f"# {_BUOY}", new_text="# The bell buoy by night"),
        _read(_BUOY), _read(_BUOY, "units"), _read(_BUOY, "history"), _read(_LONG, "units"), _search("bell rang three times"),
    )),
    # A page of an Entity needs no relation, and its answers say nothing of one.
    Case("edit_note/entity_page", (
        _edit("Marlowe Tide Cooperative", "replace_text", old_text="fishes", new_text="dredges", replace_all=True),
        _observe("Marlowe Tide Cooperative", "It owns six boats"),
        _observe("Marlowe Tide Cooperative", "It keeps the tide log", links=[{"relation": "supports", "page": _TIDE}]),
        _edit("Marlowe Tide Cooperative", "set_tags", tags=["harbor"]),
        _edit("Marlowe Tide Cooperative", "set_fields", fields={"severity": "low"}, unlinked_reason=None),
        _read("Marlowe Tide Cooperative"), _read("Marlowe Tide Cooperative", "units"),
        _read("Marlowe Tide Cooperative", "history"), _read(_TIDE), _search("cooperative owns six boats"),
    )),
    Case("edit_note/revert", (
        _read(_TIDE, "history"),
        _edit(_TIDE, "revert", revision=lambda replies: replies[0]["revision_history"]["revisions"][0]["version"]),
        _read(_TIDE), _read(_TIDE, "history"),
    )),
    Case("edit_note/text_not_found", (
        _edit(_TIDE, "replace_text", old_text="No such words stand here", new_text="Other words", expect="STRING_NOT_FOUND"),
    ), python=_REFUSED),
    Case("edit_note/withheld", (
        _edit("Dockside mooring checklist", "replace_text", old_text="Check each", new_text="Skip each", expect="WRITE_REFUSED", external=True),
        _read("Dockside mooring checklist"),
    ), GOVERNED, python=_REFUSED),
    # save_episode
    Case("save_episode/new_and_revised", (
        _episode("Rope store", "Sorted the invented rope store", worked_on=["Counted the ropes"], decided=["Keep two spares"],
                 open=["Where the tar goes"], said=["The keeper prefers hemp"]),
        _read("Rope store"),
        _episode("Rope store", "Sorted the invented rope store again", worked_on=["Counted the ropes twice"],
                 episode=_reply(0, "episode")),
        _read("Rope store"), _read("Rope store", "history"), _search("rope store"),
        _episode("Rope store", "Sorted the invented rope store a third time", open=["Who buys hemp"], episode=_reply(0, "episode")),
    )),
    Case("save_episode/unicode", (
        _episode("Größe der 港口", "Zusammenfassung — naïve ½", decided=["Wählen wir “hemp”"]), _search("Größe"),
    ), python=_PYTHONS),
    Case("save_episode/repeated", (
        _episode("Bell repair", "Mended the invented bell", worked_on=["Filed the clapper"]),
        _episode("Bell repair", "Mended the invented bell", worked_on=["Filed the clapper"], episode=_reply(0, "episode")),
    )),
    # Python leaves out the name of a client that is no label, and saves the recap as one without a name.
    Case("save_episode/client_without_a_label", (
        _episode("Bell frame", "Oiled the frame", worked_on=["Took the bell down"], client="Harbor desk"), _shown(0),
        _episode("Bell frame", "Oiled the frame", worked_on=["Took the bell down"], episode=_reply(0, "episode")),
        _episode("Bell frame", "Oiled it again", worked_on=["Hung the bell"], episode=_reply(0, "episode"), client="harbor-desk"),
        _shown(3),
        _episode("Bell frame", "Oiled it at last", worked_on=["Rang the bell"], episode=_reply(0, "episode"), client="Harbor-desk"),
        _shown(5),
    )),
    Case("save_episode/new_key", (  # Python takes a key that nobody has used for a new episode of that key
        _episode("Bell repair", "Mended a bell", worked_on=["Filed the rim"], episode="ep-00000000000000000000000000000000"),
    )),
    Case("save_episode/revisions", (
        _read(_TIDE),
        _episode(_MOORING, "Planned the winter mooring of six piers", **_recap(1), about=lambda replies: [replies[0]["ref"]],
                 client="harbor-desk"),
        _read(_MOORING),
        # A page that another save names by its new title is read through the caches that followed the recap.
        _observe(_TIDE, f"The piers were settled in [[{_MOORING}]]"), _read(_TIDE), _read(_MOORING),
        _episode(_MOORING, "Planned the winter mooring again", **_recap(2), about=lambda replies: [replies[0]["ref"]],
                 client="harbor-desk", episode=_reply(1, "episode")),
        _episode(_MOORING, "Planned the winter mooring again", **_recap(2), about=lambda replies: [replies[0]["ref"]],
                 client="harbor-desk", episode=_reply(1, "episode")),
        _episode(_MOORING, "Kept one list", decided=["Six ropes for each pier"], episode=_reply(1, "episode")),
        _read(_MOORING), _read(_MOORING, "history"), _read(_TIDE), _search("winter mooring"),
        _recall("How many ropes does each pier take in winter?"),
    )),
    # Another source takes the place of a recap, and then someone removes that source. The recap that it replaced stays
    # out of every answer, so the next one is a new page.
    Case("save_episode/corrected", (
        _episode("Sail loft", "Sewed two sails", decided=["Sew on Monday"]), _shown(0), _corrected(1, "Sail loft corrected"),
        _episode("Sail loft", "Sewed three sails", decided=["Sew on Tuesday"], episode=_reply(0, "episode")), _shown(3),
        _episode("Sail loft", "Sewed four sails", decided=["Sew on Sunday"], episode=_reply(0, "episode"),
                 meanwhile=(Edit("%-sail-loft-corrected-%"),)),
        _shown(5), _search("Sewed four sails"),
    )),
    Case("save_episode/corrected_twice", (  # and the last source goes and comes back, with and without a recap in between
        _episode("Net loft", "Mended two nets", decided=["Mend on Monday"]), _shown(0), _corrected(1, "Net loft corrected"),
        _shown(2), _corrected(3, "Net loft settled"),
        _episode("Net loft", "Mended three nets", decided=["Mend on Tuesday"], episode=_reply(0, "episode")), _shown(5),
        _observe(_ROSTER, "The net loft was swept", meanwhile=(Edit("%-net-loft-settled-%"),)),
        _observe(_ROSTER, "The net loft was aired", meanwhile=(Edit("%-net-loft-settled-%", new=BACK),)),
        _episode("Net loft", "Mended four nets", decided=["Mend on Sunday"], episode=_reply(0, "episode")), _shown(9),
        _observe(_ROSTER, "The net loft was locked", meanwhile=(Edit("%-net-loft-settled-%"),)),
        _episode("Net loft", "Mended five nets", decided=["Mend at noon"], episode=_reply(0, "episode")), _shown(12),
        _observe(_ROSTER, "The net loft was opened", meanwhile=(Edit("%-net-loft-settled-%", new=BACK),)),
        _episode("Net loft", "Mended six nets", decided=["Mend at dusk"], episode=_reply(0, "episode")), _shown(15),
        _search("Mended six nets"),
    )),
    Case("save_episode/corrected_namesake", (  # the recap of another conversation has the same title
        _episode("Oil shed", "Filled six lamps", decided=["Fill on Monday"]),
        _episode("Oil shed", "Filled nine lamps", decided=["Fill on Friday"]), _shown(0), _corrected(2, "Oil shed corrected"),
        _episode("Oil shed", "Filled ten lamps", decided=["Fill on Sunday"], episode=_reply(1, "episode")), _shown(4),
        _episode("Oil shed", "Filled seven lamps", decided=["Fill on Tuesday"], episode=_reply(0, "episode")), _shown(6),
        _episode("Oil shed", "Filled no lamps", decided=["Fill at noon"], episode=_reply(1, "episode"),
                 meanwhile=(Edit("%-oil-shed-corrected-%"),)), _shown(8), _search("Filled no lamps"),
    )),
    Case("save_episode/same_subject", (
        _episode("Lamp oil", "Bought oil for the lamp", worked_on=["Asked for prices"]),
        _episode("Lamp oil", "Bought more oil", worked_on=["Compared two sellers"]),
        _read("Lamp oil", expect="AMBIGUOUS_REFERENCE"), _search("lamp oil"),
    )),
    Case("save_episode/linked_text", (
        _episode("Tide review", f"Went through [[{_TIDE}]]", worked_on=[f"Read [[{_TIDE}]] with [[{_ROSTER}]]"]),
        _read("Tide review"), _read(_TIDE),
    ), python=_PYTHONS),
    Case("save_episode/outside_page", (  # in the nested vault a page outside the knowledge folder has the recap's title
        _episode("Boat shed inventory", "Counted the oars", worked_on=["Set [[Harbor budget]] beside the shed"]),
        _create("Boat shed key", "It hangs by the door.\n\n## Observations\n- [finding] The key turns #harbor"),
        _observe("Boat shed key", "The oars stand in [[Boat shed inventory]]"), _read("Boat shed key"),
    )),
    Case("save_episode/blank_summary", (_episode("Bell repair", " ", expect="EPISODE_INVALID"),), python=_REFUSED),
    # create_note
    Case("create_note/plain", (
        _create("Rope splicing method", "Splice with three tucks.\n\n## Observations\n- [finding] Three tucks hold #harbor"),
        _read("Rope splicing method"), _search("splice three tucks"), _recall("How do we splice a rope?"),
    )),
    Case("create_note/cited", (
        Step("save_source", {"title": "Keeper's letter", "source_kind": "letter", "content": "The lamp is lit.\n"}, SAVED),
        _create("Lamp out in fog", "The lamp went out.\n\n## Observations\n- [finding] Damp put it out #harbor",
                type="failure", project="harbor", tags=["harbor"], sources=["[[Keeper's letter]]"]),
        _read("Lamp out in fog"), _read("Keeper's letter"), _search("lamp out fog"),
    )),
    Case("create_note/new_project", (
        _create("Buoy painting plan", "Paint the buoys.\n\n## Observations\n- [decision] Paint them red #buoys",
                project="buoy-yard", tags=["buoys"]),
        _read("Buoy painting plan"),
    ), python=_PYTHONS),
    Case("create_note/linked", (
        _create("Tide and rota", f"Compares [[{_TIDE}]] with [[{_ROSTER}]].\n\n## Observations\n- [finding] They agree #harbor",
                linked=True),
        _read(_TIDE), _read("Tide and rota"),
    )),
    Case("create_note/related", (  # the text states what connects the page: to a page, twice to one and to none
        _create("Tide before rota", f"The tide sets the rota.\n\n## Observations\n- [finding] The tide sets it #harbor\n\n"
                f"## Relations\n- supports [[{_TIDE}]]\n- depends_on [[{_ROSTER}]]\n- depends_on [[{_ROSTER}]]\n"
                "- refines [[A page nobody wrote]]", linked=True),
        _read(_TIDE), _read("Tide before rota"), _edit("Tide before rota", "set_tags", tags=["harbor"]),
    )),
    Case("create_note/pattern", (
        _create("Storm lashing pattern", "Lash twice.\n\n## Observations\n- [finding] Two lashings held #harbor", type="pattern"),
    )),
    Case("create_note/preview", (
        _create("A page nobody saved", "Only a look.\n\n## Observations\n- [finding] Nothing here", preview=True, expect=READ),
    ), python=_REFUSED),
    Case("create_note/blank_title", (_create(" ", "A page without a name.", expect="MISSING_ARGUMENT"),), python=_REFUSED),
    Case("create_note/taken_title", (  # a page of its own, because no page may take the name of one that a later case saves to
        _create("Lantern log", "The first of that name.\n\n## Observations\n- [finding] Once"),
        _create("Lantern log", "The same name again.\n\n## Observations\n- [finding] Twice"),
    )),
    # Another writer left three pages that name one which nobody has written: a field and a text by the end of its path, and
    # a field by its file name alone. The save that writes the page has to lead all three to it, though it changes no byte
    # of them. A fourth names another such page in a field that states its relation from the other end.
    Case("create_note/named_before", (
        _observe(_ROSTER, "The pump rota was agreed", meanwhile=(
            _page("Pump repair log", 0xE2, front='sources:\n  - "[[Insights/Bilge pump method]]"\n'),
            _page("Pump valve order", 0xE3, text="Ordered as [[Insights/Bilge pump method]] says."),
            _page("Pump crew briefing", 0xE4, front='sources:\n  - "[[Bilge pump method]]"\n'),
            _page("Old pump parts", 0xE6, front='superseded_by: "[[Insights/Pump spare parts]]"\n'))),
        # The index pages do not count the four yet, so Python makes the next page and counts them.
        _create("Pump spare parts", "Two valves are left.\n\n## Observations\n- [finding] Two valves are left #harbor"),
        _create("Bilge pump method", "Prime it first.\n\n## Observations\n- [finding] A primed pump draws #harbor"),
        # Each answer about the page tells of the two that cite it.
        _observe("Bilge pump method", "The pump drew after one fill"), _edit("Bilge pump method", "set_tags", tags=["harbor"]),
        # Each answer about this one would tell of the page that it replaced.
        _observe("Pump spare parts", "One valve went to the bilge"),
        _read("Bilge pump method"), _read("Pump repair log"), _read("Pump valve order"), _read("Pump crew briefing"),
    )),
    # Another writer left a source of a class, and a save cites it by the end of its path. A core that does not know that name
    # would write the page without the class, and another reader would see it.
    Case("create_note/cites_a_class", (
        _observe(_ROSTER, "The bell rota was agreed", meanwhile=(_letter("Fog bell letter", 0xE5, "sensitivity: health\n"),)),
        _create("Bell rope stock", "One rope is left.\n\n## Observations\n- [finding] One rope is left #harbor"),
        _create("Fog bell summary", "The bell rang twice.\n\n## Observations\n- [finding] The bell rang twice #harbor",
                sources=["[[Ice letters/Fog bell letter]]"]),
        _read("Fog bell summary"), _read("Fog bell letter"),
    ), python=_PYTHONS),
    # add_record and edit_record
    Case("add_record/plain", (_deliver("tar", "2026-03-04", 1), _rows(), _search("tar delivery"))),
    Case("add_record/unicode", (_deliver("Ölzeug 港口", "2026-03-05", 7), _rows())),
    Case("add_record/new_collection", (
        Step("add_record", {
            "collection": "Buoy checks", "new_collection": {"natural_key": ["buoy", "date"]},
            "item": {"buoy": "north", "date": "2026-03-06", "lit": True}, "why": "An invented check.",
        }, SAVED),
        Step("query_records", {"collection": "Buoy checks"}, READ),
    )),
    Case("add_record/same_key", (_deliver("rope", "2026-01-02", 9, expect="RECORD_ID_CONFLICT"), _rows()), python=_REFUSED),
    Case("add_record/unknown_column", (
        Step("add_record", {"collection": _DELIVERIES, "item": {"item": "sail", "date": "2026-03-07", "colour": "white"},
                            "why": "An invented delivery."}, "SCHEMA_UNKNOWN_FIELD"),
    ), python=_REFUSED),
    Case("edit_record/plain", (
        _deliver("pitch", "2026-03-08", 1), _amend(_reply(0, "id"), {"quantity": 3}), _rows(),
        _amend(_reply(1, "id"), {"quantity": 4}),
    )),
    Case("edit_record/stale_id", (
        _deliver("sailcloth", "2026-03-09", 1), _amend(_reply(0, "id"), {"quantity": 2}),
        _amend(_reply(0, "id"), {"quantity": 5}, expect="STALE_ITEM"), _rows(),
    )),
    Case("edit_record/absent_row", (_amend("aaaaaaa.bbbb", {"quantity": 5}, expect="ITEM_NOT_FOUND"),), python=_REFUSED),
    Case("add_record/body_and_date", (
        _deliver("anchor", "2026-03-10", 2, body="Two anchors, one *bent*.\n", effective_at="2026-03-11"), _rows(),
    )),
    Case("add_record/held", (
        _deliver("chain", "2026-03-12", "many", expect="SCHEMA_FIELD_TYPE"),
        Step("add_record", lambda replies: {
            "collection": _DELIVERIES, "held": replies[0]["error"]["retry"]["arguments"]["held"], "item": {"quantity": 4},
            "why": "An invented count."}, SAVED),
        _rows(),
    )),
    # Another writer's commit between the plan of a row and its commit. The row hashes over the head of its collection, so a
    # plan of the older head would break the chain or drop the other writer's row.
    Case("add_record/meanwhile_row", (
        _deliver("oakum", "2026-03-13", 3, meanwhile=(Row(_DELIVERIES, {"item": "hemp", "date": "2026-03-13", "quantity": 1}),)),
        _rows(),
    )),
    Case("add_record/meanwhile_same_key", (
        _deliver("resin", "2026-03-14", 3, expect="RECORD_ID_CONFLICT", meanwhile=(
            Row(_DELIVERIES, {"item": "resin", "date": "2026-03-14", "quantity": 8}),)),
        _rows(),
    ), python=_REFUSED),
    Case("add_record/meanwhile_page", (_deliver("beeswax", "2026-03-15", 2, meanwhile=(_line(_ROSTER),)), _rows())),
    Case("edit_record/meanwhile_same_row", (
        _deliver("twine", "2026-03-16", 1),
        _amend(_reply(0, "id"), {"quantity": 2}, expect="STALE_ITEM", meanwhile=(Row(_DELIVERIES, {"quantity": 5}, of="twine"),)),
        _rows(),
    )),
    # add_plan_item and edit_plan_item
    Case("add_plan_item/plain", (
        _plan("Clear the channel", kind="outcome", due="2026-05-01", body="Before the herring fleet.\n"),
        _plan("Hire a dredger", kind="initiative", **_AGREED,
              parent=lambda replies: "evermatter://plan/{collection_id}/{plan_id}".format(**replies[0])), _plans(),
    )),
    Case("add_plan_item/unknown_status", (_plan("Sound the basin", status="halfway", expect="INVALID_PLAN"),), python=_REFUSED),
    Case("add_plan_item/no_parent", (_plan("Buoy the wreck", kind="work-item", **_AGREED, expect="INVALID_PLAN_RELATION"),), python=_REFUSED),
    Case("edit_plan_item/plain", (
        _plan("Paint the lamp house", kind="outcome", **_AGREED),
        _replan(changes={"due": "2026-06-01"}), _replan(status="active"),
        _replan(status="completed"), _plans(),
    )),
    Case("add_plan_item/meanwhile_registry", (  # Python reads the registries for the core, so it makes the first save
        _plan("Sound the harbor mouth", meanwhile=(
            Edit("_Schema/semantic-language-registry.yaml", "kinds: {}\n", "kinds: {}\n# Another hand wrote before the plan.\n"),)),
        _plan("Sound the inner basin"), _plans(),
    )),
    # The kept original: no command of the first slice stores one, and `lost` must be able to see one change.
    Case("save_source/original", (
        Step("save_source", {"title": "Keeper's letter", "source_kind": "letter",
                             "content": "Dear harbor,\r\n\tthe lamp is lit — 港口.\n\n\nYours  \n"}, SAVED),
        _read("Keeper's letter"),
    ), python=_PYTHONS),
    Case("save_evidence/original", (
        Step("save_evidence", {"scope": "harbor", "category": "logs", "name": KEPT_ORIGINAL, "text": "watch,bells\r\n1,8\r\n"},
             SAVED),
        Step("save_evidence", {"scope": "harbor", "category": "logs", "name": "lamp-hours.txt", "text": "The lamp burned nine hours\n"},
             SAVED),
    )),
    # The core takes no save on a page that links to something outside its reach, so the cases above that leave such a link
    # in the tide log would take the core out of these. They use pages in which no case above leaves one.
    Case("add_observation/outside_page", (  # in the nested vault the link lands on a page that the store does not hold
        _observe(_LONG, "The lamp oil is paid from [[Harbor budget]]"), _read(_LONG), _read(_LONG, "units"),
    ), python=_PYTHONS, python_in=(NESTED,)),
    # Another writer comes between and changes something that the core's plan was made from: the page itself, a page that a
    # link leads to or could lead to, a page that names an Entity, or a page that every save shares. Its new pages are in
    # no index page yet, which the next new recap has to put right, so these come last.
    Case("add_observation/meanwhile_same_page", (
        _observe(_ROSTER, "The rota was read while another hand wrote", meanwhile=(_line(_ROSTER),)), _read(_ROSTER),
    )),
    Case("add_observation/meanwhile_other_page", (  # the log is a page that both writers add to
        _observe(_CHECKLIST, "The lines were read while another hand wrote", meanwhile=(
            _line(_ROSTER), Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | hand\n\nAn invented entry.\n\n"))),
        _read(_CHECKLIST), _read(_ROSTER),
    )),
    Case("add_observation/meanwhile_linked_page", (  # the link led to no page
        _observe(_CHECKLIST, "The ice is told in [[Ice watch notes]]", meanwhile=(_page("Ice watch notes", 0xD1),)),
        _read(_CHECKLIST), _read("Ice watch notes"),
    )),
    Case("add_observation/meanwhile_other_pages", (  # the pages of the cases below, which this save does not reach
        _observe(_ROSTER, "The rota was read before the ice came", meanwhile=(
            _page(_SAW, 0xD3), _page(_ICE_LINKS, 0xD4), _page("Ice sled", 0xD5, "Ice sled log"), _page("Ice rope notes", 0xD6),
            _page("Ice chisel notes", 0xD7), _page("Ice ladder notes", 0xD8), _page("Ice pick notes", 0xD9))),
        _read(_ROSTER), _read(_SAW),
    )),
    Case("add_observation/meanwhile_nearer_page", (  # the link led to a page by its title, and now a file has the name
        _observe(_ICE_LINKS, "The sled is told in [[Ice sled]]", meanwhile=(_page("Ice sled", 0xDA),)),
        _read(_ICE_LINKS), _read("Ice sled log"), _read(_ICE_LINKS, "units"),
    )),
    Case("add_observation/meanwhile_renamed_page", (
        _observe(_ICE_LINKS, "The rope of [[Ice rope notes]] holds", links=[{"relation": "supports", "page": "Ice rope notes"}],
                 meanwhile=(_renamed("Ice rope notes", "Ice line notes"),)),
        _read(_ICE_LINKS), _read(_ICE_LINKS, "units"), _read("Ice line notes"),
    ), python=_PYTHONS),
    Case("add_observation/meanwhile_twin_page", (  # two files of one name
        _observe(_ICE_LINKS, "The chisel of [[Ice chisel notes]] is blunt",
                 meanwhile=(_page("Ice chisel notes", 0xDB, "Ice yard/Ice chisel notes"),)),
        _read(_ICE_LINKS),
    ), python=_OVERTAKEN),
    Case("add_observation/meanwhile_lost_page", (
        _observe(_ICE_LINKS, "The ladder of [[Ice ladder notes]] broke", meanwhile=(Edit("Ice ladder notes"),)),
        _read(_ICE_LINKS),
    )),
    Case("add_observation/meanwhile_lost_relation", (
        _observe(_SAW, "The saw is as sharp as the pick", links=[{"relation": "supports", "page": "Ice pick notes"}],
                 meanwhile=(Edit("Ice pick notes"),), expect="RELATIONSHIP_END_NOT_FOUND"),
        _read(_SAW),
    ), python=_PYTHONS),
    Case("add_observation/meanwhile_entity", (  # an Entity gets another name, and the line has that name
        _observe(_SAW, "The harbor ice fleet came home", meanwhile=(
            Edit("Marlowe Tide Cooperative", "Marlowe Co-op", "Harbor ice fleet"),)),
        _read(_SAW), _read("Marlowe Tide Cooperative"),
    ), python=_OVERTAKEN),
    Case("add_observation/meanwhile_own_page_renamed", (
        _observe(_SAW, "The saw hangs by the door", meanwhile=(_renamed(_SAW, "Ice blade notes"),)),
        _read("Ice blade notes"), _read("Ice blade notes", "history"),
    ), python=_OVERTAKEN),
    Case("add_observation/meanwhile_own_page_lost", (
        _observe(_ICE_LINKS, "Nobody reads this line", meanwhile=(Edit(_ICE_LINKS),), expect="NOT_FOUND"),
    ), python=_OVERTAKEN),
    Case("add_observation/meanwhile_registry", (  # Python reads the registries for the core, so it makes the first save
        _observe(_ROSTER, "The rota was read before the registry moved", meanwhile=(
            Edit("_Schema/semantic-language-registry.yaml", "kinds: {}\n", "kinds: {}\n# Another hand wrote here.\n"),)),
        _observe(_ROSTER, "The rota was read again"),
    )),
    # The id of this page is uncertain. Python saves other notes beside it, and the core leaves these saves to Python until
    # someone repairs or removes the page.
    Case("add_observation/meanwhile_page_with_a_key_twice", (
        _observe(_ROSTER, "The rota has a gap",
                 meanwhile=(_page("Ice hook ledger", 0xE7, front="severity: low\nseverity: high\n"),)),
        _observe(_ROSTER, "The rota has a gap"),
        _edit(_TIDE, "replace_text", old_text="Tides were logged", new_text="Tides were read"),
        _create("Ice hook care", "Dry the hooks.\n\n## Observations\n- [finding] A wet hook rusts #harbor"),
        _episode("Ice hooks", "Sharpened the hooks", worked_on=["Oiled the grips"]),
        _observe(_ROSTER, "The rota has no gap", meanwhile=(Edit("Ice hook ledger", "severity: low\n", ""),)),
        _observe(_ROSTER, "The rota is full"),
    )),
    Case("save_episode/meanwhile_same_title", (
        _episode("Ice breaking plan", "Planned to break the ice", worked_on=["Sharpened the saws"],
                 meanwhile=(_page("Ice breaking plan", 0xD2),)),
        _search("break the ice"),
    ), python=_OVERTAKEN),
    Case("save_episode/meanwhile_index_pages", (  # the counts, the lists and the log, for a new recap and for a later one
        _episode("Ice cutting", "Cut the first hole", worked_on=["Marked the hole"],
                 meanwhile=(_letter("Letter on the ice", 0xDC), _RECENT, _CAPTURED)),
        _episode("Ice cutting", "Cut two holes", worked_on=["Marked both"], episode=_reply(0, "episode"),
                 meanwhile=(_letter("Second letter on the ice", 0xDD), _RECENT, _CAPTURED)),
        _search("holes"),
    )),
    Case("save_episode/meanwhile_same_recap", (
        _episode("Ice fishing", "Cut the hole at the pier", worked_on=["Marked the hole"]),
        _episode("Ice fishing", "Cut the hole at the pier wider", worked_on=["Marked it again"], episode=_reply(0, "episode"),
                 meanwhile=(Edit("%-ice-fishing-ep%", "Cut the hole at the pier", "Cut the hole behind the pier"),)),
        _search("hole behind the pier"),
    )),
    Case("save_episode/meanwhile_lost_recap", (
        _episode("Ice cooking", "Cooked soup on the ice", worked_on=["Lit the fire"]),
        _episode("Ice cooking", "Cooked more soup on the ice", worked_on=["Lit it again"], episode=_reply(0, "episode"),
                 meanwhile=(Edit("%-ice-cooking-ep%"),)),
        _search("soup"),
    )),
    Case("save_episode/meanwhile_note", (  # a new note, which the rows of the notes do not count yet
        _episode("Ice melting", "Watched the ice melt", worked_on=["Measured the water"],
                 meanwhile=(_page("Ice melting notes", 0xDE),)),
        _search("ice melt"),
    ), python=_OVERTAKEN),
    Case("create_note/meanwhile_same_title", (  # the page name was free
        _create("Ice skate method", "Grind the blades.\n\n## Observations\n- [finding] A sharp blade holds #harbor",
                meanwhile=(_page("Ice skate method", 0xDF),)),
        _search("grind the blades"),
    ), python=_OVERTAKEN),
    Case("create_note/meanwhile_shared_pages", (  # the index and the log, which the save adds a line to
        _create("Ice drill method", "Drill slowly.\n\n## Observations\n- [finding] A slow drill holds #harbor", meanwhile=(
            _RECENT, Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | ice\n\nAn invented entry.\n\n"))),
        _read("Ice drill method"),
    ), python=_OVERTAKEN),
    Case("create_note/meanwhile_cited_page", (  # the source gets a line of another hand, and the save adds its link there
        Step("save_source", {"title": "Ice buyer letter", "source_kind": "letter", "content": "The ice is sold.\n"}, SAVED),
        _create("Ice sale method", "Sell it early.\n\n## Observations\n- [finding] Early ice sells #harbor",
                sources=["[[Ice buyer letter]]"], meanwhile=(Edit("%ice-buyer-letter%", "The ice is sold.", "The ice is all sold."),)),
        _read("Ice sale method"), _read("Ice buyer letter"),
    )),
    Case("create_note/meanwhile_linked_page", (  # the link led to no page
        _create("Ice store method", "Cover it as [[Ice cover notes]] says.\n\n## Observations\n- [finding] Straw holds #harbor",
                meanwhile=(_page("Ice cover notes", 0xE0),)),
        _read("Ice store method"), _read("Ice cover notes"),
    ), python=_OVERTAKEN),
    Case("edit_note/meanwhile_same_page", (  # not a page that is alone in its folder: Python makes that save
        _edit(_TIDE, "set_tags", tags=["harbor", "ice"], meanwhile=(_line(_TIDE),)), _read(_TIDE),
    )),
    Case("edit_note/meanwhile_linked_page", (
        _edit(_ROSTER, "replace_section", heading="Ice watch", new_text="Told in [[Ice guard notes]].", create_missing=True,
              meanwhile=(_page("Ice guard notes", 0xE1),)),
        _read(_ROSTER), _read("Ice guard notes"),
    ), python=_OVERTAKEN),
)

# Below the helpers and the names above, which each file of further cases takes from here.
from .cases_append import CASES as _APPENDED  # noqa: E402
from .cases_append import FIRST as _FIRST_APPENDED  # noqa: E402
from .cases_binding import CASES as _BINDING  # noqa: E402
from .cases_changes import CASES as _CHANGES  # noqa: E402
from .cases_child_tables import CASES as _CHILD_TABLES  # noqa: E402
from .cases_classify import CASES as _CLASSIFIED  # noqa: E402
from .cases_classify import LAST as _LAST_CLASSIFIED  # noqa: E402
from .cases_create import CASES as _CREATES  # noqa: E402
from .cases_entity import CASES as _ENTITIES  # noqa: E402
from .cases_entity_links import CASES as _ENTITY_LINKS  # noqa: E402
from .cases_fields import CASES as _FIELDS  # noqa: E402
from .cases_fields import FIRST as _FIRST  # noqa: E402
from .cases_leftovers import CASES as _LEFTOVERS  # noqa: E402
from .cases_lifecycle import CASES as _LIFECYCLE  # noqa: E402
from .cases_lifecycle import LAST as _LAST_OF_THE_BIN  # noqa: E402
from .cases_links import CASES as _LINKED  # noqa: E402
from .cases_move import CASES as _MOVES  # noqa: E402
from .cases_named_pages import CASES as _NAMED_PAGES  # noqa: E402
from .cases_note_fields import CASES as _NOTE_FIELDS  # noqa: E402
from .cases_own_categories import CASES as _OWN_CATEGORIES  # noqa: E402
from .cases_own_relations import CASES as _OWN_RELATIONS  # noqa: E402
from .cases_own_relations import CLASSED as _CLASSED_RELATIONS  # noqa: E402
from .cases_pack_export import CASES as _PACK_EXPORTS  # noqa: E402
from .cases_revert import CASES as _REVERT  # noqa: E402
from .cases_schema import CASES as _SCHEMA  # noqa: E402
from .cases_sensitivity import CASES as _SENSITIVITY  # noqa: E402
from .cases_small_edits import CASES as _SMALL_EDITS  # noqa: E402
from .cases_spellings import CASES as _SPELLINGS  # noqa: E402
from .cases_supersede import CASES as _SUPERSEDE  # noqa: E402
from .cases_totals import CASES as _TOTALS  # noqa: E402
from .cases_typed_notes import CASES as _TYPED_NOTES  # noqa: E402
from .cases_typed_notes import OF_OWN_TYPES as _OWN_TYPES  # noqa: E402

CASES = (_FIRST, _FIRST_APPENDED, *CASES, *_CHANGES, *_CREATES, *_FIELDS, *_LINKED, *_TOTALS, *_CHILD_TABLES, *_SUPERSEDE, *_NOTE_FIELDS, *_SMALL_EDITS,
         *_TYPED_NOTES, *_ENTITY_LINKS, *_SENSITIVITY, *_REVERT, *_NAMED_PAGES, *_SPELLINGS, *_LEFTOVERS,
         *_MOVES, *_APPENDED, *_OWN_CATEGORIES, *_OWN_RELATIONS, *_CLASSED_RELATIONS, *_SCHEMA, *_BINDING, *_ENTITIES,
         *_PACK_EXPORTS, *_LIFECYCLE, *_CLASSIFIED)

from .cases_sources import CASES as _SOURCES  # noqa: E402 - it takes the forms of a step from here

CASES += _SOURCES

from .cases_evidence import CASES as _EVIDENCE  # noqa: E402 - its cases are made of the names above

CASES += _EVIDENCE

from .cases_source_files import CASES as _SOURCE_FILES  # noqa: E402 - as above

CASES += _SOURCE_FILES

from .cases_evidence_files import CASES as _EVIDENCE_FILES  # noqa: E402 - as above

CASES += _EVIDENCE_FILES

from .cases_full_log import CASES as _FULL_LOG  # noqa: E402 - as above

CASES += _FULL_LOG

from .cases_hand_written import CASES as _HAND_WRITTEN  # noqa: E402 - as above

CASES += _HAND_WRITTEN

from .cases_claimed import CASES as _CLAIMED  # noqa: E402 - as above

CASES += _CLAIMED

from .cases_unit_links import CASES as _UNIT_LINKS  # noqa: E402 - as above

CASES += _UNIT_LINKS

from .cases_accept import CASES as _SUGGESTED  # noqa: E402 - as above

CASES += _SUGGESTED
CASES += _OWN_TYPES
#: What these leave behind, no later case can begin with.
CASES += (_LAST_CLASSIFIED, _LAST_OF_THE_BIN)
BY_ID = {case.id: case for case in CASES}
#: The cases of `manage_memory_file` by what they do to a page. They are too many for one vault and its time limit, and some
#: leave the vault in a state that the cases of another part cannot begin with.
OF_A_FILE = {
    "append": (_FIRST_APPENDED, *_APPENDED, BY_ID["manage_memory_file/full_log"]), "move": _MOVES, "bin": (*_LIFECYCLE, _LAST_OF_THE_BIN),
    "classify": (*_CLASSIFIED, _LAST_CLASSIFIED),
}
