"""A typed tool's refusal tells the agent every fix at once, and a row write returns the id its next edit takes.

The refusals and the ids are what an agent reads over MCP, so each test calls the served tools the
way a host does. The server holds no state between these cases, so one served session answers a table.
"""

from __future__ import annotations

import asyncio
import json

import record_fixtures
from fastmcp import Client
from lifecycle_fixtures import PLANNING_PATH, planning_manifest
from test_agent_tool_surface import _call, _session, build  # noqa: F401
from test_collection_store_s1_gate import ROW
from test_collection_store_service import _store_thread_held_with_intake_on, service  # noqa: F401
from test_collection_store_writer import CID
from test_records_receipt_names_the_row import _tool, served  # noqa: F401

from evermatter import server as server_module
from evermatter import write_intake, write_intake_kept
from evermatter.public_tools import TOOLS


def _required(tool) -> list[str]:
    return [name for name, field in tool.model.model_fields.items() if field.is_required()]


#: Every typed write tool that takes at least one required field, with those fields.
WRITE_TOOLS = {name: _required(tool) for name, tool in TOOLS.items() if tool.effect == "write" and _required(tool)}

HANDLE = {"download_url": "https://files.example/a.pdf", "file_id": "file-1"}


def test_a_call_missing_everything_gets_one_refusal_naming_every_required_field(build) -> None:  # noqa: F811
    async def scenario(client):
        return {name: await _call(client, name, {}) for name in WRITE_TOOLS}

    replies = _session(build(), scenario)

    assert {"add_record", "edit_record", "add_plan_item", "edit_plan_item", "save_evidence"} <= set(WRITE_TOOLS)
    for name, required in WRITE_TOOLS.items():
        error = replies[name]["error"]
        assert error["code"] == "MISSING_ARGUMENT", (name, error)
        assert all(f"`{field}`" in error["message"] for field in required), (name, required, error)
        assert "retry" not in error, (name, error)
        # A refused save whose input is kept leads with "Not saved:" and carries its kept reference apart.
        lead = "Not saved:" if "kept" in error else "Nothing was saved"
        assert lead in error["message"], (name, error)


def test_an_unknown_field_and_the_missing_ones_come_back_in_one_refusal(build) -> None:  # noqa: F811
    async def scenario(client):
        return await _call(client, "edit_record", {"collection": "Workouts", "bogus": 1})

    error = _session(build(), scenario)["error"]

    assert error["code"] == "INVALID_ARGUMENT"
    assert all(f"`{field}`" in error["message"] for field in ("bogus", "record", "changes", "why")), error
    assert "`collection`" not in error["message"]


def test_a_single_file_is_pointed_to_files_by_name_and_gets_no_retry(build) -> None:  # noqa: F811
    async def scenario(client):
        return await _call(client, "save_evidence", {"scope": "Case-1", "category": "contracts", "file": HANDLE})

    error = _session(build(), scenario)["error"]

    assert "retry" not in error, "a refusal never offers a call for the agent to follow"
    # `save_evidence` also declares `title`, a second close spelling of `file`; the pointer names `files` first.
    assert error["candidates"][0] == "files", error
    assert all(f"`{name}`" in error["message"] for name in error["candidates"]), "the message names each candidate"
    assert str(HANDLE) not in str(error), "the caller's value is not echoed"


def test_a_text_query_on_query_records_is_pointed_to_search_memory(build) -> None:  # noqa: F811
    async def scenario(client):
        return await _call(client, "query_records", {"query": "running shoes"})

    error = _session(build(), scenario)["error"]

    assert "search_memory" in error["message"], error
    assert "`collection`" not in error["message"], "another tool takes the field, so this tool's text fields are noise"
    assert "running shoes" not in error["message"], "the caller's value is not echoed"
    assert "candidates" not in error, "the other tool answers it, so this tool's first fields would only mislead"


_EDIT = {"collection": "Workouts", "changes": {"distance_km": 12.4}, "why": "Sync"}
def test_a_preview_flag_under_an_unknown_name_gets_no_retry(build) -> None:  # noqa: F811
    """A retry would send a call the agent did not mean: here, a preview committed as an edit."""
    async def scenario(client):
        return await _call(client, "edit_record", {**_EDIT, "record": "abcdefg.abcd", "dry_run": True})

    error = _session(build(), scenario)["error"]

    assert error["code"] == "INVALID_ARGUMENT", error
    assert "`dry_run` is not a field of this tool" in error["message"], error
    assert "retry" not in error, error


def test_a_close_spelling_that_means_the_opposite_is_named_but_never_retried(build) -> None:  # noqa: F811
    """`no_overwrite` is spelled close to `overwrite`; an agent following a retry would overwrite."""
    async def scenario(client):
        return await _call(client, "edit_note", {"note": "Sync", "why": "Fix", "action": "fill_row", "no_overwrite": True})

    error = _session(build(), scenario)["error"]

    assert error["candidates"][0] == "overwrite", error
    assert "The nearest field is `overwrite`." in error["message"], error
    assert "retry" not in error, error


def test_an_unknown_id_lists_the_missing_record_first(build) -> None:  # noqa: F811
    async def scenario(client):
        return await _call(client, "edit_record", {**_EDIT, "id": "abcdefg.abcd"})

    error = _session(build(), scenario)["error"]

    assert error["candidates"][0] == "record", error


def test_an_item_for_a_plan_item_names_the_close_field_before_the_tools_that_take_item(build) -> None:  # noqa: F811
    async def scenario(client):
        return await _call(client, "edit_plan_item", {
            "collection": "Delivery plan", "item": "abcdefg.abcd", "why": "Done", "status": "done"})

    error = _session(build(), scenario)["error"]
    message = error["message"]

    assert error["candidates"][0] == "plan_item", error
    nearest, takers = message.index("The nearest field is `plan_item`."), message.index("take `item`.")
    assert nearest < takers and "add_record" in message[nearest:takers] and "add_plan_item" in message[nearest:takers], error
    assert "retry" not in error, error


def test_a_field_that_many_tools_declare_names_three_and_counts_the_rest(build) -> None:  # noqa: F811
    others = [name for name, tool in TOOLS.items() if name != "edit_record" and "limit" in tool.model.model_fields]
    call = {"collection": "Workouts", "record": "abcdefg.abcd", "changes": {"distance_km": 12.4}, "why": "Sync", "limit": 5}

    async def scenario(client):
        return await _call(client, "edit_record", call)

    error = _session(build(), scenario)["error"]

    assert len(others) > 3, "the case needs a field that more than three tools declare"
    assert f"{', '.join(others[:3])} and {len(others) - 3} more take `limit`" in error["message"], error
    assert "retry" not in error and "candidates" not in error, error


def test_a_note_that_other_tools_take_is_pointed_to_them_and_lists_no_candidate_of_this_tool(build) -> None:  # noqa: F811
    async def scenario(client):
        return await _call(client, "edit_record", {
            "collection": "Workouts", "record": "abcdefg.abcd", "changes": {"distance_km": 12.4},
            "note": "Felt strong"})

    error = _session(build(), scenario)["error"]

    assert "add_observation, edit_note, supersede_note take `note`" in error["message"], error
    assert "candidates" not in error, "the other tools answer it, so this tool's first fields would only mislead"


def test_a_record_key_is_refused_before_queueing_while_the_store_is_busy(served, service, monkeypatch) -> None:  # noqa: F811
    edit_record = {"collection": CID, "why": "Count it", "changes": {"count": 3}}
    edit_item = {"collection": "Delivery plan", "why": "Done", "status": "done"}
    # Another form that the commit binds (a JSON text naming the record and its version) is no key.
    # Its version is not the row's, so the served snapshot refuses it as stale before it queues.
    json_text = json.dumps({"record_id": ROW, "item_version": "7mna"})

    async def run():
        async with Client(server_module.build_server(require_auth=False)) as client:
            # The count changes after the row was added, so that its key cannot guard another edit of it.
            first = await _tool(client, "edit_record", {**edit_record, "record": ROW, "changes": {"count": 2}})
            assert first["outcome"] == "committed", first
            with _store_thread_held_with_intake_on(service, monkeypatch):
                return {
                    "record key": await _tool(client, "edit_record", {**edit_record, "record": ROW}),
                    "plan item key": await _tool(client, "edit_plan_item", {**edit_item, "plan_item": ROW}),
                    # A well-formed id of a row the snapshot lacks; no open save adds it.
                    "well-formed": await _tool(client, "edit_record", {**edit_record, "record": "abcdefg.abcd"}),
                    "json text": await _tool(client, "edit_record", {**edit_record, "record": json_text}),
                }

    try:
        replies = asyncio.run(run())
    finally:
        write_intake.stop(service.root)

    for case in ("record key", "plan item key"):
        error = replies[case]["error"]
        assert error["code"] == "ITEM_ID_IS_KEY", (case, error)
        assert error["message"].startswith("Not saved:") or "Nothing was saved" in error["message"], (case, error)
        assert "queued_write" not in replies[case], case
    # The row is there, so its id is named. No plan has the other key, so that refusal says where a row id is.
    assert "The row now has id " in replies["record key"]["error"]["message"], replies["record key"]
    assert all(name in replies["plan item key"]["error"]["message"] for name in ("`id`", "`row_id`"))
    for case, code in (("well-formed", "ITEM_NOT_FOUND"), ("json text", "STALE_ITEM")):
        error = replies[case]["error"]
        assert error["code"] == code, (case, error)
        assert write_intake_kept.INPUT_KEPT in error["message"], (case, error)


def test_a_store_row_is_edited_by_the_id_its_add_reply_returned(served) -> None:  # noqa: F811
    async def run():
        async with Client(server_module.build_server(require_auth=False)) as client:
            added = await _tool(client, "add_record", {
                "collection": CID, "why": "Track dispatch", "item": {"title": "Panel shipment"}})
            edit = {"collection": CID, "why": "Count it"}
            first = await _tool(client, "edit_record", {**edit, "record": added["id"], "changes": {"count": 3}})
            stale = await _tool(client, "edit_record", {**edit, "record": added["id"], "changes": {"count": 4}})
            second = await _tool(client, "edit_record", {**edit, "record": first["id"], "changes": {"count": 5}})
            return added, first, stale, second

    added, first, stale, second = asyncio.run(run())

    assert first["outcome"] == "committed" and second["outcome"] == "committed", (first, second)
    assert len({added["id"], first["id"], second["id"]}) == 3
    assert stale["error"]["code"] == "STALE_ITEM" and first["id"] in stale["error"]["message"], stale


def test_a_file_row_and_a_plan_item_are_edited_by_the_id_their_add_reply_returned(build) -> None:  # noqa: F811
    async def scenario(client):
        await _call(client, "manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH,
            "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT, "why": "Track published entries", "scaffold": True}})
        row = await _call(client, "add_record", {
            "collection": "Publications ledger", "item": record_fixtures.ledger_item(), "why": "Log the first entry"})
        row_edit = {"collection": "Publications ledger", "why": "Corrected count"}
        row_first = await _call(client, "edit_record", {**row_edit, "record": row["id"], "changes": {"word_count": 50}})
        row_stale = await _call(client, "edit_record", {**row_edit, "record": row["id"], "changes": {"word_count": 60}})

        await _call(client, "manage_memory", {"operation": "plans.create", "arguments": {
            "manifest_path": PLANNING_PATH, "manifest_text": planning_manifest(), "why": "Plan the delivery",
            "scaffold": True}})
        item = await _call(client, "add_plan_item", {
            "collection": "Delivery plan", "item": {"title": "Ship the cutover"}, "why": "Capture the work"})
        item_edit = {"collection": "Delivery plan", "why": "Superseded by another plan"}
        item_first = await _call(client, "edit_plan_item", {**item_edit, "plan_item": item["id"], "status": "cancelled"})
        item_stale = await _call(client, "edit_plan_item", {**item_edit, "plan_item": item["id"], "status": "cancelled"})
        return row, row_first, row_stale, item, item_first, item_stale

    row, row_first, row_stale, item, item_first, item_stale = _session(build(), scenario)

    assert row_first["outcome"] == "committed" and item_first["outcome"] == "committed", (row_first, item_first)
    assert row_first["id"] != row["id"] and item_first["id"] != item["id"]
    assert row_stale["error"]["code"] == "STALE_ITEM" and item_stale["error"]["code"] == "STALE_ITEM"
