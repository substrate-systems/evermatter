"""The daily audit judges a save of the core by what its request asked for: which fault it sees, and what it leaves alone.

The store's own writer stands in for the core, as in `test_save_audit`. `write_conformance.planted` plants the same faults in
the saves that the core itself makes.
"""

from __future__ import annotations

import json
import uuid

import pytest
from test_collection_store_writer import CID, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import MOORINGS, MOORINGS_ID, audited, commit, core_save, leave
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import compiled_history, memory_refs
from evermatter.save_audit_asked import (
    ASKED_TEXT,
    EARLIER_TEXT,
    OTHER_VALUE,
    REPLACED_TEXT,
    ROW_BODY,
    VALUE_CHANGED,
    VALUE_LOST,
)

pytestmark = pytest.mark.timeout(600)

LINES = ("The first bell rang.", "The second bell rang.", "- [finding] Hemp rots.")
FIRST, SECOND, HEMP = LINES
ROPE = "- [finding] Rope holds. ^rope"
REMARK = {"category": "finding", "text": "Rope holds."}
SWAP = {"action": "replace_text", "old_text": "second bell", "new_text": "third bell"}
THIRD = "The third bell rang."
NOTE = {"title": "Bell log", "content": "\n\n".join(LINES)}

#: By case: the command, its request, the lines that it left of the page with `LINES`, and what the audit says.
PAGES = {
    "a remark": ("add_observation", REMARK, (*LINES, ROPE), None),
    "a line lost": ("add_observation", REMARK, (FIRST, HEMP, ROPE), EARLIER_TEXT),
    "a line moved": ("add_observation", REMARK, (SECOND, FIRST, HEMP, ROPE), EARLIER_TEXT),
    "a word of the remark changed": ("add_observation", REMARK, (*LINES, "- [finding] Rope helps. ^rope"), ASKED_TEXT),
    "a remark with a link": (
        "add_observation", {**REMARK, "text": "See [[Rope log]]."}, (*LINES, "- [finding] See [[Notes/Rope log]]."), None),
    "a word replaced": ("edit_note", SWAP, (FIRST, THIRD, HEMP), None),
    "a word replaced and another line changed": ("edit_note", SWAP, ("The first bell rings.", THIRD, HEMP), REPLACED_TEXT),
    "a word replaced twice": ("edit_note", {**SWAP, "old_text": "bell", "new_text": "gong"}, LINES, "matched_by_title"),
    "a tag": ("edit_note", {"action": "set_tags", "tags": ["quay"]}, LINES, "no_rule_for_set_tags"),
    "a note": ("create_note", NOTE, LINES, None),
    "a note without a line": ("create_note", NOTE, (FIRST, HEMP), ASKED_TEXT),
}


def page(lines: tuple[str, ...], identity: str) -> bytes:
    text = "\n\n".join(lines)
    return f"---\ntitle: Bell log\ntype: note\nexomem_id: {identity}\n---\n# Bell log\n\n{text}\n".encode()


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
    expected, unchecked = {}, {}
    for number, (command, args, lines, says) in enumerate(PAGES.values()):
        path, identity = f"Knowledge Base/Notes/Bell {number}.md", str(uuid.UUID(int=number + 1, version=4))
        if command != "create_note":
            commit(writer, "create_note", path, page(LINES, identity))
        token = core_save(stored, writer, command, path, page(lines, identity), args=args)
        if says and ":" in says:
            expected[token] = [says]
        elif says:
            unchecked[says] = unchecked.get(says, 0) + 1
    assert judged(audited(stored)) == (expected, unchecked, len(PAGES) - sum(unchecked.values()))


def test_the_text_of_a_save_is_judged_after_a_later_one_replaced_it(stored, writer):  # noqa: F811
    """Catches a fault that nobody sees because the page was changed again on the same day."""
    lost, after = (FIRST, HEMP, ROPE), (FIRST, HEMP, ROPE, "A later line.")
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
