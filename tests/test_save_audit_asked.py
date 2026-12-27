"""The daily audit judges a save of the core by what its request asked for: which fault it sees, and what it leaves alone.

The store's own writer stands in for the core, as in `test_save_audit`. `write_conformance.planted` plants the same faults in
the saves that the core itself makes.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter

import pytest
from test_collection_store_writer import CID, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import MOORINGS, MOORINGS_ID, audited, commit, core_save, leave
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import compiled_history, memory_refs
from evermatter import vault as vault_text
from evermatter.save_audit import JUDGED
from evermatter.save_audit_asked import (
    ASKED_FORM,
    ASKED_TEXT,
    BLANK_LINES,
    EARLIER_TEXT,
    ELSEWHERE,
    OTHER_VALUE,
    REPLACED_TEXT,
    ROW_BODY,
    UNASKED_TEXT,
    VALUE_CHANGED,
    VALUE_LOST,
    Asked,
)

pytestmark = pytest.mark.timeout(600)

LINES = ("The first bell rang.", "The second bell rang.", "- [finding] Hemp rots.")
FIRST, SECOND, HEMP = LINES
SECTION = "## Observations"
ROPE = "- [finding] Rope holds. ^rope"
REMARK = {"category": "finding", "text": "Rope holds.", "anchor": "rope"}
SWAP = {"action": "replace_text", "old_text": "second bell", "new_text": "third bell"}
THIRD = "The third bell rang."
NOTE = {"title": "Bell log", "content": "\n\n".join(LINES)}
RECAP = {"subject": "Bell log", "summary": "The bells.", "worked_on": ["The first bell."],
         "decided": ["Ring at noon.", "Use hemp."]}
RECAP_LINES = ("## Capture", "### Worked on", "- The first bell.", "### Decided", "- Ring at noon.\n- Use hemp.")
#: A page with a section of observations and another one below it.
SECTIONS = (FIRST, SECTION, HEMP, "## Log", SECOND)
CLAIM = "## Decision\n- category: finding\n- id: rope\n- tags: quay\n\nRope holds."
DATED = "### Record\n- category: finding\n- id: rope\n- as_of: 2026-01-02\n\nRope holds."

#: By case: the command, its request, the lines that it left, what the audit says, and the page before when it had other
#: lines than `LINES`. Lines in one text stand there as they are written, without a heading or blank lines of their own.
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
    "a word replaced and another line changed": ("edit_note", SWAP, ("The first bell rings.", THIRD, HEMP), REPLACED_TEXT),
    "a word replaced twice": ("edit_note", {**SWAP, "old_text": "bell", "new_text": "gong"}, LINES, "matched_by_title"),
    "a tag": ("edit_note", {"action": "set_tags", "tags": ["quay"]}, LINES, "no_rule_for_set_tags"),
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
    "a note for another with a line twice": ("supersede_note", NOTE, (*LINES, HEMP), UNASKED_TEXT, ()),
    "a recap": ("save_episode", RECAP, RECAP_LINES, None, ()),
    "a recap once more": ("save_episode", RECAP, RECAP_LINES, None),
    "a recap with a line of the one before": ("save_episode", RECAP, (*RECAP_LINES, HEMP), UNASKED_TEXT),
    "a recap with a decision under another heading": (
        "save_episode", RECAP, (*RECAP_LINES[:2], "- The first bell.\n- Ring at noon.", "### Decided", "- Use hemp."),
        ELSEWHERE, ()),
    "a recap without a heading": ("save_episode", RECAP, (*RECAP_LINES[:3], RECAP_LINES[4]), ASKED_TEXT, ()),
}
#: How many saves have a part that no rule reads, by reason.
UNJUDGED = {"linked_text": 4, "replaced_note_unknown": 1}


def page(lines: tuple[str, ...] | str, identity: str) -> bytes:
    text = lines if isinstance(lines, str) else "\n\n".join(("# Bell log", *lines))
    whole = f"---\ntitle: Bell log\ntype: note\nexomem_id: {identity}\n---\n{text}\n"
    return (vault_text.with_newline(whole, "\r\n") if "\r" in text else whole).encode()


def judged(made: dict) -> tuple[dict[str, list[str]], dict[str, int], int]:
    """The classes by token, the saves that no rule settled by reason, and how many saves were judged."""
    unchecked: dict[str, int] = {}
    asked = [checks["asked"] for checks in made["commands"].values()]
    for found in asked:
        for reason, count in found["unchecked"].items():
            unchecked[reason] = unchecked.get(reason, 0) + count
    print(json.dumps(made["commands"], indent=1))
    different = {each["token"]: list(each["classes"]) for each in made["examples"] if each["check"] == "asked"}
    return different, unchecked, sum(found["checked"] for found in asked)


def test_the_text_that_a_save_left_is_judged_by_its_request(stored, writer):  # noqa: F811
    """Catches a core that loses, moves or changes a line and answers that all is well, and an audit that blames a right
    save, or one that it cannot judge."""
    expected, unchecked, case_of = {}, {}, {}
    for number, (case, (command, args, lines, says, *before)) in enumerate(PAGES.items()):
        path, identity = f"Knowledge Base/Notes/Bell {number}.md", str(uuid.UUID(int=number + 1, version=4))
        if (earlier := before[0] if before else LINES) and command != "create_note":
            commit(writer, "create_note", path, page(earlier, identity))
        token = core_save(stored, writer, command, path, page(lines, identity), args=args)
        case_of[token] = case
        if says and ":" in says:
            expected[case] = [says]
        elif says:
            unchecked[says] = unchecked.get(says, 0) + 1
    made = audited(stored)
    different, *counts = judged(made)
    assert {case_of[token]: classes for token, classes in different.items()} == expected
    assert counts == [unchecked, len(PAGES) - sum(unchecked.values())]
    unjudged: Counter[str] = sum((Counter(checks["asked"]["unjudged"]) for checks in made["commands"].values()), Counter())
    assert unjudged == UNJUDGED


def test_the_status_names_each_command_that_has_a_rule():
    """Catches a command that the status calls judged and the audit counts as unchecked, and the other way round."""
    assert Asked(None, None, (), None)._rules.keys() == JUDGED.keys()


def test_a_page_with_other_line_ends_is_never_blamed_or_called_judged(stored, writer):  # noqa: F811
    """Catches an audit that blames a right save of a page from an editor with CR line ends, or that reads past them."""
    path, identity, before = "Knowledge Base/Notes/Gong.md", str(uuid.UUID(int=90, version=4)), f"# Bell log\r\n\r\n{FIRST}"
    commit(writer, "create_note", path, page(before, identity))
    after = f"{before}\r\n\r\n{SECTION}\r\n\r\n{ROPE}"
    core_save(stored, writer, "add_observation", path, page(after, identity), args=REMARK)
    made = audited(stored)
    assert judged(made) == ({}, {}, 1)
    assert made["commands"]["add_observation"]["asked"]["unjudged"] == {"line_ends": 1}


def test_the_text_of_a_save_is_judged_after_a_later_one_replaced_it(stored, writer):  # noqa: F811
    """Catches a fault that nobody sees because the page was changed again on the same day."""
    lost, after = (FIRST, HEMP, SECTION, ROPE), (FIRST, HEMP, SECTION, ROPE, "A later line.")
    paths = [f"Knowledge Base/Notes/Gong {number}.md" for number in range(3)]
    identities = [str(uuid.UUID(int=number + 50, version=4)) for number in range(3)]
    tokens = []
    for path, identity in zip(paths, identities, strict=True):
        commit(writer, "create_note", path, page(LINES, identity))
        tokens.append(core_save(stored, writer, "add_observation", path, page(lost, identity), args=REMARK))
    # The next save of the core keeps the text in its journal, one of Python in the page's history, and the last nowhere.
    core_save(stored, writer, "edit_note", paths[0], page(after, identities[0]), args={"action": "append"})
    folder = compiled_history.history_dir(memory_refs.memory_ref(identities[1]))
    commit(writer, "edit_note", f"{folder}/20300101T000000000000Z-00000000.json",
           json.dumps({"prior": {"source": page(lost, identities[1]).decode()}}).encode())
    for number in (1, 2):
        commit(writer, "edit_note", paths[number], page(after, identities[number]))
    assert judged(audited(stored)) == (
        {token: [EARLIER_TEXT] for token in tokens[:2]}, {"no_rule_for_append": 1, "changed_since": 1}, 2)


def test_the_values_that_a_save_left_are_judged_by_its_request(stored, writer):  # noqa: F811
    """Catches a core that drops a value, stores another one, or changes a field that nobody named."""
    writer.create_collection(MOORINGS, manifest_text().replace(CID, MOORINGS_ID), why="an invented collection", scaffold=False)
    expected = {}

    def key() -> str:
        return str(uuid.uuid4())

    for args, item, says in (
        ({"item": {"title": "Pilot boat", "count": 2}}, {"title": "Pilot boat", "count": 2}, None),
        ({"item": {"title": "Ferry", "count": 2}}, {"title": "Ferry"}, VALUE_LOST),
        ({"item": {"title": "Tender", "count": 2}}, {"title": "Tender", "count": 3}, VALUE_CHANGED),
        ({"item": {"title": "Barge"}, "body": "Moored at the quay."}, {"title": "Barge"}, ROW_BODY),
    ):
        token = leave(stored, writer, "add_record", writer.append_record(
            MOORINGS_ID, item=item, item_key=key(), why="an invented row"), args)
        if says:
            expected[token] = [says]
    for changes, says in (({"count": 5}, None), ({"count": 5, "title": "Another boat"}, OTHER_VALUE)):
        row = key()
        writer.append_record(MOORINGS_ID, item={"title": f"Boat {row}", "count": 1}, item_key=row, why="an invented row")
        container, version = writer.current_guards(MOORINGS_ID, row)
        token = leave(stored, writer, "edit_record", writer.update_record(
            MOORINGS_ID, item_key=row, changes=changes, expected_container_hash=container, expected_item_version=version,
            why="an invented change"), {"changes": {"count": 5}})
        if says:
            expected[token] = [says]
    assert judged(audited(stored)) == (expected, {}, 6)
