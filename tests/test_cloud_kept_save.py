"""Cloud kept saves through the normal cell HTTP and signed-login path."""

from __future__ import annotations

import json
import sqlite3
import time

import pytest
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from test_cloud_upload_bridge import LOGIN_A, LOGIN_B, _mcp_origin, _run, _tool
from test_cloud_upload_bridge import cell as cell  # noqa: F401 - the fixture, by name
from test_dismissal_guidance_places import long_forms  # noqa: F401
from test_write_intake_redeem import _redeem

from evermatter import write_intake, write_intake_kept, write_intake_settle, writer_lease
from evermatter.cli_ops import OpError


def test_cloud_keeps_and_redeems_a_record_then_supersedes_a_refused_edit(cell):
    """A kept save is redeemed by its sign-in or a later one of the same client; a JSON version names the later edit."""
    key, app, vault = cell
    setup_ledger_collection(vault)

    async def scenario(client):
        async def call(tool, arguments, login=LOGIN_A):
            return await _tool(client, tool, arguments, _mcp_origin(key, login))

        add = {"collection": LEDGER_COLLECTION_PATH, "item": ledger_item(word_count="many"),
               "why": "Log an entry", "hold": False}
        refused = await call("add_record", add)
        kept = refused["error"]["kept"]
        ref = kept["ref"]
        assert kept["redeem"] == {"tool": "manage_memory", "arguments": {
            "operation": "review.redeem_save", "arguments": {"ref": ref},
        }}
        redeem = _redeem(ref, {"item": ledger_item(word_count="42")})
        # Another client's sign-in has no reach to the save; a later sign-in of the same client does.
        other_client = {**LOGIN_B, "client_id": "https://other.example/oauth.json"}
        refused_other = await call("manage_memory", redeem, other_client)
        assert "error" in refused_other and "redeemed" not in refused_other
        first = await call("manage_memory", redeem, LOGIN_B)
        again = await call("manage_memory", redeem)
        assert first["redeemed"] == again["redeemed"] == {"ref": ref, "state": "applied"}

        (row,) = (await call("query_records", {"collection": LEDGER_COLLECTION_PATH}))["rows"]
        assert row["word_count"] == 42
        edit = {
            "collection": LEDGER_COLLECTION_PATH,
            "record": json.dumps({"record_id": row["record_id"], "item_version": row["item_version"]}),
            "changes": {"word_count": "43"}, "why": "Correct the count",
        }
        refused_edit = await call("edit_record", {**edit, "detail": "everything"})
        edit_ref = refused_edit["error"]["kept"]["ref"]
        changed = await call("edit_record", edit)
        assert changed["outcome"] == "committed"
        reviewed = await call("review_memory", {"mode": "queued-write", "ref": edit_ref})
        assert reviewed["queued_write"]["superseded"] is True
        (row,) = (await call("query_records", {"collection": LEDGER_COLLECTION_PATH}))["rows"]
        assert row["word_count"] == 43

    _run(app, scenario)


def test_cloud_caps_count_the_login_and_cell_and_do_not_expire_kept_inputs(cell, monkeypatch):
    """A different login can fill the cell, and the cleanup of applied receipts leaves old open rows."""
    key, app, vault = cell
    setup_ledger_collection(vault)
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_ROWS", "1")
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_CELL_MAX_ROWS", "2")

    async def scenario(client):
        async def invalid(slug, login):
            return await _tool(client, "add_record", {
                "collection": LEDGER_COLLECTION_PATH, "item": ledger_item(slug=slug, word_count="many"),
                "why": "Log an entry", "hold": False,
            }, _mcp_origin(key, login))

        first = await invalid("first", LOGIN_A)
        first_ref = first["error"]["kept"]["ref"]
        scope_full = await invalid("second", LOGIN_A)
        assert scope_full["error"]["diagnostics"]["not_kept"] == "scope_rows"
        second = await invalid("second", LOGIN_B)
        assert second["error"]["kept"]["ref"] != first_ref
        # Moving the rows back simulates the passage of time without changing the cleanup clock.
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            old = time.time() - 31 * 86400
            conn.execute("UPDATE intake SET accepted_at = ?, finished_at = ?, told_at = ?", (old, old, old))
        write_intake._prune_applied(vault)  # noqa: SLF001 - exercise the retention job on a disposable store
        cell_full = await invalid("third", {
            **LOGIN_A, "grant_id": "ea4c3b10-e21b-45d2-8eb9-2cb618ca0c22",
            "family_id": "75c499a7-d4bc-4596-9f4d-6a1a660d6c9d",
        })
        assert cell_full["error"]["diagnostics"]["not_kept"] == "cell_rows"
        for reply in (scope_full, cell_full):
            assert "input was not kept" in reply["error"]["message"].lower()
            assert "evermatter intake" not in str(reply) and "Cloud Home" not in str(reply)
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            assert conn.execute("SELECT state, arguments IS NOT NULL FROM intake").fetchall() == [
                ("kept", 1), ("kept", 1),
            ]

    _run(app, scenario)


@pytest.mark.usefixtures("long_forms")
def test_cloud_outcome_unknown_asks_for_one_check_and_refuses_owner_decisions(cell, monkeypatch):
    """The agent can check an uncertain save while the cell still blocks decisions that need the owner."""
    key, app, vault = cell
    setup_ledger_collection(vault)

    def unknown(*_args, **_kwargs):
        raise writer_lease._mutation_outcome_unknown_error()  # noqa: SLF001 - inject an uncertain claim result

    def tells_the_agent_to_check(step: str) -> None:
        assert "Read " in step and " once." in step
        assert "If it holds this save, settle it as landed" in step
        assert "tell the person it is not confirmed yet, not that it failed" in step
        assert "send the same call again, unchanged." in step

    async def scenario(client):
        async def call(tool, arguments):
            return await _tool(client, tool, arguments, _mcp_origin(key, LOGIN_A))

        with monkeypatch.context() as fault:
            fault.setattr(writer_lease.IdempotencyStore, "run", unknown)
            refused = await call("add_record", {"collection": LEDGER_COLLECTION_PATH, "item": ledger_item(),
                                                "why": "Log an entry"})
        error = refused["error"]
        ref = error["kept"]["ref"]
        assert error["code"] == "MUTATION_OUTCOME_UNKNOWN"
        tells_the_agent_to_check(error["message"])
        assert "retry" not in error and "redeem" not in error["kept"]

        reviewed = await call("review_memory", {"mode": "queued-write", "ref": ref})
        assert reviewed["queued_write"]["committed"] is None
        tells_the_agent_to_check(reviewed["user_summary"])
        recall = await call("activate_context", {"turn": "Did the earlier record save land?"})
        assert "save_notice" not in recall
        (pending,) = recall["unsettled_writes"]["saves"]
        assert pending["ref"] == ref and pending["committed"] is None
        tells_the_agent_to_check(pending["next_step"])
        assert "redeem" not in pending and "resend" not in pending
        redeem = await call("manage_memory", _redeem(ref, {}))
        assert redeem["error"]["code"] == "KEPT_SAVE_NEEDS_OWNER"
        tells_the_agent_to_check(redeem["error"]["message"])

        for decision in ({"action": "settle", "outcome": "not_landed"}, {"action": "dismiss"}):
            prepared = await call("triage_memory", {"item_id": ref, "why": "Check the save", **decision})
            assert prepared["error"]["code"] == "KEPT_DECISION_UNAVAILABLE"
            assert "prepared" not in prepared
            assert "Cloud Home" not in str(prepared) and "evermatter intake" not in str(prepared)
        assert "Cloud Home" not in str(recall) and "evermatter intake" not in str(recall)

        with pytest.raises(OpError, match="cannot take the person's confirmation"):
            write_intake_settle.confirm(vault, "unused-link")
        with pytest.raises(OpError, match="cannot take the person's confirmation"):
            write_intake_settle.settle(vault, ref, "not_landed")
        with pytest.raises(OpError, match="cannot take the person's confirmation"):
            write_intake.dismiss(vault, ref, effect_checked=True)
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            assert conn.execute("SELECT state, arguments IS NOT NULL, prepared_decision FROM intake").fetchall() == [
                ("failed", 1, None),
            ]

    _run(app, scenario)


@pytest.mark.usefixtures("long_forms")
def test_cloud_names_a_kept_save_for_its_window_then_counts_it_with_the_route_that_lists_it(cell):
    """Defect: a refused save stayed named in every later reply of the login, so a recall hours later carried the
    first conversation's titles instead of a count and the way to the full list."""
    key, app, vault = cell
    setup_ledger_collection(vault)

    async def scenario(client):
        async def call(tool, arguments):
            return await _tool(client, tool, arguments, _mcp_origin(key, LOGIN_A))

        refs = []
        for slug in ("first", "second"):
            refused = await call("add_record", {
                "collection": LEDGER_COLLECTION_PATH, "item": ledger_item(slug=slug, word_count="many"),
                "why": "Log an entry", "hold": False})
            refs.append(refused["error"]["kept"]["ref"])

        def move_failures(seconds_ago: float) -> None:
            # A kept save is told when its grace ends, so its window starts then.
            with sqlite3.connect(write_intake.store_path(vault)) as conn:
                failed_at = time.time() - seconds_ago - write_intake_kept.GRACE_SECONDS
                conn.execute("UPDATE intake SET finished_at = ?, updated_at = ?, told_at = ?", (failed_at,) * 3)

        recall = {"turn": "Did the earlier record save land?"}
        move_failures(300)
        inside = (await call("activate_context", recall))["unsettled_writes"]
        assert {save["ref"] for save in inside["saves"]} == set(refs)

        move_failures(4 * 3600)
        reply = await call("activate_context", recall)
        after = reply["unsettled_writes"]
        # Counted exactly, named nowhere, with the one route that lists them.
        # A reply that was cut says it in one sentence, without the empty list.
        assert (after.get("saves", []), after["kept"]) == ([], 2)
        assert "review.queued_write" in after["summary"] and "review.queued_write" not in reply.get("user_summary", "")
        assert not any(ref in str(reply) for ref in refs)
        listing = await call("review_memory", {"mode": "queued-write"})
        assert {item["ref"] for item in listing["items"]} == set(refs)
        assert all(item["error"]["code"] for item in listing["items"])

    _run(app, scenario)
