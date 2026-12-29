"""Saves of a page that other pages name: a new note to which pages relate that were there before it, and an Entity whose
names stand in the prose of other pages. And saves of a note that names the page of a collection.

`cases.py` takes these cases in, so import that module first. Everything here is invented.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from .cases import (
    _DELIVERIES,
    _DREDGING,
    _ROSTER,
    READ,
    SAVED,
    Case,
    Edit,
    Replies,
    Step,
    _create,
    _edit,
    _observe,
    _page,
    _read,
)

_FOUND = "\n\n## Observations\n- [finding] {} #harbor"
#: A page of another writer, of a type that no registry holds.
_TALLY = Edit("Rope tally sheet", None, "---\ntype: tally\ntitle: Rope tally sheet\nevermatter_id: "
              "00000000-0000-4000-8000-0000000002c0\n---\n# Rope tally sheet\n\nNine ropes.\n")
#: Pages of another writer that relate to the same note: one of such a type, and one that names no type.
_CLAIMING = tuple(
    Edit(title, None, f"---\n{kind}title: {title}\nevermatter_id: 00000000-0000-4000-8000-0000000002{number}\n---\n"
         f"# {title}\n\nNine coils.\n\n## Relations\n- supports [[Rope coil]]\n")
    for title, kind, number in (("Coil tally sheet", "type: tally\n", "c1"), ("Coil slip", "", "c2")))
#: Pages of another writer without an id: one of a note's type, and one that names no type either.
_BARE = tuple(
    Edit(title, None, f"---\n{kind}title: {title}\n---\n# {title}\n\nThe pulley ran.\n")
    for title, kind in (("Pulley day card", "type: insight\nstatus: active\n"), ("Pulley slip", "")))


def _named(filler: str, *pages: Edit) -> tuple[Step, ...]:
    """Another writer leaves ``pages``. The index pages do not count them yet, so Python makes the next page and does."""
    return (
        _observe(_ROSTER, f"The {filler.lower()} was agreed", meanwhile=pages),
        _create(filler, f"Kept by the pier.{_FOUND.format('It is kept by the pier')}"),
    )


def _new(title: str, *, alone: bool = True, meanwhile: Sequence[Edit] = ()) -> Step:
    """The page that others name. Without ``alone`` the call does not say why nothing connects it."""
    return _create(title, f"Do it slowly.{_FOUND.format('Slow work holds')}", linked=not alone, meanwhile=meanwhile)


def _relates(target: str, label: str = "supports") -> str:
    return f"Written on the pier.\n\n## Relations\n- {label} [[{target}]]"


def _decides(target: str, named: str = "", label: str = "supports") -> str:
    """A unit that states a relation, with the name ``named`` if it has one."""
    name = f"- id: {named}\n" if named else ""
    return f"Written on the pier.\n\n## Decision\n{name}- relations: {label}: [[{target}]]\n\nThe crew does it so."


def _entity(name: str, *, type: str = "organization", distinct: int | None = None, expect: str = SAVED, **more: Any) -> Step:
    """A new Entity. ``distinct`` is the step whose reply asked whether it is another one of its name."""
    def arguments(replies: Replies) -> dict[str, Any]:
        decided = {} if distinct is None else {"identity_decision": {
            "outcome": "distinct", "candidate_fingerprint": _fingerprint(replies[distinct])}}
        return {"operation": "connections.create_entity", "arguments": {
            "entity_type": type, "name": name, "summary": "Known on the pier.", **decided, **more}}

    return Step("manage_memory", arguments, expect)


def _fingerprint(reply: Any) -> str:
    found: str = re.search(r'candidate_fingerprint\W+([0-9a-f]{64})', json.dumps(reply))[1]
    return found


def _uncounted(*steps: Step) -> tuple[Step, ...]:
    """The steps while no row of the index of Entities ends in a count: another writer takes the counts out, and puts them
    back. `planned` has no form for a row like `- Folder (3)`, so with one Python would make each save of a new Entity."""
    edits = [("## By type", "## By hand"), *((f"- {folder} (", f"- {folder}: (") for folder in ("Organizations", "Concepts"))]
    def rewritten(what: str, old: str, new: str) -> Step:
        return _observe(_ROSTER, f"The index {what} {old.strip('#- (').lower()}", meanwhile=(Edit("Entities/index.md", old, new),))
    return (*(rewritten("lost", old, new) for old, new in edits), *steps,
            *(rewritten("found", new, old) for old, new in reversed(edits)))


def _calls(page: str, *aliases: str) -> Step:
    return _edit(page, "set_fields", fields={"aliases": list(aliases)})


def _mentioning(text: str, *pages: str, first: int) -> Step:
    """Another writer leaves ``pages``, which all say ``text``."""
    return _observe(_ROSTER, f"The talk of {pages[0].lower()} was heard", meanwhile=tuple(
        _page(page, number, text=text) for number, page in enumerate(pages, first)))


CASES: tuple[Case, ...] = (
    # Each kind of place in which a page can state a relation. Of those in a header only a replacement connects the new note.
    Case("create_note/related_in_header", (
        *_named(
            "Winch key shelf",
            _page("Winch rope survey", 0x201, front='related:\n  - "[[Insights/Winch care method]]"\n'),
            _page("Winch crew talk", 0x202, front='transcripts:\n  - "[[Quay lamp method]]"\n'),
            _page("Winch part count", 0x203, front='supersedes: "[[Insights/Keel paint method]]"\n'),
        ),
        _new("Winch care method"), _new("Quay lamp method"), _new("Keel paint method", alone=False),
        _observe("Winch care method", "The winch ran after one coat"), _observe("Quay lamp method", "The lamp burned all night"),
        _observe("Keel paint method", "The paint held a year"),
        _read("Winch care method"), _read("Quay lamp method"), _read("Keel paint method"), _read("Winch crew talk"),
    )),
    Case("create_note/related_on_a_line", (
        *_named(
            "Net loft hook",
            _page("Net twine survey", 0x204, text=_relates("Insights/Net mending method")),
            _page("Net loft talk", 0x205, text="Written on the pier.\n\n- supports: [[Net drying method]]"),
            # Neither a label with a capital letter in that section nor a plain word is a relation.
            _page("Net float count", 0x206, text=_relates("Net tarring method", "Supports")),
            _page("Net cork count", 0x211, text="Written on the pier.\n\n- see [[Net tarring method]]"),
        ),
        _new("Net mending method", alone=False), _new("Net drying method"), _new("Net tarring method"),
        _observe("Net mending method", "The mended net held"), _edit("Net drying method", "set_tags", tags=["harbor"]),
        _observe("Net tarring method", "The tar was dry by noon"),
        _read("Net mending method"), _read("Net drying method"), _read("Net twine survey"),
    )),
    Case("create_note/related_in_a_unit", (
        *_named(
            "Sail loft key",
            _page("Sail cloth survey", 0x207, text=_decides("Insights/Sail patching method")),
            _page("Sail thread count", 0x208, text=_decides("Sail folding method", "sail-rule", "depends_on")),
        ),
        _new("Sail patching method", alone=False), _new("Sail folding method"),
        _observe("Sail patching method", "The patch held in a gale"), _observe("Sail folding method", "The folds stayed dry"),
        _read("Sail patching method"), _read("Sail folding method"), _read("Sail cloth survey"),
    )),
    # A page that says from its own end that the new note took its place: as one that no longer counts, as one that still
    # does, and as one that was put away for another reason.
    Case("create_note/names_its_successor", (
        *_named(
            "Old oar rack",
            _page("Old oar method", 0x209, front='status: superseded\nsuperseded_by: "[[Insights/Oar shaping method]]"\n'),
            _page("Old thole method", 0x20A, front='superseded_by: "[[Insights/Thole pin method]]"\n'),
            _page("Old bailer method", 0x20B, front='status: archived\nsuperseded_by: "[[Insights/Bailer care method]]"\n'),
        ),
        _new("Oar shaping method", alone=False), _new("Thole pin method"), _new("Bailer care method"),
        _observe("Oar shaping method", "The oar kept its shape"), _observe("Thole pin method", "The pin did not wear"),
        _observe("Bailer care method", "The bailer did not leak"),
        _read("Oar shaping method"), _read("Old oar method"), _read("Bailer care method"),
    )),
    # Two pages name one note, one of them twice, and one that no longer counts cites it.
    Case("create_note/related_by_several", (
        *_named(
            "Buoy paint shelf",
            _page("Buoy chain survey", 0x20C, front='evidence:\n  - "[[Buoy lifting method]]"\n',
                  text=_relates("Buoy lifting method") + "\n- supports [[Buoy lifting method]]"),
            _page("Buoy lamp count", 0x20D, text=_decides("Insights/Buoy lifting method")),
            _page("Buoy bell count", 0x20E, front='status: archived\nsources:\n  - "[[Buoy lifting method]]"\n'),
        ),
        _new("Buoy lifting method"), _observe("Buoy lifting method", "The buoy came up whole"),
        _read("Buoy lifting method"), _read("Buoy chain survey"),
    )),
    # A link with a label of its own, and a relation that no registry holds, which the core leaves to Python.
    Case("create_note/related_in_other_words", (
        *_named(
            "Ice auger rack",
            _page("Ice auger survey", 0x212, text=_relates("Ice auger method|that method")),
            _page("Ice tongs count", 0x213, text="Written on the pier.\n\n- hangs beside: [[Ice tongs method]]\n- beside: [[Ice tongs method]]"),
        ),
        _new("Ice auger method", alone=False), _new("Ice tongs method"),
        _observe("Ice auger method", "The auger cut clean"), _observe("Ice tongs method", "The tongs did not slip"),
        _read("Ice auger method"), _read("Ice tongs method"),
    )),
    # The relation goes, or its page, while the save waits. The note then stands alone.
    Case("create_note/meanwhile_unrelated", (
        *_named(
            "Mast wax shelf",
            _page("Mast wood survey", 0x20F, text=_relates("Mast waxing method")),
            _page("Mast ring count", 0x210, text=_relates("Mast raising method")),
        ),
        _new("Mast waxing method", meanwhile=(Edit("Mast wood survey", "- supports [[Mast waxing method]]", "Nothing yet."),)),
        _new("Mast raising method"),
        _observe("Mast raising method", "Four hands raised it", meanwhile=(
            Edit("Mast ring count", "- supports [[Mast raising method]]", "Nothing yet."),)),
        _read("Mast waxing method"), _read("Mast raising method"),
    )),
    # A name that no page holds, and one that a page holds. Then a second Entity takes the name, which now tells of neither.
    Case("manage_memory/names_a_new_entity", _uncounted(
        _mentioning("The Pebble Lantern Guild met here.", "Pebble talk", first=0x220),
        _entity("Brine Kettle Circle"), _entity("Pebble Lantern Guild", aliases=["Lantern Guild of Pebbles", "Pebblers"]),
        _entity("Pebble Lantern Guild", type="concept", expect=READ),
        _entity("Pebble Lantern Guild", type="concept", distinct=-1),
        _read("Pebble talk"),
    )),
    Case("manage_memory/renames_an_entity", _uncounted(
        _mentioning("The Dune Whistle Band played, and Whistlers danced.", "Whistle talk", first=0x221),
        _mentioning("The Dune Drum Band played.", "Drum talk", first=0x222),
        _entity("Dune Pipe Band", aliases=["Dune Whistle Band"]),
        _calls("Dune Pipe Band", "Dune Drum Band", "Whistlers"), _calls("Dune Pipe Band", "Whistlers"),
        _edit("Dune Pipe Band", "set_fields", fields={"name_mentions": "skip"}),
        _read("Whistle talk"), _read("Drum talk"),
    )),
    # More pages than one step takes. The next saves of the Entity find its walk under way where no thread has gone on.
    Case("manage_memory/named_by_many", _uncounted(
        _mentioning("The Tallow Barge Crew came by, and Tallowers sang.", *(f"Barge talk {n}" for n in range(45)), first=0x240),
        _entity("Tallow Barge Crew", aliases=["Tallowers"]),
        _edit("Tallow Barge Crew", "replace_text", old_text="Known on the pier.", new_text="Seen on the pier."),
        _calls("Tallow Barge Crew", "Tallow Barge Mates", "Tallowers"),
        _calls("Tallow Barge Crew", "Tallow Barge Mates"),
        _read("Barge talk 44"),
    )),
    # More pages than one step reads hold the words of the name, and only the last one the name.
    Case("manage_memory/named_after_many_candidates", _uncounted(
        _mentioning("A crew with a cobble, and later a sledge.", *(f"Sledge talk {n}" for n in range(101)), first=0x300),
        _mentioning("The Cobble Sledge Crew came by.", "Sledge song", first=0x380),
        _entity("Cobble Sledge Crew"),
        _edit("Cobble Sledge Crew", "replace_text", old_text="Known on the pier.", new_text="Seen on the pier."),
        _read("Sledge song"),
    )),
    # The page of a plan or of records is a file beside the store. Neither a relation nor a link to it connects the note.
    Case("edit_note/names_a_collection", (
        _create("Crate count", f"{_relates(_DREDGING)}{_FOUND.format('Nine crates came')}"),
        _observe("Crate count", f"Ten crates in [[{_DREDGING}]]"),
        _edit("Crate count", "replace_text", old_text="on the pier", new_text=f"beside [[{_DREDGING}]]"),
        _read("Crate count"),
        _create("Crate marks", f"As in [[{_DREDGING}]].{_FOUND.format('Each crate has a mark')}"),
        _edit("Crate marks", "replace_text", old_text="As in", new_text="Unlike"),
        _read("Crate marks"),
        _create("Crate weights", f"As in [[{_DELIVERIES}]].{_FOUND.format('Each crate has a weight')}"),
    )),
    # A link to a page of a type that no registry holds connects nothing either.
    Case("edit_note/names_a_page_of_no_kind", (
        *_named("Rope hook", _TALLY),
        _create("Rope count", f"As the [[Rope tally sheet]] says.{_FOUND.format('Nine ropes are sound')}"),
        _observe("Rope count", "One rope is worn"),
        _edit("Rope count", "replace_text", old_text="As the", new_text="Not as the"),
        _read("Rope count"),
    )),
    # Such a page connects nothing by its own relation, which the note's answer tells all the same.
    Case("edit_note/named_by_pages_of_no_kind", (
        *_named("Rope chest", *_CLAIMING),
        _new("Rope coil"),
        _observe("Rope coil", "One coil is wet"),
        _edit("Rope coil", "replace_text", old_text="Do it slowly.", new_text="Do it with care."),
        _read("Rope coil"),
    )),
    # A page without an id has the reference of its path. A relation to it that the note has already is told so, whether a
    # unit has it or the text states it.
    Case("edit_note/names_pages_without_an_id", (
        *_named("Pulley chest", *_BARE),
        _new("Pulley care"),
        *(_observe("Pulley care", text, links=[{"relation": "supports", "page": page}])
          for text, page in (("The card says so", "Pulley day card"), ("The slip says so", "Pulley slip"))),
        _edit("Pulley care", "replace_text", old_text="Do it slowly.", new_text="Do it with care."),
        _observe("Pulley care", "One pulley is worn"),
        _read("Pulley care"),
        _create("Pulley count", f"{_relates('Pulley day card')}{_FOUND.format('Nine pulleys are sound')}"),
        _edit("Pulley count", "replace_text", old_text="on the pier", new_text="beside the pier"),
        _read("Pulley count"),
    )),
)
