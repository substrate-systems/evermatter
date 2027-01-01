"""The engine plans `add_observation`, `create_note` and `edit_note` as Python does, on the write oracle's cases and on
the calls below.

`note_captures.py` serves the cases with Python and keeps, for each call, the store as the call found it, Python's
change in the form of a plan, and the result that Python stores. The engine then plans the same calls from the same
stores, ids and clock. Every row must be equal, or the engine must give the call back by the name below.

Run it with ``PYTHONPATH=src:benchmarks pytest native/test_note_plans.py``. It builds the engine's test binary with
cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names.
"""

from __future__ import annotations

import copy
import difflib
import functools
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "benchmarks"))

from write_conformance import planned  # noqa: E402

from evermatter.sensitivity_classes import UNKNOWN  # noqa: E402

pytestmark = pytest.mark.timeout(900)  # without a named test binary, cargo makes one first

ADD, CREATE, EDIT = "add_observation", "create_note", "edit_note"
DRIVER = "note::proof::plan_the_captures"
LAYOUTS = ("root", "nested")
#: Where a nested vault keeps a folder that a vault without one folder for all has at its root.
NESTED = {"Records": "Knowledge Base/", "Insights": "Knowledge Base/Notes/"}
#: Each step of the cases that calls the case's tool, with the reason why the engine gives it back; None is an equal
#: plan.
STEPS: dict[str, dict[str, dict[int, str | None]]] = {}
STEPS[ADD] = {
    "plain": {0: None},
    "unicode": {0: None},
    "linked": {0: None},
    "linked_unit": {1: "page_unported"},  # the unit has no name yet, and Python writes one into its page
    "twice": {0: None, 1: None},
    "preview": {0: "args_unported"},  # nothing is saved
    "long_page": {0: None},
    "unknown_category": {0: None, 2: "args_unported"},  # "???" names no category
    "absent_page": {0: "name_unresolved"},
    "no_reason": {0: None},
    "withheld": {1: "governance"},  # another caller sees only a part of the vault
    "on_source": {1: "args_unported", 4: None},  # Python writes the source into the header of the page
    "after_a_link_to_a_source": {2: None, 3: None},
}
STEPS[CREATE] = {
    "plain": {0: None},
    "new_project": {0: "args_unported"},  # the save also registers the project
    "linked": {0: None},
    "pattern": {0: None},
    "preview": {0: "args_unported"},  # nothing is saved
    "blank_title": {0: "args_unported"},
    "taken_title": {0: None, 1: None},
}
STEPS[EDIT] = {
    "replace_text": {0: None},
    "replace_section": {0: None},
    "replace_body": {1: None},
    "stale_id": {2: "name_unresolved"},  # the page moved on
    "set_tags": {0: None},
    "set_fields": {0: None},
    "edit_observation": {1: None},
    "remove_observation": {2: None},
    "supersede_observation": {0: None},
    "revert": {1: None},
    "text_not_found": {0: "args_unported"},
    "withheld": {0: "governance"},  # another caller sees only a part of the vault
}

WHY = "An invented page that stands alone."
UNIT = "\n\n## Observations\n- [finding] One bell #harbor"
TIDE, FOG = "Harbor tide log", "Long fog watch journal"
COOP = "Marlowe Tide Cooperative"  # an Entity
Step = tuple[str, dict[str, Any], str | None]


def note(title: str, content: str, units: str = UNIT) -> Step:
    return "create_note", {"type": "insight", "title": title, "content": content + units, "unlinked_reason": WHY}, None


def edit(page: str, action: str, **more: Any) -> Step:
    return "edit_note", {"note": page, "action": action, "why": "An invented change.", "unlinked_reason": WHY, **more}, None


def moved(old: str, new: str) -> Step:
    arguments = {"old_path": old, "new_path": new}
    return "manage_memory", {"operation": "files.move", "arguments": arguments}, None


def note_of(project: str, title: str, **more: Any) -> Step:
    tool, arguments, _ = note(title, "Seen from the pier.")
    return tool, {**arguments, "project": project, **more}, None


def declared(title: str, number: int, says: str) -> Step:
    """A collection that says which pages are its own."""
    text = f"""---
type: collection
exomem_id: {number}1111111-1111-4111-8111-111111111111
title: {title}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [subject]
  fields:
    subject: {{type: string, required: true}}
    state: {{type: enum, enum: [lit, dark, flickering]}}
    tags: {{type: array, items: {{type: string}}}}
    sources: {{type: array, items: {{type: link}}}}
{says}---
"""
    path = f"Records/{title}/_collection.md"
    arguments = {"manifest_path": path, "manifest_text": text, "why": "An invented collection."}
    return "manage_memory", {"operation": "records.create", "arguments": arguments}, None


def row(collection: str, **item: Any) -> Step:
    return "add_record", {"collection": collection, "item": item, "why": "An invented row."}, None


def add(page: str, text: str, back: str | None = None, **more: Any) -> Step:
    """A call that the engine plans, or gives back by the reason `back`."""
    if "relation" in more:
        relation, target = more.pop("relation")
        more["links"] = [{"relation": relation, "page": target}]
    else:
        more["unlinked_reason"] = WHY
    return ADD, {"note": page, "category": "finding", "text": text, **more}, back


def page(title: str, content: str = "Seen from the pier.", back: str | None = None, *, units: str = UNIT,
         why: str | None = WHY, **more: Any) -> Step:
    """A new page that the engine plans, or gives back by the reason `back`."""
    if why:
        more["unlinked_reason"] = why
    return CREATE, {"title": title, "content": content + units, **more}, back


def change(page: str | dict[str, Any], action: str, back: str | None = None, **more: Any) -> Step:
    """An edit that the engine plans, or gives back by the reason `back`."""
    tool, arguments, _ = edit(page, action, **more)
    return tool, {name: value for name, value in arguments.items() if value is not None}, back


def change_of(step: Step, **more: Any) -> Step:
    """The same call with other values, or without the ones that are None."""
    tool, arguments, back = step
    return tool, {name: value for name, value in {**arguments, **more}.items() if value is not None}, back


def reworded(page: str, old: str, new: str, back: str | None = None, **more: Any) -> Step:
    return change(page, "replace_text", back, old_text=old, new_text=new, **more)


def claimed(page: str, unit: str | dict[str, Any], text: str, back: str | None = None, **more: Any) -> Step:
    """A claim that takes the place of another one on its page."""
    return change(page, "supersede_observation", back, unit=unit, text=text, **more)


def assessed(page: str, back: str | None = None, **more: Any) -> Step:
    """Another verdict on a claim, or another day to check it by."""
    return change(page, "assess_observation", back, **more)


def corrected(page: str, unit: str | dict[str, Any], text: str, back: str | None = None, **more: Any) -> Step:
    """Other words for a claim where it stands."""
    return change(page, "edit_observation", back, observation=unit, text=text, **more)


def profile(**more: Any) -> Step:
    """A page of the owner's own rules, whose changes need a preview first."""
    tool, arguments, _ = note("Quay rules", "The rules of the quay.", "\n\n## Observations\n- [rule] Ring one bell.")
    return tool, {**arguments, "type": "profile", "fields": {"topics": ["harbor"]}, **more}, None


def looked_at(page: str) -> Step:
    return "read_page", {"page": page}, None


def shown(step: int, field: str = "id") -> dict[str, Any]:
    """What the reply of an earlier step gave: the id of a page as it was read, or the token of a preview."""
    return {"$reply": [step, field]}


def letter(title: str) -> Step:
    """A source. The cases of a tool share one vault, and a second letter with the title of a replaced one is a page of
    its own: a case that replaces its letter gives it a title that no other case has."""
    return "save_source", {"title": title, "source_kind": "letter", "content": f"{title}, and the lamp is lit.\n"}, None


#: Calls that the oracle's cases do not make, served in the same way.
CALLS: dict[str, dict[str, list[Step]]] = {}
CALLS[ADD] = {
    # A link in the prose connects a note, and the answer then reports that no relation says how.
    "prose_links": [
        note("Linked pier", f"See [[{TIDE}]], [[{TIDE.lower()}|the log]], [[Old tide chart]] and [[No such page]]."),
        add("Linked pier", "A bell rang"),
        note("Lost pier", f"See [[No such page]], [[Lost pier]] and `[[{TIDE}]]`."),
        add("Lost pier", "A bell rang"),
        note("Late pier", "Stands alone."),
        add("Late pier", "Before the link"),
        edit("Late pier", "replace_text", old_text="Stands alone.", new_text="Stands beside [[Dockside memo]]."),
        add("Late pier", "After the link"),
        add("Late pier", "After a relation", relation=("supports", "Lighthouse keeper roster")),
    ],
    # Python reads tags and a context at the end of the caller's words, and leaves the line as it was written.
    "read_suffix": [
        add(TIDE, "ends #tag #other (in a context)"),
        add(TIDE, "ends (here)", tags=["harbor"]),
        add(TIDE, "ends #own", tags=["harbor"], context="Stone pier"),
    ],
    # A unit goes to the end of its section or of the page, whatever else the page holds.
    "page_shapes": [
        note("Fenced pier", "Intro.\n\n```\n## Observations\n- [finding] not one\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |"),
        add("Fenced pier", "A bell rang"),
        add("Fenced pier", "Line one\n\n- item a\n- item b", kind="hypothesis", verdict="Confirmed", as_of="2026-02-01",
            until="2026-03-01", tags=["a", "b"], context="Stone pier"),
        add("Fenced pier", "A line after a heading"),
        edit("Fenced pier", "set_fields", fields={"status": "archived"}),
        add("Fenced pier", "Too late"),
    ],
    # A line holds no dates, so a dated one gets a heading of its own in the section, below the lines that come later.
    "dated": [
        add(TIDE, "The bell was new", as_of="2026-02-01"),
        add(TIDE, "A line above the heading"),
        add(TIDE, "Two lines\n\n- one bell", as_of="2026-02-01", until="2026-03-01", tags=["harbor"], context="Stone pier"),
        add(TIDE, "The bell was old", until="2026-03-01", relation=("supports", FOG)),
        add(TIDE, "The kind is the caller's", kind="hypothesis", until="2026-03-01"),
        note("Bare pier", "Seen from the pier.", "\n\n## Decision\n- category: requirement\n\nKeep the quay lit"),
        add("Bare pier", "The first of its section", as_of="2026-02-01"),
        note("Long pier", "Intro.", UNIT + "\n\n## Later\n\nThe end."),
        add("Long pier", "Not at the end", as_of="2026-02-01"),
        add("Long pier", "A line\n\n#### and a heading", "page_unported", as_of="2026-02-01"),
        add("Long pier", "A line has no dates", "args_unported", kind="observation", as_of="2026-02-01"),
        note("Odd pier", "Intro.", UNIT.replace("##", "  ##")),
        add("Odd pier", "One reader sees no section", "page_unported", as_of="2026-02-01"),
    ],
    # A page that Python asks for no relation keeps no review of one, and its caller learns that the reason went unused.
    "unreviewed_pages": [
        add(COOP, "It owns six boats"),
        change_of(add(COOP, "It owns a seventh boat of the [[Dockside memo|memo]]"), unlinked_reason=None),
        add(COOP, "It was founded late", as_of="2026-02-01", tags=["harbor"]),
        add(COOP, "It keeps a log", relation=("supports", TIDE)),
        add(TIDE, "The other end"),
        note("Old quay", "Seen from the quay."),
        edit("Old quay", "set_fields", fields={"status": "archived"}),
        add("Old quay", "A late bell"),
        change_of(add("Old quay", "A later bell"), unlinked_reason=None),
        add("Old quay", "Of the log", "args_unported", relation=("supports", TIDE)),
        note_of("harbor", "Quays of the harbor", tags=["hub"]),
        add("Quays of the harbor", "One more quay"),
    ],
    # The answer shows eight categories that no registry holds, and counts the others.
    "many_categories": [
        note("Barnacle pier", "Intro.", UNIT + "".join(f"\n- [barnacle {n}] Kind {n}" for n in range(9))),
        add("Barnacle pier", "One more", category=["finding", "barnacle ten"]),
    ],
    # The words of a heading that name a kind and no category file its unit under that kind: in the counts of the answer,
    # and for a collection that claims pages by their category.
    "heading_words": [
        note("Worded pier", "Seen from the pier.", "\n\n## Results\n\nIt stayed lit.\n\n## Todo\n- tags: harbor\n\nTrim it."),
        add("Worded pier", "The lamp is trimmed"),
        declared("Quay results", 2, """claims:
  terms: [sounding]
  match: {category: [result], tags: [sounding]}
"""),
        change_of(note("Sounded pier", "Seen from the pier.", "\n\n## Results\n\nFour fathoms."), tags=["sounding"]),
        add("Sounded pier", "Five fathoms"),
    ],
    # A relation within one note both leaves and enters it. The engine leaves the making of one to Python.
    "own_relation": [
        add(FOG, "Fog again", "args_unported", relation=("depends_on", FOG)),
        add(FOG, "And after", relation=("supports", TIDE)),
    ],
    # A relation to one unit of a page. The unit gets an identity with its first relation and keeps it.
    "to_units": [
        note("Belled pier", "Seen from the pier.",
             UNIT + " ^one\n- [finding] Two bells ^two"),
        add(TIDE, "As the first bell says", relation=("supports", "Belled pier#one")),
        add(FOG, "The first bell again", relation=("refines", "[[belled pier#one|the bell]]")),
        (ADD, {"note": "Dockside memo", "category": "finding", "text": "All of them", "links": [
            {"relation": "supports", "page": "Belled pier"}, {"relation": "supports", "page": "Belled pier#two"},
            {"relation": "refines", "page": FOG}, {"relation": "supports", "page": "Belled pier#one"}]}, None),
        add("Belled pier", "The other end"),
        add("Belled pier", "Of its own page", relation=("supports", "#two")),
        add("Belled pier", "And by its name", relation=("supports", "Belled pier#one")),
        reworded("Belled pier", "Two bells", "No bells"),
        add(TIDE, "No such bell", "name_unresolved", relation=("supports", "Belled pier#three")),
        add(TIDE, "As a block", "args_unported", relation=("supports", "Belled pier#^one")),
        letter("First letter"),
        add(TIDE, "Of a letter", "name_unresolved", relation=("supports", "First letter#one")),
    ],
    # Python stores a link in the new text as the shortest name of its page, and tells the caller of a link that leads
    # nowhere. A link connects the note that had none, as one in its prose does.
    "text_links": [
        add(TIDE, "See [[dockside memo|the memo]], [[Insights/Long fog watch journal.md#Observations]] and `[[low tide]]` #harbor"),
        note("Old tide chart", "Stands where a deleted page stood."),
        add("Old tide chart", "Another [[old tide chart]] is in the trash, and [[No such page]] and [['Else', \"where\"]] are nowhere"),
        add("Old tide chart", "Now it is beside [[dockside memo]]"),
        add("Old tide chart", "Near [[Marlowe Tide Cooperative]] and [[Marlowe Co-op]]"),
        add(TIDE, "Two lines\n\n- [[old tide chart]]\n- [[No such page|a place]]", kind="hypothesis", tags=["harbor"]),
        add(TIDE, "Beside [[old tide chart]]", relation=("supports", "Dockside memo")),
        # A collection's own page is a file beside the store, and connects no note.
        add(TIDE, "Of [[Harbor deliveries]] and [[mooring inspections]]"),
        note("Lone buoy", "Stands alone."),
        add("Lone buoy", "Of [[Harbor deliveries]]"),
        moved("Insights/Dockside memo.md", "Insights/Quayside memo.md"),
        add(TIDE, "By its old name, [[Dockside memo]], and [[insights/dockside memo]]"),
    ],
    # A collection says which pages are its own, and the words that its rows repeat count as its words from then on.
    "routes": [
        declared("Lamp faults", 1, f"""capture: {{method: "[[{TIDE}]]"}}
claims:
  terms: [lamp, beacon]
  match: {{type: [insight], project: [lighthouse]}}
"""),
        note("Lamp and b\u00e9acon notes", "Seen from the pier."),
        add("Lamp and b\u00e9acon notes", "Went out at night", tags=["beacon"]),
        row("Lamp faults", subject="north", state="flickering"),
        add("Lamp and b\u00e9acon notes", "One lamp only", tags=["flickering"]),
        row("Lamp faults", subject="south", state="flickering"),
        add("Lamp and b\u00e9acon notes", "Two lamps now"),
        note_of("lighthouse", "South lamp"),
        add("South lamp", "Nobody wrote it down yet"),
        row("Lamp faults", subject="east", sources=["[[South lamp]]"]),
        add("South lamp", "Written down now"),
        add("Lamp and b\u00e9acon notes", "Three rows"),
    ],
    # A citation connects no note, and the answer says so of each one.
    "cited": [
        letter("First letter"),
        letter("Next letter"),
        (CREATE, {**note("Cited pier", "Seen from the pier.")[1], "sources": ["First letter", "Next letter"]}, None),
        add("Cited pier", "A bell rang"),
        add("Cited pier", "Beside [[dockside memo]]"),
        add("Cited pier", "And after", relation=("supports", TIDE)),
    ],
    # Python writes the sources of a line into the header of its page, where each link of the line names one. It stores
    # the links of another line, of a claim with a kind and of one with a day as relations.
    "lines_from_a_source": [
        letter("Old letter"),
        letter("New letter"),
        note("Lined pier", "Stands alone."),
        add("Lined pier", "The keeper wrote it", relation=("derived_from", FOG)),
        change_of(add("Lined pier", "The log agrees", relation=("supports", TIDE)), links=[
            {"relation": "derived_from", "page": "New letter"}, {"relation": "supports", "page": TIDE}]),
        add("Lined pier", "The lamp stays lit", relation=("derived_from", "New letter"), kind="decision",
            category="requirement"),
        add("Lined pier", "It burned in winter", relation=("derived_from", "New letter"), as_of="2026-02-01"),
        add("Lined pier", "The lamp is lit", "args_unported", relation=("derived_from", "Old letter")),
        add("Lined pier", "And after"),
        change_of(add("Lined pier", "It burned a week", "args_unported", relation=("supports", TIDE)), kind="observation",
                  links=[{"relation": "derived_from", "page": name} for name in ("Old letter", "New letter")]),
    ],
    # A relation that says only where a claim comes from, or that ends at what somebody else wrote, connects a note as a
    # link does, and the answer says why no more. One that comes in connects nothing. The letter has a title of its own:
    # a second save of the same letter answers without a path.
    "loose_relations": [
        letter("Signed letter"),
        note("Quoted pier", "Stands alone."),
        add("Quoted pier", "The lamp is lit", relation=("evidenced_by", "Signed letter")),
        add("Quoted pier", "And after"),
        add("Quoted pier", "The letter bears it out", relation=("supports", "Signed letter")),
        add("Quoted pier", "Seen in the fog", relation=("observed_in", FOG)),
        add(FOG, "The other end"),
        add("Quoted pier", "With a relation of its own", relation=("supports", TIDE)),
        reworded("Quoted pier", "Stands alone.", "Stands beside [[Dockside memo]]."),
        add("Quoted pier", "Both kinds now"),
        looked_at("Signed letter"),
        add("Quoted pier", "The letter by its path", relation=("cites", shown(0, "path"))),
        add("Quoted pier", "The letter by its id", "name_unresolved", relation=("cites", shown(10))),
        change_of(add("Quoted pier", "Both at once", relation=("derived_from", shown(0, "path"))), kind="decision",
                  category="requirement", as_of="2026-02-01"),
        # The last step, because the engine also gives back each later save of a page with such a relation.
        add("Quoted pier", "Instead of the letter", "page_unported", relation=("supersedes", "Signed letter")),
    ],
    # The answer tells sixteen relations of a kind and counts the others.
    "many_loose_relations": [
        letter("First letter"),
        note("Crowded pier", "Stands alone."),
        (ADD, {"note": "Crowded pier", "category": "finding", "text": "In every way", "links": [
            {"relation": label, "page": "First letter"} for label in (
                "answers", "assesses", "blocks", "caused_by", "causes", "cites", "contains", "contradicts", "depends_on",
                "derived_from", "duplicates", "evidenced_by", "extends", "follows", "implements", "mitigates", "observed_in")
        ]}, None),
        add("Crowded pier", "And after"),
    ],
    # A page that is no longer current connects nothing, and it stays at the other end.
    "old_ends": [
        add(TIDE, "As the roster says", relation=("supports", "Lighthouse keeper roster")),
        edit("Lighthouse keeper roster", "set_fields", fields={"status": "archived"}),
        add(TIDE, "The roster is old"),
        add("Dockside memo", "As the watch says", relation=("supports", FOG)),
        edit("Dockside memo", "set_fields", fields={"status": "archived"}),
        add(FOG, "The memo is old"),
        add(TIDE, "As the old memo says", relation=("supports", "Dockside memo")),
    ],
    # What Python saves in other words than the caller's, and a target that is no page of the store.
    "reworded": [
        add(TIDE, "api_key: abcdef0123456789abcdef", "args_unported"),
        add("Dockside memo", "Counted", "name_unresolved", relation=("supports", "Harbor deliveries")),
    ],
    # Python's token binds each relation that the call states, and Python finds no target by its short id.
    "named_ends": [
        looked_at(FOG),
        add(TIDE, "By its id", "name_unresolved", relation=("supports", shown(0))),
        add(TIDE, "Said twice", "args_unported", unlinked_reason=None, links=[{"relation": "supports", "page": FOG}] * 2),
        add(TIDE, "By two names", "args_unported", unlinked_reason=None, links=[
            {"relation": "supports", "page": FOG}, {"relation": "supports", "page": shown(0, "ref")}]),
        add(TIDE, "By its reference", relation=("supports", shown(0, "ref"))),
    ],
    # Python refuses each of these after the first, so a plan for one would save what the vault's rules keep out.
    "refused": [
        add(TIDE, "Named", anchor="one-name"),
        add(TIDE, "Named again", "args_unported", anchor="one-name"),
        add(TIDE, "Two\nlines", "args_unported"),
        add(TIDE, "A tag of two words", "args_unported", tags=["two words"]),
        add(TIDE, "Ends before it starts", "args_unported", kind="hypothesis", as_of="2026-02-01", until="2026-01-01"),
        add(TIDE, "Says nothing", "args_unported", relation=("relates_to", FOG)),
        add(TIDE, "Says the least", "args_unported", relation=("mentions", FOG)),
        add(TIDE, "## A heading inside", "page_unported", kind="hypothesis"),
    ],
    # The owner's rules change only as a preview showed them.
    "reviewed": [
        profile(preview=True), profile(review=shown(0, "review_token")),
        add("Quay rules", "Ring at noon", "page_unported"),
        add("Quay rules", "Ring at noon", "args_unported", preview=True),
        add("Quay rules", "Ring at night", "args_unported", review=shown(3, "review_token")),
        add("Quay rules", "Ring at noon", review=shown(3, "review_token")),
    ],
    # A name is taken by a block, too. Python keeps a NUL that it would refuse in a new note, so that call comes last.
    "taken_by_a_block": [
        note("Crane pier", "Seen from the pier.", "\n\n## Decision\n- id: quay\n\nPaint it red. ^crane"),
        add("Crane pier", "The crane is green", "page_unported", anchor="crane"),
        add("Crane pier", "The crane\0 is green", "args_unported"),
    ],
}
CALLS[CREATE] = {
    # The kinds of page that people write, with the fields that each one takes.
    "types": [
        page("Moored pier", type="insight"),
        page("Untyped pier", tags=["Harbor Watch", "tide_log", "harbor", " ", "harbor"]),
        page("Broken rail", type="failure", project="harbor", tags=["harbor"]),
        page("Tide study", type="research-note", project="harbor"),
        page("Lashing habit", type="pattern", project="harbor"),
        page("Shared rail", type="failure", projects=["harbor", "harbor"]),
        page("Sail trial", type="experiment", back="args_unported"),
        page("Lamp log", type="production-log", back="args_unported"),
        page("No such type", type="barnacle", back="args_unported"),
        # Python may tell the caller of the form that more pages use.
        page("Outer rail", tags=["harbors"], back="args_unported"),
        page("Inner rail", tags=["harbor", "harbor_watch"]),
        # Nobody reviews the links of a broad page. The log takes the brackets from a tag.
        page("Broad pier", tags=["harbor", "Hub"], back="page_unported"),
        page("Pier as it was", tags=["#snapshot"], back="page_unported"),
        page("Bracketed pier", tags=["[[tide]]"], back="args_unported"),
    ],
    # A title is stored as it is given. The file name leaves out what a file or a link cannot hold.
    "titles": [
        page("Keeper's \"log\": part 1/2?"),
        page("  Spaced   title "),
        page("Trailing dots..."),
        page("Tagged #pier & <x> ^y [z]"),
        page(".hidden pier"),
        page("A very long title " * 20),
        page("Ölwechsel im Größenvergleich — naïve ½ ﬁne"),
        page("港口 の 灯台"),
        page("true"),
        page("2026-03-10"),
        page("- a list?"),
        page("CON", back="args_unported"),
        page("???", back="args_unported"),
    ],
    # A name is taken by a file name or a title anywhere in the vault. The next one gets a number.
    "taken": [
        page("Moored pier"),
        page("Moored pier"),
        page("moored PIER", type="pattern"),
        page("Moored pier (2)"),
        page("Moored: pier"),
        moved("Insights/Moored pier.md", "Insights/Quiet quay.md"),
        page("Moored pier"),
        page("Quiet quay"),
        page("Old tide chart"),
        page("Marlowe Tide Cooperative"),
        page("index"),
        page("Hub", back="args_unported"),  # Python keeps no note in a file of this name
        page("Harbor deliveries"),
    ],
    # The page has its title as the one heading of the first level, and the caller's words below it.
    "bodies": [
        page("Headed pier", "# Headed pier\n\nBody."),
        page("Other head", "# Another title\n\nBody."),
        page("Padded pier", "\n\n  Body.  \n\n"),
        page("Deep head", "## Part\n\nBody.\n\n# Late title\n\nMore."),
        page("Rich pier", "Intro.", units="\n\n## Hypothesis\n- category: finding\n- tags: harbor\n\nIt will hold.\n"),
        # The answer counts the units by their kinds, whatever word of a kind the heading has.
        page("Headed pier", "Intro.", units="\n\n## Decisions\n- category: requirement\n\nKeep the quay lit.\n\n"
             "## Finding\n- category: finding\n\nIt is lit.\n\n## DECISION:\n- category: requirement\n\nKeep it so.\n"),
        page("Worded pier", "Intro.", units="\n\n## Claims\n\nThe quay is dry.\n\n## Open threads\n\nWho dried it?\n"),
        page("Barnacle pier", units=UNIT + "".join(f"\n- [barnacle {n}] Kind {n}" for n in range(9))),
        page("Fenced pier", "Intro.\n\n```\n[[No such page]]\n# not a head\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |"),
        page("Carriage pier", "Line one\r\nline two", back="args_unported"),
        page("Unitless pier", units="", back="page_unported"),
        page("Doubled pier", units=UNIT + " ^one\n- [finding] Two bells ^one", back="page_unported"),
        page("Cut pier", "Seen\0 from the pier.", back="args_unported"),
        # A unit may name its block as itself, but not as another unit.
        page("Crane pier", "The crane stands here.", units="\n\n## Decision\n- id: quay\n\nPaint it red. ^quay"),
        page("Green crane", units=UNIT + " ^crane\n\n## Decision\n- id: quay\n\nPaint it red. ^crane", back="page_unported"),
    ],
    # A link to a page connects the note, and one that leads nowhere is told to the caller.
    "links": [
        page("Tide and rota", f"Compares [[{TIDE.lower()}]] with [[{FOG}|the watch]].", why=None),
        page("Has reason and link", f"See [[{TIDE}]]."),
        page("Lost pier", "See [[No such page]] and [[lost bell]]."),
        # Python asks whether the note's own title deserves a page, because none has it before the save.
        page("Found pier", f"See [[{TIDE}]] and [[found pier]].", back="name_unresolved"),
        page("Only itself", "See [[Only itself]].", why=None, back="page_unported"),
        page("No reason", why=None, back="page_unported"),
        page("Names a cooperative", "Of [[Marlowe Co-op]] and [[Marlowe Tide Cooperative]]."),
        page("Names a collection", "Of [[mooring inspections]]."),
        page("Alone with a collection", "Of [[mooring inspections]].", why=None, back="page_unported"),
        # Python judges a new relation to the page of a collection, and every one that says which pages it takes.
        page("Counts moorings", "Body.\n\n## Relations\n- supports [[mooring inspections]]", back="page_unported"),
        add("Counts moorings", "Another mooring"),
        add("Counts moorings", "And of [[Harbor deliveries]]", relation=("supports", TIDE)),
        reworded("Counts moorings", "Body", "Text"),
        page("Lists moorings", "Body.\n\n## Relations\n- recorded_in [[mooring inspections]]", back="page_unported"),
        add("Lists moorings", "Another mooring", "page_unported"),
        page("Relates pier", f"Body.\n\n## Relations\n- supports [[{TIDE}]]", why=None),
    ],
    # A cited source learns which page was written from it. A page without a reason may rest on one.
    "cited": [
        letter("Keeper's letter"),
        letter("Second letter"),
        letter("Third: letter"),
        page("From the letter", sources=["Keeper's letter"]),
        page("Again the letter", sources=["[[Keeper's letter]]", "Keeper's letter", "Second letter"]),
        page("Odd: \"letter\"", sources=["Third: letter"], type="failure", project="harbor"),
        page("From it", sources=["Keeper's letter"], why=None, back="page_unported"),
        page("With a link", f"See [[{TIDE}]].", sources=["Second letter"], why=None),
        ("save_evidence", {"scope": "harbor", "category": "logs", "name": "lamp-hours.txt",
                           "text": "The lamp burned nine hours\n"}, None),
        page("From the log", sources=["lamp-hours.txt"]),
        page("Lost citation", sources=["Nothing there"], back="name_unresolved"),
        page("Cites a note", sources=[TIDE], back="page_unported"),
        page("Links its source", "Drawn from [[Keeper's letter]].", sources=["Keeper's letter"]),
        looked_at("Second letter"),
        page("By its path", sources=[shown(0, "path")]),
        page("By its id", sources=[shown(13), shown(0, "path")], back="name_unresolved"),
        page("By another path", f"Beside [[{FOG}]].", sources=[shown(1, "path")], why=None),
    ],
    # A new page whose text states relations: the record of the save names each one that the vault did not have, and the
    # page needs no reason when one of them connects it. Without one, its links do, or its reason.
    "relates": [
        letter("Second letter"),
        page("Kept pier", units=UNIT + " ^kept"),
        page("Bound pier", f"Seen from the pier.\n\n## Relations\n- supports [[{TIDE}]]\n- supports [[{TIDE}|again]]\n"
             "- refines [[Kept pier#kept]]\n- refines [[Kept pier#lost]]\n- depends_on [[No such page]]", why=None),
        page("Bound twice", f"Beside [[{FOG}]].\n\n## Relations\n- supports [[{TIDE}]]\n- supports [[{TIDE}]]"),
        page("Of the coop", f"Seen from the pier.\n\n## Relations\n- about_entity [[{COOP}]]", why=None),
        page("Of a letter", f"Beside [[{FOG}]].\n\n## Relations\n- derived_from [[Second letter]]\n"
             "- cites [[Second letter]]", why=None),
        page("Of a letter alone", "Seen.\n\n## Relations\n- derived_from [[Second letter]]"),
        page("Of nothing", "Seen.\n\n## Relations\n- supports [[No such page]]"),
        page("Of itself", "Seen.\n\n## Relations\n- contradicts [[Of itself]]"),
        page("In its prose", f"Seen.\n\n- supports: [[{TIDE}]], and [[Kept pier]]\n- see [[Kept pier]]", why=None),
        page("In a unit", "Seen from the pier.", why=None, units="\n\n## Decision\n- category: requirement\n"
             f"- relations: depends_on: [[{TIDE}]], refines: [[Kept pier#kept|the bell]]\n\nKeep the quay lit"),
        page("In a named unit", "Seen from the pier.", why=None, units="\n\n## Decision\n- id: quay\n"
             f"- category: requirement\n- relations: depends_on: [[{TIDE}]], depends_on: [[{TIDE}]]\n\nKeep the quay lit"),
        page("Loosely", f"Seen.\n\n## Relations\n- relates_to [[{TIDE}]]", back="args_unported"),
        page("As a link", f"Seen.\n\n## Relations\n- links_to [[{TIDE}]]", back="args_unported"),
        page("As a mention", f"Seen.\n\n## Relations\n- mentions [[{TIDE}]]", back="args_unported"),
        page("As an answer", f"Seen.\n\n## Relations\n- answers [[{TIDE}]]"),
    ],
    # A row of relations in which one of them lacks its colon or its target says nothing, and Python refuses the page.
    "broken_rows": [
        page(f"Row {number}", back="page_unported", units="\n\n## Decision\n- category: requirement\n"
             f"- relations:{row}\n\nKeep the quay lit")
        for number, row in enumerate((f" supports [[{TIDE}]]", "", f" supports: [[{TIDE}]], refines [[{FOG}]]", " supports:"))
    ],
    # A page that a collection claims as a whole, and one that it claims in part.
    "routes": [
        declared("Lamp faults", 1, """claims:
  terms: [lamp, beacon]
  match: {type: [insight], project: [harbor]}
"""),
        declared("Lens faults", 2, """claims:
  terms: [lens, glass]
  match: {type: [failure], project: [harbor]}
"""),
        page("Lamp and beacon notes", type="insight"),
        page("Lens glass broke", type="failure", project="harbor"),
    ],
    # What Python saves in other words than the caller's, beside the page, or not at all.
    "given_back": [
        page("Secret pier", "api_key: abcdef0123456789abcdef", back="args_unported"),
        page("Fielded pier", fields={"severity": "high"}, type="failure", project="harbor", back="args_unported"),
        page("Topical pier", fields={"topics": ["tides"]}, back="args_unported"),
        page("Private pier", sensitivity=["private"], back="args_unported"),
        page("Suggested pier", suggest_links=True, back="args_unported"),
        page("Unknown project", project="lighthouse", type="failure", back="args_unported"),
        # Python reads a type and a project in another spelling. The engine takes the registry's own spelling only.
        page("Type in capitals", project="harbor", type="Failure", back="args_unported"),
        page("Project in capitals", project="Harbor", type="failure", back="args_unported"),
    ],
    # A title of two lines leaves half a row in the index of recent notes. The next save keeps it, as a line of its owner.
    "half_row": [
        page("Two\nlines", back="args_unported"),
        page("Quiet pier"),
        page("Quieter pier"),
    ],
}
CALLS[EDIT] = {
    # Words of the page, of a unit without a name and of a unit with one. The history names each unit that changed.
    "words": [
        note("Moored pier", "Seen from the pier. A bell, a bell.", UNIT + "\n- [finding] Two bells ^two"),
        reworded("Moored pier", "Seen from the pier.", "Seen from the quay."),
        reworded("Moored pier", "One bell", "No bell"),
        reworded("Moored pier", "Two bells", "Three bells"),
        reworded("Moored pier", "bell", "horn", replace_all=True),
        reworded("Moored pier", "horn", "bell", "args_unported"),
        reworded("Moored pier", "Not there", "bell", "args_unported"),
        reworded("Moored pier", "- [finding] No horn #harbor", "- [finding] No horn #harbor\n- [decision] Keep one"),
        reworded("Moored pier", "\n- [decision] Keep one", ""),
        reworded("Moored pier", " ^two", " ^three"),
        reworded("Moored pier", "\n- [finding] Three horns ^three", ""),
        reworded("Moored pier", "A horn, a horn.", "A horn.\n\n\n"),
        reworded("Moored pier", "- [finding] No horn #harbor", "", "page_unported"),
        # The header still names the page.
        reworded("Moored pier", "# Moored pier", "# Another pier"),
        reworded("Moored pier", "A horn.", "Two horns."),
    ],
    # A unit that no page links to may go. One that a page links to by its name stays.
    "linked_units": [
        note("Cited quay", "Seen from the quay.", "\n\n## Observations\n- [finding] One bell ^one\n- [finding] Two bells ^two\n"
             "- [finding] Three bells ^three\n- [finding] Four bells ^four"),
        note("Citing pier", "As [[Cited quay#^two]] and [[Cited quay#^four|the last]] say."),
        reworded("Cited quay", "\n- [finding] One bell ^one", ""),
        reworded("Cited quay", " ^three", " ^third"),
        reworded("Cited quay", "Two bells", "No bells"),
        reworded("Cited quay", "\n- [finding] No bells ^two", "", "page_unported"),
        reworded("Cited quay", " ^four", "", "page_unported"),
        reworded("Citing pier", "[[Cited quay#^two]] and ", ""),
        reworded("Cited quay", "\n- [finding] No bells ^two", ""),
    ],
    # A caller reads a link by its page's title and may write the title back.
    "links": [
        note("Linked pier", f"See [[{TIDE}]] and [[{FOG}|the watch]].\n\nStands beside `[[{TIDE}]]`."),
        reworded("Linked pier", f"See [[{TIDE}]] and", f"Look at [[{TIDE}]], [[dockside memo]] and"),
        reworded("Linked pier", "Look at", "See"),
        reworded("Linked pier", f"[[{FOG}|the watch]]", "[[No such page]] and [[Lost bell]]"),
        reworded("Linked pier", "tide log", "log", "args_unported"),
        reworded("Linked pier", f"Stands beside `[[{TIDE}]]`", f"Stands beside [[{TIDE}]]"),
        reworded("Linked pier", f"See [[{TIDE}]], [[Dockside memo]] and [[No such page]] and [[Lost bell]].", "See nothing."),
        # Python saves it and says that the page links to nothing now.
        reworded("Linked pier", f"Stands beside [[{TIDE}]].", "Stands alone.", "page_unported", unlinked_reason=None),
        reworded("Linked pier", "Stands alone.", f"Stands beside [[{TIDE}]]."),
        reworded("Linked pier", "Stands beside", "Stood beside", unlinked_reason=None),
    ],
    # No caller reads the title of a source that a correction replaced, so a link to it reads as it is stored.
    "replaced_source": [
        letter("Stormy letter"),
        note("Informed pier", "Seen from the pier, says [[Stormy letter]]."),
        reworded("Informed pier", "says [[Stormy letter]]", "writes [[Stormy letter]]"),
        looked_at("Stormy letter"),
        ("save_source", {"title": "Better letter", "source_kind": "letter", "content": "The lamp is out.\n", "options": {
            "correction": {"supersedes": shown(3, "ref"), "expected_hash": shown(3, "content_hash"), "reason": "It is out."},
        }}, None),
        reworded("Informed pier", "writes [[Stormy letter]]", "writes nobody", "args_unported"),
        reworded("Informed pier", "Seen from the pier, writes", "Heard on the pier, writes"),
        # Python takes the letter again, because the replaced one is no copy of it. Two pages then have the title, and it
        # refuses a claim that cites the title, as the core does. The path still names one of them.
        letter("Stormy letter"),
        note("Twice told pier", "Seen from the pier.", UNIT + " ^one\n- [finding] Two bells"),
        claimed("Twice told pier", "one", "No bell rings", "name_unresolved", unlinked_reason=None, as_of="2026-02-01",
                links=[{"relation": "cites", "page": "Stormy letter"}]),
        claimed("Twice told pier", "one", "No bell rings", unlinked_reason=None, as_of="2026-02-01",
                links=[{"relation": "cites", "page": shown(7, "path")}]),
    ],
    # The reason of a note that stood alone lapses once a connection comes and goes, and holds as long as none comes.
    "lapsed": [
        note("Left pier", "Seen from the pier."),
        reworded("Left pier", "Seen", "Heard", unlinked_reason=None),
        reworded("Left pier", "the pier", f"the pier near [[{TIDE}]]"),
        reworded("Left pier", f" near [[{TIDE}]]", "", "page_unported", unlinked_reason=None),
        reworded("Left pier", "the pier", f"the pier near [[{TIDE}]]"),
        reworded("Left pier", f" near [[{TIDE}]]", ""),
        reworded("Left pier", "Heard", "Seen", unlinked_reason=None),
        reworded("Left pier", "the pier", f"the pier near [[{TIDE}]]"),
        reworded("Left pier", f" near [[{TIDE}]]", " at dusk"),
        reworded("Left pier", "at dusk", "at dawn", unlinked_reason=None),
    ],
    "sections": [
        note("Parted pier", "Intro.\n\n## Part one\nFirst.\n\n### Deeper\nDeep.\n\n## Part two\n\nSecond."),
        change("Parted pier", "replace_section", heading="Part one", new_text="More."),
        change("Parted pier", "replace_section", heading="## part TWO", new_text="Before.\n", position="prepend"),
        change("Parted pier", "replace_section", heading="Deeper", new_text="Only this.\n", position="replace"),
        change("Parted pier", "replace_section", heading="Observations", new_text="- [finding] Another bell"),
        change("Parted pier", "replace_section", "args_unported", heading="No such part", new_text="Lost."),
        change("Parted pier", "replace_section", heading="A new part", new_text="Of [[dockside memo]].",
               create_missing=True),
        change("Parted pier", "replace_section", heading="Relations",
               new_text=f"- supports [[{TIDE}]]", create_missing=True),
    ],
    # Empty lines stay where a person left them. Of two headings that a reader takes for one, the exact one is meant.
    "parted_by_hand": [
        note("Hand parted pier", "Intro.\n\n## Open items\nFirst.\n\n\n## open_items\nSecond.\n\nUnderlined\n----------\nThird.\n\n\n\n"
             "## Twice\nOne.\n\n## Twice\nTwo."),
        change("Hand parted pier", "replace_section", heading="Open items", new_text="More."),
        change("Hand parted pier", "replace_section", heading="open_items", new_text="Before.", position="prepend"),
        change("Hand parted pier", "replace_section", heading="underlined", new_text="Only this.", position="replace"),
        change("Hand parted pier", "replace_section", "args_unported", heading="Twice", new_text="Lost."),
        change("Hand parted pier", "replace_section", "args_unported", heading="OPEN ITEMS", new_text="Lost."),
        change("Hand parted pier", "replace_section", "args_unported", heading="open_items", new_text="```\nLeft open"),
    ],
    # Several changes in one save, each on the text that the one before it left.
    "batch": [
        note("Batched pier", f"One, two, two. See [[{TIDE}]]."),
        change("Batched pier", "replace_text", edits=[
            {"old_text": "One,", "new_text": "Two,"}, {"old_text": "two", "new_text": "three", "replace_all": True},
            {"old_text": f"[[{TIDE}]]", "new_text": f"[[{TIDE}]] and [[No such page]]"},
        ]),
        change("Batched pier", "replace_text", "args_unported", edits=[
            {"old_text": "Two,", "new_text": "One,"}, {"old_text": "Not there", "new_text": "Lost"},
        ]),
    ],
    # The whole text, for a caller that has read the one that stands.
    "whole": [
        note("Whole pier", "Seen from the pier.", UNIT + "\n- [finding] Two bells ^two"),
        looked_at("Whole pier"),
        change(shown(1), "replace_body", body="# Whole pier\n\nWritten again beside [[dockside memo]].\n\n"
               "## Observations\n- [finding] One bell #harbor\n- [decision] Keep one\n\n\n"),
        change(shown(1), "replace_body", "name_unresolved", body="# Whole pier\n\nToo late."),
        looked_at("Whole pier"),
        change(shown(4), "replace_body", "page_unported", body="# Another pier\n\nSeen from there."),
    ],
    "tags": [
        note("Tagged pier", "Seen from the pier."),
        change("Tagged pier", "set_tags", "page_unported", tags=[]),
        change("Tagged pier", "set_tags", tags=["Quay", "old_bell", " quay ", "2026-10-24"]),
        change("Tagged pier", "set_tags", "page_unported", tags=["quay", "old-bell", "2026-10-24"]),
        change("Tagged pier", "set_tags", tags=[]),
    ],
    # A new claim beside the one that it replaces: from a line and from a unit with a heading, with what the old one says
    # of itself and with words of its own, and once more from the new one. One claim has one successor.
    # A claim without a name of its own gets one, and what led to it before still does.
    "claims": [
        note("Belled pier", "Seen from the pier.",
             UNIT + " ^one\n- [finding, open] Two bells #quay (at dusk) ^two\n- [finding] A bell without a name"
             "\n- [finding] Another one\n- [question, open] The last one #quay (at noon)"),
        add("Belled pier", "Keep one bell", kind="decision", anchor="kept", category="requirement"),
        claimed("Belled pier", "one", "No bell rings"),
        claimed("Belled pier", "one", "One bell again", "args_unported"),
        claimed("Belled pier", "two", f"Three bells, as the [[{TIDE}]] says", category="decision", tags=["quay"],
                context="at dawn", as_of="2026-01-02", links=[{"relation": "supports", "page": FOG}], unlinked_reason=None),
        claimed("Belled pier", "kept", "Keep no bell\n\nThe quay is quiet."),
        claimed("Belled pier", shown(2, "unit_id"), "The bell rings twice"),
        claimed("Belled pier", "nowhere", "A bell", "name_unresolved"),
        claimed("Belled pier", None, "A named bell", span="A bell without"),
        ("read_page", {"page": "Belled pier", "part": "units"}, None),
        claimed("Belled pier", shown(9, "unnamed_id"), "Another named bell"),
        claimed("Belled pier", shown(9, "unnamed_id"), "A stale bell", "name_unresolved"),
        ("read_page", {"page": "Belled pier", "part": "units"}, None),
        claimed("Belled pier", shown(12, "unnamed_unit_ref"), "The last named bell"),
        claimed("Belled pier", None, "A bell", "name_unresolved", span="bell"),
        claimed("Belled pier", None, "A bell", "name_unresolved", span="Seen from the pier"),
        claimed("Belled pier", "kept", "A bell", "args_unported", preview=True),
        reworded("Belled pier", "Seen from", "Heard from"),
    ],
    "broken_rows": [
        note("Racked pier", "Seen from the pier.", "\n\n## Decision\n- category: requirement\n"
             f"- relations: supports: [[{TIDE}]]\n\nKeep the quay lit"),
        reworded("Racked pier", "supports:", "supports", "page_unported"),
        reworded("Racked pier", f" supports: [[{TIDE}]]", "", "page_unported"),
        reworded("Racked pier", "Seen", "Heard"),
    ],
    # Of equal lines only those without a name are counted, to tell one from another. The place of the last one changes
    # when the one before it gets a name.
    "equal_claims": [
        note("Twin pier", "Seen from the pier.", f"{UNIT} ^one\n- [finding] One bell #harbor"),
        ("read_page", {"page": "Twin pier", "part": "units"}, None),
        claimed("Twin pier", shown(1, "unnamed_id"), "Two bells"),
        reworded("Twin pier", "the pier.", "the pier.\n\n- [finding] One bell #harbor\n- [finding] One bell #harbor"),
        ("read_page", {"page": "Twin pier", "part": "units"}, None),
        claimed("Twin pier", shown(4, "unnamed_id"), "Three bells", "page_unported"),
    ],
    # A claim that takes another one's place names the source that it rests on, by any of its names.
    "sourced_claims": [
        letter("First letter"),
        looked_at("First letter"),
        note("Told pier", "Seen from the pier.", UNIT + " ^one\n- [finding] Two bells"),
        claimed("Told pier", "one", "No bell rings", unlinked_reason=None, as_of="2026-02-01",
                links=[{"relation": "cites", "page": shown(0, "path")}]),
        # Python finds no source by its short id.
        claimed("Told pier", None, "Three bells ring", "name_unresolved", span="Two bells", unlinked_reason=None,
                links=[{"relation": "cites", "page": shown(1)}]),
        claimed("Told pier", None, "Three bells ring", span="Two bells", unlinked_reason=None,
                links=[{"relation": "cites", "page": shown(0, "path")},
                       {"relation": "derived_from", "page": "First letter"}]),
        looked_at("Told pier"),
        # Words do not name a claim with relations: the lines of its list are its fields.
        claimed(shown(6), None, "Four bells ring", "name_unresolved", span="Three bells", unlinked_reason=None,
                links=[{"relation": "cites", "page": shown(0, "path")}]),
        add("Told pier", "Four bells ring"),
        looked_at("Told pier"),
        claimed(shown(9), None, "Five bells ring", span="Four bells", unlinked_reason=None, kind="decision",
                category="requirement", links=[{"relation": "cites", "page": shown(0, "path")}]),
    ],
    # A line keeps its tags and its context only where nothing but the category changes.
    "corrected": [
        note("Gated pier", "Seen from the pier.",
             UNIT + " ^one\n- [finding, open] Two bells #quay (at dusk) ^two\n- [finding] A bell without a name"
             "\n\n## Decision\n- category: requirement\n\nKeep the quay lit"),
        add("Gated pier", "Keep one bell", kind="decision", anchor="kept", category="requirement", tags=["quay"],
            check_by="2026-02-03"),
        ("read_page", {"page": "Gated pier", "part": "units"}, None),
        corrected("Gated pier", shown(2, "unnamed_id"), f"A bell with a name, as the [[{TIDE}]] says", tags=["quay"]),
        corrected("Gated pier", shown(2, "unnamed_unit_ref"), "Another bell", "name_unresolved"),
        ("read_page", {"page": "Gated pier", "part": "units"}, None),
        corrected("Gated pier", shown(5, "unnamed_id"), "Keep the quay dark"),
        corrected("Gated pier", shown(5, "named_id_0"), "One bell rings"),
        corrected("Gated pier", shown(5, "named_id_0"), "One bell rings again", "name_unresolved"),
        corrected("Gated pier", shown(5, "named_unit_ref_1"), "Two bells", category="question"),
        corrected("Gated pier", shown(5, "named_unit_ref_1"), "Two bells", "args_unported", tags=["quay"], context="at dusk"),
        corrected("Gated pier", shown(5, "named_unit_ref_1"), "Three bells", category="finding", context="at dawn"),
        corrected("Gated pier", "two", "Four bells", "name_unresolved"),
        corrected("Gated pier", shown(5, "named_unit_ref_1"), "Four bells", "args_unported", verdict="confirmed"),
        # A claim under a heading keeps its kind and its rows, and may take several lines.
        corrected("Gated pier", shown(1, "unit_ref"), f"Keep two bells.\n\nThe [[{TIDE}]] says why.", tags=["pier"]),
        corrected("Gated pier", shown(1, "unit_ref"), "One bell.\n\n## Finding\n\nIt rang", "page_unported"),
        corrected("Gated pier", shown(1, "unit_ref"), "Keep one bell", "args_unported", links=[]),
        add("Gated pier", "A bell with a day", as_of="2026-01-02"),
        corrected("Gated pier", shown(17, "unit_ref"), "Another day"),
    ],
    # A claim with another kind, day or verdict. A line that becomes a unit with a heading leaves its place, and only a
    # day puts it into its section. A unit below that section's heading stays there while its words stay below its own.
    "another_kind": [
        note("Turned pier", "Seen from the pier.", UNIT + " ^one\n- [finding] Two bells #quay (at dusk) ^two"
             "\n- [finding] Three bells ^three\n- [finding] A bell without a name\n- [finding] Another one\n\n## Later\n\nThe end."),
        ("read_page", {"page": "Turned pier", "part": "units"}, None),
        corrected("Turned pier", shown(1, "named_unit_ref_0"), "One bell", kind="hypothesis", verdict="confirmed",
                  as_of="2026-01-02"),
        corrected("Turned pier", shown(1, "named_unit_ref_1"), "Two bells", as_of="2026-01-02"),
        corrected("Turned pier", shown(1, "named_unit_ref_2"), "Three bells", "args_unported", as_of="2026-01-02",
                  verdict="confirmed"),
        corrected("Turned pier", shown(1, "named_unit_ref_2"), "Three bells", "args_unported", kind="observation",
                  as_of="2026-01-02"),
        corrected("Turned pier", shown(1, "named_unit_ref_2"), "Three bells", "args_unported", kind="observation", as_of=""),
        ("read_page", {"page": "Turned pier", "part": "units"}, None),
        corrected("Turned pier", shown(7, "unnamed_id"), "A dated bell", category="question", as_of="2026-01-03"),
        # The unit that a day made: other words, another day, a verdict, another kind, and a line again.
        corrected("Turned pier", shown(1, "named_unit_ref_1"), "Two bells ring\n\nAt dusk.", tags=["quay"]),
        corrected("Turned pier", shown(1, "named_unit_ref_1"), "Two bells ring", as_of="2026-01-04", verdict="qualified"),
        corrected("Turned pier", shown(1, "named_unit_ref_1"), "Two bells ring", "args_unported"),
        corrected("Turned pier", shown(1, "named_unit_ref_1"), "Two bells\n\n#### Ring", "page_unported"),
        corrected("Turned pier", shown(1, "named_unit_ref_1"), "Two bells ring", kind="decision"),
        corrected("Turned pier", shown(1, "named_unit_ref_1"), "Two bells", "args_unported", kind="observation"),
        assessed("Turned pier", unit="two", verdict=""),
        corrected("Turned pier", shown(1, "named_unit_ref_1"), "Two bells", kind="observation", as_of=""),
        corrected("Turned pier", shown(1, "named_unit_ref_0"), "One bell", verdict="", as_of=""),
        corrected("Turned pier", shown(1, "named_unit_ref_0"), "One bell", kind="observation"),
        corrected("Turned pier", shown(1, "named_unit_ref_2"), "Three bells", kind="no such kind", back="args_unported"),
    ],
    # A claim with a name is no twin of the claims without one: Python counts those among themselves.
    "twins": [
        note("Twinned pier", "Seen from the pier.", "\n\n## Observations\n- [finding] The rope holds ^bell-rope\n- [finding] The rope holds"),
        ("read_page", {"page": "Twinned pier", "part": "units"}, None),
        reworded("Twinned pier", "holds ^bell-rope", "frays ^bell-rope"),
        reworded("Twinned pier", "frays", "chafes"),
        reworded("Twinned pier", "chafes", "holds"),
        corrected("Twinned pier", shown(1, "unnamed_id"), "The second rope frays", "name_unresolved"),  # the page moved on
        ("read_page", {"page": "Twinned pier", "part": "units"}, None),
        corrected("Twinned pier", shown(6, "unnamed_id"), "The second rope frays"),
        note("Paired pier", "Seen from the pier.", "\n\n## Observations\n- [finding] The rope holds\n- [finding] The rope holds ^bell-rope"),
        reworded("Paired pier", "Seen from", "Heard from"),
        reworded("Paired pier", "holds ^bell-rope", "frays ^bell-rope"),
    ],
    # A verdict and a day to check a claim by change without its words.
    "assessed": [
        note("Weighed pier", "Seen from the pier.", UNIT + " ^one"),
        add("Weighed pier", f"The [[{TIDE}]] lifts the pier", kind="decision", anchor="kept", category="requirement",
            tags=["quay"], context="at dusk", as_of="2026-01-02"),
        assessed("Weighed pier", unit="kept", verdict="confirmed"),
        assessed("Weighed pier", "args_unported", unit="kept", verdict="confirmed"),
        assessed("Weighed pier", unit=shown(1, "unit_ref"), verdict="qualified", check_by="2026-02-03"),
        assessed("Weighed pier", unit="kept", check_by=""),
        assessed("Weighed pier", unit="kept", verdict="", check_by="2026-03-04"),
        assessed("Weighed pier", "args_unported", unit="kept", verdict="confirmed", links=[]),
        assessed("Weighed pier", "name_unresolved", unit="none", verdict="confirmed"),
        assessed("Weighed pier", "args_unported", unit="kept", verdict="confirmed", kind="hypothesis"),
        assessed("Weighed pier", unit="kept", verdict="qualified", kind="Decision"),
        # A line has no verdict. It takes one with the kind that the caller names, and goes to the end of the page.
        reworded("Weighed pier", "One bell #harbor ^one", "One bell #harbor (at dusk) ^one\n- [finding, open] Two bells"),
        assessed("Weighed pier", "args_unported", unit="one", verdict="confirmed"),
        assessed("Weighed pier", "args_unported", unit="one", verdict="confirmed", kind="observation"),
        assessed("Weighed pier", unit="one", verdict="confirmed", kind="hypothesis"),
        assessed("Weighed pier", span="Two bells", check_by="2026-02-03", kind="hypothesis"),
        add("Weighed pier", "A bell with a day", as_of="2026-01-02", anchor="dated"),
        assessed("Weighed pier", unit="dated", verdict="confirmed"),
    ],
    # A line's name stays on its first paragraph when it gets a heading, and on the same block after that.
    "block_names": [
        note("Named pier", "Seen from the pier.", UNIT + " ^one\n- [finding] Two bells ^two\n- [finding] Three bells"),
        ("read_page", {"page": "Named pier", "part": "units"}, None),
        corrected("Named pier", shown(1, "named_unit_ref_0"), "One bell\n\n- By day\n- By night\n\nAt dusk.",
                  kind="hypothesis"),
        corrected("Named pier", shown(1, "named_unit_ref_0"), "At dawn.\n\nOne bell", kind="hypothesis"),
        corrected("Named pier", shown(1, "named_unit_ref_0"), "At dawn.\n\nOne bell rings", tags=["quay"]),
        corrected("Named pier", shown(1, "named_unit_ref_0"), "At dawn.\n\nAt noon.\n\nOne bell rings"),
        assessed("Named pier", unit="one", verdict="confirmed"),
        corrected("Named pier", shown(1, "named_unit_ref_0"), "At noon rings one bell."),
        corrected("Named pier", shown(1, "named_unit_ref_1"), "```\nTwo bells\n```\n\nIn code.", kind="hypothesis"),
        corrected("Named pier", shown(1, "named_unit_ref_1"), "- Two bells", kind="hypothesis"),
        ("read_page", {"page": "Named pier", "part": "units"}, None),
        corrected("Named pier", shown(10, "unnamed_id"), "```\nThree bells\n```", kind="hypothesis"),
        corrected("Named pier", shown(1, "named_unit_ref_1"), "```\nTwo bells\n```", kind="hypothesis"),
    ],
    # A page that another one replaced is history.
    "superseded": [
        note("Early pier", "Seen from the pier."),
        ("supersede_note", {"note": "Early pier", "title": "Later pier", "why": "An invented change.",
                            "content": "Seen from the quay." + UNIT, "unlinked_reason": WHY}, None),
        # Python changes no page that another one replaced, and so words these refusals itself.
        reworded("Early pier", "Seen", "Not seen", "page_unported"),
        change("Early pier", "set_tags", "page_unported", tags=["quay"]),
        # The header of each of the two names the other one, and so connects the page that is current.
        reworded("Later pier", "Seen", "Heard"),
        note("Naming pier", "Seen from the pier.\n\n- supports: [[Early pier]]"),
        reworded("Naming pier", "Seen", "Heard"),
    ],
    # What the text of a page relates it to, by a line of its prose, a row of a unit or a field of its header: a page, a
    # unit, nothing or itself. The page at the other end says it too, and such a line is no plain link beside that.
    "stated": [
        note("Kept pier", "Seen from the pier.", UNIT + " ^kept\n- [finding] Two bells"),
        note("Related pier", f"Seen from the pier.\n\n## Relations\n- supports [[{TIDE}]]\n"
             f"- cites [[{FOG}|the log]]\n- depends_on [[No such page]]\n- refines [[Kept pier#kept]]\n"
             "- refines [[Kept pier#lost]]\n- contradicts [[Related pier]]\n- answers [[Dockside memo]]"),
        reworded("Related pier", "Seen", "Heard"),
        reworded("Related pier", "- supports", "- refines"),
        reworded("Kept pier", "Seen", "Heard"),
        change("Kept pier", "set_tags", tags=["quay"]),
        note("Loose pier", f"Seen from the pier.\n\n- cites: [[{FOG}]]\n- cites: [[{TIDE}]]\n"
             "- see [[Kept pier]]"),
        reworded("Loose pier", "Seen", "Heard"),
        note("Beside pier", f"Beside [[{FOG}]].\n\n- supports: [[No such page]], and [[{TIDE}]]"),
        reworded("Beside pier", f"Beside [[{FOG}]]", f"Near [[{FOG}]]"),
        note("Rowed pier", "Seen from the pier.", "\n\n## Decision\n- category: requirement\n"
             f"- relations: depends_on: [[{TIDE}]], refines: [[Kept pier#kept|the bell]]\n\nKeep the quay lit"),
        reworded("Rowed pier", "Seen", "Heard"),
        change("Rowed pier", "set_fields", "args_unported",
               fields={"related": [f"[[{FOG}]]", "Kept pier", "Nowhere"]}),
        change("Rowed pier", "set_fields", "args_unported", fields={"evidence": f"[[{TIDE}]]"}),
        reworded("Rowed pier", "Heard", "Seen"),
        reworded("Rowed pier", "refines: [[Kept pier#kept|the bell]]", "supports: [[Kept pier#kept|the bell]]"),
        reworded("Rowed pier", "- category: requirement", "- id: quay\n- category: requirement"),
        reworded("Rowed pier", f"depends_on: [[{TIDE}]]", f"depends_on: [[{FOG}]]"),
        reworded("Kept pier", "Heard", "Seen"),
    ],
    # The owner's rules change only as a preview showed them.
    "reviewed": [
        profile(preview=True), profile(review=shown(0, "review_token")),
        reworded("Quay rules", "one bell", "two bells", "page_unported"),
        reworded("Quay rules", "one bell", "two bells", "args_unported", preview=True),
        reworded("Quay rules", "one bell", "no bell", "args_unported", review=shown(3, "review_token")),
        reworded("Quay rules", "one bell", "two bells", review=shown(3, "review_token")),
        reworded("Quay rules", "two bells", "one bell", "args_unported", review=shown(3, "review_token")),
    ],
    # A collection says which pages are its own, by the words that the page has after the edit.
    "routes": [
        declared("Lamp faults", 1, f"""capture: {{method: "[[{TIDE}]]"}}
claims:
  terms: [lamp, beacon]
  match: {{type: [insight], project: [lighthouse]}}
"""),
        note("Quiet notes", "Seen from the pier."),
        reworded("Quiet notes", "Seen", "The lamp and the beacon, seen"),
        reworded("Quiet notes", "The lamp and the beacon, seen", "Seen"),
        note_of("lighthouse", "South lamp"),
        reworded("South lamp", "Seen", "Nobody wrote it down, seen"),
    ],
    # What Python saves in other words than the caller's, refuses, or keeps beside the page.
    "given_back": [
        reworded(TIDE, "invented harbor", "api_key: abcdef0123456789abcdef", "args_unported"),
        reworded(TIDE, "invented harbor", "old harbor", "args_unported", preview=True),
        reworded(TIDE, "invented harbor", "invented harbor", "args_unported"),
        reworded("No such page", "invented harbor", "old harbor", "name_unresolved"),
    ],
    # A page that Python asks for no relation: no review is kept, and the page of an Entity may have no unit.
    "unreviewed_pages": [
        reworded(COOP, "fishes", "dredges", replace_all=True),
        reworded(COOP, "dredges", "fishes", replace_all=True, unlinked_reason=None),
        change(COOP, "set_tags", tags=["harbor"]),
        add(COOP, "It owns six boats", anchor="boats"),
        ("read_page", {"page": COOP, "part": "units"}, None),
        corrected(COOP, shown(4, "named_id_0"), "It owns seven boats"),
        claimed(COOP, "boats", "It owns eight boats", unlinked_reason=None),
        note("Old quay", f"Seen from the quay by [[{TIDE}]].", UNIT + "\n- [decision] Two bells ^two"),
        claimed("Old quay", "two", "Three bells", unlinked_reason=None),
        note("New quay", "As the [[Old quay]] says."),
        # Python drops the reason of a page that it no longer reviews, and says so.
        change("Old quay", "set_fields", "args_unported", fields={"status": "archived"}),
        change("Old quay", "set_fields", "page_unported", fields={"status": "active"}, unlinked_reason=None),
        change("Old quay", "set_fields", fields={"status": "archived"}, unlinked_reason=None),
        reworded("New quay", "says", "said"),
        reworded("Old quay", "Seen", "Looked at"),
        reworded("Old quay", "Looked at", "Seen", unlinked_reason=None),
        reworded("Old quay", "One bell", "Two bells"),
        note_of("harbor", "Quays of the harbor", tags=["hub"]),
        reworded("Quays of the harbor", "Seen", "Looked at"),
        # The page is reviewed from this save on.
        change("Quays of the harbor", "set_tags", "page_unported", tags=["harbor"]),
    ],
    # As in a new note. Python keeps a NUL that it would refuse there, so that call comes last.
    "names_and_marks": [
        note("Crane pier", "Seen from the pier.", UNIT + " ^crane\n\n## Decision\n- id: quay\n\nPaint it red."),
        reworded("Crane pier", "Paint it red.", "Paint it red. ^crane", "page_unported"),
        change("Crane pier", "set_tags", "args_unported", tags=["[[tide]]"]),
        reworded("Crane pier", "Paint it red.", "Paint\0 it red.", "args_unported"),
    ],
}
for tool, calls in CALLS.items():
    STEPS[tool] |= {case: {at: back for at, (used, _, back) in enumerate(steps) if used == tool}
                    for case, steps in calls.items()}


@pytest.fixture(scope="module")
def binary(tmp_path_factory) -> str:
    if named := os.environ.get(planned.BINARY):
        return named
    target = os.environ.get("CARGO_TARGET_DIR") or str(tmp_path_factory.mktemp("cargo-target"))
    built = subprocess.run(  # noqa: S603
        ["cargo", "test", "--no-run", "--locked", "--message-format=json", "--manifest-path",
         str(HERE / "read-engine/Cargo.toml")],
        check=True, stdout=subprocess.PIPE, text=True, env={**os.environ, "CARGO_TARGET_DIR": target},
    )
    made = [json.loads(line) for line in built.stdout.splitlines()]
    return next(each["executable"] for each in made if each.get("executable") and each["profile"]["test"])


@pytest.fixture(scope="module")
def captures(binary, tmp_path_factory) -> Callable[[str, str], dict[tuple[str, int], dict[str, Any]]]:
    """Each call of a tool with what Python made of it, and under ``made`` what the engine did."""
    @functools.cache
    def held(layout: str, tool: str) -> dict[tuple[str, int], dict[str, Any]] | ChildProcessError:
        try:
            return recorded(binary, tmp_path_factory, layout, tool)
        except ChildProcessError as error:
            return error  # a recording takes minutes, and another one for the next test would end the same way

    def asked(layout: str, tool: str) -> dict[tuple[str, int], dict[str, Any]]:
        calls = held(layout, tool)
        if isinstance(calls, ChildProcessError):
            raise calls
        return calls

    return asked


def placed(layout: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The arguments of a call on files, whose paths the cases give as a vault with its folders at the root has them."""
    named = arguments.get("arguments") or {}
    paths = {key: NESTED[path.partition("/")[0]] + path
             for key, path in named.items() if layout == "nested" and key.endswith("path")}
    return {**arguments, "arguments": {**named, **paths}} if paths else arguments


def ran(command: list[str], environment: dict[str, str]) -> None:
    """A step of the recording. What it printed stands in its failure, which every test of the calls then shows."""
    step = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=environment)  # noqa: S603
    if step.returncode:
        raise ChildProcessError(f"the calls could not be recorded: {step.stdout[-1500:]}")


def recorded(binary: str, tmp_path_factory, layout: str, tool: str) -> dict[tuple[str, int], dict[str, Any]]:
    held, given = tmp_path_factory.mktemp("captures"), tmp_path_factory.mktemp("given") / "calls.jsonl"
    environment = {**os.environ, "PYTHONHASHSEED": "0", "NOTE_CAPTURED_TOOL": tool}
    rows = [{"id": f"{tool}/{case}", "steps": [
        {"tool": used, "arguments": placed(layout, arguments)} for used, arguments, _ in steps
    ]} for case, steps in CALLS[tool].items()]
    given.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    cases = [part for case in STEPS[tool] if case not in CALLS[tool] for part in ("--case", f"{tool}/{case}")]
    for served in (cases, ["--saves", str(given)]):
        work = tmp_path_factory.mktemp("twin")
        child = [sys.executable, "-m", "write_conformance", "child", "--work", str(work), "--build", "open"]
        ran([*child, "--layout", layout], environment)
        record = [sys.executable, str(HERE / "note_captures.py"), "--work", str(work), "--out", str(work / "twin.pickle")]
        ran([*record, *served], {**environment, "NOTE_CAPTURES": str(held)})
    for path in held.glob("*.sqlite"):  # a row of Records whose class cannot be read is no page and keeps no note back
        with closing(sqlite3.connect(path)) as store, store:
            store.execute("INSERT INTO sensitivity_items(item_id, key) VALUES (0, '/row/0')")
            store.execute("INSERT INTO sensitivity_support(item_id, class, basis) VALUES (0, ?, 'own')", (UNKNOWN,))
    asked = [binary, "--exact", DRIVER, "--ignored", "--nocapture"]
    ran(asked, {**environment, "EVERMATTER_NOTE_CAPTURES": str(held)})
    calls = {}
    for path in sorted(held.glob("*.json")):
        call = json.loads(path.read_text(encoding="utf-8"))
        call["made"] = json.loads(path.with_suffix(".made").read_text(encoding="utf-8"))
        case, step = call["at"]
        calls[case.removeprefix(f"{tool}/"), step] = call
    for path in held.glob("*.unprepared"):
        case, step, says = json.loads(path.read_text(encoding="utf-8"))
        calls[case.removeprefix(f"{tool}/"), step] = {"unprepared": says}
    return calls


def same(theirs: Any, ours: Any, *, sort_keys: bool = False) -> None:
    """Equal with the order of every key, as the bytes that are stored."""
    texts = (json.dumps(each, ensure_ascii=False, indent=1, sort_keys=sort_keys) for each in (theirs, ours))
    difference = list(difflib.unified_diff(*(text.splitlines() for text in texts), "python", "engine", n=2, lineterm=""))
    assert not difference, "\n".join(difference)


EVERY = [(layout, tool, case, step) for layout in LAYOUTS for tool, cases in STEPS.items()
         for case, steps in cases.items() for step in steps]
PLANNED = [(layout, tool, case, step) for layout, tool, case, step in EVERY if STEPS[tool][case][step] is None]


@pytest.mark.parametrize("tool", STEPS)
@pytest.mark.parametrize("layout", LAYOUTS)
def test_every_call_of_the_cases_is_compared(captures, layout, tool):
    """Catches a case that the recording no longer serves, a step before a call that Python refused, or a call that
    nobody looked at."""
    calls = captures(layout, tool)
    assert not [(*at, call["unprepared"]) for at, call in calls.items() if "unprepared" in call]
    assert set(calls) == {(case, step) for case, steps in STEPS[tool].items() for step in steps}


@pytest.mark.parametrize(("layout", "tool", "case", "step"), EVERY)
def test_a_call_is_planned_as_python_plans_it_or_given_back(captures, layout, tool, case, step):
    """Catches a wrong byte, row or order in anything that the save stores, and a call that the engine would commit
    although Python refuses it."""
    call, reason = captures(layout, tool)[case, step], STEPS[tool][case][step]
    made = call["made"]
    if reason is not None:
        assert made == {"refused": reason}
        return
    assert "refused" not in made, made
    assert not call["options"], "the commit has an option that a plan does not carry"
    kept = [write for write in made["plan"]["writes"] if write["kind"] == "kept"]
    made["plan"]["reads"] += [[write["page"], *write["base"]] for write in kept]  # Python only reads such a page
    made["plan"]["reads"].sort()  # as `planned.plan` gives them
    writes = made["plan"]["writes"] = [write for write in made["plan"]["writes"] if write not in kept]
    for write in writes:
        if write["base"] is None and write["kind"] in ("create", "shared", "history"):
            del write["base"]  # such a write has none in any plan
        if write["kind"] == "history":
            page, text = write.pop("page"), write.pop("text")
            write.update(planned._history(json.loads(text), page.rsplit("/", 2)[0]), kind="history")
        elif write["kind"] == "prepared":
            covers = [each["covers"] for each in call["plan"]["writes"] if each["kind"] == "prepared"][0]
            record = json.loads(write.pop("text"))
            assert record.pop("auxiliary_hash") == sealed(covers)
            write.update(fields=record, covers=covers)
    same(call["plan"], made["plan"], sort_keys=True)


def sealed(covers: list[str]) -> str:
    """The digest of a transition over files that stand for themselves (`proof::write`)."""
    from evermatter import relation_review

    writes = [{"path": path, "content_hash": path} for path in covers]
    return relation_review._canonical_hash({"schema_version": 1, "writes": writes})


def semantic(terminal: dict[str, Any], tool: str) -> dict[str, Any]:
    """The part of a stored result that holds the advice of its save."""
    return terminal["leaf_result"]["creation" if tool == CREATE else "semantic"]


def without_slot(terminal: dict[str, Any], tool: str) -> dict[str, Any]:
    """A copy of a stored result of Python's without the place of its advice. The tests share the recording, and they run
    in any order, so none may change it."""
    copied = copy.deepcopy(terminal)
    del semantic(copied, tool)["_advice_slot"]
    return copied


@pytest.mark.parametrize(("layout", "tool", "case", "step"), PLANNED)
def test_the_stored_result_is_pythons_apart_from_its_advice(captures, layout, tool, case, step):
    """Catches a field of the result that a caller reads and that the engine words otherwise, and advice that Python gave
    and that the engine left out without a name. Advice is no match: the engine marks the result and names its steps.

    Whether a linked name deserves a page is Python's to ask after the commit, of the names that the page did not link
    before. A name missing there asks the caller again at each edit, and one too many never asks."""
    call = captures(layout, tool)[case, step]
    theirs, ours = without_slot(call["terminal"], tool), call["made"]["terminal"]
    assert ours.pop("_worker_advice_unavailable") == "advice_skipped"
    route = semantic(ours, tool).pop("records_routing", None)
    same(theirs, ours)
    same(call["route"], route)
    skipped = {name for intent in call["made"]["intents"] for name in intent.get("advice_skipped", ())}
    asked = set(call["advice"]) & {"entity_candidate", "undeclared_referents"}
    assert set(call["advice"]) - asked - {"capture_sweep"} <= skipped  # the door gives the reminder after a pause
    before = [intent["named_before"] for intent in call["made"]["intents"] if "named_before" in intent]
    assert before == [call["named_before"]] or not (before or asked)


@pytest.mark.parametrize(("layout", "tool", "case", "step"), PLANNED)
def test_a_save_names_the_page_that_python_hands_to_its_due_state(captures, layout, tool, case, step):
    """Catches a save that counts as no governed write, or that the due state looks up under another page, such as the one
    that the new note supersedes."""
    call = captures(layout, tool)[case, step]
    assert [call["made"]["governed"]] == call["governed"]


#: The advice that Python finds by the vectors of a text, for each kind of save that it compares with the other pages.
COMPARED = {None: set(), "edit": {"overlap"}, "remember": {"near_duplicate", "overlap"}}


@pytest.mark.parametrize(("layout", "tool", "case", "step"), PLANNED)
def test_a_save_names_the_comparison_that_python_would_make(captures, layout, tool, case, step):
    """Catches a new text of a note that no longer compares itself with the others while nothing says so, and a save that
    names a comparison which Python does not make. These runs have no vectors, so no answer of Python's shows it."""
    call = captures(layout, tool)[case, step]
    skipped = {name for intent in call["made"]["intents"] for name in intent.get("advice_skipped", ())}
    assert skipped & COMPARED["remember"] == COMPARED[call["compared"]]


@pytest.mark.parametrize("step", [step for step, back in STEPS[CREATE]["cited"].items() if back is None])
def test_the_line_of_the_write_log_names_the_sources_in_the_calls_words(captures, step):
    """Catches a citation that the plan rewords or drops, so that the next recall no longer finds its source warm."""
    call = captures("root", CREATE)["cited", step]
    logged = [intent["logged"] for intent in call["made"]["intents"] if "logged" in intent]
    assert logged == [{"tool": "note", "cited_sources": call["args"].get("sources", [])}]


@pytest.mark.parametrize(("layout", "tool", "case", "step"), PLANNED)
def test_a_route_is_left_out_when_its_rows_moved_before_the_turn(captures, layout, tool, case, step):
    """Catches a route that the answer gives as current although another save changed the rows that it rests on."""
    call = captures(layout, tool)[case, step]
    theirs, late = without_slot(call["terminal"], tool), call["made"]["late"]
    unverified = late.pop("_worker_advice_unavailable") == "records_routing_unverified"
    same(theirs, late)
    assert unverified or call["route"] is None
