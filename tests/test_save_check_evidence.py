"""What the check of a save says where the evidence that the save core itself has to leave is missing or wrong.

The core keeps the text of each page that it replaces on the disk before it commits, and writes one row for one request. A
check that calls a save without that evidence "not judged" leaves the switch of a wrong command on.
"""

from __future__ import annotations

import json

import pytest
from test_collection_store_writer import CID, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import MOORINGS, MOORINGS_ID, body, commit, core_save, leave
from test_save_audit_asked import SWAP
from test_save_check import checked, edited, replacement, states, switched_on  # noqa: F401
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import save_audit
from evermatter.save_audit_pages import EARLIER_MISSTATED, EARLIER_UNSAID
from evermatter.save_audit_row import NOT_ONE_ROW

LETTER = "Knowledge Base/Sources/Letter from the keeper.md"


def with_pages(root, token: str, change) -> None:
    """Give the journal of the save ``token`` the lines that ``change`` makes of each page that it names."""
    journal = save_audit.journals_of(root) / f"{token}.jsonl"
    request, *pages = [json.loads(line) for line in journal.read_text("utf-8").split("\n") if line]
    assert pages, "the save replaced no page, so this changes nothing"
    left = [request, *(made for page in pages if (made := change(page)) is not None)]
    journal.write_text("".join(json.dumps(line) + "\n" for line in left), "utf-8")


def asked_of(told: dict) -> list[tuple[str, list[str]]]:
    return [(each["token"], each["classes"]) for each in told["differences"] if each["check"] == "asked"]


@pytest.mark.parametrize("make", [edited, replacement], ids=["an edit", "a replacement"])
def test_a_save_that_kept_no_earlier_text_is_a_fault(stored, writer, make):  # noqa: F811
    """Catches a core that makes a new page where it was to change one, or that saves before it kept what it replaced."""
    token, _path = make(stored, writer)
    with_pages(stored, token, lambda _page: None)
    told = checked(stored)
    assert asked_of(told) == [(token, [EARLIER_UNSAID])]
    assert states()[{edited: "edit_note", replacement: "supersede_note"}[make]] == "off"


@pytest.mark.parametrize("make", [edited, replacement], ids=["an edit", "a replacement"])
def test_a_save_that_kept_another_earlier_text_is_a_fault(stored, writer, make):  # noqa: F811
    """Catches a core that keeps a text which the page never had, so that nobody can put the right one back from there."""
    token, _path = make(stored, writer)
    with_pages(stored, token, lambda page: {**page, "body": page["body"] + "Another line.\n"})
    told = checked(stored)
    (found, classes), = asked_of(told)
    assert found == token and EARLIER_MISSTATED in classes
    assert states()[{edited: "edit_note", replacement: "supersede_note"}[make]] == "off"


def test_an_earlier_text_that_the_store_has_no_entry_for_stays_unproved(stored, writer):  # noqa: F811
    """Catches a check that blames a save for a page which the store took over with a vault of files, without an entry of it."""
    core_save(stored, writer, "edit_note", ALPHA, body("Alpha", "The keeper logs the tide."), args=SWAP)
    told = checked(stored)
    assert asked_of(told) == [] and states()["edit_note"] == "on"
    assert told["commands"]["edit_note"]["asked"]["unchecked"] == {"earlier_text_unproved": 1}


def test_a_save_that_wrote_two_rows_for_one_request_is_a_fault(stored, writer):  # noqa: F811
    """Catches a core that saves a second row beside the right one, which the receipt names and nobody asked for."""
    writer.create_collection(MOORINGS, manifest_text().replace(CID, MOORINGS_ID), why="an invented collection", scaffold=False)
    commit(writer, "a capture", LETTER, body("Letter from the keeper", "Two boats lie at the quay."))  # what the rows rest on
    items = [{"title": title} for title in ("The pilot boat", "The ferry")]
    reply = writer.bulk_upsert_records(MOORINGS_ID, rows=[{"item": item} for item in items], why="two invented rows", source=LETTER,
                                       expected_container_hash=writer.current_guards(MOORINGS_ID)[0])
    assert reply["committed"] and reply["counts"]["inserted"] == 2, reply
    leaf = {"affected_paths": [MOORINGS], "audit_correlation": reply["rows"][0]["transition_id"]}
    token = leave(stored, writer, "add_record", leaf, {"collection": MOORINGS, "item": items[0]})
    told = checked(stored)
    assert asked_of(told) == [(token, [NOT_ONE_ROW])] and states()["add_record"] == "off"
