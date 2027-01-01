"""New notes whose call has `fields` or a `domain`, for each type and for each value that the engine hands back.

`cases` appends them to its own. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import READ, SAVED, TIDE, Case, Step, _create, _read, _search

_UNIT = "\n\n## Observations\n- [finding] The {} held #harbor"


def _typed(title: str, expect: str = SAVED, *, type: str = "insight", fields: dict[str, Any] | None = None, **more: Any) -> Step:
    given = {} if fields is None else {"fields": fields}
    return _create(title, f"Seen from the pier.{_UNIT.format(title.lower())}", expect, type=type, **given, **more)


#: As many bytes as a file name may have, without the month before it.
_CUT_BY_ITS_MONTH = "Hull " + "\u6e2f\u53e3" * 31 + " rinse"


def _tried(title: str, expect: str = SAVED, **fields: Any) -> Step:
    """A note that is filed by its domain, under the month in which the work started."""
    given = {"started": "2026-02-03", "duration": "nine days", "domain": "equipment", **fields}
    return _typed(title, expect, type="experiment", fields=given)


def _of(title: str, project: str = "harbor", *, fields: dict[str, Any] | None = None, **more: Any) -> Step:
    """Such a note whose call names a project, for which its type has no field."""
    given = {"started": "2026-02-03", "duration": "nine days", "domain": "equipment", **(fields or {})}
    return _typed(title, type="experiment", project=project, fields=given, **more)


def _summed(title: str, summary: str) -> Step:
    return _typed(title, fields={"summary": summary})


CASES = (
    Case("create_note/typed_summary", (
        _summed("Winch grease", "A dry winch slips."), _read("Winch grease"), _search("dry winch slips"),
        _summed("Winch chain", "  One line\n and\t another \n\n and a third  "), _read("Winch chain"),
        _summed("Winch crank", 'Turn it: "slowly" #never fast'),
        _summed("Winch drum", "Öl für die Trommel \U0001f6a2"), _read("Winch drum"),
        _summed("Winch bolt", "2026-03-04"),
        _summed("Winch house", " "), _read("Winch house"),
        _summed("Winch rope", "ö" * 1024),
        _typed("Winch paint", fields={}),
        _typed("Winch cover", fields={"summary": None, "topics": None}),
    )),
    Case("create_note/typed_topics", (
        _typed("Oar rack", fields={"topics": ["travel", "food", "travel"]}), _read("Oar rack"), _search("oar rack"),
        _typed("Oar shed", fields={"topics": "food"}),
        _typed("Oar hook", fields={"topics": []}),
        _typed("Oar strap", domain="travel"), _read("Oar strap"),
        _typed("Oar blade", domain="finance", fields={"topics": ["travel", "food"], "summary": "Ash is best."}),
        _typed("Oar grip", domain="food", fields={"topics": "food"}),
        _typed(TIDE, domain="food"),  # the name is taken
        _typed("Oar count", domain="travel", project="harbor", tags=["harbor", "oar"], sources=[]), _read("Oar count"),
    )),
    # Each type with its smallest call and with its fullest one.
    Case("create_note/typed_types", (
        _typed("Keel study", type="research-note", project="harbor"),
        _typed("Keel survey", type="research-note", project="harbor", domain="food",
               fields={"topics": ["travel"], "summary": "The keel is sound."}), _read("Keel survey"),
        _typed("Keel crack", type="failure"),
        _typed("Keel split", type="failure", projects=["harbor"], tags=["keel"], domain="food",
               fields={"topics": ["travel"], "summary": "It split: twice.", "severity": None}), _read("Keel split"),
        _typed("Keel frost", type="failure", fields={"severity": "serious"}), _read("Keel frost"),
        _typed("Keel lift", type="pattern"),
        _typed("Keel sling", type="pattern", domain="travel", fields={"summary": "Two slings lift it."}),
        _typed("Keel chock", type="pattern", projects=["harbor"], tags=["keel"], domain="travel",
               fields={"summary": "Four chocks.", "pattern_type": "workflow"}), _read("Keel chock"),
        _typed("Keel wash", type="procedure"),
        _typed("Keel scrub", type="procedure", domain="equipment", fields={"summary": "When the keel is green."}),
        _typed("Keel tar", type="experiment", fields={"started": "2026-02-03", "duration": "nine days", "domain": "equipment"}),
        _typed("Keel wax", type="experiment", tags=["keel"], domain="food", fields={
            "started": "2025-12-31", "outcome": " Confirmed ", "duration": "nine days", "domain": "equipment", "n": 3,
            "concluded": "2026-02-28", "hypothesis": "Wax holds: better", "summary": "Wax on the keel."}), _read("Keel wax"),
        _typed("Keel film", type="production-log", fields={"medium": "Posts"}),
        _typed("Keel reel", type="production-log", projects=["harbor"], domain="food", fields={
            "recorded": "2026-02-28", "medium": "Posts", "published": "2026-03-01", "editor": "Ada Quill", "host": "Quay Radio"}),
        _typed("Keel reel", type="production-log", fields={"medium": "Posts"}), _read("Keel film"),  # the name is taken
        _typed("Keel rules", type="profile", domain="food", expect="PROFILE_PREVIEW_REQUIRED"),
    )),
    # A name that starts with a month: taken, free in another month, too long, and with a mark that no file name holds.
    Case("create_note/typed_filed", (
        _tried("Hull rub"), _tried("Hull rub", started="2026-02-20"), _tried("Hull rub", started="2026-03-01"),
        _tried(_CUT_BY_ITS_MONTH), _tried(_CUT_BY_ITS_MONTH),
        _tried("Hull: dry?", domain="travel"), _read("Hull: dry?"),
        _tried("Hull oil", domain="Equipment"),  # another spelling of a key
        _tried("Hull pitch", domain="hull nets"),  # a domain that no registry has
        _typed("Hull cord", type="experiment", expect="INVALID_NOTE", fields={"started": "2026-02-03", "domain": "travel"}),
        # The type has no place for a project, and Python passes over a registered one without a word.
        _of("Hull felt"), _read("Hull felt"),
        _of("Hull lamp", domain="equipment", detail="compact"), _read("Hull lamp"),
        _of("Hull lead", domain="food", tags=["hull"], sources=[], projects=["harbor"],
            fields={"n": 2, "summary": "Lead on the hull."}), _read("Hull lead"),
        _typed("Hull list", type="procedure", project="harbor"), _read("Hull list"),
        _search("hull rub"),
    )),
    # Python answers each of these but the first, which only shows that the engine is there.
    Case("create_note/typed_refused", (
        _typed("Net line", domain="food", fields={"summary": "A line."}),
        _typed("Net knot", sensitivity=["health"], fields={"summary": "A knot."}),
        _typed("Net float", fields={"topics": ["net mending"]}),  # a new topic is registered with the save
        _typed("Net weight", domain="healht"),  # and so is one that is nearly another
        _typed("Net cord", domain="Food"),  # another spelling of a key
        _typed("Net twine", expect="INVALID_ARGUMENT", fields={"colour": "red"}),
        _typed("Net mesh", fields={"severity": "minor"}),  # an insight has none, and Python says nothing of it
        _typed("Net tear", type="failure", expect="INVALID_NOTE", fields={"severity": "Serious"}),
        _typed("Net patch", expect="INVALID_NOTE", fields={"summary": "x" * 1025}),
        _typed("Net loft", expect="INVALID_NOTE", fields={"summary": "Two\vlines"}),
        _typed("Net pole", expect="INVALID_ARGUMENT", fields={"summary": 7}),
        _tried("Net wax", hypothesis="The wax\ufeffholds"),  # a character that the engine writes into no header
        _typed("Net reel", fields={"summary": f"See [[{TIDE}]]"}),
        _typed("Net bridge", expect="INVALID_NOTE", fields={"bridge_of": ["Dockside memo"]}),
        _typed("Net skill", type="skill", fields={"summary": "How to mend a net."}),
        _of("Net buoy", "sail-loft"),  # Python registers the new key, though the type has no place for it
        _typed("Net gaff", type="procedure", projects=["harbor"]),  # the log names the list, and the page does not
        _typed("Net look", preview=True, expect=READ, domain="food", fields={"summary": "Only a look."}),
        _typed("Net review", expect="INVALID_ARGUMENT", review="no such preview", domain="food"),
        _typed("Net choice", domain="food", vocabulary_decision={
            "evidence_fingerprint": "0" * 64, "outcome": "create", "canonical": "nets"}),
    )),
)

#: Types that a vault adds: one of its own, one that a domain files, and one that a project files.
OWN: dict[str, dict[str, Any]] = {
    "pier-round": {"label": "Pier round", "description": "What one round of the pier showed.",
                   "attributes": {"role": "compiled", "folder": "Notes/Pier rounds"}},
    "hull-trial": {"label": "Hull trial", "description": "One trial of a coat for the hull.", "parent": "experiment",
                   "attributes": {"folder": "Notes/Hull trials"}},
    "tar-study": {"label": "Tar study", "description": "What the books say of tar.", "parent": "research-note",
                  "attributes": {"folder": "Notes/Tar studies"}},
}


def _added() -> list[Step]:
    asked = {"operation": "schema.inspect", "arguments": {"subject": "note-types"}}
    return [Step("inspect_memory", asked, READ), Step("manage_memory", lambda replies: {
        "operation": "schema.save", "arguments": {
            "subject": "note-types", "proposal": {"upsert": OWN}, "why": "Invented types of the piers.",
            "expected_hash": replies[0]["content_hash"]}}, READ)]


def _coated(title: str, domain: str) -> Step:
    return _typed(title, type="hull-trial", fields={"started": "2026-02-03", "duration": "nine days", "domain": domain})


#: `cases` puts this one last, since the vault keeps its types.
OF_OWN_TYPES = (
    Case("create_note/own_type", (
        *_added(),
        _typed("First round", type="pier-round"),
        _typed("Second round", type="pier-round", domain="travel", tags=["harbor"], fields={"summary": "All lamps burn."}),
        _coated("Red coat", "equipment"), _coated("Blue coat", "food"),
        _typed("Pine tar", type="tar-study", project="harbor"),
        # From here on each of these types has a page.
        _typed("Third round", type="pier-round"), _coated("Green coat", "equipment"),
        _typed("Birch tar", type="tar-study", project="harbor"),
        _read("Second round"), _read("Red coat"), _read("Pine tar"), _search("which coat held on the hull"),
    )),
)
