"""An edit of a collection row that is refused for its row id offers only a way that works.

Every case sends the edit through the typed tool and takes the offer as the reply gives it, with only its slot
filled. The cases take a `Rows`, so `test_vault_store_row_id_offer` runs the same ones over a served store.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from lifecycle_fixtures import PLANNING_PATH, seed_vault
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from test_write_no_loss import _mcp, _mcp_call

from evermatter import write_intake, write_intake_recall
from evermatter import write_intake_kept as kept
from evermatter.governance.principal import local_owner_principal, request_scope


@dataclass
class Rows:
    """One collection with two rows, and the words that its own tools use for a row."""

    root: Path
    mcp: Any
    #: The collection as the edits name it: its title or its path.
    collection: str
    edit_tool: str
    query_tool: str
    #: The edit tool's argument that names the row.
    slot: str
    #: A field that the cases set, and one that only the other save sets.
    field: str
    wanted: Any
    newer: Any
    #: The id of the first row, as its add answered it.
    row_id: str

    def edit(self, row: str, value: Any, **more: Any) -> dict:
        return _mcp_call(self.mcp, self.edit_tool, {
            "collection": self.collection, self.slot: row, "changes": {self.field: value}, "why": "correct it", **more})

    def value(self) -> Any:
        head = self.row_id.partition(".")[0]
        rows = _mcp_call(self.mcp, self.query_tool, {"collection": self.collection})["rows"]
        return next(row for row in rows if row["id"].partition(".")[0] == head)[self.field]

    def state(self, ref: str) -> str:
        return write_intake.read(self.root, ref=ref)["queued_write"]["state"]

    def head(self) -> str:
        return self.row_id.partition(".")[0]

    def no_row(self) -> str:
        """A well-formed versioned id whose head no row has."""
        return f"{'a' * len(self.head())}.{self.row_id.partition('.')[2]}"

    def other_version(self) -> str:
        """An earlier id of the first row: another save has changed the row since."""
        earlier = self.row_id
        self.row_id = self.saved(self.edit(earlier, self.newer))["id"]
        return earlier

    @staticmethod
    def saved(reply: dict) -> dict:
        assert "error" not in reply, reply
        return reply


def take(rows: Rows, offered: dict, row_id: str) -> dict:
    """Send the offered call as it stands, with only its slot filled."""
    text = json.dumps(offered["arguments"])
    assert kept.ROW_ID_SLOT in text, offered
    return _mcp_call(rows.mcp, offered["tool"], json.loads(text.replace(kept.ROW_ID_SLOT, row_id)))


def later_offers(rows: Rows, ref: str) -> list[dict]:
    """What the list of saves, a read of the reference, a later reply and a recall each offer for the save."""
    with sqlite3.connect(write_intake.store_path(rows.root)) as conn:
        conn.execute("UPDATE intake SET told_at = told_at - ?", (kept.GRACE_SECONDS + 1,))
    views = [write_intake.read(rows.root, ref=ref)["queued_write"],
             next(item for item in write_intake.read(rows.root)["items"] if item["ref"] == ref)]
    with request_scope(local_owner_principal(surface="mcp")):
        views += [next(save for save in write_intake.with_unsettled_writes(
            rows.root, {"user_summary": "Recalled."}, recall=recall)["unsettled_writes"]["saves"] if save["ref"] == ref)
            for recall in (False, True)]
    recalled = _mcp_call(rows.mcp, "recall_context", {"turn": "what about the ladder"})
    views.append(next(save for save in recalled["unsettled_writes"]["saves"] if save["ref"] == ref))
    return [{part: view[part] for part in ("redeem", "next_step") if part in view} for view in views]


def offer(refusal: dict) -> dict:
    return {part: refusal["kept"][part] for part in ("redeem", "next_step") if part in refusal["kept"]}


def an_id_of_no_row_is_redeemed_with_the_right_id(rows: Rows) -> None:
    refusal = rows.edit(rows.no_row(), rows.wanted)["error"]
    ref = refusal["kept"]["ref"]

    assert refusal["code"] == "ITEM_NOT_FOUND"
    assert refusal["kept"]["redeem"]["arguments"]["arguments"] == {"ref": ref, "overrides": {rows.slot: kept.ROW_ID_SLOT}}
    assert f"set `{rows.slot}` to the row's current id" in refusal["message"]
    assert later_offers(rows, ref) == [offer(refusal)] * 5

    # A second wrong id is asked for again, not sent back as a part of the offer.
    again = take(rows, refusal["kept"]["redeem"], rows.no_row().replace("a", "b"))["error"]
    assert (again["code"], offer(again)) == ("ITEM_NOT_FOUND", offer(refusal))
    assert f"set `{rows.slot}` to the row's current id" in again["message"]

    landed = rows.saved(take(rows, again["kept"]["redeem"], rows.row_id))
    assert landed["redeemed"] == {"ref": ref, "state": "applied"}
    assert (rows.value(), rows.state(ref)) == (rows.wanted, "applied")


def an_id_of_no_row_never_overwrites_a_row_that_changed_since(rows: Rows) -> None:
    refusal = rows.edit(rows.no_row(), rows.wanted)["error"]
    earlier = rows.other_version()

    refused = take(rows, refusal["kept"]["redeem"], earlier)["error"]

    assert refused["code"] == "KEPT_SAVE_TARGET_CHANGED", refused
    assert refused["kept"]["current_values"] == {rows.field: rows.newer}
    assert "redeem" not in refused["kept"]
    # The kept call names no row, so an edit of this one has another target and replaces nothing.
    assert "replaces it" not in refused["message"]
    assert (rows.value(), rows.state(refused["kept"]["ref"])) == (rows.newer, "kept")


def an_id_of_another_version_offers_a_new_edit_and_no_redeem(rows: Rows) -> None:
    refusal = rows.edit(rows.other_version(), rows.wanted)["error"]
    ref = refusal["kept"]["ref"]

    assert (refusal["code"], "redeem" in refusal["kept"]) == ("STALE_ITEM", False)
    assert offer(refusal) == {"next_step": kept.NEW_EDIT_STEP}
    assert kept.NEW_EDIT_STEP in refusal["message"]
    assert later_offers(rows, ref) == [offer(refusal)] * 5
    read = write_intake.read(rows.root, ref=ref)
    assert kept.NEW_EDIT_STEP in read["user_summary"] and "redeem it with" not in read["user_summary"]
    assert read["queued_write"]["arguments"]["changes"] == {rows.field: rows.wanted}

    # A redeem that the agent makes up is refused, and that reply offers none either, whatever refuses it.
    made_up = {"operation": kept.REDEEM_OPERATION, "arguments": {"ref": ref, "overrides": {rows.slot: rows.row_id}}}
    refused = _mcp_call(rows.mcp, kept.REDEEM_TOOL, made_up)["error"]
    assert (refused["code"], "redeem" in refused["kept"]) == ("KEPT_SAVE_TARGET_CHANGED", False)
    made_up["arguments"]["overrides"] = {"no_such_argument": 1}
    refused = _mcp_call(rows.mcp, kept.REDEEM_TOOL, made_up)["error"]
    assert offer(refused) == offer(refusal), refused
    assert later_offers(rows, ref) == [offer(refusal)] * 5
    assert (rows.value(), rows.state(ref)) == (rows.newer, "kept")

    rows.saved(rows.edit(rows.row_id, rows.wanted))
    view = write_intake.read(rows.root, ref=ref)["queued_write"]
    assert (rows.value(), view["superseded"]) == (rows.wanted, True)
    assert "next_step" not in view and "redeem" not in view


def a_key_without_a_version_is_redeemed_with_the_current_id(rows: Rows) -> None:
    refusal = rows.edit(rows.head(), rows.wanted)["error"]
    ref = refusal["kept"]["ref"]

    assert refusal["code"] == "STALE_ITEM"
    assert refusal["kept"]["redeem"]["arguments"]["arguments"] == {"ref": ref, "overrides": {rows.slot: kept.ROW_ID_SLOT}}
    assert later_offers(rows, ref) == [offer(refusal)] * 5

    landed = rows.saved(take(rows, refusal["kept"]["redeem"], rows.row_id))
    assert landed["redeemed"] == {"ref": ref, "state": "applied"}
    assert (rows.value(), rows.state(ref)) == (rows.wanted, "applied")


def a_key_without_a_version_never_overwrites_a_row_that_changed_since(rows: Rows) -> None:
    """The keep recorded the version that it read, so not even the row's current id lets the older edit through."""
    refusal = rows.edit(rows.head(), rows.wanted)["error"]
    earlier = rows.other_version()

    for row_id in (earlier, rows.row_id):
        refused = take(rows, refusal["kept"]["redeem"], row_id)["error"]
        assert refused["code"] == "KEPT_SAVE_TARGET_CHANGED", refused
        assert refused["kept"]["current_values"] == {rows.field: rows.newer}
    assert (rows.value(), rows.state(refused["kept"]["ref"])) == (rows.newer, "kept")


def the_same_edit_refused_again_for_its_version_loses_its_redeem(rows: Rows) -> None:
    """One call has one kept row: the row takes the offer of its last refusal, as the reply does."""
    refused = {"options": {"colour": "green"}}
    row_id = rows.row_id
    first = rows.edit(row_id, rows.wanted, **refused)["error"]
    assert "redeem" in first["kept"]
    with sqlite3.connect(write_intake.store_path(rows.root)) as conn:
        # The kept call without its bad option is the call that is sent next.
        stored = json.loads(conn.execute("SELECT arguments FROM intake").fetchone()[0])
        del stored["options"]
        conn.execute("UPDATE intake SET arguments = ?, argument_digest = ?", (json.dumps(stored), kept.digest(stored)))
    rows.other_version()
    with sqlite3.connect(write_intake.store_path(rows.root)) as conn:
        conn.execute("UPDATE intake SET superseded_at = NULL")  # the other save replaced it, which is another case

    second = rows.edit(row_id, rows.wanted)["error"]

    assert (second["code"], second["kept"]["ref"]) == ("STALE_ITEM", first["kept"]["ref"])
    assert "redeem" not in second["kept"]
    assert later_offers(rows, second["kept"]["ref"]) == [offer(second)] * 5 == [{"next_step": kept.NEW_EDIT_STEP}] * 5


CASES: list[Callable[[Rows], None]] = [
    an_id_of_no_row_is_redeemed_with_the_right_id,
    an_id_of_no_row_never_overwrites_a_row_that_changed_since,
    an_id_of_another_version_offers_a_new_edit_and_no_redeem,
    a_key_without_a_version_is_redeemed_with_the_current_id,
    a_key_without_a_version_never_overwrites_a_row_that_changed_since,
    the_same_edit_refused_again_for_its_version_loses_its_redeem,
]
every_case = pytest.mark.parametrize("case", CASES, ids=lambda case: case.__name__)


def record_rows(root: Path, mcp: Any, collection: str, first: dict, second: dict, field: str, wanted: Any,
                newer: Any) -> Rows:
    added = [Rows.saved(_mcp_call(mcp, "add_record", {"collection": collection, "why": "log it", **add}))
             for add in (first, second)]
    return Rows(root, mcp, collection, "edit_record", "query_records", "record", field, wanted, newer, added[0]["id"])


def plan_rows(root: Path, mcp: Any, collection: str) -> Rows:
    added = [Rows.saved(_mcp_call(mcp, "add_plan_item", {
        "collection": collection, "item": {"title": title}, "why": "plan it"}))
        for title in ("Return the ladder", "Sharpen the saw")]
    return Rows(root, mcp, collection, "edit_plan_item", "query_plan_items", "plan_item", "title",
                "Return both ladders", "Return a ladder", added[0]["id"])


@pytest.mark.parametrize("named_by", ["title", "path"])
@pytest.mark.parametrize("kind", ["record", "plan"])
@every_case
def test_a_refused_row_id_offers_only_a_way_that_works_where_pages_are_files(
    vault: Path, monkeypatch, case, kind: str, named_by: str,
) -> None:
    """Defect: an edit that named no row, or an older version of its row, was offered a redeem that is always refused."""
    mcp = _mcp(monkeypatch)
    if kind == "record":
        setup_ledger_collection(vault)
        rows = record_rows(vault, mcp, "Publications ledger" if named_by == "title" else LEDGER_COLLECTION_PATH,
                           {"item": ledger_item()}, {"item": ledger_item(slug="another-note")}, "word_count", 60, 50)
    else:
        seed_vault(vault)
        rows = plan_rows(vault, mcp, "Delivery plan" if named_by == "title" else PLANNING_PATH)
    case(rows)


def test_a_reply_that_lists_both_kinds_says_which_entry_takes_a_redeem(vault: Path, monkeypatch) -> None:
    """One redeem sentence for every kept save sent the agent to a call that the changed row's entry does not hold."""
    mcp = _mcp(monkeypatch)
    setup_ledger_collection(vault)
    rows = record_rows(vault, mcp, LEDGER_COLLECTION_PATH, {"item": ledger_item()},
                       {"item": ledger_item(slug="another-note")}, "word_count", 60, 50)

    def summary() -> str:
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            conn.execute("UPDATE intake SET told_at = told_at - ?", (kept.GRACE_SECONDS + 1,))
        with request_scope(local_owner_principal(surface="mcp")):
            return write_intake.with_unsettled_writes(vault, {"user_summary": "Saved."})["unsettled_writes"]["summary"]

    rows.edit(rows.other_version(), rows.wanted)
    only_changed = summary()
    rows.edit(rows.no_row(), rows.wanted)
    both = summary()

    assert "The input is kept: follow the next step in its entry." in only_changed and "redeem" not in only_changed
    assert ("fix what the refusal named, then redeem each one with the call in its entry, or follow the next step "
            "that its entry holds instead.") in both
    # A recall in its shortest form takes the whole step out of either sentence.
    for said in (only_changed, both):
        assert "The input is kept. If you sent" in write_intake_recall._REDEEM_STEP.sub("", said)  # noqa: SLF001
