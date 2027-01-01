"""An add that holds a day is saved on the first call, without the planning values that alone would refuse it.

An agent that heard "on Monday the 4th" sent the day with a status or a horizon that did not fit, the add was refused,
and some agents stopped there: the day was lost over a value that the person never spoke of.
"""

from __future__ import annotations

import itertools
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from lifecycle_fixtures import PLANNING_PATH, initiative_ref, seed_vault
from test_agenda import CID, key
from test_agenda import (
    vault as store_vault,  # noqa: F401 - a store plan that declares its window and its deadline
)
from test_automatic_collection import WHY
from test_automatic_collection import file_vault as file_vault  # noqa: F401 - the fixture, by name
from test_collection_store_service import call
from test_plan_window_fields import PLAN, create_plan, declared
from test_planning_mutation import _manifest as planning_manifest
from test_vocabulary_registries import _served
from test_write_intake import _hold_and_queue, _send, _wait_for_state
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_no_loss import _command

from evermatter import (
    mutation_terminal,
    planning,
    planning_values,
    request_budget,
    structured_collections,
    write_intake,
    write_intake_access,
    write_intake_redeem,
    write_intake_sweep,
    write_intake_unknown,
)
from evermatter import plan_memory as plans
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import local_owner_principal
from evermatter.plan_memory import plan_memory

TITLE = "Ring the plasterer"
DAY = {"window_start": "2027-01-04", "window_end": "2027-01-04"}
HORIZONS = "week, month, quarter, year, multi-year"
COMMITTED = {"kind": "work-item", "status": "planned", "commitment": "committed"}
#: The three calls that agents sent, what is stored of their state, and what the reply says.
SENT = [
    ({**COMMITTED, "horizon": "now", **DAY}, ("candidate", "committed", "inbox"),
     f"Saved with its day. 'planned' and 'now' were left out: status planned needs horizon {HORIZONS}, and a parent item"),
    ({**COMMITTED, "horizon": "inbox", **DAY}, ("candidate", "committed", "inbox"),
     f"Saved with its day. 'planned' was left out: status planned needs horizon {HORIZONS}, and a parent item"),
    ({"status": "planned", "window_end": "2027-01-04"}, ("candidate", "uncommitted", "inbox"),
     "Saved with its day. 'planned' was left out: status planned needs commitment considering or committed "
     f"and horizon {HORIZONS}"),
]


def add(vault, collection=PLAN, **item):
    return plan_memory(vault, "add", collection=collection, item={"title": TITLE, **item}, why=WHY)


def rows(vault, collection=PLAN):
    return plan_memory(vault, "query", collection=collection)["rows"]


def state(row):
    return row["status"], row["commitment"], row["horizon"]


@pytest.mark.parametrize(("item", "stored", "said"), SENT)
def test_the_three_calls_are_saved_with_their_day(file_vault, item, stored, said):
    """Each was refused whole, so the person's day was kept nowhere."""
    create_plan(file_vault)

    reply = call(file_vault, "plan_memory", action="add", collection=PLAN, why=WHY, item={"title": TITLE, **item})

    (row,) = rows(file_vault)
    assert state(row) == stored
    assert row["window_end"] == "2027-01-04"
    assert reply["planning_left_out"] == said
    assert said in reply["user_summary"]


@pytest.mark.parametrize(("item", "stored", "said"), SENT)
def test_a_store_plan_saves_them_too_and_the_busy_check_agrees(store_vault, item, stored, said):  # noqa: F811
    """A busy save is refused at the call from a copy of the rules, which must take what the writer takes."""
    root, writer = store_vault
    arguments = {"action": "add", "collection": CID, "item": {"title": TITLE, **item}, "why": WHY}
    with preview_store(root, writer.handle):
        assert plans.value_refusal(root, arguments, request_budget.RequestBudget(seconds=30)) is None
        reply = add(root, CID, **item)
        (row,) = rows(root, CID)
    assert (state(row), reply["planning_left_out"]) == (stored, said)


@pytest.mark.parametrize(("item", "stored", "said"), SENT)
@pytest.mark.parametrize("title", [TITLE, "Return the library's atlas", "Sing at the choir's rehearsal"])
def test_the_busy_check_of_a_file_plan_agrees_with_its_save(file_vault, title, item, stored, said):
    create_plan(file_vault)
    sent = {"title": title, **item}
    arguments = {"action": "add", "collection": PLAN, "item": sent, "why": WHY}

    assert plans.value_refusal(file_vault, arguments, request_budget.RequestBudget(seconds=30)) is None

    reply = plan_memory(file_vault, "add", collection=PLAN, item=sent, why=WHY)
    (row,) = rows(file_vault)
    assert (row["title"], state(row), reply["planning_left_out"]) == (title, stored, said)


def test_a_thing_that_ends_keeps_both_days_without_the_state_that_does_not_fit(file_vault):
    """A voucher sent as planned work: the day to act by and the last day both stand, and the reply says both things."""
    create_plan(file_vault)
    sent = {"title": "Use the pottery voucher", "status": "planned", "window_end": "2027-02-01", "last_day": "2027-02-20"}
    arguments = {"action": "add", "collection": PLAN, "item": sent, "why": WHY}

    assert plans.value_refusal(file_vault, arguments, request_budget.RequestBudget(seconds=30)) is None
    summary = call(file_vault, "plan_memory", **arguments)["user_summary"]

    (row,) = rows(file_vault)
    assert (row["window_end"], row["last_day"], row["status"]) == ("2027-02-01", "2027-02-20", "candidate")
    assert "'planned' was left out" in summary
    assert "the last day is 2027-02-20" in summary


def test_a_left_out_value_with_a_comma_is_quoted_as_it_was_sent(file_vault):
    create_plan(file_vault)
    said = add(file_vault, status="planned", horizon="this week, maybe", **DAY)["planning_left_out"]
    assert said.startswith("Saved with its day. 'planned' and 'this week, maybe' were left out: ")


def test_a_due_day_counts_as_a_day(store_vault):  # noqa: F811
    root, writer = store_vault
    with preview_store(root, writer.handle):
        add(root, CID, status="planned", deadline="2027-01-04")
        (row,) = rows(root, CID)
    assert (row["deadline"], row["status"]) == ("2027-01-04", "candidate")


def test_a_plan_item_whose_parent_exists_is_saved_as_sent(tmp_path, monkeypatch):
    """A state that fits is kept whole, and the reply says nothing of it."""
    vault, served = _served(tmp_path, monkeypatch)
    seed_vault(vault)

    added = served("add_plan_item", {"collection": PLANNING_PATH, "why": WHY, "item": {
        "title": TITLE, **COMMITTED, "horizon": "week", "parent": initiative_ref(vault), **DAY}})

    assert "error" not in added, added
    assert "planning_left_out" not in added
    listed = served("plan_memory", {"action": "query", "collection": PLANNING_PATH})["rows"]
    (row,) = [row for row in listed if row["title"] == TITLE]
    assert state(row) == ("planned", "committed", "week")


@pytest.mark.parametrize(("item", "stored", "said"), [
    # The horizon goes before the status: a finished item stays finished.
    ({"status": "completed", "commitment": "committed", "horizon": "week"}, ("completed", "committed", "inbox"),
     "'week' was left out: it needs a parent item"),
    ({"status": "waiting", "commitment": "committed", "horizon": "now"}, ("waiting", "committed", "inbox"),
     f"'now' was left out: horizon must be one of: inbox, {HORIZONS}; outside the inbox the item also needs a parent item"),
    ({"horizon": "week"}, ("candidate", "uncommitted", "inbox"), "'week' was left out: status candidate needs horizon inbox"),
    ({"commitment": "considering"}, ("candidate", "uncommitted", "inbox"),
     "'considering' was left out: status candidate needs commitment uncommitted or committed"),
    ({"status": "planned", "commitment": "considering"}, ("candidate", "uncommitted", "inbox"),
     f"'planned' and 'considering' were left out: status planned needs horizon {HORIZONS}"),
    ({**COMMITTED, "horizon": "week"}, ("candidate", "committed", "inbox"),
     "'planned' and 'week' were left out: they need a parent item"),
])
def test_the_smallest_set_is_left_out_and_the_rest_is_kept(file_vault, item, stored, said):
    create_plan(file_vault)
    reply = add(file_vault, **item, **DAY)
    assert (state(rows(file_vault)[0]), reply["planning_left_out"]) == (stored, f"Saved with its day. {said}")


MISSING = "evermatter://plan/2db90f18-70df-4e41-986e-2d7d7db1caca/00000000-0000-4000-8000-000000000001"


@pytest.mark.parametrize("item", [
    {"status": "planned"},  # no day
    {"status": "planned", "window_end": None},
    {"status": "planned", "window_end": "next monday"},
    {"status": "planned", "window_start": "2027-01-05", "window_end": "2027-01-04"},
    {"status": "planned", "colour": "red", **DAY},
    {"status": "planned", "kind": "chore", **DAY},
    {"status": "planned", "kind": "area", **DAY},
    {"status": "planned", "priority": "soon", **DAY},
    {"status": "planned", "lifecycle": "archived", **DAY},
    {"status": "planned", "parent": "the kitchen", **DAY},
    {**COMMITTED, "horizon": "week", "parent": MISSING, **DAY},
    {**COMMITTED, "horizon": "inbox", "parent": MISSING, **DAY},
    {**COMMITTED, "horizon": "week", "area": MISSING, **DAY},
    {"status": "done", **DAY},  # no registered status, so nothing says that the item is still open
    {"title": "", "status": "planned", **DAY},
])
def test_everything_else_is_refused_and_changes_nothing(file_vault, item):
    create_plan(file_vault, planning_manifest().replace(
        "    area:\n", "    window_start:\n      type: date\n    window_end:\n      type: date\n    area:\n", 1))
    before = (file_vault / PLAN).read_bytes()

    with pytest.raises(OpError) as refused:
        add(file_vault, **item)

    assert refused.value.code in {"INVALID_PLAN", "INVALID_PLAN_RELATION", "SCHEMA_UNKNOWN_FIELD"}
    assert rows(file_vault) == [] and (file_vault / PLAN).read_bytes() == before


def test_an_update_stays_refused(file_vault):
    """The item already stands, so nothing is lost: the agent corrects the change."""
    create_plan(file_vault)
    add(file_vault, **DAY)
    (row,) = rows(file_vault)

    with pytest.raises(OpError, match="status planned needs commitment"):
        plan_memory(file_vault, "update", collection=PLAN, item_id=row["id"], changes={"status": "planned", **DAY}, why=WHY)

    assert state(rows(file_vault)[0]) == ("candidate", "uncommitted", "inbox")


def test_a_curation_step_stays_refused(file_vault):
    """Its preview is what the person approves, so it holds exactly the values that are written."""
    create_plan(file_vault)
    add(file_vault, **DAY)

    with pytest.raises(structured_collections.CollectionError, match="status planned needs commitment"):
        planning.prepare(file_vault, "add", {"collection": PLAN, "item": {"title": TITLE, "status": "planned", **DAY},
                                             "why": WHY, "expected_container_hash": None})


def test_an_unreadable_values_file_still_refuses_a_value_that_it_may_define(file_vault):
    """The vault's own horizon may be a good one that this moment cannot read, so it is not left out."""
    create_plan(file_vault)
    overlay = planning_values.registry_path(file_vault)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text("schema_version: [1\n", encoding="utf-8")

    with pytest.raises(OpError) as refused:
        add(file_vault, horizon="fortnight", **DAY)
    assert refused.value.code == "PLANNING_VALUES_UNAVAILABLE" and rows(file_vault) == []

    # The shipped values need no file, so an add with them is saved as in any vault.
    assert "'planned' was left out" in add(file_vault, status="planned", horizon="inbox", **DAY)["planning_left_out"]


def test_a_plan_without_window_fields_gains_them_with_the_item(file_vault):
    create_plan(file_vault)
    written = add(file_vault, status="planned", **DAY)
    assert written["added_fields"] == ["window_start", "window_end"] and declared(file_vault).count("window_end") == 1
    assert written["planning_left_out"] and rows(file_vault)[0]["window_end"] == "2027-01-04"


def test_a_queued_add_says_afterwards_what_it_left_out(vault, managers, drainer, monkeypatch):
    """Nobody reads the reply of a replay, so the save stays listed with its input until somebody has heard of it."""
    create_plan(vault)
    sent = {"action": "add", "collection": PLAN, "item": {"title": TITLE, "status": "planned", **DAY}, "why": WHY}
    _writer, holder = managers
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(_command("plan_memory"), vault, sent), monkeypatch=monkeypatch)

    queued = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")

    (row,) = rows(vault)
    assert (row["title"], row["status"], row["window_end"]) == (TITLE, "candidate", DAY["window_end"])
    assert (queued["error"]["code"], queued["error"]["committed"]) == ("SAVE_INCOMPLETE", True)
    assert queued["error"]["message"].startswith("Saved with its day. 'planned' was left out: ")
    assert "do not add it again" in queued["error"]["remediation"]
    assert queued["arguments"]["item"]["status"] == "planned"


@pytest.mark.parametrize(("answered", "whole"), [(True, True), (False, False)])
def test_an_add_that_lands_after_its_caller_left_is_not_closed_as_whole(vault, monkeypatch, answered, whole):
    """The caller read "Not confirmed yet", so the sentence reached nobody: the replay has to name what was left out."""
    create_plan(vault)
    result = add(vault, status="planned", **DAY)
    assert result["planning_left_out"]
    ends = []
    receipt = write_intake.OpenReceipt(id="1", vault_root=vault, origin="", origin_ttl=0.0, files=0, custody=None)
    monkeypatch.setattr(receipt, "_settle_applied", lambda _result: ends.append("whole"))
    monkeypatch.setattr(receipt, "_mark_commit_unconfirmed", lambda: ends.append("open"))

    receipt.settle({"committed": True, **result}, None, answered=answered)

    assert ends == ["whole" if whole else "open"]


def _unknown_add(vault, item):
    """A kept add that ended "outcome unknown", and the reply that its claim holds: the item landed."""
    create_plan(vault)
    reply = {"committed": True, **add(vault, **item)}
    sent = {"action": "add", "collection": PLAN, "item": {"title": TITLE, **item}, "why": WHY}
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))
    attempt = kept.Attempt(
        command="plan_memory", arguments=sent, form="leaf", principal=principal, surface=None,
        scope=write_intake_access.recorded_scope(principal), error_code=kept.OUTCOME_UNKNOWN,
        error={"code": kept.OUTCOME_UNKNOWN, "message": "the save may have landed"}, state=write_intake.FAILED,
        outcome={"outcome_unknown": True}, ending=True)
    return kept.keep(vault, attempt).intake_id, sent, reply


@pytest.mark.parametrize("answer", ["stored", "lost"])
@pytest.mark.parametrize("route", ["claim", "redeem", "dead-claim"])
def test_an_add_that_is_settled_later_keeps_what_it_left_out(vault, monkeypatch, route, answer):
    """Nobody reads a reply that a claim stored, so the save ends incomplete and the input stays."""
    intake_id, sent, reply = _unknown_add(vault, {"status": "planned", **DAY})
    found = reply if answer == "stored" else None
    if route == "claim":
        with closing(sqlite3.connect(write_intake.store_path(vault))) as conn:
            (generation,) = conn.execute("SELECT generation FROM intake WHERE id = ?", (intake_id,)).fetchone()
        assert write_intake_unknown.settle(vault, intake_id, generation, "applied", found)
        row = write_intake.read(vault, ref=write_intake.ref_for(intake_id))["queued_write"]
        state, error, kept_input = row["state"], row["error"], row["arguments"]
    elif route == "redeem":
        state, _code, error, _outcome = write_intake_redeem._settled(vault, intake_id, "applied", found)
        kept_input = sent
    else:
        ends = []
        monkeypatch.setattr(kept, "keep", lambda _root, attempt: ends.append(attempt) or SimpleNamespace(intake_id="1"))
        capture = kept.Capture("plan_memory", sent, "leaf", None, {}, None, "", TITLE, "test")
        assert write_intake_sweep._keep_claim(vault, "key", capture.encode(), True, result=found, within_window=lambda: True)
        (end,) = ends
        state, error, kept_input = end.state, end.error, end.arguments if end.keeps_input else None

    assert state != "applied" and error["code"] == "SAVE_INCOMPLETE"
    assert kept_input["item"]["status"] == "planned"
    if answer == "stored":
        assert error["message"] == reply["planning_left_out"]


@pytest.mark.parametrize(("item", "whole"), [(DAY, True), ({"status": "candidate", **DAY}, False)])
def test_an_add_that_lost_its_answer_is_whole_only_when_it_could_leave_nothing_out(item, whole):
    sent = {"action": "add", "collection": PLAN, "item": {"title": TITLE, **item}, "why": WHY}
    custody, files = kept.save_requirements(_command("plan_memory"), sent)
    assert mutation_terminal.whole_landing(custody, committed=True, files=files) is whole
    # A row that was read back and holds every value proves the same without an answer.
    assert mutation_terminal.whole_landing(custody, committed=True, files=files, matched=True)


def test_a_row_that_holds_every_value_ends_an_unknown_add_as_saved(vault):
    intake_id, _sent, reply = _unknown_add(vault, {"status": "candidate", **DAY})
    assert "planning_left_out" not in reply
    with closing(sqlite3.connect(write_intake.store_path(vault))) as conn:
        (generation,) = conn.execute("SELECT generation FROM intake WHERE id = ?", (intake_id,)).fetchone()

    assert write_intake_unknown.settle(vault, intake_id, generation, "final", None)  # no claim can settle it any more
    assert write_intake_unknown.settle(vault, intake_id, generation, "applied", None, by_target=True)
    assert write_intake.read(vault, ref=write_intake.ref_for(intake_id))["queued_write"]["state"] == "applied"


def test_a_resend_in_a_store_plan_adds_nothing(store_vault):  # noqa: F811
    """A client that lost the answer sends the same item again, and gets the same answer."""
    root, writer = store_vault
    sent = {"collection": CID, "plan_id": key(7), "item": {"title": TITLE, "status": "planned", **DAY}, "why": WHY}
    with preview_store(root, writer.handle):
        first, again = (plan_memory(root, "add", **sent) for _ in range(2))
        assert len(rows(root, CID)) == 1
    assert (again["outcome"], again["planning_left_out"]) == ("replayed", first["planning_left_out"])


def test_the_busy_check_and_the_writer_agree_on_every_combination(store_vault):  # noqa: F811
    """The check at the call and the commit must not answer one item in two ways."""
    root, writer = store_vault
    choices = itertools.product(
        (None, "candidate", "planned", "active", "waiting", "completed", "done"),
        (None, "considering", "committed", "promised"), (None, "inbox", "week", "now"), ({}, DAY))
    with preview_store(root, writer.handle):
        for number, (status, commitment, horizon, day) in enumerate(choices):
            sent = {"status": status, "commitment": commitment, "horizon": horizon}
            item = {"title": f"{TITLE} {number}", **day, **{name: value for name, value in sent.items() if value is not None}}
            checked = plans.value_refusal(
                root, {"action": "add", "collection": CID, "item": item, "why": WHY}, request_budget.RequestBudget(seconds=30))
            try:
                plan_memory(root, "add", collection=CID, item=item, why=WHY)
            except OpError as refused:
                assert checked is None or str(checked) == str(refused), item
                assert not day or status == "done", item
            else:
                assert checked is None, item
