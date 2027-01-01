"""The daily audit judges a save of the core by what its request asked for: which fault it sees, and what it leaves alone.

The store's own writer stands in for the core, as in `test_save_audit`. `write_conformance.planted` plants the same faults in
the saves that the core itself makes.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
import time
import uuid
from collections import Counter
from dataclasses import replace

import pytest
from lifecycle_fixtures import PLANNING_ID, PLANNING_PATH, planning_manifest
from test_collection_store_migration import WORK
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, KEY, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import (  # noqa: F401
    MOORINGS,
    MOORINGS_ID,
    audited,
    body,
    commit,
    core_save,
    leave,
    room,
    spoil,
)
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import (
    automatic_collection,
    compiled_history,
    context_refs,
    episode_capture,
    memory_refs,
    page_ids,
    planning,
    recap_folder,
    save_audit,
)
from evermatter import vault as vault_text
from evermatter.collection_store import tokens, typed_storage
from evermatter.governance.principal import OWNER_AUDIENCE, owner_principal, request_scope
from evermatter.save_audit import JUDGED
from evermatter.save_audit_asked import (
    LINKED_VALUE,
    LINKS_LOST,
    NO_ARGUMENT_RULE,
    OTHER_ABOUT,
    OTHER_VALUE,
    ROW_BODY,
    ROW_TIME,
    UNASKED_VALUE,
    VALUE_CHANGED,
    VALUE_LOST,
    Asked,
)
from evermatter.save_audit_names import (
    OTHER_EPISODE,
    OTHER_FOLDER,
    OTHER_NAME,
    OTHER_TARGET,
    OTHER_VERSION,
    PLACE,
    TAKEN_NAME,
    TARGET,
    TO_SEVERAL,
    Names,
)
from evermatter.save_audit_names import UNNAMED as NO_PAGE
from evermatter.save_audit_others import (
    LINK_LOST,
    OTHER_PAGE,
    OTHER_PAGES,
    SECOND_PAGE,
)
from evermatter.save_audit_pages import (
    ASKED_FORM,
    ASKED_TEXT,
    BLANK_LINES,
    EARLIER_HEADER,
    EARLIER_TEXT,
    ELSEWHERE,
    HEADER_FORM,
    HEADER_LINE,
    LINK_ELSEWHERE,
    NAME_TAKEN,
    PYTHON_REFUSES,
    REPLACED_HEADER,
    REPLACED_NOTE,
    REPLACED_TEXT,
    UNASKED_LINE,
    UNASKED_TEXT,
)
from evermatter.save_audit_row import OTHER_FIELDS
from evermatter.structured_collections import plan_ref
from evermatter.vault_store import derivation, relationships, unit_anchors, write

pytestmark = pytest.mark.timeout(600)

LINES = ("The first bell rang.", "The second bell rang.", "- [finding] Hemp rots.")
FIRST, SECOND, HEMP = LINES
SECTION = "## Observations"
ROPE = "- [finding] Rope holds. ^rope"
REMARK = {"category": "finding", "text": "Rope holds.", "anchor": "rope"}
SWAP = {"action": "replace_text", "old_text": "second bell", "new_text": "third bell"}
THIRD = "The third bell rang."
SWAPS = {"action": "replace_text", "edits": [
    {"old_text": "second bell", "new_text": "third bell"}, {"old_text": "Hemp", "new_text": "Jute"}]}
WORD = {"old_text": "bell", "new_text": "gong"}
ALL = {"action": "replace_text", **WORD, "replace_all": True}
NOTE = {"title": "Bell log", "content": "\n\n".join(LINES)}
RECAP = {"subject": "Bell log", "summary": "The bells.", "worked_on": ["The first bell."],
         "decided": ["Ring at noon.", "Use hemp."]}
RECAP_LINES = ("## Capture", "### Worked on", "- The first bell.", "### Decided", "- Ring at noon.\n- Use hemp.")
#: A page with a section of observations and another one below it.
SECTIONS = (FIRST, SECTION, HEMP, "## Log", SECOND)
CLAIM = "## Decision\n- category: finding\n- id: rope\n- tags: quay\n\nRope holds."
DATED = "### Record\n- category: finding\n- id: rope\n- as_of: 2026-01-02\n\nRope holds."

#: The name that Python makes of `UNNAMED`, and the same remark on the page.
UNNAMED = {"category": "finding", "text": "Rope holds."}
MADE = "- [finding] Rope holds. ^obs-a4b7e9bd0024"
HYPOTHESIS = "## Hypothesis\n- category: finding\n- id: rope\n- verdict: {}\n\nRope holds."
BARE = HYPOTHESIS.replace("- verdict: {}\n", "")
LINKED = {**REMARK, "text": "See [[Rope log|the long log]]."}
TESTED = "```\nif [[ -f keep ]]; then ring; fi\n```"

#: By case: the command, its request, the lines that it left, what the audit says, and the page before when it had other
#: lines than `LINES`. Lines in one text stand there as they are written, without a heading or blank lines of their own, and
#: those in bytes without the end of the last line too.
PAGES = {
    "a remark": ("add_observation", REMARK, (*LINES, SECTION, ROPE), None),
    "a remark in a section": ("add_observation", REMARK, (FIRST, SECTION, HEMP, ROPE, "## Log", SECOND), None, SECTIONS),
    "a remark with tags in another spelling": (
        "add_observation", {**REMARK, "tags": ["Quay", "QUAY"]}, (*LINES, SECTION, "- [finding] Rope holds. #quay ^rope"), None),
    "a claim": ("add_observation", {**REMARK, "kind": "decision", "tags": ["Quay"]}, (*LINES, CLAIM), None),
    "a dated remark": ("add_observation", {**REMARK, "as_of": "2026-01-02"}, (*LINES, SECTION, DATED), None),
    "a remark between two earlier lines": ("add_observation", REMARK, (FIRST, ROPE, SECOND, HEMP), ELSEWHERE),
    "a remark below a later section": ("add_observation", REMARK, (*SECTIONS, ROPE), ELSEWHERE, SECTIONS),
    "a remark without its section": ("add_observation", REMARK, (*LINES, ROPE), ELSEWHERE),
    "a remark and a line that nobody asked for": (
        "add_observation", REMARK, (*LINES, SECTION, "- [finding] Rope slips. ^slip", ROPE), UNASKED_TEXT),
    "a remark twice": ("add_observation", REMARK, (*LINES, SECTION, ROPE, ROPE), UNASKED_TEXT),
    "a remark and a blank line lost": (
        "add_observation", REMARK, "\n\n".join(("# Bell log", f"{FIRST}\n{SECOND}", HEMP, SECTION, ROPE)), BLANK_LINES),
    "a remark without its tag": ("add_observation", {**REMARK, "tags": ["quay"]}, (*LINES, SECTION, ROPE), ASKED_FORM),
    "a remark without its name": ("add_observation", REMARK, (*LINES, SECTION, "- [finding] Rope holds."), ASKED_FORM),
    "a remark under another category": (
        "add_observation", REMARK, (*LINES, SECTION, "- [decision] Rope holds. ^rope"), ASKED_FORM),
    "a claim without its tag": (
        "add_observation", {**REMARK, "kind": "decision", "tags": ["Quay"]}, (*LINES, CLAIM.replace("- tags: quay\n", "")), ASKED_FORM),
    "a dated remark outside its section": (
        "add_observation", {**REMARK, "as_of": "2026-01-02"}, (*SECTIONS, DATED), ELSEWHERE, SECTIONS),
    "a line lost": ("add_observation", REMARK, (FIRST, HEMP, SECTION, ROPE), EARLIER_TEXT),
    "a line moved": ("add_observation", REMARK, (SECOND, FIRST, HEMP, SECTION, ROPE), EARLIER_TEXT),
    "a word of the remark changed": (
        "add_observation", REMARK, (*LINES, SECTION, "- [finding] Rope helps. ^rope"), ASKED_TEXT),
    "a remark with a link": (
        "add_observation", {**REMARK, "text": "See [[Rope log]]."},
        (*LINES, SECTION, "- [finding] See [[Notes/Rope log]]. ^rope"), None),
    "a remark with a link between two earlier lines": (
        "add_observation", {**REMARK, "text": "See [[Rope log]]."},
        (FIRST, SECTION, "- [finding] See [[Notes/Rope log]]. ^rope", SECOND, HEMP), ELSEWHERE),
    "a word replaced": ("edit_note", SWAP, (FIRST, THIRD, HEMP), None),
    "two words replaced": ("edit_note", SWAPS, (FIRST, THIRD, "- [finding] Jute rots."), None),
    "two words asked for and one replaced": ("edit_note", SWAPS, (FIRST, THIRD, HEMP), REPLACED_TEXT),
    "a word replaced wherever it stands": (
        "edit_note", ALL, ("The first gong rang.", "The second gong rang.", HEMP), None),
    "a word that stands twice replaced once": ("edit_note", ALL, ("The first gong rang.", SECOND, HEMP), REPLACED_TEXT),
    "a word of a list of edits replaced wherever it stands": (
        "edit_note", {"action": "replace_text", "edits": [{**WORD, "replace_all": True}]},
        ("The first gong rang.", "The second gong rang.", HEMP), None),
    "a word replaced and another line changed": ("edit_note", SWAP, ("The first bell rings.", THIRD, HEMP), REPLACED_TEXT),
    "a word replaced twice": ("edit_note", {**SWAP, "old_text": "bell", "new_text": "gong"}, LINES, "matched_by_title"),
    "a take of a row": ("edit_note", {"action": "fill_row", "row": "Hemp", "take": "It rots."}, LINES, "no_rule_for_fill_row"),
    "an argument that no rule reads": ("edit_note", {**SWAP, "heading": "Tides"}, (FIRST, THIRD, HEMP), NO_ARGUMENT_RULE),
    "an argument that no rule reads, left out": ("edit_note", {**SWAP, "heading": None}, (FIRST, THIRD, HEMP), None),
    "a note": ("create_note", NOTE, LINES, None),
    "a note without a line": ("create_note", NOTE, (FIRST, HEMP), ASKED_TEXT),
    "a note with a line that nobody asked for": ("create_note", NOTE, (*LINES, "The fourth bell rang."), UNASKED_TEXT),
    "a note with a line twice": ("create_note", NOTE, (*LINES, HEMP), UNASKED_TEXT),
    "a note with two lines in another order": ("create_note", NOTE, (SECOND, FIRST, HEMP), ELSEWHERE),
    "a note with two paragraphs in one": (
        "create_note", NOTE, "\n\n".join(("# Bell log", f"{FIRST}\n{SECOND}", HEMP)), BLANK_LINES),
    "a note under another title": ("create_note", NOTE, "\n\n".join(("# Gong log", *LINES)), ASKED_TEXT),
    "a note with a link": (
        "create_note", {**NOTE, "content": "See [[Rope log]].\n\nRope holds."}, ("See [[Notes/Rope log]].", "Rope holds."), None),
    "a note with a link and a word changed": (
        "create_note", {**NOTE, "content": "See [[Rope log]]."}, ("Seen [[Notes/Rope log]].",), ASKED_TEXT),
    "a remark with a name of its own": ("add_observation", UNNAMED, (*LINES, SECTION, MADE), None),
    "the same remark once more": (
        "add_observation", UNNAMED, (*LINES, SECTION, MADE, f"{MADE}-2"), None, (*LINES, SECTION, MADE)),
    "a remark under a name that the page has": (
        "add_observation", UNNAMED, (*LINES, SECTION, MADE, MADE), NAME_TAKEN, (*LINES, SECTION, MADE)),
    "a remark under a given name that the page has": (
        "add_observation", REMARK, (*LINES, SECTION, "- [finding] Tar holds. ^rope", ROPE), NAME_TAKEN,
        (*LINES, SECTION, "- [finding] Tar holds. ^rope")),
    "a remark with a number that nothing explains": ("add_observation", UNNAMED, (*LINES, SECTION, f"{MADE}-99"), None),
    "a claim with a verdict": (
        "add_observation", {**REMARK, "kind": "hypothesis", "verdict": "Confirmed"},
        (*LINES, HYPOTHESIS.format("confirmed")), None),
    "a claim with the other verdict": (
        "add_observation", {**REMARK, "kind": "hypothesis", "verdict": "confirmed"},
        (*LINES, HYPOTHESIS.format("refuted")), ASKED_FORM),
    "a claim with a verdict of the vault": (
        "add_observation", {**REMARK, "kind": "hypothesis", "verdict": "Sunk at sea"},
        (*LINES, HYPOTHESIS.format("sunk")), None),
    "a remark with a verdict, which Python refuses": (
        "add_observation", {**REMARK, "verdict": "confirmed"}, (*LINES, SECTION, ROPE), PYTHON_REFUSES),
    "a remark with a link and its words": (
        "add_observation", LINKED, (*LINES, SECTION, "- [finding] See [[Notes/Rope log|the long log]]. ^rope"), None),
    "a remark with a link to the only page of that name": (
        "add_observation", {**REMARK, "text": "See [[Keel log#Oak]]."},
        (*LINES, SECTION, "- [finding] See [[Sources/Keel log#Oak]]. ^rope"), None),
    "a remark with a link to another part of the page": (
        "add_observation", {**REMARK, "text": "See [[Keel log#Oak]]."},
        (*LINES, SECTION, "- [finding] See [[Sources/Keel log#Elm]]. ^rope"), ASKED_TEXT),
    "a remark with a link and without its words": (
        "add_observation", LINKED, (*LINES, SECTION, "- [finding] See [[Notes/Rope log]]. ^rope"), ASKED_TEXT),
    "a remark with an empty link": (
        "add_observation", {**REMARK, "text": "See [[Rope log]]."}, (*LINES, SECTION, "- [finding] See [[]]. ^rope"), ASKED_TEXT),
    "a remark with a relation that is nowhere": (
        "add_observation", {**REMARK, "links": [{"relation": "supports", "page": "Tar log"}]}, (*LINES, SECTION, ROPE), LINKS_LOST),
    "a remark with a source that is nowhere": (
        "add_observation", {**REMARK, "links": [{"relation": "derived_from", "page": "Keel log"}]}, (*LINES, SECTION, ROPE), LINKS_LOST),
    "a claim with a source, which is not in the store": (
        "add_observation", {**REMARK, "kind": "hypothesis", "links": [{"relation": "derived_from", "page": "Keel log"}]},
        (*LINES, BARE), LINKS_LOST),
    "a remark and the end of its line lost": (
        "add_observation", REMARK, "\n\n".join(("# Bell log", *LINES, SECTION, ROPE)).encode(), BLANK_LINES),
    "a word replaced and the end of the last line lost": (
        "edit_note", SWAP, "\n\n".join(("# Bell log", FIRST, THIRD, HEMP)).encode(), REPLACED_TEXT),
    "a note with a test in a script": ("create_note", {**NOTE, "content": TESTED}, (TESTED,), None),
    "a note with another test in a script": (
        "create_note", {**NOTE, "content": TESTED}, (TESTED.replace("-f keep", "-d boat"),), ASKED_TEXT),
    "a note without the end of its last line": (
        "create_note", NOTE, "\n\n".join(("# Bell log", *LINES)).encode(), BLANK_LINES),
    "a recap": ("save_episode", RECAP, RECAP_LINES, None, ()),
    "a recap once more": ("save_episode", RECAP, RECAP_LINES, None),
    "a recap with a line of the one before": ("save_episode", RECAP, (*RECAP_LINES, HEMP), UNASKED_TEXT),
    "a recap with a decision under another heading": (
        "save_episode", RECAP, (*RECAP_LINES[:2], "- The first bell.\n- Ring at noon.", "### Decided", "- Use hemp."),
        ELSEWHERE, ()),
    "a recap without a heading": ("save_episode", RECAP, (*RECAP_LINES[:3], RECAP_LINES[4]), ASKED_TEXT, ()),
}
#: A page states the moment of its save, and the store dates the commit by its own clock.
NOW = dt.datetime.now(dt.UTC)
STAMP, DAY = NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), NOW.astimezone().date().isoformat()
#: The header of a page that a save changes, and what a new page has instead, as Python writes them.
KEPT = """title: Bell log
type: note
exomem_id: {identity}
aliases:
  - Gong
tags: [quay]
sensitivity: [health]
updated: 2026-01-01"""
STAMPED = {"add_observation": KEPT.replace("2026-01-01", DAY), "edit_note": KEPT.replace("2026-01-01", STAMP)}
NEW = f"""type: insight
evermatter_id: {{identity}}
title: Bell log
status: active
created: {STAMP}
updated: {STAMP}
sources: []
tags: []"""
SUPERSEDES = 'supersedes: "[[Notes/Old {number}]]"'
SUPERSEDED = "status: superseded\nsuperseded_by:\n  - \"[[Notes/Insights/Bell log {number}]]\""
RECAPPED = f"""type: source
evermatter_id: {{identity}}
title: Bell log
source_type: episode
captured: {STAMP}
summary: The bells.
episode: {{episode}}
episode_digest: 3fe3046538e02d3fd4913e7a46901ccb4c718e43d0a3c541b86497f0da10a7c1
tags: []
ingested_into: []"""
RECAP_BEFORE = RECAPPED.replace("The bells.", "The gongs.").replace("3fe3046538e0", "000000000000")
#: The lines of a header that a writer adds stand below the digest, in the order of their names.
RECAPPED_AGAIN = RECAPPED.replace("\ntags:", f"\nupdated: \"{STAMP}\"\ntags:")

FULL = {"title": "Bell log", "content": NOTE["content"], "type": "failure", "projects": ["quay"], "tags": ["Quay side"],
        "sources": ["Sources/Keel log.md"], "sensitivity": ["Health"],
        "fields": {"severity": "high", "summary": "The bells: all.", "topics": ["health"]}}
FULLY = f"""type: failure
evermatter_id: {{identity}}
title: Bell log
summary: "The bells: all."
topics: [health]
sensitivity: [health]
status: active
created: {STAMP}
updated: {STAMP}
sources:
  - "[[Sources/Keel log]]"
projects: [quay]
severity: high
tags: [quay-side]"""
CITING = {**REMARK, "links": [{"relation": "derived_from", "page": "Keel log"}]}
CITED = STAMPED["add_observation"] + '\nsources: ["[[Sources/Keel log]]"]'
#: By case: the command, its request, the header that it left, and what the audit says. The text below it is right.
HEADERS = {
    "every field of a note": ("create_note", FULL, FULLY, None),
    "two sources, one of them unknown": (
        "create_note", {**FULL, "sources": ["Keel log", "Tar log"]},
        FULLY.replace('log]]"', 'log]]"\n  - "[[Sources/Tar log]]"'), None),
    "a source by the name of its page": ("create_note", {**FULL, "sources": ["[[Keel log]]"]}, FULLY, None),
    "a source that only the vault can name": ("create_note", {**FULL, "sources": ["The long log 1"]}, FULLY, None),
    "a topic that only the vault can name": (
        "create_note", {**FULL, "fields": {**FULL["fields"], "topics": ["tidal"]}}, FULLY.replace("[health]", "[tides]", 1), None),
    "a type that only the vault can name": (
        "create_note", {**NOTE, "type": "ledger"}, NEW.replace("insight", "ledger").replace("active", "open"), None),
    "a note of such a type with a project that nobody asked for": (
        "create_note", {**NOTE, "type": "ledger"}, f"{NEW.replace('insight', 'ledger')}\nprojects: [quay]", UNASKED_LINE),
    "a note of such a type with what its fields say by themselves": (
        "create_note", {**NOTE, "type": "ledger"}, f"{NEW.replace('insight', 'ledger')}\nn: 1\npublished: null", None),
    "a note of such a type with a number that nobody asked for": (
        "create_note", {**NOTE, "type": "ledger"}, f"{NEW.replace('insight', 'ledger')}\nn: 3", UNASKED_LINE),
    "a note with a field that only the vault can name and another status": (
        "create_note", {**NOTE, "fields": {"mood": "calm"}}, NEW.replace("status: active", "status: draft"), HEADER_LINE),
    **{f"a note without its {name}": ("create_note", FULL, FULLY.replace(line, instead), HEADER_LINE) for name, line, instead in (
        ("type", "type: failure", "type: insight"), ("title", "title: Bell log", "title: Gong log"),
        ("summary", 'summary: "The bells: all."\n', ""), ("topic", "topics: [health]\n", ""),
        ("sensitivity", "sensitivity: [health]\n", ""), ("identity", "evermatter_id: {identity}\n", ""),
        ("time", f"created: {STAMP}", "created: today"),
        ("source", 'sources:\n  - "[[Sources/Keel log]]"', "sources: []"), ("project", "projects: [quay]\n", ""),
        ("severity", "severity: high\n", ""), ("tags", "tags: [quay-side]", "tags: []"))},
    "a note with another topic of the pack": ("create_note", FULL, FULLY.replace("topics: [health]", "topics: [legal]"), HEADER_LINE),
    "a note with a source that nobody asked for": (
        "create_note", FULL, FULLY.replace('log]]"', 'log]]"\n  - "[[Sources/Tar log]]"'), HEADER_LINE),
    "a source left as the name that was asked": (
        "create_note", {**FULL, "sources": ["Keel log"]}, FULLY.replace("[[Sources/Keel", "[[Keel"), HEADER_LINE),
    "a source by its whole path": ("create_note", {**FULL, "sources": ["Keel log"]}, FULLY.replace("[[Sources", "[[Knowledge Base/Sources"), None),
    "a source by a name that two pages have": (
        "create_note", {**FULL, "sources": ["Oak log"]}, FULLY.replace("[[Sources/Keel", "[[Oak"), None),
    "a source that is one of two pages": (
        "create_note", {**FULL, "sources": ["Oak log"]}, FULLY.replace("[[Sources/Keel", "[[Notes/Oak"), HEADER_LINE),
    "a source that is asked for twice": ("create_note", {**FULL, "sources": ["Keel log", "Sources/Keel log.md"]}, FULLY, None),
    "a source that is asked for twice, with another one between": (
        "create_note", {**FULL, "sources": ["Keel log", "Notes/Rope log", "Sources/Keel log"]},
        FULLY.replace('log]]"', 'log]]"\n  - "[[Notes/Rope log]]"'), None),
    "a source that is asked for twice and left as the name": (
        "create_note", {**FULL, "sources": ["Keel log", "Sources/Keel log.md"]}, FULLY.replace("[[Sources/Keel", "[[Keel"), HEADER_LINE),
    "a project that is asked for twice": ("create_note", {**FULL, "projects": ["quay", "quay"]}, FULLY, None),
    "a project that is asked for twice and kept twice": (
        "create_note", {**FULL, "projects": ["quay", "quay"]}, FULLY.replace("[quay]", "[quay, quay]"), HEADER_LINE),
    "a note with a project that nobody asked for": ("create_note", NOTE, f"{NEW}\nprojects: [quay]", UNASKED_LINE),
    **{f"a page whose {name} by a {what}": (command, args, STAMPED[command].replace(line, instead), EARLIER_HEADER)
       for what, command, args in (("remark", "add_observation", REMARK), ("word replaced", "edit_note", SWAP))
       for name, line, instead in (
        ("title is changed", "title: Bell", "title: Gong"), ("other name is lost", "aliases:\n  - Gong\n", ""),
        ("tags are lost", "tags: [quay]", "tags: []"), ("sensitivity is lost", "sensitivity: [health]\n", ""),
        ("identity is changed", "{identity}", "33333333-3333-4333-8333-333333333333"))},
    "a page with a new key by a remark": (
        "add_observation", REMARK, STAMPED["add_observation"].replace("tags:", "topics: [quay]\ntags:"), UNASKED_LINE),
    "a remark with a source": ("add_observation", CITING, CITED, None),
    "a remark with a source and one that nobody asked for": (
        "add_observation", CITING, CITED.replace('log]]"', 'log]]", "[[Sources/Tar log]]"'), f"{UNASKED_LINE} {LINKS_LOST}"),
    "a page that keeps its old time": ("add_observation", REMARK, KEPT.replace("\nupdated: 2026-01-01", ""), HEADER_LINE),
    "a recap with the opposite summary": ("save_episode", RECAP, RECAPPED.replace("The bells.", "No bells."), HEADER_LINE),
    "a recap without its key": (
        "save_episode", RECAP, RECAPPED.replace("episode: {episode}\n", ""), f"{HEADER_LINE} {OTHER_NAME}"),
    **{f"a page that states {name} by a {what}": (command, args, STAMPED[command].replace(line, f"updated: {moment}"), HEADER_LINE)
       for what, command, args, line in (("remark", "add_observation", REMARK, f"updated: {DAY}"),
                                         ("word replaced", "edit_note", SWAP, f"updated: {STAMP}"))
       for name, moment in (
           ("the moment of the save before", KEPT.rpartition(" ")[2]), ("a month 13", f"{line[9:14]}13{line[16:]}"),
           ("a moment of a year ago", f"{NOW.year - 1}{line[13:]}"))},
    "a note of a moment to come": ("create_note", NOTE, NEW.replace(STAMP, STAMP.replace(STAMP[:4], str(NOW.year + 1))), HEADER_LINE),
    "a note with its type in another spelling": ("create_note", NOTE, NEW.replace("insight", "Insight"), HEADER_LINE),
}
#: How many saves have a part that no rule reads, by reason.
UNJUDGED = {"unit_name": 1, "unit_verdict": 1, "header": 9, "place": 4}
#: The folder of a new note, by its type. A type that only the vault knows has none here.
FOLDERS = {"insight": "Knowledge Base/Notes/Insights", "failure": "Knowledge Base/Notes/Failures"}
#: What the text of a page is after each command, when it is right.
RIGHT = {"add_observation": (*LINES, SECTION, ROPE), "edit_note": (FIRST, THIRD, HEMP), "create_note": LINES, "save_episode": RECAP_LINES}


def page(lines: tuple[str, ...] | str | bytes, header: str) -> bytes:
    if isinstance(lines, bytes):
        return f"---\n{header}\n---\n".encode() + lines
    text = lines if isinstance(lines, str) else "\n\n".join(("# Bell log", *lines))
    # Python leaves a blank line below the header of a new page.
    whole = f"---\n{header}\n---\n" + ("" if "exomem_id" in header else "\n") + f"{text}\n"
    return (vault_text.with_newline(whole, "\r\n") if "\r" in text else whole).encode()


def recap_name(episode: str, when: dt.datetime = NOW) -> str:
    """The path that Python gives the recap of `RECAP` under the key ``episode``."""
    made = episode_capture.prepare(episode=episode, when=when, audience=OWNER_AUDIENCE, **RECAP)
    return f"{recap_folder.shared_folder()}/{when.astimezone().date().isoformat()}-{made.slug}.md"


def as_its_own(name: str, value):
    """``value``, a request or the text of a page, for a note that has the title ``name`` in place of the common one."""
    if isinstance(value, bytes):
        return value.replace(b"Bell log", name.encode())
    return json.loads(json.dumps(value).replace("Bell log", name))


def header(command: str, *, is_new: bool = False) -> str:
    """The header that a right save of ``command`` leaves."""
    return {**STAMPED, "create_note": NEW, "save_episode": RECAPPED if is_new else RECAPPED_AGAIN}[command]


def replaced(root, writer, number: int, lines, older: tuple[str, str], head: str, left: tuple[str, tuple[str, ...]]) -> str:  # noqa: F811
    """Commit a note in the place of another, as one save, and leave what the core leaves with it."""
    paths, name = [f"Knowledge Base/Notes/Old {number}.md", f"Knowledge Base/Notes/Insights/Bell log {number}.md"], f"Bell log {number}"
    commit(writer, "create_note", paths[0], page(older[1], older[0]))
    return core_save(root, writer, "supersede_note", paths[1], as_its_own(name, page(lines, head)),
                     args={**as_its_own(name, NOTE), "why": "It rang."},
                     leaf={"old_path": paths[0], "new_path": paths[1]}, beside={paths[0]: page(left[1], left[0])})


def superseding(number: int, path: str, title: str) -> tuple[str, bytes, bytes, dict[str, object]]:
    """A right save that puts a note in the place of the one at ``path``, which has ``title``: the path and the text of the new
    note, the text of the older one with its mark, and the request without the name of the older one."""
    name, stem = f"Gong log {number}", path.rpartition("/")[2].removesuffix(".md")
    head = NEW.replace("status:", "sensitivity: [health]\nstatus:") + "\n" + SUPERSEDES.replace("Old {number}", stem)
    mark = KEPT.replace("2026-01-01", STAMP) + "\n" + SUPERSEDED.replace("Bell log {number}", name)
    return (f"{FOLDERS['insight']}/{name}.md", as_its_own(name, page(LINES, head.format(identity=uuid.UUID(int=800 + number, version=4)))),
            as_its_own(title, page(LINES, mark.format(identity=short_named(number)))),
            {**as_its_own(name, NOTE), "why": "It rang."})


#: By case: the command, the source that its request cites, another page before and after the save, and what the audit says. A
#: page before stands for its header, one after for what the save did to it. ``{link}`` is the way to the note of the save.
CITABLE = "title: Reed log {n}\ntype: source\nexomem_id: {identity}\ningested_into: []"
REED, GAINED = "Knowledge Base/Sources/Reed {n}.md", 'ingested_into: ["{link}"]'
CITED_WHOLE, CITED_SHORT, CITED_NAME = (
    GAINED.replace("{link}", f"[[{link}]]") for link in ("{path}", "{relative}", "{name}"))
OTHERS = {
    "a cited page with the path of the note": ("create_note", "Sources/Reed {n}", REED, CITABLE, CITED_WHOLE, None),
    "a cited page with its path in the folder": ("create_note", "[[Reed {n}]]", REED, CITABLE, CITED_SHORT, None),
    "a cited page with a name that leads anywhere": ("create_note", "Sources/Reed {n}", REED, CITABLE, CITED_NAME, OTHER_PAGE),
    "a cited page with another note": (
        "create_note", "Sources/Reed {n}", REED, CITABLE, GAINED.replace("{link}", "[[Notes/Rope log]]"), OTHER_PAGE),
    "a cited page that loses a line": ("create_note", "Sources/Reed {n}", REED, CITABLE, f"{CITED_WHOLE}\0", OTHER_PAGE),
    "a cited page that is left as it was": ("create_note", "Sources/Reed {n}", REED, CITABLE, None, LINK_LOST),
    "a cited page without a list": (
        "create_note", "Sources/Reed {n}", REED, CITABLE.replace("\ningested_into: []", ""), None, None),
    "a page that only a title names": ("create_note", "Reed log {n}", REED, CITABLE, CITED_WHOLE, OTHER_PAGES),
    "a page that nobody cites": ("create_note", "Notes/Rope log", REED, CITABLE, CITED_WHOLE, OTHER_PAGE),
    "a second new page": ("create_note", None, REED, None, CITED_WHOLE, SECOND_PAGE),
    "another page by a remark": ("add_observation", None, REED, CITABLE, CITED_WHOLE, OTHER_PAGE),
    "another page by an edit": ("edit_note", None, REED, CITABLE, CITED_WHOLE, OTHER_PAGE),
    "a page that the reply does not name": ("edit_note", None, REED, CITABLE, CITED_WHOLE, OTHER_PAGE),
    "a new page by an edit": ("edit_note", None, REED, None, CITED_WHOLE, SECOND_PAGE),
    "a second page by a recap": ("save_episode", None, REED, None, CITED_WHOLE, SECOND_PAGE),
    "the log": ("edit_note", None, "Knowledge Base/log.md", CITABLE, CITED_WHOLE, None),
    "an archive of the log": ("create_note", None, "Knowledge Base/_archive/logs/log-0{n}.md", None, CITED_WHOLE, None),
    "an index page": ("create_note", None, "Knowledge Base/Sources/index.md", CITABLE, CITED_WHOLE, None),
    "an entry of the history": ("edit_note", None, "Knowledge Base/_Compiled/history/0{n}/1.json", None, "", None),
    "a review": ("create_note", None, "Knowledge Base/_Schema/relation-reviews/0{n}.json", None, "", None),
    "a registry": ("create_note", None, "Knowledge Base/_Schema/relations.yaml", CITABLE, "", OTHER_PAGE),
}


def beside(number: int, path: str, other: str, header: str | None, left: str | None) -> tuple[str, bytes | None, bytes | None]:
    """The other page of a case of `OTHERS`, whose note stands at ``path``: where it is, and its text before and after."""
    named = {"n": number, "identity": short_named(number + 300)}
    before = None if header is None else page((FIRST, SECOND), header.format(**named)).replace(b"Bell log", b"Reed log %d" % number)
    if left is None:
        return other.format(**named), before, None
    link = path.removesuffix(".md")
    gained = left.format(path=link, relative=link.removeprefix("Knowledge Base/"), name=link.rpartition("/")[2])
    text = (before or page((FIRST,), CITABLE.format(**named))).replace(b"ingested_into: []", gained.removesuffix("\0").encode())
    if left.endswith("\0"):
        text = text.replace(SECOND.encode(), b"")
    return other.format(**named), before, text if left else b"{}\n"


def of_the_note(number: int, command: str, source: str | None) -> tuple[str, bytes | None, bytes, dict[str, object]]:
    """A right save of ``command`` that cites ``source``: its page, the text before and after, and its request."""
    title, identity = f"Bell log {number}", str(short_named(number))
    if command == "save_episode":
        episode = f"ep-{number:032x}"
        return recap_name(episode), None, page(RECAP_LINES, RECAPPED.format(identity=identity, episode=episode)), RECAP
    if command == "create_note":
        new, args = NEW.format(identity=identity), as_its_own(title, NOTE)
        if source is not None:
            source = source.format(n=number)
            path = "Notes/Rope log" if "Rope" in source else f"Sources/Reed {number}"
            written = source if source.startswith("Reed log") else path
            new, args = new.replace("sources: []", f'sources:\n  - "[[{written}]]"'), {**args, "sources": [source]}
        return f"{FOLDERS['insight']}/{title}.md", None, as_its_own(title, page(LINES, new)), args
    return (f"Knowledge Base/Notes/Bell {number}.md", page(LINES, KEPT.format(identity=identity)),
            page(RIGHT[command], STAMPED[command].format(identity=identity)), {"add_observation": REMARK, "edit_note": SWAP}[command])


def test_a_change_of_another_page_than_the_request_explains_is_a_fault(stored, writer):  # noqa: F811
    """Catches a core that damages the page of a source, or leaves a second page behind, while its note is right, and an audit
    that blames the link in a cited page or the pages that the service keeps."""
    named_pages(writer)
    expected, unjudged, case_of = {}, Counter(), {}
    for number, (case, (command, source, other, header_before, left, says)) in enumerate(OTHERS.items()):
        path, before, new, args = of_the_note(number, command, source)
        other, held, after = beside(number, path, other, header_before, left)
        if "/_Compiled/history/" in other:  # it keeps the text that the save replaced
            earlier = before.decode()
            after = json.dumps({"path": path, "before_hash": hashlib.sha256(earlier.encode()).hexdigest(), "prior": {"source": earlier}}).encode()
        for each, text in ((path, before), (other, held)):
            if text is not None:
                commit(writer, "save_source", each, text)
        token = core_save(stored, writer, command, path, new, args=args, beside={} if after is None else {other: after},
                          unsaid=(other,) if "does not name" in case else ())
        case_of[token] = case
        if says and ":" in says:
            expected[case] = [says]
        elif says:
            unjudged[says] += 1
    made = audited(stored)
    different, *counts = judged(made)
    assert {case_of[token]: classes for token, classes in different.items()} == expected
    assert counts == [{}, len(OTHERS)]
    assert sum((Counter(checks["asked"]["unjudged"]) for checks in made["commands"].values()), Counter())[OTHER_PAGES] == unjudged[OTHER_PAGES]


def named_pages(writer) -> None:  # noqa: F811
    """Pages that a request can name: one that has its name alone, one of a kept source, two with one name, and one that a
    test can move."""
    for number, path in enumerate(("Notes/Rope log", "Sources/Keel log", "Notes/Oak log", "Sources/Oak log", "Notes/Reef log")):
        text = page((), NEW.format(identity=uuid.UUID(int=600 + number, version=4)))
        commit(writer, "save_source", f"Knowledge Base/{path}.md", as_its_own(f"The long log {number}", text))


def judged(made: dict) -> tuple[dict[str, list[str]], dict[str, int], int]:
    """The classes by token, the saves that no rule settled by reason, and how many saves were judged."""
    assert made["stopped"] is None, f"the audit ended early: {made['stopped']}"
    unchecked: dict[str, int] = {}
    asked = [checks["asked"] for checks in made["commands"].values()]
    for found in asked:
        for reason, count in found["unchecked"].items():
            unchecked[reason] = unchecked.get(reason, 0) + count
    print(json.dumps(made["commands"], indent=1))
    different = {each["token"]: list(each["classes"]) for each in made["examples"] if each["check"] == "asked"}
    return different, unchecked, sum(found["checked"] for found in asked)


def test_the_text_that_a_save_left_is_judged_by_its_request(stored, writer, monkeypatch):  # noqa: F811
    """Catches a core that loses, moves or changes a line and answers that all is well, and an audit that blames a right
    save, or one that it cannot judge."""
    expected, unchecked, case_of = {}, {}, {}
    cases = [(case, command, args, lines, header(command, is_new=before == [()]), says, before[0] if before else LINES)
             for case, (command, args, lines, says, *before) in PAGES.items()]
    cases += [(case, command, args, RIGHT[command], left, says, () if command == "save_episode" else LINES)
              for case, (command, args, left, says) in HEADERS.items()]
    monkeypatch.setattr(save_audit, "KEPT_EXAMPLES", len(cases))
    named_pages(writer)
    for number, (case, command, args, lines, left, says, earlier) in enumerate(cases):
        named = {"identity": str(uuid.UUID(int=number + 1, version=4)), "episode": f"ep-{number:032x}"}
        path, new = f"Knowledge Base/Notes/Bell {number}.md", page(lines, left.format(**named))
        if earlier and command != "create_note":
            before = RECAP_BEFORE if command == "save_episode" else KEPT
            commit(writer, "create_note", path, page(earlier, before.format(**named)))
            args = {**args, "episode": named["episode"]} if command == "save_episode" else args
        elif command == "save_episode":
            path = recap_name(named["episode"])
        else:  # each note has a title of its own, which is the name of its file
            title = f"Bell log {number}"
            path, args, new = f"{FOLDERS.get(args.get('type', 'insight'), 'Knowledge Base/Notes')}/{title}.md", as_its_own(title, args), as_its_own(title, new)
        token = core_save(stored, writer, command, path, new, args=args)
        case_of[token] = case
        if says and ":" in says:
            expected[case] = says.split()
        elif says:
            unchecked[says] = unchecked.get(says, 0) + 1
    made = audited(stored)
    different, *counts = judged(made)
    assert {case_of[token]: classes for token, classes in different.items()} == expected
    assert counts == [unchecked, len(cases) - sum(unchecked.values())]
    unjudged: Counter[str] = sum((Counter(checks["asked"]["unjudged"]) for checks in made["commands"].values()), Counter())
    assert unjudged == UNJUDGED


#: By case: the page that a request names, the one that the save links, and what the audit says.
LEFT_LINKS = {
    "the path of the one page": ("Rope log", "Notes/Rope log", None),
    "its whole path": ("Rope log", "Knowledge Base/Notes/Rope log", None),
    "the name as it was asked": ("Rope log", "Rope log", LINK_ELSEWHERE),
    "another page": ("Rope log", "Sources/Keel log", LINK_ELSEWHERE),
    "a page that nobody has": ("Rope log", "Notes/Elm log", LINK_ELSEWHERE),
    "another page than the path that was asked": ("Notes/Rope log", "Sources/Keel log", LINK_ELSEWHERE),
    "a name that two pages have": ("Oak log", "Oak log", None),
    "one of two pages with that name": ("Oak log", "Notes/Oak log", LINK_ELSEWHERE),
    "a name that no page has": ("Ash log", "Ash log", NO_PAGE),
    "another page for a name that no page has": ("Ash log", "Notes/Rope log", LINK_ELSEWHERE),
    # This store took over a vault of files, so its trail does not say that the page was not one of them.
    "a name that a page got after the save": ("Tar log", "Tar log", TO_SEVERAL),
    "the page of a title": ("The long log 0", "Notes/Rope log", NO_PAGE),
    "another page than the one of a title": ("The long log 0", "Sources/Keel log", LINK_ELSEWHERE),
}


@pytest.mark.parametrize("command", ["add_observation", "edit_note", "create_note"])
def test_a_link_to_another_page_than_python_writes_is_a_fault(stored, writer, command):  # noqa: F811
    """Catches a core that links the wrong page while each audit only says that it did not judge the link, and an audit that
    blames a link by what the vault holds today and did not hold at the save."""
    named_pages(writer)
    expected, unjudged, case_of = {}, Counter(), {}
    for number, (case, (asked, saved, says)) in enumerate(LEFT_LINKS.items()):
        identity, title = str(uuid.UUID(int=number + 1, version=4)), f"Bell log {number}"
        path = f"{FOLDERS['insight']}/{title}.md"
        args, lines, left = {
            "add_observation": ({**REMARK, "text": f"See [[{asked}]]."}, (*LINES, SECTION, f"- [finding] See [[{saved}]]. ^rope"),
                                STAMPED["add_observation"]),
            "edit_note": ({**SWAP, "new_text": f"bell by [[{asked}]]"}, (FIRST, f"The bell by [[{saved}]] rang.", HEMP), STAMPED["edit_note"]),
            "create_note": ({**NOTE, "title": title, "content": f"See [[{asked}]]."}, (f"See [[{saved}]].",), NEW),
        }[command]
        if command != "create_note":
            commit(writer, "create_note", path, page(LINES, KEPT.format(identity=identity)))
        new = page(lines, left.format(identity=identity))
        token = core_save(stored, writer, command, path, as_its_own(title, new) if command == "create_note" else new, args=args)
        case_of[token] = case
        if says == LINK_ELSEWHERE:
            expected[case] = [says]
        elif says:
            unjudged[says] += 1
    commit(writer, "create_note", "Knowledge Base/Notes/Tar log.md", page((), NEW.format(identity=uuid.UUID(int=700, version=4))))
    made = audited(stored)
    different, *counts = judged(made)
    assert {case_of[token]: classes for token, classes in different.items()} == expected
    assert counts == [{}, len(LEFT_LINKS)]
    assert made["commands"][command]["asked"]["unjudged"] == dict(unjudged)


#: By case: the file name and the title of the page that a save changed, the name that its request has for it, and what the
#: audit says of that. `target_names` fills the braces.
TARGETS = {
    "its path": ("Bell {n}", "Bell log {n}", "Knowledge Base/Notes/Bell {n}.md", None),
    "the end of its path": ("Bell {n}", "Bell log {n}", "Notes/Bell {n}", None),
    "its title in another spelling": ("Bell {n}", "Bell log {n}", " bell LOG {n} ", None),
    "its file name": ("Bell {n}", "Bell log {n}", "Bell {n}", None),
    "its reference": ("Bell {n}", "Bell log {n}", "evermatter://memory/{identity}", None),
    "its reference as an older release wrote it": ("Bell {n}", "Bell log {n}", "exomem://memory/{identity}", None),
    "its short id": ("Bell {n}", "Bell log {n}", "{id}", None),
    "its identity alone": ("Bell {n}", "Bell log {n}", "{identity}", None),
    # Two things can have the name, and the store does not say which of them Python's writer took.
    "a title that two pages have": ("Bell {n}", "The twin log", "The twin log", TARGET),
    "a title that a page outside the store has too": ("Bell {n}", "The loose log", "The loose log", TARGET),
    "the path of a page outside the store": ("Bell {n}", "Bell log {n}", "Inbox/Loose log", TARGET),
    "a file name that two pages have": ("Oak log", "Bell log {n}", "Oak log", TARGET),
    "a file name that a page outside the store has too": ("Loose log", "Bell log {n}", "Loose log", TARGET),
    "its path in another spelling": ("Bell {n}", "Bell log {n}", "notes/bell {n}", TARGET),
    "the reference of a file": ("Bell {n}", "Bell log {n}", "evermatter://vault/Notes/Bell%20{n}.md", TARGET),
    "the path of another page": ("Bell {n}", "Bell log {n}", "Notes/Rope log", OTHER_TARGET),
    "the title of another page": ("Bell {n}", "Bell log {n}", "The long log 0", OTHER_TARGET),
    "the file name of another page": ("Bell {n}", "Bell log {n}", "Rope log", OTHER_TARGET),
    "the reference of another page": ("Bell {n}", "Bell log {n}", "evermatter://memory/{other}", OTHER_TARGET),
    "the short id of another page": ("Bell {n}", "Bell log {n}", "{other_id}", OTHER_TARGET),
    "a name that no page has": ("Bell {n}", "Bell log {n}", "Ash log", OTHER_TARGET),
    "its file name in a folder that lacks it": ("Bell {n}", "Bell log {n}", "Sources/Bell {n}", OTHER_TARGET),
    "its file name, which is the title of another page": ("Elm log", "Bell log {n}", "Elm log", OTHER_TARGET),
}


def short_named(number: int) -> uuid.UUID:
    """An identity whose short id no other page has: that id shows its first 35 bits alone."""
    return uuid.UUID(int=number + 1 << 96, version=4)


def target_pages() -> dict[str, bytes]:
    """The pages that a request of `TARGETS` can name beside the one that its save changed."""
    return {f"Knowledge Base/{path}.md": as_its_own(title, page((), NEW.format(identity=short_named(number))))
            for number, (path, title) in enumerate((
                ("Notes/Rope log", "The long log 0"), ("Sources/Oak log", "The long log 1"), ("Notes/Twin", "The twin log"),
                ("Notes/Elder", "Elm log")), 600)}


def target_names(number: int, path: str, text: bytes) -> dict[str, object]:
    """What fills the braces of `TARGETS` for the page at ``path``, which had ``text`` when it was named."""
    identity, other = short_named(number), short_named(600)
    sha256 = hashlib.sha256(text).hexdigest()
    return {"n": number, "identity": identity, "id": page_ids.page_id(str(identity), path, sha256), "other": other,
            "other_id": page_ids.page_id(str(other), "", sha256)}


@pytest.mark.parametrize("command", ["add_observation", "edit_note", "supersede_note"])
def test_a_save_of_another_page_than_its_request_named_is_a_fault(stored, writer, command):  # noqa: F811
    """Catches a core that changes or replaces another page than Python's writer does, and an audit that blames a page which
    has the name in one of the other ways, or calls it right where two pages can have the name."""
    (stored / "Inbox").mkdir(exist_ok=True)
    (stored / "Inbox/Loose log.md").write_text("---\ntitle: The loose log\n---\n\nThe tide table.\n", encoding="utf-8")
    for each, text in target_pages().items():
        commit(writer, "create_note", each, text)
    expected, unjudged, case_of = {}, Counter(), {}
    for number, (case, (stem, title, asked, says)) in enumerate(TARGETS.items()):
        path, title = f"Knowledge Base/Notes/{stem.format(n=number)}.md", title.format(n=number)
        earlier = as_its_own(title, page(LINES, KEPT.format(identity=short_named(number))))
        asked = asked.format(**target_names(number, path, earlier))
        commit(writer, "create_note", path, earlier)
        if command == "supersede_note":
            new, left, marked, args = superseding(number, path, title)
            token = core_save(stored, writer, command, new, left, args={**args, "note": asked},
                              leaf={"old_path": path, "new_path": new}, beside={path: marked})
        else:
            left = as_its_own(title, page(RIGHT[command], STAMPED[command].format(identity=short_named(number))))
            token = core_save(stored, writer, command, path, left, args={**{"add_observation": REMARK, "edit_note": SWAP}[command], "note": asked})
        case_of[token] = case
        if says == OTHER_TARGET:
            expected[case] = [says]
        elif says:
            unjudged[says] += 1
    derivation.drain(stored, writer)
    made = audited(stored)
    different, *counts = judged(made)
    assert {case_of[token]: classes for token, classes in different.items()} == expected
    assert counts == [{}, len(TARGETS)]
    assert made["commands"][command]["asked"]["unjudged"] == dict(unjudged)


def test_a_name_in_a_request_is_read_as_it_stood_at_the_save(stored, writer):  # noqa: F811
    """Catches an audit that blames a right save by what the vault holds today, or calls one right that only today's vault
    explains, and an edit of a text that its caller had not read."""
    expected, unjudged, late = {}, {}, {}
    commit(writer, "create_note", "Knowledge Base/Notes/Elder.md", as_its_own(
        "The elder log", page((), NEW.format(identity=short_named(600)))))
    commit(writer, "create_note", "Knowledge Base/Notes/Late 1.md", as_its_own(
        "Not yet late", page((), NEW.format(identity=short_named(601)))))
    for number, (asked, says, later) in enumerate((
        ("Bell log 0", None, ("Bell 0", "The late log", short_named(0))),  # its own title changed since
        ("Bell log 1", TARGET, ("Late 1", "Bell log 1", short_named(601))),  # a page that stood got the title since
        ("The elder log", TARGET, ("Elder", "The elder log", short_named(600))),  # another page has it, and was changed since
        ("evermatter://memory/{identity}", TARGET, ("Copy", "A copy", short_named(3))),  # two pages have the identity
        ("{older}", OTHER_VERSION, None),
    )):
        path, title = f"Knowledge Base/Notes/Bell {number}.md", f"Bell log {number}"
        earlier = as_its_own(title, page(LINES, KEPT.format(identity=short_named(number))))
        commit(writer, "create_note", path, earlier)
        named = asked.format(**target_names(number, path, earlier), older=target_names(number, path, b"")["id"])
        token = core_save(stored, writer, "edit_note", path, as_its_own(title, page(
            RIGHT["edit_note"], STAMPED["edit_note"].format(identity=short_named(number)))), args={**SWAP, "note": named})
        expected |= {token: [says]} if says and ":" in says else {}
        unjudged |= {token: [says]} if says and ":" not in says else {}
        if later is not None:
            late[f"Knowledge Base/Notes/{later[0]}.md"] = as_its_own(later[1], page((SECOND,), KEPT.format(identity=later[2])))
    for path, text in late.items():  # a save of the core keeps the text that it replaced
        core_save(stored, writer, "edit_note", path, text, args={"action": "fill_row"})
    derivation.drain(stored, writer)
    made = audited(stored)
    assert judged(made) == (expected, {"no_rule_for_fill_row": len(late)}, 5)
    assert made["commands"]["edit_note"]["asked"]["unjudged"] == {TARGET: len(unjudged)}


#: The collections of the rows below, by identity: the path and the title of each. Two of them have one title.
COLLECTIONS = {
    MOORINGS_ID: (MOORINGS, "Moorings"),
    **{f"{number}4444444-4444-4444-8444-444444444444": (f"Knowledge Base/Records/{name}/_collection.md", title)
       for number, (name, title) in enumerate((("Berths", "Berths"), ("Slips", "Slips"), ("Old slips", "Slips")), 4)},
}
_, BERTHS_ID, SLIPS_ID, _ = COLLECTIONS
#: How a request names the collection and the row of a save that gave the row "count", and what the audit says of it. The row
#: stands in `SLIPS_ID` where the request says so, and else in `MOORINGS_ID`.
ROW_TARGETS: dict[str, tuple[str, str, str | None]] = {
    "a path and an id": (MOORINGS, "{id}", None),
    "a title": ("Moorings", "{id}", None),
    "a title in another spelling": (" moorings ", "{id}", None),
    "a reference": (memory_refs.memory_ref(MOORINGS_ID), "{id}", None),
    "a reference in the earlier spelling": (f"exomem://memory/{MOORINGS_ID}", "{id}", None),
    "an identity": (MOORINGS_ID.upper(), "{id}", None),
    "an id as the text of an object": (MOORINGS, "{object}", None),
    "the path of another collection": (COLLECTIONS[BERTHS_ID][0], "{id}", OTHER_TARGET),
    "the title of another collection": ("Berths", "{id}", OTHER_TARGET),
    "the reference of another collection": (memory_refs.memory_ref(BERTHS_ID), "{id}", OTHER_TARGET),
    "a title that no collection has": ("Pontoons", "{id}", OTHER_TARGET),
    # The collection got another manifest since, and may have moved with it.
    "a path that no collection has": ("Knowledge Base/Records/Pontoons/_collection.md", "{id}", TARGET),
    "a title that two collections have": ("Slips", "{id}", TARGET),
    "the path of one of them": (COLLECTIONS[SLIPS_ID][0], "{id}", None),
    "the id of another row": (MOORINGS, "{other}", OTHER_TARGET),
    "the key of the row": (MOORINGS, "{key}", OTHER_TARGET),
    # Python takes an earlier id where nothing that the save writes changed since that version of the row.
    "an earlier id, and the value changed since": (MOORINGS, "{first}", OTHER_VERSION),
    "an earlier id, and another value changed since": (MOORINGS, "{second}", TARGET),
    "an id of no version": (MOORINGS, "{none}", OTHER_VERSION),
}


def key_of(reply: dict) -> str:
    """The key that Python's writer gave the row of its ``reply``."""
    return reply.get("item_key") or reply["plan_id"]


def collection_text(identity: str) -> str:
    return manifest_text().replace(CID, identity).replace("title: Work", f"title: {COLLECTIONS[identity][1]}")


def row_names(key: str, first: str, second: str, last: str, other: str) -> dict[str, str]:
    """Each name of the row ``key``, whose versions had these tokens, and the id of an ``other`` row."""
    return {"id": page_ids.part_id(key, last), "object": json.dumps({"record_id": key, "item_version": last}), "key": key,
            "first": page_ids.part_id(key, first), "second": page_ids.part_id(key, second), "none": page_ids.part_id(key, "x"),
            "other": page_ids.part_id(other, last)}


def test_a_save_of_another_row_than_its_request_named_is_a_fault(stored, writer):  # noqa: F811
    """Catches a core that changes another row, or one of another collection, or a row that its caller had not read as it is.
    An audit that reads the names as they stand today blames a save by a title that changed since."""
    for identity, (path, _title) in COLLECTIONS.items():
        writer.create_collection(path, collection_text(identity), why="an invented collection", scaffold=False)
    expected, unjudged = {}, {"add_record": {}, "edit_record": {}}

    def said(command: str, reply: dict, args: dict, says: str | None) -> None:
        token = leave(stored, writer, command, reply, args)
        if says is not None and ":" in says:
            expected[token] = [says]
        elif says is not None:
            unjudged[command][says] = unjudged[command].get(says, 0) + 1

    adds = 0
    for case, (collection, name, says) in ROW_TARGETS.items():
        home, versions = SLIPS_ID if "lips" in collection else MOORINGS_ID, []
        item = {"title": case, "count": 1}
        reply = writer.append_record(home, item=item, why="an invented row")
        key = key_of(reply)
        if name == "{id}":
            adds += 1
            said("add_record", reply, {"collection": collection, "item": item}, says)
        for changes in ({"count": 2}, {"title": f"{case}, again"}, {"count": 3}):
            container, version = writer.current_guards(home, key)
            versions.append(version)
            reply = writer.update_record(home, item_key=key, changes=changes, expected_container_hash=container,
                                         expected_item_version=version, why="an invented change")
        said("edit_record", reply, {"collection": collection, "record": name.format(
            **row_names(key, *versions, str(uuid.uuid4()))), "changes": {"count": 3}}, says)
    # The collection gets another title after its saves, and the title that a request named becomes that of another one.
    revised = collection_text(MOORINGS_ID).replace("title: Moorings", "title: Berths")
    writer.revise_collection(
        MOORINGS_ID, manifest_text=revised, expected_manifest_hash=tokens.manifest_hash(collection_text(MOORINGS_ID)),
        expected_container_hash=writer.current_guards(MOORINGS_ID)[0], why="an invented title")
    made = audited(stored)
    assert judged(made) == (expected, {}, adds + len(ROW_TARGETS))
    assert {command: made["commands"][command]["asked"]["unjudged"] for command in unjudged} == unjudged


def test_a_new_page_in_another_place_than_python_gives_it_is_a_fault(stored, writer):  # noqa: F811
    """Catches a core that files a note or a recap where nobody looks for it, or under the name of another page, and an audit
    that blames a number which another page explains."""
    folder, sources = FOLDERS["insight"], recap_folder.shared_folder()
    for number, name in enumerate(("Gong log", "Elm log")):
        commit(writer, "create_note", f"{folder}/{name}.md", page(LINES, KEPT.format(identity=uuid.UUID(int=710 + number, version=4))))
    expected, unjudged, taken = {}, Counter(), f"ep-{99:032x}"
    commit(writer, "save_episode", recap_name(taken), page(RECAP_LINES, RECAPPED.format(
        identity=uuid.UUID(int=701, version=4), episode=taken)))
    for number, (title, path, says) in enumerate((
        ("Bell log 1", f"{folder}/Bell log 1.md", None),
        ("Bell log 2", f"{FOLDERS['failure']}/Bell log 2.md", OTHER_FOLDER),
        ("Bell log 3", f"{folder}/Bell.md", OTHER_NAME),
        ("Gong log", f"{folder}/{vault_text.numbered_stem('Gong log', 2)}.md", None),
        ("Elm log", f"{folder}/Elm log.md", TAKEN_NAME),
        ("Bell log 4", f"{folder}/{vault_text.numbered_stem('Bell log 4', 2)}.md", "place_number"),
    )):
        new = page(LINES, NEW.format(identity=uuid.UUID(int=number + 1, version=4)))
        token = core_save(stored, writer, "create_note", path, as_its_own(title, new), args=as_its_own(title, NOTE))
        expected |= {token: [says]} if says and ":" in says else {}
        unjudged.update([says] if says and ":" not in says else ())
    for number, (key, path, says) in enumerate((
        (f"ep-{1:032x}", recap_name(f"ep-{1:032x}"), None),
        (f"ep-{2:032x}", recap_name(f"ep-{2:032x}").replace(sources, folder), OTHER_FOLDER),
        (f"ep-{3:032x}", recap_name(f"ep-{4:032x}"), OTHER_NAME),
        (f"ep-{5:032x}", f"{sources}/Bell log.md", OTHER_NAME),
        (taken, recap_name(taken, NOW + dt.timedelta(seconds=1)), OTHER_EPISODE),
    )):
        new = page(RECAP_LINES, RECAPPED.format(identity=uuid.UUID(int=number + 50, version=4), episode=key))
        token = core_save(stored, writer, "save_episode", path, new, args=RECAP)
        expected |= {token: [says]} if says else {}
    made = audited(stored)
    assert judged(made) == (expected, {}, 11)
    assert made["commands"]["create_note"]["asked"]["unjudged"] == dict(unjudged)


@pytest.mark.parametrize(("then", "now"), [("slug", "title"), ("title", "slug")])
def test_a_service_that_starts_with_another_style_blames_no_name_of_a_note(stored, writer, monkeypatch, then, now):  # noqa: F811
    """Catches an audit that names a note only as the service of today would: after a restart with another style, each right
    note of before is a fault, and the core loses the command. A name of neither style is still one."""
    folder = FOLDERS["insight"]
    name = {"title": str, "slug": lambda title: title.lower().replace(" ", "-")}
    monkeypatch.setenv("EVERMATTER_FILENAME_STYLE", now)
    expected = {}
    for number, (title, stem, says) in enumerate((
        ("Bell log 1", name[then]("Bell log 1"), None), ("Bell log 2", name[now]("Bell log 2"), None),
        ("Bell log 3", "Bell", OTHER_NAME), ("Bell log 1", vault_text.numbered_stem(name[then]("Bell log 1"), 2), None),
        ("Bell log 2", vault_text.numbered_stem(name[now]("Bell log 2"), 2), None),
    )):
        new = page(LINES, NEW.format(identity=uuid.UUID(int=number + 1, version=4)))
        token = core_save(stored, writer, "create_note", f"{folder}/{stem}.md", as_its_own(title, new), args=as_its_own(title, NOTE))
        expected |= {token: [says]} if says else {}
    made = audited(stored)
    assert judged(made) == (expected, {}, 5)
    assert made["commands"]["create_note"]["asked"]["unjudged"] == {PLACE: 2}


def test_a_new_note_over_a_page_that_the_store_took_over_is_a_fault(stored, writer):  # noqa: F811
    """Catches a core that writes a new note over an old page in a store that took over a vault of files. Its trail has no
    row for that page, and the audit took what it does not know for "no page was there"."""
    folder = FOLDERS["insight"]
    for number, name in enumerate(("Elm log", "Oak log")):
        commit(writer, "create_note", f"{folder}/{name}.md", page(LINES, KEPT.format(identity=uuid.UUID(int=710 + number, version=4))))
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) "
                   "SELECT max(revision), NULL, 'migrate', 'store-mode migrate', NULL, 'an invented take-over', max(at) FROM store_audit")
    tokens = {title: core_save(stored, writer, "create_note", f"{folder}/{title}.md", as_its_own(
        title, page(LINES, NEW.format(identity=uuid.UUID(int=number + 1, version=4)))), args=as_its_own(title, NOTE))
        for number, title in enumerate(("Elm log", "Bell log 1"))}
    made = audited(stored)
    assert judged(made) == ({tokens["Elm log"]: [TAKEN_NAME]}, {}, 2)
    assert made["commands"]["create_note"]["asked"]["unjudged"] == {}


#: The marks around a header, in place of the ones that Python writes.
MARKS = {
    "no end mark": ("---\n", "\n"), "the end mark in the last entry": ("---\n", "---\n"),
    "four dashes above": ("----\n", "\n---\n"), "four dashes below": ("---\n", "\n----\n"),
    "a space after the first mark": ("--- \n", "\n---\n"), "a space after the end mark": ("---\n", "\n--- \n"),
    "a blank line above": ("\n---\n", "\n---\n"), "a byte order mark above": ("\ufeff---\n", "\n---\n"),
    "no first mark": ("", "\n---\n"),
}


@pytest.mark.parametrize("command", ["add_observation", "edit_note", "create_note"])
def test_a_save_that_damages_the_marks_of_a_header_is_a_fault(stored, writer, command):  # noqa: F811
    """Catches a core that leaves a page whose header no reader finds while each audit calls the save unjudged. An earlier page
    without a sound header is the one thing that leaves a save so: no rule says what a right save makes of it."""
    tokens = []
    for number, (opened, closed) in enumerate((*MARKS.values(), ("---\n", "\n---\n"))):
        identity, title = str(uuid.UUID(int=number + 1, version=4)), f"Bell log {number}"
        path, right = f"{FOLDERS['insight']}/{title}.md", page(RIGHT[command], header(command).format(identity=identity))
        if command != "create_note":
            commit(writer, "create_note", path, page(LINES, KEPT.format(identity=identity)))
        head, below = right.decode().removeprefix("---\n").split("\n---\n", 1)
        new, args = f"{opened}{head}{closed}{below}".encode(), {"add_observation": REMARK, "edit_note": SWAP, "create_note": NOTE}[command]
        if command == "create_note":
            new, args = as_its_own(title, new), as_its_own(title, args)
        tokens.append(core_save(stored, writer, command, path, new, args=args))
    different, *counts = judged(audited(stored))
    assert different == {token: [HEADER_FORM] for token in tokens[:-1]} and counts == [{}, len(tokens)]
    if command != "create_note":
        path = f"{FOLDERS['insight']}/Bell log 0.md"  # the page whose header has no end now
        core_save(stored, writer, command, path, page(RIGHT[command], header(command).format(identity=uuid.UUID(int=1, version=4))),
                  args={"add_observation": REMARK, "edit_note": SWAP}[command])
        assert judged(audited(stored))[1] == {"header_form": 1}


def test_the_note_that_another_replaces_is_marked_and_keeps_the_rest(stored, writer):  # noqa: F811
    """Catches a core that leaves the older note as current, or that changes it beside the mark."""
    expected, before = {}, KEPT.format(identity=str(uuid.UUID(int=700, version=4)))
    # The new note keeps the classes of the older one.
    new = NEW.replace("status:", "sensitivity: [health]\nstatus:")
    marked = before.replace("2026-01-01", STAMP) + "\n" + SUPERSEDED
    for number, (lines, left, now, says) in enumerate((
        (LINES, new, (marked, LINES), None),
        ((*LINES, HEMP), new, (marked, LINES), UNASKED_TEXT),
        (LINES, NEW, (marked, LINES), HEADER_LINE),
        (LINES, new, (before, LINES), REPLACED_HEADER),
        (LINES, new, (marked.replace("tags: [quay]", "tags: []"), LINES), REPLACED_HEADER),
        (LINES, new, (marked.replace("Insights/Bell", "Insights/Gong"), LINES), REPLACED_HEADER),
        (LINES, new, (marked, (FIRST, SECOND)), REPLACED_NOTE),
    )):
        head = f"{left}\n{SUPERSEDES}".format(identity=str(uuid.UUID(int=800 + number, version=4)), number=number)
        older = before.replace("4000-8000-0000000002bc", f"4000-8000-0000000003{number:02d}")
        token = replaced(stored, writer, number, lines, (older, LINES), head,
                         (now[0].replace("4000-8000-0000000002bc", f"4000-8000-0000000003{number:02d}").replace("{number}", str(number)), now[1]))
        if says:
            expected[token] = [says]
    made = audited(stored)
    assert judged(made) == (expected, {}, 7)
    assert made["commands"]["supersede_note"]["asked"]["unjudged"] == {}


#: By case: how the new note names the older one, how the older one names the new note, and what the audit says. Each of the two
#: names is the one of another page as well.
NAMED_MARKS = {
    "the paths in the folder": ("Notes/Old {number}", "Notes/Insights/Bell log {number}", None),
    "the whole paths": ("Knowledge Base/Notes/Old {number}", "Knowledge Base/Notes/Insights/Bell log {number}", None),
    "the older note by its name alone": ("Old {number}", "Notes/Insights/Bell log {number}", HEADER_LINE),
    "the new note by its name alone": ("Notes/Old {number}", "Bell log {number}", REPLACED_HEADER),
    "the new note by the end of its path": ("Notes/Old {number}", "Insights/Bell log {number}", REPLACED_HEADER),
    "the other page of the new note's name": ("Notes/Old {number}", "Sources/Bell log {number}", REPLACED_HEADER),
}


def marking(number: int, old: str, new: str) -> tuple[bytes, bytes, bytes]:
    """A right replacement whose two marks are ``old`` and ``new``: the note, and the older one before and after."""
    head = NEW.replace("status:", "sensitivity: [health]\nstatus:") + "\n" + SUPERSEDES.replace("Notes/Old {number}", old)
    before = KEPT.format(identity=short_named(number))
    mark = before.replace("2026-01-01", STAMP) + "\n" + SUPERSEDED.replace("Notes/Insights/Bell log {number}", new)
    return (as_its_own(f"Bell log {number}", page(LINES, head.format(identity=short_named(number + 300), number=number))),
            page(LINES, before), page(LINES, mark.format(number=number)))


def test_the_marks_of_a_replacement_name_the_two_notes_by_their_paths(stored, writer):  # noqa: F811
    """Catches a core that marks an older note with a name that another page has too, so that a reader is sent there."""
    expected = {}
    for number, (old, new, says) in enumerate(NAMED_MARKS.values()):
        note, before, after = marking(number, old, new)
        paths = [f"Knowledge Base/Notes/Old {number}.md", f"Knowledge Base/Notes/Insights/Bell log {number}.md"]
        commit(writer, "create_note", paths[0], before)
        for name in (f"Old {number}", f"Bell log {number}"):
            commit(writer, "create_note", f"Knowledge Base/Sources/{name}.md", page((), NEW.format(identity=uuid.uuid4())))
        token = core_save(stored, writer, "supersede_note", paths[1], note, beside={paths[0]: after},
                          args={**as_its_own(f"Bell log {number}", NOTE), "why": "It rang."},
                          leaf={"old_path": paths[0], "new_path": paths[1]})
        if says:
            expected[token] = [says]
    made = audited(stored)
    assert judged(made) == (expected, {}, len(NAMED_MARKS))


@pytest.mark.parametrize("trail, stood", [
    ([(1, "write")], True), ([], False), ([(7, "write")], False), ([(7, "import")], None), ([(7, "delete")], True),
    ([(1, "write"), (2, "delete")], False), ([(1, "write"), (2, "delete"), (7, "write")], False),
    # A store that took over a vault of files has no row for each of them.
    ([(1, "migrate"), (7, "write")], None), ([(1, "write"), (2, "migrate"), (7, "write")], None),
    ([(1, "migrate"), (2, "write")], True), ([(1, "migrate")], False),
])
def test_the_trail_says_which_page_stood_before_a_save(trail, stood):
    """Catches an audit that blames a link by a page that came later, or takes a page that it does not know of for a missing one."""
    conn, path = sqlite3.connect(":memory:"), "Notes/Bell.md"
    conn.execute("CREATE TABLE store_pages(path, revision, body)")
    conn.execute("CREATE TABLE store_audit(seq INTEGER PRIMARY KEY, revision, path, operation, origin, reason, from_path)")
    conn.executemany("INSERT INTO store_audit(revision, path, operation, origin) VALUES (?, ?, ?, ?)", [
        (revision, None if operation == "migrate" else path, operation, "outside editor" if operation == "import" else "mcp")
        for revision, operation in trail])
    assert Names(conn, None).stood(path, 5) is stood


def test_the_status_names_each_command_that_has_a_rule():
    """Catches a command that the status calls judged and the audit counts as unchecked, and the other way round."""
    assert Asked(None, None, (), None)._rules.keys() == JUDGED.keys()


#: The kinds and the names that a remark is asked to relate to, the relations that the store has, and what the audit says: None, a
#: class, or `links` where it cannot tell. The name after the arrow is the place that the end of the relation got since.
RELATIONS: dict[str, tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...], str | None]] = {
    "the page that was asked for": ((("supports", "Rope log"),), (("supports", "Notes/Rope log"),), None),
    "the part of a page that was asked for": ((("supports", "Rope log#tide"),), (("supports", "Notes/Rope log#tide"),), None),
    "one page by two names": ((("supports", "Rope log"), ("supports", "Notes/Rope log")), (("supports", "Notes/Rope log"),), None),
    "two kinds for one page": (
        (("supports", "Rope log"), ("contradicts", "Rope log")),
        (("supports", "Notes/Rope log"), ("contradicts", "Notes/Rope log")), None),
    "a relation that nobody asked for": ((), (("contradicts", "Notes/Rope log"),), LINKS_LOST),
    "a relation to a part that nobody asked for": ((), (("contradicts", "Notes/Rope log#tide"),), LINKS_LOST),
    "the kinds of two pages swapped": (
        (("supports", "Rope log"), ("contradicts", "Keel log")),
        (("contradicts", "Notes/Rope log"), ("supports", "Sources/Keel log")), LINKS_LOST),
    "a part of another page": ((("supports", "Rope log#tide"),), (("supports", "Sources/Keel log#tide"),), LINKS_LOST),
    "a name that two pages have": ((("supports", "Oak log"),), (("supports", "Notes/Oak log"),), "links"),
    "a kind that only the vault knows": ((("rings for", "Rope log"),), (("supports", "Notes/Rope log"),), "links"),
    "a page that moved since": ((("supports", "Notes/Reef log"),), (("supports", "Notes/Reef log -> Notes/Moss log"),), "links"),
    "a part that moved to another page since": (
        (("supports", "Rope log#tide"),), (("supports", "Notes/Rope log#tide -> Sources/Keel log#tide"),), "links"),
}


def related(names: tuple[tuple[str, str], ...]) -> list[tuple[str, tuple[str, str], tuple[str, str] | None]]:
    """The kind of each relation of `RELATIONS`, and the page and the unit that it led to and, where it moved, leads to now."""
    def place(name: str) -> tuple[str, str]:
        path, _, unit = name.partition("#")
        return f"Knowledge Base/{path}.md", unit

    return [(kind, *(place(each) for each in name.split(" -> ")), *(() if " -> " in name else (None,))) for kind, name in names]


def test_a_remark_has_the_relations_that_its_request_gives_and_no_others(stored, writer):  # noqa: F811
    """Catches a core that says of a remark that it contradicts another note while nobody said so, and an audit that blames a
    remark whose source was moved later."""
    named_pages(writer)
    expected, moves, unjudged = {}, [], 0
    for number, (asked, found, says) in enumerate(RELATIONS.values()):
        # Each case has a unit of its own, so that the one that moves takes no other relation with it.
        asked, found = (tuple((kind, name.replace("#tide", f"#tide-{number}")) for kind, name in names) for names in (asked, found))
        path, identity = f"Knowledge Base/Notes/Bell {number}.md", str(uuid.UUID(int=number + 1, version=4))
        commit(writer, "create_note", path, page(LINES, KEPT.format(identity=identity)))
        rope = relationships.UnitIdentity(f"rope-{number}", path, "rope")
        ends = [(kind, relationships.UnitIdentity(f"end-{number}-{at}", *before) if before[1] else before[0], after)
                for at, (kind, before, after) in enumerate(related(found))]
        change = relationships.Change(
            actor="owner", identities=(rope, *(end for _, end, _ in ends if not isinstance(end, str))),
            added=tuple(relationships.Relationship(f"relation-{number}-{at}", rope.id, kind, **(
                {"target_page_path": end} if isinstance(end, str) else {"target_unit_id": end.id}))
                for at, (kind, end, _) in enumerate(ends)))
        links = {"links": [{"relation": kind, "page": name} for kind, name in asked]} if asked else {}
        token = core_save(stored, writer, "add_observation", path, page(RIGHT["add_observation"], STAMPED["add_observation"].format(
            identity=identity)), args={**REMARK, **links}, related=change)
        expected |= {token: [says]} if says and ":" in says else {}
        unjudged += says == "links"
        moves += [(end, after) for _, end, after in ends if after is not None]
    for end, (path, unit) in moves:
        if isinstance(end, str):
            write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "an invented tidying", moves=(write.PageMove(end, path),)))
            continue
        held = {each: rows(stored, "SELECT CAST(body AS TEXT), revision FROM store_pages WHERE path = ?", each)[0]
                for each in (path, end.parent_path)}
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "an invented tidying", puts=tuple(write.PagePut(each, f"{now}\n{said}\n".encode()) for each, now, said in (
                (path, held[path][0], f"- [rule] Check the tide. ^{unit}"), (end.parent_path, held[end.parent_path][0], "The rule left."))),
            expect={each: write.Expect(revision=revision) for each, (_, revision) in held.items()}, anchor_landings=(unit_anchors.AnchorLanding(
                f"{context_refs.vault_ref(end.parent_path)}#{end.anchor}", replace(end, parent_path=path, anchor=unit),
                require_projected=False, previous=end),)))
    made = audited(stored)
    assert judged(made) == (expected, {}, len(RELATIONS))
    assert made["commands"]["add_observation"]["asked"]["unjudged"] == {"links": unjudged}


#: The pages of `ABOUT`, by letter: an identity each. The capital is the short id of a page, as it was at some earlier text of it.
PAGES_ABOUT = {letter: str(uuid.UUID(int=number << 96, version=4)) for number, letter in enumerate("rk", 0x5a1)}
#: The pages that a request says a recap is about, those that the reply has, and what the audit says.
ABOUT: dict[str, tuple[tuple[str, ...] | None, tuple[str, ...], str | None]] = {
    "no page": (None, (), None),
    "a reference": (("r",), ("r",), None),
    "one page three times": (("r", "exomem r", "R"), ("r",), None),
    "the earlier spelling first": (("exomem r", "r"), ("exomem r",), None),
    "a short id": (("R",), ("r",), None),
    "a reference and a short id": (("k", "R"), ("k", "r"), None),
    "something that is no page": (("project:quay", "r"), ("r",), None),
    "a page that is lost": (("r", "k"), ("r",), OTHER_ABOUT),
    "every page lost": (("R",), (), OTHER_ABOUT),
    "a page that nobody asked for": (("r",), ("r", "k"), OTHER_ABOUT),
    "a page where none was asked for": (None, ("r",), OTHER_ABOUT),
    "another page": (("r",), ("k",), OTHER_ABOUT),
    "another page than the short id has": (("R",), ("k",), OTHER_ABOUT),
}


def about(names: tuple[str, ...] | None) -> list[str] | None:
    """The references and the short ids that `ABOUT` has letters for."""
    if names is None:
        return None
    said = {letter: memory_refs.memory_ref(identity) for letter, identity in PAGES_ABOUT.items()}
    said |= {f"exomem {letter}": f"exomem://memory/{identity}" for letter, identity in PAGES_ABOUT.items()}
    said |= {letter.upper(): page_ids.page_id(identity, "", "ab" * 32) for letter, identity in PAGES_ABOUT.items()}
    return [said.get(name, name) for name in names]


def recap_about(asked: tuple[str, ...] | None, settled: tuple[str, ...], number: int) -> tuple[str, dict, dict, bytes, bytes]:
    """The path of a recap, its request, the part of the reply that names its pages, and its page before and after the save."""
    key = f"ep-{number:032x}"
    digest = episode_capture.prepare(episode=key, when=NOW, audience=OWNER_AUDIENCE, about=about(settled), **RECAP).digest
    before, after = (page(RECAP_LINES, re.sub("(?<=episode_digest: ).*", digest, head).format(
        identity=uuid.UUID(int=number + 70, version=4), episode=key)) for head in (RECAP_BEFORE, RECAPPED_AGAIN))
    said = {"episode_recorded": {"client": None, "about": about(settled), "decided": 2, "revisions": []}}
    return f"Knowledge Base/Sources/Bell {number}.md", {**RECAP, "episode": key, "about": about(asked)}, said, before, after


def test_a_recap_is_about_the_pages_that_its_request_names(stored, writer):  # noqa: F811
    """Catches a core that binds a recap to another page, or to none, and an audit that blames one for the spelling of a page."""
    expected = {}
    for number, (asked, settled, says) in enumerate(ABOUT.values()):
        path, args, said, before, after = recap_about(asked, settled, number)
        commit(writer, "create_note", path, before)
        token = core_save(stored, writer, "save_episode", path, after, args=args, said=said)
        expected |= {token: [says]} if says else {}
    made = audited(stored)
    assert judged(made) == (expected, {}, len(ABOUT))
    assert made["commands"]["save_episode"]["asked"]["unjudged"] == {}


def test_a_page_with_other_line_ends_is_never_blamed_or_called_judged(stored, writer):  # noqa: F811
    """Catches an audit that blames a right save of a page from an editor with CR line ends, one of a page with a single
    carriage return in it, and an audit that reads past them."""
    crlf, one = f"# Bell log\r\n\r\n{FIRST}", f"# Bell log\n\n{FIRST}\r{SECOND}"
    for number, (before, after) in enumerate((
        (crlf, f"{crlf}\r\n\r\n{SECTION}\r\n\r\n{ROPE}"), (one, f"{one}\n\n{SECTION}\n\n{ROPE}"),
        (one, "\n".join(("# Bell log", "", FIRST, SECOND, "", SECTION, "", ROPE))),
    )):
        path, identity = f"Knowledge Base/Notes/Gong {number}.md", str(uuid.UUID(int=number + 90, version=4))
        ends = "\r\n" if "\r\n" in before else "\n"
        heads = (KEPT, STAMPED["add_observation"])
        old, new = (f"---\n{head.format(identity=identity)}\n---\n".replace("\n", ends) + text + ends
                    for head, text in zip(heads, (before, after), strict=True))
        commit(writer, "create_note", path, old.encode())
        core_save(stored, writer, "add_observation", path, new.encode(), args=REMARK)
    made = audited(stored)
    assert judged(made) == ({}, {}, 3)
    assert made["commands"]["add_observation"]["asked"]["unjudged"] == {"line_ends": 3}


def test_the_text_of_a_save_is_judged_after_a_later_one_replaced_it(stored, writer):  # noqa: F811
    """Catches a fault that nobody sees because the page was changed again on the same day."""
    def left(lines: tuple[str, ...], identity: str) -> bytes:
        return page(lines, STAMPED["add_observation"].format(identity=identity))

    lost, after = (FIRST, HEMP, SECTION, ROPE), (FIRST, HEMP, SECTION, ROPE, "A later line.")
    paths = [f"Knowledge Base/Notes/Gong {number}.md" for number in range(3)]
    identities = [str(uuid.UUID(int=number + 50, version=4)) for number in range(3)]
    tokens = []
    for path, identity in zip(paths, identities, strict=True):
        commit(writer, "create_note", path, page(LINES, KEPT.format(identity=identity)))
        tokens.append(core_save(stored, writer, "add_observation", path, left(lost, identity), args=REMARK))
    # The next save of the core keeps the text in its journal, one of Python in the page's history, and the last nowhere.
    core_save(stored, writer, "edit_note", paths[0], left(after, identities[0]), args={"action": "append"})
    folder = compiled_history.history_dir(memory_refs.memory_ref(identities[1]))
    commit(writer, "edit_note", f"{folder}/20300101T000000000000Z-00000000.json",
           json.dumps({"prior": {"source": left(lost, identities[1]).decode()}}).encode())
    for number in (1, 2):
        commit(writer, "edit_note", paths[number], left(after, identities[number]))
    assert judged(audited(stored)) == (
        {token: [EARLIER_TEXT] for token in tokens[:2]}, {"no_rule_for_append": 1, "changed_since": 1}, 2)


def test_the_values_that_a_save_left_are_judged_by_its_request(stored, writer):  # noqa: F811
    """Catches a core that drops a value, stores another one, or changes a field that nobody named."""
    writer.create_collection(MOORINGS, manifest_text().replace(CID, MOORINGS_ID), why="an invented collection", scaffold=False)
    expected = {}
    for args, item, says in (
        ({"item": {"title": "Pilot boat", "count": 2}}, {"title": "Pilot boat", "count": 2}, None),
        ({"item": {"title": "Ferry", "count": 2}}, {"title": "Ferry"}, VALUE_LOST),
        ({"item": {"title": "Tender", "count": 2}}, {"title": "Tender", "count": 3}, VALUE_CHANGED),
        ({"item": {"title": "Barge"}, "body": "Moored at the quay."}, {"title": "Barge"}, ROW_BODY),
    ):
        token = leave(stored, writer, "add_record", writer.append_record(
            MOORINGS_ID, item=item, why="an invented row"), {"collection": MOORINGS, **args})
        if says:
            expected[token] = [says]
    for changes, says in (({"count": 5}, None), ({"count": 5, "title": "Another boat"}, OTHER_VALUE)):
        row = key_of(writer.append_record(MOORINGS_ID, item={"title": f"Boat {len(changes)}", "count": 1}, why="an invented row"))
        container, version = writer.current_guards(MOORINGS_ID, row)
        token = leave(stored, writer, "edit_record", writer.update_record(
            MOORINGS_ID, item_key=row, changes=changes, expected_container_hash=container, expected_item_version=version,
            why="an invented change"), {"collection": MOORINGS, "record": page_ids.part_id(row, version), "changes": {"count": 5}})
        if says:
            expected[token] = [says]
    assert judged(audited(stored)) == (expected, {}, 6)


#: The values that a row had before an edit below, with the day from which each held. A plan item had the last of `PLANNED`.
HELD = (({"count": 1}, "2026-03-01"), ({"count": 2}, "2026-03-05"))
PLANNED = {"kind": "work-item", "status": "candidate", "priority": "high"}
#: What a request says of its row, what the store's writer was given in its place (None: the same), and what the audit says.
ROW_VALUES: dict[str, tuple[str, dict, dict | None, str | None]] = {
    "a value that nobody asked for": ("add_record", {"item": {}}, {"item": {"count": 7}}, UNASKED_VALUE),
    "a number in a text": ("add_record", {"item": {"count": "3"}}, None, None),
    "a day": ("add_record", {"item": {"count": 1}, "effective_at": "2026-03-02"}, None, None),
    "a moment": ("add_record", {"item": {"count": 1}, "effective_at": "2026-03-02T09:00:00+02:00"}, None, None),
    "a day that is lost": ("add_record", {"item": {"count": 1}, "effective_at": "2026-03-02"}, {"item": {"count": 1}}, ROW_TIME),
    "another day": ("add_record", {"item": {}, "effective_at": "2026-03-02"}, {"item": {}, "effective_at": "2026-03-03"}, ROW_TIME),
    "a day that nobody asked for": ("add_record", {"item": {}}, {"item": {}, "effective_at": "2026-03-02"}, ROW_TIME),
    # Python gives a plan item its defaults, and other ones to an area.
    "a plan item": ("add_plan_item", {"item": {}}, None, None),
    "an area": ("add_plan_item", {"item": {"kind": "area"}}, None, None),
    "another default": ("add_plan_item", {"item": {}}, {"item": {"priority": "high"}}, VALUE_CHANGED),
    "a parent that nobody asked for": ("add_plan_item", {"item": {"kind": "initiative"}}, {
        "item": {"kind": "initiative", "parent": "{parent}"}}, UNASKED_VALUE),
    "a later day": ("edit_record", {"changes": {"count": 5}, "effective_at": "2026-03-08"}, None, None),
    "a later day that is lost": (
        "edit_record", {"changes": {"count": 5}, "effective_at": "2026-03-08"}, {"changes": {"count": 5}}, ROW_TIME),
    "another later day": ("edit_record", {"changes": {"count": 5}, "effective_at": "2026-03-08"},
                          {"changes": {"count": 5}, "effective_at": "2026-03-09"}, ROW_TIME),
    "a later day that nobody asked for": (
        "edit_record", {"changes": {"count": 5}}, {"changes": {"count": 5}, "effective_at": "2026-03-08"}, ROW_TIME),
    # The row keeps its value for one that an earlier day had, which goes to its history.
    "an earlier day": ("edit_record", {"changes": {"count": 5}, "effective_at": "2026-03-03"}, None, None),
    "a day before the first": ("edit_record", {"changes": {"count": 5}, "effective_at": "2026-02-01"}, None, None),
    "an earlier day for one of two values": (
        "edit_record", {"changes": {"count": 5, "title": "{title}, again"}, "effective_at": "2026-03-03"}, None, None),
    "an earlier day, and the value of today": (
        "edit_record", {"changes": {"count": 5}, "effective_at": "2026-03-03"}, {"changes": {"count": 5}}, ROW_TIME),
    "another earlier day": ("edit_record", {"changes": {"count": 5}, "effective_at": "2026-03-03"},
                            {"changes": {"count": 5}, "effective_at": "2026-03-02"}, ROW_TIME),
    "another value of an earlier day": ("edit_record", {"changes": {"count": 5}, "effective_at": "2026-03-03"},
                                        {"changes": {"count": 6}, "effective_at": "2026-03-03"}, VALUE_CHANGED),
    # An empty text clears the text of a plan item, and one that the request leaves out stays.
    "a text that is cleared": ("edit_plan_item", {"changes": {"priority": "low"}, "body": ""}, None, None),
    "a text that is left out": ("edit_plan_item", {"changes": {"priority": "low"}}, None, None),
    "a text that was to be cleared": (
        "edit_plan_item", {"changes": {"priority": "low"}, "body": ""}, {"changes": {"priority": "low"}}, ROW_BODY),
    "a text that is cleared for nobody": (
        "edit_plan_item", {"changes": {"priority": "low"}}, {"changes": {"priority": "low"}, "body": ""}, ROW_BODY),
}


def update(writer, home: str, row: str, **said: object) -> tuple[str, dict]:  # noqa: F811
    """Change a row as Python's writer does. Returns the version that it had, and the reply."""
    container, version = writer.current_guards(home, row)
    return version, writer.update_record(home, item_key=row, expected_container_hash=container, expected_item_version=version,
                                         why="an invented change", **said)


def test_a_row_has_the_values_and_the_time_that_its_request_gives_and_no_others(stored, writer):  # noqa: F811
    """Catches a core that adds a value, dates one wrongly, puts one of the past in place of today's, or leaves a text that was
    to go. An audit that does not know Python's defaults, its history of a value or an empty text blames a right save."""
    writer.create_collection(MOORINGS, manifest_text().replace(CID, MOORINGS_ID), why="an invented collection", scaffold=False)
    writer.create_collection(PLANNING_PATH, planning_manifest(), why="an invented collection", scaffold=False)
    parent = key_of(writer.append_record(PLANNING_ID, item={"title": "The quay", "kind": "outcome"}, why="an invented row"))
    expected = {}

    def named(said: dict, title: str) -> dict:
        return json.loads(json.dumps(said).replace("{title}", title).replace("{parent}", plan_ref(PLANNING_ID, parent)))

    for title, (command, asked, made, says) in ROW_VALUES.items():
        home, path = (PLANNING_ID, PLANNING_PATH) if "plan" in command else (MOORINGS_ID, MOORINGS)
        asked, made = named(asked, title), named(asked if made is None else made, title)
        if "item" in asked:
            asked, made = ({**said, "item": {"title": title, **said["item"]}} for said in (asked, made))
            reply = writer.append_record(home, why="an invented row", **made)
        else:
            if home == PLANNING_ID:
                row = key_of(writer.append_record(home, item={"title": title, **PLANNED}, body="Two coats.", why="an invented row"))
            else:
                (first, since), (second, until) = HELD
                row = key_of(writer.append_record(home, item={"title": title, **first}, effective_at=since, why="an invented row"))
                update(writer, home, row, changes=second, effective_at=until)
            version, reply = update(writer, home, row, **made)
            asked["plan_item" if home == PLANNING_ID else "record"] = page_ids.part_id(row, version)
        token = leave(stored, writer, command, reply, {"collection": path, **asked})
        if says:
            expected[token] = [says]
    assert judged(audited(stored)) == (expected, {}, len(ROW_VALUES))


#: The dates that a request gives an item, the fields that its save declared in the plan before the row, and what the audit
#: says. The plan has neither field, and Python declares both for an item with one of them.
WINDOWS: dict[str, tuple[dict[str, str], tuple[str, ...], str | None]] = {
    "one of the two dates": ({"window_start": "2026-03-01"}, planning.WINDOW_FIELDS, None),
    "both dates": ({"window_start": "2026-03-01", "window_end": "2026-03-08"}, planning.WINDOW_FIELDS, None),
    "one field alone": ({"window_start": "2026-03-01"}, ("window_start",), OTHER_FIELDS),
    "no date": ({}, planning.WINDOW_FIELDS, OTHER_FIELDS),
}


def rewrite(stored, writer, table: str, statement: str, *arguments: object) -> None:  # noqa: F811
    """Change what the store only adds to, as a core does that wrote it wrong."""
    guard = f"{table}_append_only_update"
    (guarded,), = rows(stored, "SELECT sql FROM sqlite_master WHERE name = ?", guard)
    spoil(writer, (f"DROP TRIGGER {guard}", ()), (f"UPDATE {table} SET {statement}", arguments), (guarded, ()))  # noqa: S608


@pytest.mark.parametrize("command", ["add_plan_item", "edit_plan_item"])
def test_the_fields_that_a_save_gave_its_plan_are_the_ones_that_its_request_needs(stored, writer, command):  # noqa: F811
    """Catches a core that declares half of a window, or one for an item without dates: the plan keeps it for good."""
    expected = {}
    for title, (dates, added, says) in WINDOWS.items():
        home, path, request = str(uuid.uuid4()), f"Knowledge Base/Planning/{title}/_collection.md", str(uuid.uuid4())
        text, asked = planning_manifest(collection_id=home), {"title": title, "priority": "low", **dates}
        writer.create_collection(path, text, why="an invented collection", scaffold=False)
        if command == "edit_plan_item":
            row = key_of(writer.append_record(home, item={"title": title}, why="an invented row"))
            asked.pop("title")
        writer.revise_collection(home, why="an invented change", request_id=f"{request}:fields",
                                 manifest_text=automatic_collection.with_added_fields(text, dict.fromkeys(added, planning.WINDOW_FIELD_TYPE)),
                                 **writer.inspect_collection(home)["lifecycle_guards"])
        if command == "add_plan_item":
            reply, args = writer.append_record(home, item=asked, why="an invented row", request_id=request), {"item": asked}
        else:
            version, reply = update(writer, home, row, changes=asked, request_id=request)
            args = {"plan_item": page_ids.part_id(row, version), "changes": asked}
        token = leave(stored, writer, command, reply, {"collection": path, **args})
        if says:
            expected[token] = [says]
        elif added:
            sound = token, home
    assert judged(audited(stored)) == (expected, {}, len(WINDOWS))
    # The write that declares the fields keeps the access marks of the collection, which each later row takes from it.
    token, home = sound
    rewrite(stored, writer, "collection_manifests", "governance_json = json_set(governance_json, '$.projects', json_array('quay')) "
            "WHERE collection_id = ? AND manifest_version = 2", home)
    assert judged(audited(stored)) == ({**expected, token: [OTHER_FIELDS]}, {}, len(WINDOWS))


def test_a_row_is_not_blamed_for_the_page_that_was_saved_before_it(stored, writer):  # noqa: F811
    """Catches an audit that takes the pages of the last commit for those of the row: a row moves no revision, so its result
    states the one that the last saved page made."""
    writer.create_collection(MOORINGS, manifest_text().replace(CID, MOORINGS_ID), why="an invented collection", scaffold=False)
    writer.create_collection(PLANNING_PATH, planning_manifest(), why="an invented collection", scaffold=False)
    commands = ("add_record", "edit_record", "add_plan_item", "edit_plan_item")
    for command in commands:
        home, path = (PLANNING_ID, PLANNING_PATH) if "plan" in command else (MOORINGS_ID, MOORINGS)
        title, args = f"Boat of {command}", {"collection": path}
        reply = writer.append_record(home, item={"title": title}, why="an invented row")
        commit(writer, "create_note", f"Knowledge Base/Notes/{title}.md", body(title, "Moored at the quay."))
        if command.startswith("add"):
            args["item"] = {"title": title}
        else:
            changes = {"priority": "low"} if home == PLANNING_ID else {"count": 5}
            row = key_of(reply)
            version, reply = update(writer, home, row, changes=changes)
            args |= {"plan_item" if home == PLANNING_ID else "record": page_ids.part_id(row, version), "changes": changes}
        leave(stored, writer, command, reply, args)
    made = audited(stored)
    assert judged(made) == ({}, {}, len(commands))
    assert {command: made["commands"][command]["asked"]["unjudged"] for command in commands} == dict.fromkeys(commands, {})


def test_the_edits_of_an_imported_row_are_judged(stored, writer):  # noqa: F811
    """Catches an audit that looks for the version that a caller read among the writes of the store alone: an import leaves
    the first version of a row and no write of it."""
    first, expected = writer.current_guards(CID, KEY)[1], {}
    # A day before the import is one of the past, for which the row keeps its value. The day of the import is no such day for sure.
    today = dt.datetime.now(dt.UTC).date().isoformat()
    edits = ((None, 3, None, {"effective_at": "2001-02-03"}), (None, 4, None, {}), ("x", 5, OTHER_VERSION, {}), (None, 6, None, {}),
             (first, 7, OTHER_VERSION, {}), (None, 8, None, {"effective_at": "2001-02-04"}), (None, 9, None, {"effective_at": today}))
    for asked, count, says, dated in edits:
        version, reply = update(writer, CID, KEY, changes={"count": count}, **dated)
        token = leave(stored, writer, "edit_record", reply, {
            "collection": WORK, "record": page_ids.part_id(KEY, asked or version), "changes": {"count": count}, **dated})
        if says:
            expected[token] = [says]
    assert judged(audited(stored)) == (expected, {}, len(edits))


#: What a request says of a row that was taken back with a count of 2 and a text, what the store's writer was given in its place
#: (None: the same), and what the audit says. Python makes the row anew: what the request leaves out is gone.
RETURNS: dict[str, tuple[dict, dict | None, str | None]] = {
    # The row stood, and a core that takes it for one that was taken back calls its new version an `insert`.
    "a row that stood": ({"item": {"count": 3}, "body": "Two coats."}, None, OTHER_TARGET),
    # Python brings back the row that has the key of the values, and makes a new one where none has it.
    "the row of another boat": ({"item": {"title": "Oak", "count": 2}, "body": "Two coats."}, None, OTHER_TARGET),
    "the same values and text": ({"item": {"count": 2}, "body": "Two coats."}, None, None),
    "the same values": ({"item": {"count": 2}}, None, None),
    "another value": ({"item": {"count": 3}, "body": "Three coats."}, None, None),
    "no value and no text": ({"item": {}}, None, None),
    "a later day": ({"item": {"count": 3}, "effective_at": "2026-03-08"}, None, None),
    "a later day that dates nothing": ({"item": {"count": 2}, "effective_at": "2026-03-08"}, None, None),
    "a day before the first, for the value that it had": ({"item": {"count": 2}, "effective_at": "2026-02-01"}, None, None),
    "a value that stayed": ({"item": {}}, {"item": {"count": 2}}, UNASKED_VALUE),
    "a text that stayed": ({"item": {"count": 2}}, {"item": {"count": 2}, "body": "Two coats."}, ROW_BODY),
    "a value that is lost": ({"item": {"count": 2}}, {"item": {}}, VALUE_LOST),
    "a later day that is lost": ({"item": {"count": 3}, "effective_at": "2026-03-08"}, {"item": {"count": 3}}, ROW_TIME),
}


def test_a_row_that_was_taken_back_comes_back_as_its_request_says(stored, writer):  # noqa: F811
    """Catches an audit that takes a row that came back for one that was there, or that wants the values that it had, and a core
    that keeps them."""
    # Python takes no row back from a collection that shows each row on a page of its own.
    writer.create_collection(MOORINGS, sqlite_text().replace(CID, MOORINGS_ID), why="an invented collection", scaffold=False)
    expected = {}

    def left(command: str, reply: dict, says: str | None = None, **args: object) -> None:
        token = leave(stored, writer, command, reply, {"collection": MOORINGS, **args})
        if says:
            expected[token] = [says]

    for title, (asked, made, says) in RETURNS.items():
        asked, made = ({**said, "item": {"title": title, **said["item"]}} for said in (asked, made or asked))
        row = key_of(writer.append_record(MOORINGS_ID, item={"title": title, "count": 2}, body="Two coats.",
                                          effective_at="2026-03-01", why="an invented row"))
        if title == "a row that stood":
            left("add_record", update(writer, MOORINGS_ID, row, changes=made["item"])[1], says, **asked)
            rewrite(stored, writer, "audit_effects",
                    "effect = 'insert', effect_label = NULL WHERE item_key = ? AND version_before = 1", row)
            continue
        container, version = writer.current_guards(MOORINGS_ID, row)
        writer.retract_record(MOORINGS_ID, item_key=row, expected_container_hash=container, expected_item_version=version,
                              why="it left the quay")
        left("add_record", writer.append_record(MOORINGS_ID, item_key=row, why="it is back", **made), says, **asked)
    # A day before the row was taken back is one of the past for the row that came back too.
    later = (({"count": 8}, "edit_record", None, {}), ({"count": 9}, "add_record", OTHER_TARGET, {}),
             ({"count": 6}, "edit_record", None, {"effective_at": "2026-03-04"}), ({"count": 7}, "edit_record", None, {"effective_at": "2026-02-01"}))
    for changes, command, says, dated in later:
        version, reply = update(writer, MOORINGS_ID, row, changes=changes, **dated)
        left(command, reply, says, **dated, **({"record": page_ids.part_id(row, version), "changes": changes} if says is None else
                                               {"item": {"title": title, **changes}}))
    # Python takes no edit by an id from before a row was taken back, though the row has the same values again.
    item = {"title": "The skiff that came back", "count": 2}
    row = key_of(writer.append_record(MOORINGS_ID, item=item, why="an invented row"))
    container, version = writer.current_guards(MOORINGS_ID, row)
    writer.retract_record(MOORINGS_ID, item_key=row, expected_container_hash=container, expected_item_version=version, why="it left the quay")
    writer.append_record(MOORINGS_ID, item_key=row, item=item, why="it is back")
    for count, gone, says in ((3, version, OTHER_VERSION), (4, None, None)):
        now, reply = update(writer, MOORINGS_ID, row, changes={"count": count})
        left("edit_record", reply, says, record=page_ids.part_id(row, gone or now), changes={"count": count})
    # Nor one by the id of the very version that was taken back, which a core stores as a change of the row that is gone.
    item = {"title": "The skiff that is gone", "count": 2}
    row = key_of(writer.append_record(MOORINGS_ID, item=item, why="an invented row"))
    container, version = writer.current_guards(MOORINGS_ID, row)
    writer.retract_record(
        MOORINGS_ID, item_key=row, expected_container_hash=container, expected_item_version=version, why="it left the quay")
    left("edit_record", writer.append_record(MOORINGS_ID, item_key=row, item={**item, "count": 3}, why="an invented change"), OTHER_VERSION,
         record=page_ids.part_id(row, version), changes={"count": 3})
    rewrite(stored, writer, "audit_effects", "effect = 'update' WHERE item_key = ? AND version_before = 1 AND effect = 'insert'", row)
    assert judged(audited(stored)) == (expected, {}, len(RETURNS) + len(later) + 3)


def test_a_new_row_has_the_key_that_python_makes_of_its_values(stored, writer):  # noqa: F811
    """Catches a core that saves a row under a key of its own, so that Python finds no row of that name and saves it twice, or
    one that brings back a row for values that name none. An audit that wants a key where Python draws one blames a right save."""
    writer.create_collection(MOORINGS, sqlite_text().replace(CID, MOORINGS_ID).replace("natural_key: [title]", "natural_key: [title, count]"),
                             why="an invented collection", scaffold=False)
    writer.create_collection(PLANNING_PATH, planning_manifest(), why="an invented collection", scaffold=False)
    expected = {}
    gone = key_of(writer.append_record(MOORINGS_ID, item={"title": "Yew", "count": 1}, why="an invented row"))
    container, version = writer.current_guards(MOORINGS_ID, gone)
    writer.retract_record(MOORINGS_ID, item_key=gone, expected_container_hash=container, expected_item_version=version,
                          why="it left the quay")
    saves = (
        ("add_record", {"title": "Elm", "count": 1}, None, None), ("add_plan_item", {"title": "Elm"}, None, None),
        ("add_record", {"title": "Oak", "count": 1}, str(uuid.uuid4()), OTHER_TARGET),
        ("add_plan_item", {"title": "Oak"}, str(uuid.uuid4()), OTHER_TARGET),
        # Python draws a key where a part of the natural one has no value, and such a key is no row's that was there.
        ("add_record", {"title": "Ash"}, None, None), ("add_record", {"title": "Yew"}, gone, OTHER_TARGET))
    for command, item, key, says in saves:
        home, path = (PLANNING_ID, PLANNING_PATH) if "plan" in command else (MOORINGS_ID, MOORINGS)
        reply = writer.append_record(home, item=item, item_key=key, why="an invented row")
        token = leave(stored, writer, command, reply, {"collection": path, "item": item})
        if says:
            expected[token] = [says]
    assert judged(audited(stored)) == (expected, {}, len(saves))


def test_a_link_in_a_value_of_a_row_leads_where_its_request_said(stored, writer):  # noqa: F811
    """Catches a core that loses a link of a list, or names another page than Python's writer does, and an audit that takes a
    page by its title for a wrong one."""
    linked = manifest_text().replace(CID, MOORINGS_ID).replace(
        "    count: {type: integer}\n", "    count: {type: integer}\n    log: {type: link}\n    logs: {type: array, items: {type: link}}\n")
    writer.create_collection(MOORINGS, linked, why="an invented collection", scaffold=False)
    bell, gong = (str(uuid.UUID(int=number, version=4)) for number in (0x3a1, 0x3a2))
    for name, identity in (("Bell", bell), ("Gong", gong)):
        commit(writer, "create_note", f"Knowledge Base/Notes/{name}.md", page(LINES, KEPT.format(identity=identity).replace(
            "Bell log", f"The {name.lower()} log").replace("- Gong", "- Loud one")))
        # Python's writer reads the identity of a page from its file.
        (stored / f"Knowledge Base/Notes/{name}.md").write_bytes(
            rows(stored, "SELECT CAST(body AS BLOB) FROM store_pages WHERE path = ?", f"Knowledge Base/Notes/{name}.md")[0][0])
    time.sleep(1.1)  # the trail of the pages counts in seconds
    bell, gong = (memory_refs.memory_ref(identity) for identity in (bell, gong))
    expected, tokens = {}, []
    for asked, saved, says in (
        ("[[Bell]]", bell, None), ("Bell|the log", bell, None), (["[[Bell]]", gong], [bell, gong], None),
        ("[[Bell]]", gong, VALUE_CHANGED), (bell, gong, VALUE_CHANGED), ("Nowhere", gong, VALUE_CHANGED),
        ("[[Bell#Oak]]", bell, VALUE_CHANGED), ("[[Bell]]", "[[Gong]]", VALUE_CHANGED),
        (["[[Bell]]", "[[Gong]]"], [bell], VALUE_CHANGED), (["[[Bell]]", "[[Gong]]"], [gong, bell], VALUE_CHANGED),
        ("The bell log", bell, LINKED_VALUE), ([bell, "The gong log"], [bell, gong], LINKED_VALUE),
        # What Python's own writer makes of a value is never blamed.
        *((asked, asked, None) for asked in (
            "[[Bell]]", "Bell", "bell", "Bell|the log", "Notes/Bell", "[[Knowledge Base/Notes/Bell]]", "Knowledge Base/Notes/Bell.md",
            "The bell log", "[[The bell log]]", "Nowhere", "[[Nowhere/Bell]]", "[[Bell#Oak]]", "https://example.org/bell", bell,
            ["Gong", "Nowhere", "Gong"])),
    ):
        name = "logs" if isinstance(asked, list) else "log"
        title = f"Boat {len(tokens)}"
        with request_scope(owner_principal()):
            row = writer.append_record(MOORINGS_ID, item={"title": title, name: saved}, why="an invented row")
        tokens.append(leave(stored, writer, "add_record", row, {"collection": MOORINGS, "item": {"title": title, name: asked}}))
        if says == VALUE_CHANGED:
            expected[tokens[-1]] = [says]
    left = [typed_storage.version_values(writer.connection, row, 1)[0] for row, in writer.connection.execute(
        "SELECT row_id FROM item_rows WHERE collection_id = ? ORDER BY row_id", (MOORINGS_ID,))]
    # It found the page by its path, its file name in any spelling and its title, and left the rest as it was.
    assert [each.get("log") or each.get("logs") for each in left[-15:]] == context_refs.stored_values([
        *[bell] * 9, "Nowhere", "[[Nowhere/Bell]]", "[[Bell#Oak]]", "https://example.org/bell", bell, [gong, "Nowhere", gong]])
    made = audited(stored)
    assert judged(made) == (expected, {}, len(tokens))
    assert made["commands"]["add_record"]["asked"]["unjudged"] == {LINKED_VALUE: 5}  # by a title, or a name in another spelling
