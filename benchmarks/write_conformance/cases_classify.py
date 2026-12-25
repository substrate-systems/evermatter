"""The cases of a classification of a stored page, as `files.classify` of `manage_memory` asks for it: the classes set,
changed, cleared and taken back, on a note and on a captured source.

A page is named by its path, which differs by layout, so each step takes it from an earlier reply of its case.
`cases` reads this file at its end, so import `cases` first.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from .cases import (
    _LONG,
    _ROSTER,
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
    _read,
    _recall,
    _search,
)
from .cases_append import _append, _file
from .cases_sensitivity import _govern_a_class, _register

_UNIT = "\n\n## Observations\n- [finding] The brass sextant hangs dry #harbor"
_WHY = "An invented look at the page."
_RETIRED = "chart-papers"


def _classify(
    classes: Sequence[str] | None = None, expect: str = SAVED, *, to: int = 0, beside: str = "", revert: int | None = None,
    record: str | None = None, guard: Callable[[Replies], str] | None = None, reason: str = _WHY, external: bool = False,
    meanwhile: Sequence[Edit] = (), **more: Any,
) -> Step:
    """``to`` is the step whose reply names the page, or the page that the one ``beside`` stands next to. ``revert`` is the
    step whose classification is taken back, and ``record`` names a record outright."""
    def arguments(replies: Replies) -> dict[str, Any]:
        path = replies[to]["path"]
        path = f"{path.rpartition('/')[0]}/{beside}.md" if beside else path
        said: dict[str, Any] = {"path": path, "reason": reason, **more}
        if classes is not None:
            said["sensitivity"] = list(classes)
        if revert is not None or record is not None:
            said["revert_record"] = record or replies[revert]["pointer_write"]
        if guard is not None:
            said["expected_hash"] = guard(replies)
        return {"operation": "files.classify", "arguments": said}

    return Step("manage_memory", arguments, expect, external, meanwhile)


def _same(classes: Sequence[str], **more: Any) -> Step:
    """A classification that changes nothing, or that only asks. It proves no save, so it claims none."""
    return _classify(classes, READ, **more)


def _source(title: str, content: str | None = None, **options: Any) -> Step:
    # Two captures of one text are one source, and the cases of a command share a vault.
    content = content or f"The {title.lower()} names nine brass hinges.\n"
    return Step("save_source", {"title": title, "source_kind": "letter", "content": content, **options}, SAVED)


def _header(title: str, field: str = "", *, type: str = "insight") -> str:
    return (f"---\ntype: {type}\ntitle: {title}\nstatus: active # größe\n{field}created: 2026-01-02\n"
            f"updated: 2026-01-02\n---\n# {title}\n\nHang it as [[{_ROSTER}]] says.{_UNIT}\n")


def _cites(title: str, *targets: str, relation: str = "derived_from") -> Step:
    rows = "".join(f"- {relation} [[{target}]]\n" for target in targets)
    return _create(title, f"Read beside the others.{_UNIT}\n\n## Relations\n{rows}", linked=True)


CASES: Sequence[Case] = (
    Case("manage_memory_file/classify", (  # a field that is new, then one class, two, their other order, none, and one again
        _create("Sextant store", f"Hang it as [[{_ROSTER}]] says." + _UNIT + "\n", linked=True),
        _classify(["identity"]), _read("Sextant store"), _classify(["identity", "health"]), _same(["identity", "health"]),
        _classify(["health", "Identity", "health"]), _classify([]), _same([]), _classify(["health"]),
        _read("Sextant store"), _read("Sextant store", "history"), _read("Sextant store", "units"),
        _search("brass sextant"), _recall("Where does the brass sextant hang?"),
    )),
    Case("manage_memory_file/classify_revert", (  # the revert, the revert of the revert, and one of an older record
        _create("Compass store", "Lay it flat." + _UNIT + "\n"),
        _classify(["identity"]), _classify(revert=1), _read("Compass store"),
        _classify(["health"]), _classify(["identity", "health"]), _classify(revert=5), _classify(revert=6),
        _classify(revert=7, reason="The first look\nwas \"right\" \\ größe"), _read("Compass store"), _read("Compass store", "history"),
        _classify(expect="POINTER_REVERT_STALE", revert=1), _classify(expect="POINTER_RECORD_UNKNOWN", record="0" * 32),
        _classify(expect="POINTER_REVERT_STALE", revert=2),
    )),
    Case("manage_memory_file/classify_guarded", (
        _create("Barometer store", "Tap it once." + _UNIT + "\n"), _read("Barometer store"),
        _classify(["identity"], guard=lambda replies: replies[1]["content_hash"]),
        _classify(["health"], "STALE_SEMANTIC_WRITE", guard=lambda replies: replies[1]["content_hash"]),
        _classify(["health"]), _read("Barometer store"),
    )),
    Case("manage_memory_file/classify_forms", (  # what stands in the header beside the field stays as it was
        _create("Spyglass store", "Wipe it once." + _UNIT + "\n"),
        _file("Spyglass block", _header("Spyglass block", "sensitivity:\n  - identity\n  - health # so\n")),
        _classify(["health"], to=1), _classify(revert=2, to=1), _classify([], to=1), _read("Spyglass block"),
        _file("Spyglass flow", _header("Spyglass flow", "sensitivity: [ 'identity', \"health\" ]  # so\n")),
        _classify(["identity"], to=6), _classify(revert=7, to=6), _read("Spyglass flow"),
        _file("Spyglass empty", _header("Spyglass empty", "sensitivity:\n")),
        _classify(["identity"], to=10), _classify(revert=11, to=10),
        _file("Spyglass Windows", _header("Spyglass Windows").replace("\n", "\r\n")),
        _classify(["identity"], to=13), _classify(["health", "identity"], to=13), _classify(revert=15, to=13), _read("Spyglass Windows"),
        _file("Spyglass open", _header("Spyglass open", "sensitivity: []\n").rstrip("\n")),
        _classify(["identity"], to=18), _classify([], to=18), _read("Spyglass open"),
    )),
    Case("manage_memory_file/classify_lines", (  # a list or an item over several lines, a comment between, a quoted name
        _create("Ruler store", "Keep it straight." + _UNIT + "\n"),
        _file("Ruler folded", _header("Ruler folded", "sensitivity: [identity,\n  health]\n")),
        _classify(["health"], to=1), _classify(revert=2, to=1),
        _file("Ruler quoted", _header("Ruler quoted", '"sensitivity": [identity]\n')),
        _classify(["health"], to=4), _classify(revert=5, to=4),
        _file("Ruler item", _header("Ruler item", "sensitivity:\n- 'identity'\n- >-\n  health\n")),
        _classify(["health"], to=7), _classify(revert=8, to=7),
        _read("Ruler folded"), _read("Ruler quoted"), _read("Ruler item"),
    )),
    Case("manage_memory_file/classify_cited", (  # three pages rest on it, one of them only through another
        _create("Hinge letter notes", "Nine of brass." + _UNIT + "\n"), _cites("Hinge count", "Hinge letter notes"),
        _cites("Hinge order", "Hinge letter notes"), _cites("Hinge order copy", "Hinge order"),
        _classify(["identity"]), _classify(["identity", "health"]), _classify(["health"], to=2), _classify(["health"]),
        _classify([]), _classify([], to=2), _classify(["identity"], to=1),
        _read("Hinge order copy"), _read("Hinge count"), _search("brass sextant"),
        _classify(["health"], to=3), _classify(["identity"]), _classify(revert=15), _read("Hinge letter notes"),
    )),
    Case("manage_memory_file/classify_derived", (  # it rests on two pages, whose classes it has besides its own
        _source("Anvil letter"), _create("Anvil notes", "It rings." + _UNIT + "\n"), _classify(["identity"], to=1),
        _cites("Anvil tale", "Anvil letter", "Anvil notes"), _classify(["identity"], to=3), _classify(["health"], to=3),
        _classify([], to=3), _classify([], to=1), _read("Anvil tale"), _read("Anvil notes"),
    )),
    Case("manage_memory_file/classify_source", (  # a captured page, which takes no other change
        _source("Bellows letter"), _classify(["identity"]), _classify(["identity", "health"]), _same(["identity", "health"]),
        _classify([]), _classify(revert=4), _classify(revert=5), _read("Bellows letter"), _search("nine brass hinges"),
        _append("Not in a source.\n", "APPEND_ONLY"),
        _source("Tongs letter", "Ein Schreiben über 港口 🛶.\n\n- [finding] A line of its own #harbor\n"), _classify(["health"], to=10),
        _classify(revert=11, to=10), _read("Tongs letter"),
    )),
    Case("manage_memory_file/classify_source_cited", (
        _source("Lathe letter"), _cites("Lathe notes", "Lathe letter"), _cites("Lathe tale", "Lathe notes"),
        _classify(["identity"]), _read("Lathe tale"), _classify(["health"]), _classify([]), _read("Lathe notes"), _read("Lathe letter"),
    )),
    Case("manage_memory_file/classify_between", (  # other saves of the page and of its readers stand between two of these
        _create("Chisel store", "Wrap it in cloth." + _UNIT + "\n"), _classify(["identity"]),
        _edit("Chisel store", "set_tags", tags=["harbor", "tools"]), _classify(["health"]), _append("One line more.\n"),
        _classify(expect="POINTER_REVERT_STALE", revert=3), _classify([]), _read("Chisel store"), _read("Chisel store", "history"),
    )),
    Case("manage_memory_file/classify_meanwhile", (  # another writer changes the page between the plan and the commit
        _create("Mallet store", "Oil the handle." + _UNIT + "\n"),
        _classify(["identity"], meanwhile=(Edit("Mallet store", "Oil the handle.", "Oil the ash handle."),)),
        _classify(revert=1), _classify(["health"]), _read("Mallet store"),
        _source("Mallet letter"), _classify(["identity"], to=5, meanwhile=(_line(_LONG),)),
        _read("Mallet letter"),
    )),
    Case("manage_memory_file/classify_governed", (
        _create("Plumb line store", "Hang it still." + _UNIT + "\n"), _classify(["identity"]), _read("Plumb line store"),
    ), GOVERNED, python="the engine gives a classification back in a vault with an access policy"),
    Case("manage_memory_file/classify_back", (
        _create("Awl store", "Stick it in cork." + _UNIT + "\n"), _classify(["low-tide"], "SENSITIVITY_CLASS_UNKNOWN"),
        _classify(["identity"], "REASON_REQUIRED", reason=" \n"), _classify(["identity"], "INVALID_CLASSIFY", record="0" * 32),
        _classify(["identity"], "NOT_FOUND", beside="No such awl"), _read("Awl store"),
    )),
    Case("manage_memory_file/classify_retired", (  # it changes the registry of the vault, so it comes last
        _create("Chart store", "Roll them loosely." + _UNIT + "\n"),
        _register("Invented papers of the charts.", "none", upsert={
            _RETIRED: {"label": "Chart papers", "description": "the invented chart papers"}}),
        _classify([_RETIRED]), _create("Chart rack", "Hang them." + _UNIT + "\n"),
        Step("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "sensitivity-classes"}}, READ),
        _register("The chart papers are gone.", lambda replies: replies[4]["content_hash"], deprecate={_RETIRED: None}),
        _classify([_RETIRED, "health"]), _classify(["health"]), _classify([_RETIRED, "health"], "SENSITIVITY_CLASS_UNKNOWN"),
        _classify(revert=7), _classify([_RETIRED], "SENSITIVITY_CLASS_UNKNOWN", to=3), _read("Chart store"),
    )),
)

#: The vault gets its first policy after the saves, about a class that they set. An outside reader who was let in gets no
#: classified page from then on, and none that rests on one. It changes who reads what, so it comes after every other case.
LAST = Case("manage_memory_file/classify_then_a_policy", (
    _create("Ledger shelf", "Dust it weekly." + _UNIT + "\n"), _source("Ledger letter"), _cites("Ledger tale", "Ledger shelf"),
    _cites("Ledger summary", "Ledger letter"),
    _read("Ledger shelf", external=True), _read("Ledger letter", external=True),
    _classify(["financial"]), _classify(["financial"], to=1), _govern_a_class(),
    _read("Ledger shelf"), _read("Ledger letter"), _read("Ledger summary"),
    *(_read(title, external=True, expect="NOT_FOUND") for title in ("Ledger shelf", "Ledger letter", "Ledger tale", "Ledger summary")),
))
