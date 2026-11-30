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

from exomem import server as server_module
from exomem import write_intake
from exomem.public_tools import TOOLS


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
        assert "Nothing was saved" in error["message"], (name, error)


def test_an_unknown_field_and_the_missing_ones_come_back_in_one_refusal(build) -> None:  # noqa: F811
    async def scenario(client):
        return await _call(client, "edit_record", {"collection": "Workouts", "bogus": 1})

    error = _session(build(), scenario)["error"]

    assert error["code"] == "INVALID_ARGUMENT"
    assert all(f"`{field}`" in error["message"] for field in ("bogus", "record", "changes", "why")), error
    assert "`collection`" not in error["message"]


def test_a_single_file_is_pointed_to_files_and_the_retry_carries_the_handle(build) -> None:  # noqa: F811
    async def scenario(client):
        alone = await _call(client, "save_evidence", {"file": HANDLE})
        whole = await _call(client, "save_evidence", {"scope": "Case-1", "category": "contracts", "file": HANDLE})
        return alone, whole

    alone, whole = _session(build(), scenario)

    assert "`files`" in alone["error"]["message"] and "`scope`" in alone["error"]["message"]
    assert "retry" not in alone["error"], "a required value is missing, so no call can succeed yet"
    assert whole["error"]["retry"] == {"tool": "save_evidence", "arguments": {"files": [HANDLE], "file": None}}


def test_a_text_query_on_query_records_is_pointed_to_search_memory(build) -> None:  # noqa: F811
    async def scenario(client):
        return await _call(client, "query_records", {"query": "running shoes"})

    error = _session(build(), scenario)["error"]

    assert "search_memory" in error["message"], error
    assert "`collection`" not in error["message"], "another tool takes the field, so this tool's text fields are noise"
    assert "running shoes" not in error["message"], "the caller's value is not echoed"
    assert "candidates" not in error, "the other tool answers it, so this tool's first fields would only mislead"


_EDIT = {"collection": "Workouts", "changes": {"distance_km": 12.4}, "why": "Sync"}
#: Calls that are complete but for one unknown field that no declared field is spelled close to. A retry
#: would send a call the agent did not mean (a preview committed, a page lost), so none gets a `retry`.
NO_RETRY = {
    "edit_record dry_run": ("edit_record", {**_EDIT, "record": "abcdefg.abcd", "dry_run": True}, "dry_run"),
    "add_record validate_only": (
        "add_record", {"collection": "Workouts", "item": {"title": "Run"}, "why": "Log it", "validate_only": True}, "validate_only"),
    "query_records page": ("query_records", {"collection": "Workouts", "page": 2}, "page"),
    "query_records offset": ("query_records", {"collection": "Workouts", "offset": 50}, "offset"),
    "edit_record id": ("edit_record", {**_EDIT, "id": "abcdefg.abcd"}, "id"),
}


def test_a_flag_or_a_paging_field_under_an_unknown_name_gets_no_retry(build) -> None:  # noqa: F811
    async def scenario(client):
        return {case: await _call(client, tool, call) for case, (tool, call, _) in NO_RETRY.items()}

    for case, reply in _session(build(), scenario).items():
        error = reply["error"]
        unknown = NO_RETRY[case][2]
        assert error["code"] == "INVALID_ARGUMENT", (case, error)
        assert f"`{unknown}` is not a field of this tool" in error["message"], (case, error)
        assert "retry" not in error, (case, error)


def test_a_misspelled_field_gets_its_close_match_first_and_no_same_type_fields(build) -> None:  # noqa: F811
    async def scenario(client):
        # `why` is missing too, so the refusal has no retry and `candidates` is the whole pointer.
        return await _call(client, "add_record", {"collection": "Workouts", "item": {"title": "Run"}, "sensitvity": "health"})

    error = _session(build(), scenario)["error"]

    assert error["candidates"] == ["sensitivity"], error
    assert "`sensitivity`" in error["message"] and "`why`" in error["message"], error


def test_a_misspelled_field_with_one_close_match_keeps_its_retry(build) -> None:  # noqa: F811
    async def scenario(client):
        return await _call(client, "query_records", {"collection": "Workouts", "limt": 5})

    error = _session(build(), scenario)["error"]

    assert error["retry"] == {"tool": "query_records", "arguments": {"limit": 5, "limt": None}}, error


def test_a_field_that_many_tools_declare_names_three_and_counts_the_rest(build) -> None:  # noqa: F811
    others = [name for name, tool in TOOLS.items() if name != "edit_record" and "limit" in tool.model.model_fields]
    call = {"collection": "Workouts", "record": "abcdefg.abcd", "changes": {"distance_km": 12.4}, "why": "Sync", "limit": 5}

    async def scenario(client):
        return await _call(client, "edit_record", call)

    error = _session(build(), scenario)["error"]

    assert len(others) > 3, "the case needs a field that more than three tools declare"
    assert f"{', '.join(others[:3])} and {len(others) - 3} more take `limit`" in error["message"], error
    assert "retry" not in error and "candidates" not in error, error


def test_a_note_under_an_unknown_name_is_never_moved_into_why_by_a_retry(build) -> None:  # noqa: F811
    note = "Felt strong on the hills"

    async def scenario(client):
        edit = await _call(client, "edit_record", {
            "collection": "Workouts", "record": "abcdefg.abcd", "changes": {"distance_km": 12.4}, "note": note})
        add = await _call(client, "add_record", {"collection": "Workouts", "item": {"title": "Run"}, "notes": note})
        return edit, add

    for error in (reply["error"] for reply in _session(build(), scenario)):
        assert "retry" not in error, "a value's type says nothing about meaning, so no retry may place it in `why`"
        assert "`why`" in error["message"], "the missing audit reason is still named"
        assert note not in str(error), "the caller's value is not echoed"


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
    json_text = json.dumps({"record_id": ROW, "item_version": "7mna"})

    async def run():
        async with Client(server_module.build_server(require_auth=False)) as client:
            with _store_thread_held_with_intake_on(service, monkeypatch):
                return {
                    "record key": await _tool(client, "edit_record", {**edit_record, "record": ROW}),
                    "plan item key": await _tool(client, "edit_plan_item", {**edit_item, "plan_item": ROW}),
                    # A well-formed id of a row that an earlier queued save will create still queues.
                    "well-formed": await _tool(client, "edit_record", {**edit_record, "record": "abcdefg.abcd"}),
                    "json text": await _tool(client, "edit_record", {**edit_record, "record": json_text}),
                }

    try:
        replies = asyncio.run(run())
    finally:
        write_intake.stop(service.root)

    for case, reply_names, query_name in (
        ("record key", ("add_record", "edit_record"), "query_records"),
        ("plan item key", ("add_plan_item", "edit_plan_item"), "query_plan_items"),
    ):
        error = replies[case]["error"]
        assert error["code"] == "INVALID_ARGUMENT", (case, error)
        assert all(name in error["message"] for name in (*reply_names, query_name, "`id`", "`row_id`")), (case, error)
        assert "nothing was saved" in error["message"], (case, error)
        assert ROW not in error["message"], "the caller's value is not echoed"
        assert "queued_write" not in replies[case], case
    assert replies["well-formed"]["state"] == "queued", replies["well-formed"]
    assert replies["json text"]["state"] == "queued", replies["json text"]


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
