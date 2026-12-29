"""What Evermatter answers about a kept save that was sent again agrees with what happened to that save."""

import asyncio
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from conftest import FIXTURE_VAULT
from test_agenda import dated_plan
from test_collection_store_service import DAILY_PATH, DAILY_TEXT, RELEASE_PLAN_ID
from test_collection_store_service import service as service
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID
from test_write_intake import _mcp_server

from evermatter import write_intake
from evermatter.collection_store import admission, connection, ownership
from evermatter.governance import egress
from evermatter.governance.principal import local_owner_principal, request_scope

pytestmark = pytest.mark.timeout(300)

RECORDS = {"manifest_path": DAILY_PATH, "manifest_text": DAILY_TEXT, "why": "Keep a daily log"}
PLAN = {
    "manifest_path": "Knowledge Base/Planning/Studio/_collection.md",
    "manifest_text": sqlite_text(dated_plan()).replace(CID, RELEASE_PLAN_ID).replace("title: Work", "title: Studio"),
    "why": "Keep track of studio jobs",
}


@pytest.fixture
def ask(service, monkeypatch, tmp_path):
    """Call `manage_memory` as the owner does, and read the reply that an agent reads."""
    schema = Path("Knowledge Base/_Schema")
    shutil.copytree(FIXTURE_VAULT / schema, service.root / schema, dirs_exist_ok=True)
    server = _mcp_server(monkeypatch, tmp_path)

    def call(operation, **arguments):
        with request_scope(local_owner_principal(surface="mcp")):
            result = asyncio.run(server.call_tool(
                "manage_memory", {"operation": operation, "arguments": arguments}, run_middleware=True))
        return result.structured_content or json.loads(result.content[0].text)

    return call


@pytest.fixture(params=[("plans.create", PLAN)], ids=["a plan list"])
def kept(ask, monkeypatch, request):
    """The reference of a new list that was refused because another new list was still being set up."""
    create = admission.create_new

    def busy(*args, **kwargs):
        raise connection.busy("another collection's create is finishing its publication, so this create saved nothing",
                              lead="Another collection is still being set up, so nothing was saved")

    monkeypatch.setattr(admission, "create_new", busy)
    operation, arguments = request.param
    refused = ask(operation, **arguments)["error"]
    monkeypatch.setattr(admission, "create_new", create)
    assert refused["code"] == "COLLECTION_STORE_BUSY"
    return refused["kept"]["ref"]


def lists(root, path):
    """How many lists the store holds at `path`."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute("SELECT COUNT(*) FROM collections WHERE manifest_path = ?", (path,)).fetchone()[0]


def state(root):
    with sqlite3.connect(write_intake.store_path(root)) as conn:
        return conn.execute("SELECT state, error_code FROM intake").fetchall()


@pytest.mark.parametrize("kept, path", [
    (("plans.create", PLAN), PLAN["manifest_path"]), (("records.create", RECORDS), RECORDS["manifest_path"]),
], indirect=["kept"], ids=["a plan list", "a records list"])
def test_a_new_list_that_lands_when_sent_again_is_answered_as_saved(service, ask, kept, path):
    """The list was created, and the answer said that nothing was saved: the check of the answer took the list
    that this very call had created for a change from outside."""
    reply = ask("review.redeem_save", ref=kept)

    assert lists(service.root, path) == 1
    assert state(service.root) == [("applied", None)]
    assert "error" not in reply, reply["error"]
    assert reply["redeemed"] == {"ref": kept, "state": "applied"}
    assert "reply_recorded" not in reply  # the save's own reply, not the short one of a lost reply

    # An assistant that sends it once more hears that it is there, and creates nothing.
    again = ask("review.redeem_save", ref=kept)
    assert "error" not in again and again["redeemed"]["state"] == "applied"
    assert lists(service.root, path) == 1


def refuse_the_answer(monkeypatch, then=lambda: None):
    """A check that runs after the redeem returned refuses its reply, with a refusal that names no commit."""

    def refuse(*args, **kwargs):
        then()
        raise ownership.unavailable()

    monkeypatch.setattr(egress, "released_item_count", refuse)


def test_a_refused_check_after_the_save_answers_from_the_state_of_the_kept_save(service, ask, kept, monkeypatch):
    refuse_the_answer(monkeypatch)

    reply = ask("review.redeem_save", ref=kept)

    assert state(service.root) == [("applied", None)]
    assert "error" not in reply, reply["error"]
    assert reply["user_summary"].startswith("Saved")
    assert (reply["committed"], reply["redeemed"]) == (True, {"ref": kept, "state": "applied"})


def test_an_answer_whose_state_cannot_be_read_says_so_and_offers_no_second_send(service, ask, kept, monkeypatch):
    opened, unreadable = write_intake._store, []

    def store(vault_root, *, mode, **kwargs):
        if mode == "read" and unreadable:
            unreadable.pop()
            raise sqlite3.OperationalError("disk I/O error")
        return opened(vault_root, mode=mode, **kwargs)

    monkeypatch.setattr(write_intake, "_store", store)
    refuse_the_answer(monkeypatch, then=lambda: unreadable.append(True))

    error = ask("review.redeem_save", ref=kept)["error"]

    assert state(service.root) == [("applied", None)] and not unreadable
    assert error["code"] == "MUTATION_OUTCOME_UNKNOWN"
    assert "Nothing was saved" not in error["message"]
    assert "Whether it was saved is not known yet." in error["message"]
    assert "Do not send this save again yet." in error["message"] and "review.queued_write" in error["message"]
    assert "retry" not in error
