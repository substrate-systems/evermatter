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

from evermatter import command_surface, request_budget, write_intake, write_intake_redeem
from evermatter.cli_ops import OpError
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


def refuse_the_answer(monkeypatch):
    """A check that runs after the redeem returned refuses its reply, with a refusal that names no commit."""

    def refuse(*args, **kwargs):
        raise ownership.unavailable()

    monkeypatch.setattr(egress, "released_item_count", refuse)


def test_a_refused_check_after_the_save_still_answers_that_it_was_saved(service, ask, kept, monkeypatch):
    refuse_the_answer(monkeypatch)

    reply = ask("review.redeem_save", ref=kept)

    assert state(service.root) == [("applied", None)]
    assert "error" not in reply, reply["error"]
    assert reply["user_summary"].startswith("Saved.")
    assert reply["redeemed"] == {"ref": kept, "state": "applied"}


def test_a_correction_that_was_not_saved_is_not_answered_as_saved(service, ask, kept, monkeypatch):
    """The kept save landed earlier, so its state says "applied" while this correction was not written."""
    ask("review.redeem_save", ref=kept)
    correction = {"manifest_text": PLAN["manifest_text"].replace("title: Studio", "title: Workshop")}
    told = ask("review.redeem_save", ref=kept, overrides=correction)
    refuse_the_answer(monkeypatch)

    reply = ask("review.redeem_save", ref=kept, overrides=correction)

    assert reply["user_summary"].startswith("This correction was not saved now")
    assert {name: reply[name] for name in ("user_summary", "mutated", "next_step", "redeemed")} == {
        name: told[name] for name in ("user_summary", "mutated", "next_step", "redeemed")}


@pytest.mark.parametrize("result", [
    # A correction to another target can have landed while the kept save itself stays kept.
    {"user_summary": "Saved a private title", "mutated": True, "redeemed": {"ref": "r", "state": "kept"}},
    {"user_summary": "Saved a part", "committed": True, "redeemed": {"ref": "r", "state": "failed"}},
    None,
], ids=["another target", "a part", "no result"])
def test_an_end_that_does_not_settle_the_save_answers_that_it_is_not_known(result):
    with pytest.raises(OpError) as refused:
        write_intake_redeem.answer_after_refusal("r", result, ownership.unavailable())

    assert refused.value.code == "MUTATION_OUTCOME_UNKNOWN"
    assert refused.value.details["committed"] is None and "private title" not in str(refused.value.details)


def test_a_refused_check_keeps_the_outcome_unknown_that_the_redeem_itself_reported(service, ask, kept, monkeypatch):
    finish = write_intake_redeem._finish

    def unsettled(*args, **kwargs):
        finish(*args, **kwargs)
        raise write_intake_redeem._settlement_pending(None)

    def refuse(self):
        self.finished = True
        raise ownership.unavailable()

    monkeypatch.setattr(write_intake_redeem, "_finish", unsettled)
    monkeypatch.setattr(ownership.ReadScope, "finish", refuse)

    error = ask("review.redeem_save", ref=kept)["error"]

    assert lists(service.root, PLAN["manifest_path"]) == 1
    assert error["code"] == "MUTATION_OUTCOME_UNKNOWN"
    assert "Nothing was saved" not in error["message"]
    assert "Whether it was saved is not known yet." in error["message"]
    assert "Do not send this save again yet." in error["message"] and "retry" not in error


@pytest.mark.parametrize("fault", [request_budget.ReadBudgetExhausted, ownership.unavailable],
                         ids=["out of time", "refused"])
def test_a_reply_that_the_tool_itself_cannot_finish_never_says_that_nothing_was_saved(
        service, ask, kept, monkeypatch, fault):
    def stop(*args, **kwargs):
        raise fault()

    monkeypatch.setattr(command_surface, "with_disk_warning", stop)

    error = ask("review.redeem_save", ref=kept)["error"]

    assert state(service.root) == [("applied", None)]
    assert "Nothing was saved" not in error["message"] and "not known" in error["message"], error
