"""The saves of a text as a Source, in the form of `cases`, which adds them to its own.

Each case ends with the read or the search that sees its page. A step that a comment calls Python's is one that the core
gives back; `native/test_source_saves.py` names the reason of each. Everything here is invented.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from evermatter import source_taxonomy

from .cases import (
    _CAPTURED,
    _OVERTAKEN,
    _PYTHONS,
    _RECENT,
    _REFUSED,
    _TIDE,
    GOVERNED,
    READ,
    SAVED,
    Case,
    Edit,
    Row,
    Step,
    _create,
    _letter,
    _observe,
    _read,
    _search,
)

_KIND = "app-note"
_LEDGER = "Rope ledger"
_PLACE = "https://Ropes.invalid:443/ledger?page=2#top"


#: The folder of the kind below, and the second name of a page in it.
_NOTES = "Sources/App notes"
_RAKE = f"{_NOTES}/2026-03-10-ice-rake-note-2"


def _page(title: str, number: int, name: str) -> Edit:
    """Another writer's new source with this path."""
    return Edit(name, None, f"---\ntype: source\nsource_type: {_KIND}\ntitle: {title}\n"
                f"evermatter_id: 00000000-0000-4000-8000-{number:012x}\n---\n# {title}\n\nThe ice is thin here.\n")


def _keep(
    title: str, content: str | None, expect: str = SAVED, *, kind: str | None = _KIND, external: bool = False,
    meanwhile: Sequence[Edit | Row] = (), **more: Any,
) -> Step:
    given = {"title": title, "source_kind": kind, "content": content, **more}
    return Step("save_source", {name: value for name, value in given.items() if value is not None}, expect, external, meanwhile)


#: The kinds that a caller may choose. The server files the pages of a reserved one itself.
_KINDS = [kind for key, kind in sorted(source_taxonomy.builtin_kinds().items())
          if kind.status == "active" and not kind.reserved_path and not kind.unchosen]
#: Words that no plain word of a header or of a log line is.
_WHY = "The \"tar\" price: 4 # a coin\n\n  > and why it rose  \nAsked by the keeper — twice"

#: Each other name of these kinds, as an agent often says it: a letter, an invoice, a transcript.
_NAMES = [(name, kind) for kind in _KINDS for name in sorted(kind.aliases)]

CASES: tuple[Case, ...] = (
    # The first Source of each folder, which the index of the sources does not name yet.
    Case("save_source/each_kind", (
        *(_keep(f"Rope {kind.key} first", f"What the {kind.key} says of hemp.", kind=kind.key,
                url=f"https://ropes.invalid/{kind.key}" if kind.requires_url else None) for kind in _KINDS),
        _search("hemp"),
    )),
    # A source that is named by another name of its kind goes where the kind's own key leads, and the page says the key.
    Case("save_source/other_names", (
        *(_keep(f"Mast {name}", f"What the {name} says of the mast.", kind=name,
                url=f"https://masts.invalid/{name}" if kind.requires_url else None) for name, kind in _NAMES),
        _keep("Mast letter of the winter", "The mast is of fir.", kind="letter", domain="finance"), _read("Mast letter of the winter"),
        _keep("Mast letter in capitals", "The mast is of pine.", kind="Letter"), _search("mast"),
    )),
    Case("save_source/plain", (
        _keep("Tar sale note", "Tar is sold by the barrel."), _read("Tar sale note"), _search("tar barrel"),
        _observe(_TIDE, "The tar came late, says [[Tar sale note]]"), _read(_TIDE),
    )),
    Case("save_source/odd_text", (
        _keep("Bell-ringer's  diary: part 1", " \n\t\n\u2028First\r\n\tsecond\ttab \n\n\n---\n\n# A heading\n\n## Capture\n\n"
              "- [finding] not ours #bell\n\n🔔 rings \x1c twice  \n\n \x1f\n"),
        _read("Bell-ringer's  diary: part 1"), _search("rings twice"),
        _keep(" Blank ends ", "\n\n  Kept in the middle\n"), _read("Blank ends"),
        _keep("true", "A title that YAML reads as something else"),
        _keep("The \"tar\" \\ barrel [old] #1", "---\ntitle: Not a header\n---\nSee [the yard](https://ropes.invalid/yard) <!-- aside -->"
              " #tar `[x]`\n\n```\n## Not a heading\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"),
        _keep("Tar log", "\n\n".join(f"Entry {number}: the invented barrel lost {number % 7} cups." for number in range(400))),
        _search("invented barrel"),
    )),
    Case("save_source/domains", (
        _keep("Hemp tariff", "The tariff of one winter.", domain="finance"), _read("Hemp tariff"),
        _keep("Hemp trade", "The trade of one winter.", domain="finance", projects=["harbor", "harbor"]), _read("Hemp trade"),
        _keep("Hemp yard", "The yard of one winter.", projects=["harbor"]), _read("Hemp yard"),
        _keep("Hemp trip", "The trip of one winter.", domain="travel", kind="correspondence"), _read("Hemp trip"),
        _search("one winter"),
    )),
    Case("save_source/every_field", (
        _keep(_LEDGER, "Forty coils were sold.\n", kind="article", url=_PLACE, domain="business", projects=["harbor"],
              tags=["Rope Store", "rope_store", " Hemp", "2024", "keeper's", ""], why=_WHY, document_form="excerpt"),
        _read(_LEDGER), _search("forty coils"),
        _keep("Rope ledger reasons", "Why the coils were sold.", why="  A reason that goes on. " * 20, url="", options={}, domain=None),
        _read("Rope ledger reasons"),
    )),
    Case("save_source/names", (
        _keep("Größe der Häfen — ½", "Ein Hafen."), _search("Hafen"),
        _keep("Tide at the 港口", "Python alone spells this name."),
        _keep("?!", "A title without a letter."),
        _keep("A very long title of a leaflet that says all there is to say about the ropes of the harbor and then goes on", "Long."),
        _search("leaflet"),
    )),
    Case("save_source/same_title", (
        _keep("Pitch price", "Four coins."), _keep("Pitch price", "Five coins."), _keep("Pitch, price!", "Six coins."),
        _search("coins"),
    )),
    Case("save_source/same_text", (  # Python answers with the page that is there
        _keep("Oakum note", "Oakum fills the seams."), _keep("Oakum note again", "\n Oakum fills the seams.\n", READ), _read("Oakum note"),
    )),
    Case("save_source/same_address", (  # Python's answer names the page that has it
        _keep("Seam guide", "Fill the seams.", url="https://seams.invalid/guide"),
        _keep("Seam guide copy", "Fill them twice.", url="HTTPS://Seams.invalid:443/guide#two"), _read("Seam guide copy"),
        _keep("Seam guide next page", "Fill them well.", url="https://seams.invalid/guide?page=2"),
    )),
    Case("save_source/new_words", (  # Python writes a registry with each of these, or takes the word for another one
        _keep("Sail plan", "Two sails.", kind="sail-drawing"), _keep("Sail letter", "Three sails.", kind="letter"),
        _keep("Sail cloth", "Four sails.", domain="sailmaking"), _keep("Sail cost", "Five sails.", domain="Finance"),
        _keep("Sail loft", "Six sails.", projects=["sail-loft"]), _keep("Sail sketch", "Seven sails.", document_form="sketch"),
        _keep("Sail repair", "Eight sails.", tags=["ropes"]), _keep("Sail care", "Nine sails.", tags=["rope"]),
        _search("sails"),
    )),
    Case("save_source/other_answers", (  # Python says more of these texts, or keeps them in another way
        _keep("Barrel table", "barrel,price\ntar,4\npitch,5\n"), _keep("Barrel lists", '{"barrels": [{"tar": 4}, {"tar": 5}]}'),
        _keep("Barrel card", "Paid with 4111 1111 1111 1111."), _keep("Barrel key", "Sold.", why="token: abcdefghij0123456789"),
        _keep("Barrel link", f"Told in [[{_TIDE}]]."), _read("Barrel link"),
        _keep("Barrel keeping", "Kept for safety.", options={"custody_only": True}),
        _keep("Barrel health", "A sore back.", sensitivity=["health"]),
        _keep("Barrel address", "At the quay.", url="https://[::1]/quay"),
    ), python=_PYTHONS),
    Case("save_source/unchosen_kind", (  # Python saves the text and asks for its kind
        _keep("Barrel hoop", "Ten hoops.", kind=None), _keep("Barrel stave", "Eleven staves.", kind="other"),
    ), python=_PYTHONS),
    Case("save_source/refused", (
        _keep("Barrel count", "Nine.", "INVALID_SOURCE", kind="article"), _keep("Barrel count", " \n", "INVALID_SOURCE"),
    ), python=_REFUSED),
    Case("save_source/governed", (  # an access policy decides for each page what the answer says of it
        _keep("Lamp glass note", "The glass is thick."), _read("Lamp glass note"),
        _keep("Lamp glass letter", "Someone else wrote.", "WRITE_REFUSED", external=True),
    ), GOVERNED, python=_PYTHONS),
    Case("save_source/cited", (
        _keep("Caulking letter", "Caulk in May."),
        _create("Caulking method", "Caulk early.\n\n## Observations\n- [finding] May is dry #harbor", sources=["[[Caulking letter]]"]),
        _read("Caulking letter"), _read("Caulking method"),
    )),
    # What another writer commits between the plan and the commit.
    Case("save_source/meanwhile_index_pages", (
        _keep("Ice saw note", "The saw is blunt.", meanwhile=(_letter("Letter on the saw", 0x4E8), _RECENT, _CAPTURED)),
        _search("blunt"),
    ), python=_OVERTAKEN),
    Case("save_source/meanwhile_same_page", (  # the first name is free, and the second page of it comes later
        _keep("Ice hook note", "The hook is bent."),
        _keep("Ice hook note", "The hook is straight.", meanwhile=(Edit("%-ice-hook-note", "bent", "lost"),)),
        _search("hook"),
    )),
    Case("save_source/meanwhile_same_title", (  # another writer takes the name that the engine planned
        _keep("Ice rake note", "The rake is long."),
        _keep("Ice rake note", "The rake is short.", meanwhile=(_page("Ice rake note", 0x4E9, _RAKE),)),
        _search("rake"),
    )),
    Case("save_source/spelled_folder", (  # the folder of a domain is there under another spelling than the registry's
        _keep("Tar duty", "The duty of one winter.", meanwhile=(_page("Tar duty of old", 0x4EA, f"{_NOTES}/FOOD/Tar duty of old"),)),
        _keep("Tar levy", "The levy of one winter.", domain="food"), _read("Tar levy"),
    )),
)
