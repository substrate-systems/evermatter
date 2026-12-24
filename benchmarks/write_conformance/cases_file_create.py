"""The cases of a new page that the caller writes, as `files.create` of `manage_memory` asks for it.

The folders differ by layout, so a step takes the folder of a page of notes from an earlier reply of its case.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .cases import (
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
    _read,
    _search,
)

_HEADING = "\n## Observations\n"
_UNIT = f"\n{_HEADING}- [finding] Ash splits along the grain #harbor\n"
_MANAGED = "Knowledge Base/"


def _call(path: str, content: str, more: dict[str, Any]) -> dict[str, Any]:
    return {"operation": "files.create", "arguments": {"path": path, "content": content, **more}}


def _at(path: str, content: str, expect: str = SAVED, *, meanwhile: Sequence[Edit] = (), **more: Any) -> Step:
    """A page at this path, which leaves out the managed folder."""
    return Step("manage_memory", _call(path, content, more), expect, meanwhile=meanwhile)


def _beside(name: str, content: str, expect: str = SAVED, *, to: int = 0, below: str = "", is_short: bool = False,
            external: bool = False, meanwhile: Sequence[Edit] = (), **more: Any) -> Step:
    """A page in the folder of the one that the step ``to`` names, or in one ``below`` it."""
    def arguments(replies: Replies) -> dict[str, Any]:
        folder = replies[to]["path"].rpartition("/")[0] + below
        return _call(f"{folder.removeprefix(_MANAGED) if is_short else folder}/{name}", content, more)

    return Step("manage_memory", arguments, expect, external, meanwhile)


def _text(title: str, words: str, *, type: str = "insight", front: str = "", unit: str = _UNIT) -> str:
    """The whole page as a caller writes it, header included."""
    return (f"---\ntype: {type}\ntitle: {title}\nstatus: active\ncreated: 2026-01-02\nupdated: 2026-01-02\n{front}---\n"
            f"# {title}\n\n{words}{unit}")


def _linked(title: str, **more: Any) -> str:
    return _text(title, f"Cut it as [[{_TIDE}]] says.", **more)


def _append(to: int, content: str) -> Step:
    return Step("manage_memory", lambda replies: {
        "operation": "files.append", "arguments": {"path": replies[to]["path"], "content": content}}, SAVED)


CASES: Sequence[Case] = (
    Case("manage_memory_file/create_linked", (
        _read(_TIDE), _beside("Adze handle notes.md", _linked("Adze handle notes")),
        _read("Adze handle notes"), _read("Adze handle notes", "units"), _read("Adze handle notes", "history"), _read(_TIDE),
        _search("splits along the grain"), _search("adze"),
    )),
    Case("manage_memory_file/create_left_open", (  # an older page has linked to it all along
        _create("Broom shelf notes", f"Told in [[Spokeshave notes]].{_UNIT}"),
        _beside("Spokeshave notes.md", _linked("Spokeshave notes")),
        _read("Broom shelf notes"), _read("Spokeshave notes"), _read("index"),
    )),
    Case("manage_memory_file/create_untyped", (  # the first page makes the folder, which stays with Python
        _at("Workshop/Peg board.md", "Nothing but a line.\n"),
        _at("Workshop/Glue pot.md", "# Glue pot\n\nWarm it slowly.\n"),
        _at("Workshop/Rasp drawer.md", f"Next to [[Glue pot]] and [[{_TIDE}]], not [[No such drawer]].\n"),
        _at("Workshop/Awl rack.md", "---\ntitle: Awl rack\ntags: [harbor]\n---\n\nThree awls, no end"),
        _at("Workshop/Saw rack.md", "---\r\ntitle: Saw rack\r\n---\r\n\r\nTwo saws.\r\n"),
        _at("Workshop/Empty shelf.md", ""),
        _at("Workshop/Units.md", f"# Units{_UNIT}"),
        _read("Glue pot"), _read("Rasp drawer"), _read("Awl rack"), _read("Saw rack"), _search("awls"), _read("index"),
    )),
    Case("manage_memory_file/create_plain_types", (  # a type that is known, but no compiled one, and one that nobody knows
        _at("Reading room/Shelf plan.md", "First.\n"),
        _at("Reading room/Atlas shelf.md", _text("Atlas shelf", "Two old atlases.", type="record", unit="\n")),
        _at("Reading room/Map drawer.md", _text("Map drawer", "Six flat maps.", type="shelfmark", unit="\n")),
        _at("Reading room/Globe stand.md", _text("Globe stand", f"One globe, by [[{_TIDE}]].", type="skill", unit="\n")),
        _at("Reading room/Dataset shelf.md", _text("Dataset shelf", "Rows.", type="dataset", unit="\n")),
        _read("Atlas shelf"), _read("Map drawer"), _read("Globe stand"), _search("atlases"),
    )),
    # Python stores a compiled page with line feeds and a last line end, and answers the hash of the text before that. The
    # daily audit takes that hash for the page's, so the engine gives such a page back. Any other page stays as it came.
    Case("manage_memory_file/create_windows", (
        _read(_TIDE),
        _beside("Tar brush notes.md", _linked("Tar brush notes").replace("\n", "\r\n").removesuffix("\r\n")),
        _beside("Tar spoon notes.md", _linked("Tar spoon notes").removesuffix("\n")),
        _at("Tar store/Tar tin.md", "First.\n"), _at("Tar store/Tar pail.md", "# Tar pail\r\n\r\nBirch tar.\r\n\r\nNo end"),
        _read("Tar brush notes"), _read("Tar spoon notes"), _read("Tar pail"),
    )),
    Case("manage_memory_file/create_unicode", (
        _read(_TIDE),
        _beside("Öl für Hölzer 🌲.md", _text("Öl für Hölzer 🌲", f"Trägt [[{_TIDE}|die Flut]] 🌊 ins Holz.")),
        _read("Öl für Hölzer 🌲"), _search("Hölzer"),
    )),
    Case("manage_memory_file/create_long", (  # more than a thousand characters
        _read(_TIDE),
        _beside("Lathe tool notes.md", _text(
            "Lathe tool notes", f"After [[{_TIDE}]].\n\n" + "\n\n".join(
                f"Turn {turn}: the gouge took {turn + 2} shavings — then rested." for turn in range(1, 60)))),
        _read("Lathe tool notes"),
    )),
    Case("manage_memory_file/create_folders", (  # a folder of a type, one below it, and one without the managed folder
        _create("Chisel roll notes", f"Oil them.{_UNIT}"),
        _beside("Mallet head notes.md", _linked("Mallet head notes")),
        _beside("Mallet peg notes.md", _linked("Mallet peg notes"), is_short=True),
        _beside("First jig notes.md", _linked("First jig notes"), below="/Jigs"),
        _beside("Second jig notes.md", _linked("Second jig notes"), below="/Jigs"),
        _beside("Jig pattern notes.md", _linked("Jig pattern notes", type="pattern")),
        _read("index"), _read("Mallet peg notes"), _read("Second jig notes"),
    )),
    Case("manage_memory_file/create_twice", (
        _read(_TIDE), _beside("Vise jaw notes.md", _linked("Vise jaw notes")),
        _beside("Vise jaw notes.md", _linked("Vise jaw notes"), "FILE_EXISTS"),
        _beside("vise Jaw notes.md", _linked("Vise jaw notes"), "FILE_EXISTS"),
        _append(1, "The left one is new.\n"),
        _edit("Vise jaw notes", "set_tags", tags=["harbor", "ropes"]),
        _edit("Vise jaw notes", "replace_text", old_text="The left one is new.", new_text="The right one is old."),
        _read("Vise jaw notes"), _read("Vise jaw notes", "history"),
    )),
    Case("manage_memory_file/create_relations", (  # relations that the text states, and more than one unit
        # The target is the case's own: a page of the fixture that gets a relation is no longer one that stands alone.
        _read(_TIDE), _beside("Fret saw notes.md", _linked("Fret saw notes")),
        _beside("Bow saw notes.md", _text(
            "Bow saw notes", "It cuts curves.", unit=f"{_UNIT}- [decision] The blade stays slack #harbor\n\n"
            f"## Relations\n- supports [[Fret saw notes]]\n")),
        _beside("Coping saw notes.md", _text(
            "Coping saw notes", "It cuts tight curves.", unit=f"{_UNIT}\n## Relations\n- relates_to [[{_ROSTER}]]\n"),
            "GENERIC_RELATION_REFUSED"),
        _read("Bow saw notes"), _read("Fret saw notes"),
    )),
    Case("manage_memory_file/create_field", (  # a header of one field, and the two dates below it
        _at("Seed store/Bean jar.md", "First.\n"),
        _at("Seed store/Pea jar.md", "Dry peas.", frontmatter={"title": "Pea jar"}),
        _at("Seed store/Kale jar.md", "Kale: seven.\n", frontmatter={"title": "Kale: jar #7"}),
        _at("Seed store/Leek jar.md", "", frontmatter={"shelf": "upper, left"}),
        _at("Seed store/Dill jar.md", "Dill.\n", frontmatter={"created": "2026-01-02"}),
        _at("Seed store/Cress jar.md", f"By [[{_TIDE}]].\n", frontmatter={"type": "shelfmark"}),
        _read("Pea jar"), _read("Kale jar"), _read("Leek jar"),
    )),
    Case("manage_memory_file/create_field_type", (  # a compiled note, whose one field is its type
        _read(_TIDE),
        _beside("Plumb line notes.md", f"# Plumb line notes\n\nHang it as [[{_TIDE}]] says.{_UNIT}", frontmatter={"type": "insight"}),
        _read("Plumb line notes"), _read("Plumb line notes", "units"),
    )),
    Case("manage_memory_file/create_meanwhile_linked", (  # another writer's link leads to the page before it is there
        _read(_ROSTER),
        _beside("Drill brace notes.md", _linked("Drill brace notes"), to=0, meanwhile=(Edit(
            _ROSTER, _HEADING, f"{_HEADING}- [finding] Another hand named [[Drill brace notes]] #harbor\n"),)),
        _read("Drill brace notes"), _read(_ROSTER),
    )),
    Case("manage_memory_file/create_governed", (
        _read(_TIDE), _beside("Rope walk notes.md", _linked("Rope walk notes")), _read("Rope walk notes"),
    ), GOVERNED, python="the engine gives a new file back in a vault with an access policy"),
    Case("manage_memory_file/create_back", (  # Python's, by what the call asks
        _read(_TIDE), _beside("Plane iron notes.md", _linked("Plane iron notes")),
        _beside("Plane iron notes.md", _linked("Plane iron notes", front="tags: [harbor]\n"), "STABLE_ID_BYPASS", overwrite=True),
        _beside("Curated page.md", _linked("Curated page"), allow_curated=True),
        _beside("Shown page.md", _linked("Shown page"), "INVALID_OPERATION_ARGUMENTS", validate_only=True),
        _beside("Guest page.md", _linked("Guest page"), external=True),
        _beside("Lonely page.md", _text("Lonely page", "It names nobody."), "RELATION_DISPOSITION_MISSING"),
        _beside("Unlinked page.md", _text("Unlinked page", "It names [[No such plank]]."), "RELATION_DISPOSITION_MISSING"),
        _beside("Unitless page.md", _linked("Unitless page", unit="\n"), "MISSING_SEMANTIC_UNIT"),
        _beside("Headless page.md", "Nothing but a line.\n", "COMPILED_TYPE_MISMATCH"),
        _beside("Broken page.md", "---\ntype: insight\ntitle: [broken\n---\nText.\n", "INVALID_FRONTMATTER"),
        _beside("Confident page.md", _linked("Confident page", front="confidence: high\n"), "EXCLUDED_FIELD"),
        _beside("Named page.md", _linked("Named page", front="evermatter_id: 00000000-0000-4000-8000-0000000000fd\n")),
        _beside("Open link page.md", _linked("Open link page") + "\nAnd [[No such plank]].\n"),
        _beside("Two fields.md", "Text.\n", "COMPILED_TYPE_MISMATCH", frontmatter={"title": "Two fields", "shelf": "low"}),
        _beside("No field.md", _linked("No field"), "COMPILED_TYPE_MISMATCH", frontmatter={}),
        _at("Sources/Quay letter.md", "Text.\n", "APPEND_ONLY"), _at("Evidence/Quay letter.md", "Text.\n", "APPEND_ONLY"),
        _at("New folder/Quay page.md", "Text.\n"), _at("new folder/Quay sheet.md", "Text.\n"),
        _at("New folder/Quay list.txt", "Text.\n"), _at("../Quay page.md", "Text.\n", "INVALID_PATH"),
        _at("log.md", "Text.\n", "FILE_EXISTS"), _at("New folder/Numbered.md", "Text.\n", frontmatter={"shelf": 3}),
        _read("Named page"),
    )),
)
