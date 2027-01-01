"""A row edit that is refused for the id it was given says enough for the next try to land without a query.

Defect: the refusal of a stale id named the row's current id but not what the row has now, and the refusal of a row's
permanent key named neither, so each second try needed a query first.
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
import time

import pytest
import record_fixtures
import test_collection_field_admission as fields_admission
from fastmcp import Client
from lifecycle_fixtures import PLANNING_PATH, planning_manifest
from test_agent_tool_surface import _call, _session
from test_agent_tool_surface import build as build  # noqa: F401
from test_collection_store_s1_gate import ROW
from test_collection_store_service import _store_thread_held_with_intake_on
from test_collection_store_service import service as service  # noqa: F401
from test_collection_store_writer import CID, KEY, OTHER, create, manifest_path, manifest_text
from test_collection_store_writer import store as store  # noqa: F401
from test_governance_egress import write_scope
from test_records_receipt_names_the_row import _tool
from test_records_receipt_names_the_row import served as served  # noqa: F401

from evermatter import page_ids, records, row_refusal, write_intake, write_intake_guard
from evermatter import server as server_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import tokens
from evermatter.governance import policy
from evermatter.governance.principal import (
    ClientBinding,
    OriginSessionBinding,
    RequestPrincipal,
)
from evermatter.record_memory import record_memory

NOBODY = "44444444-4444-4444-8444-444444444444"
EDIT = {"collection": CID, "why": "Correct it"}


@pytest.fixture(autouse=True)
def _a_slow_machine_still_reads_the_row(monkeypatch) -> None:
    """The refusal gives up its read early, which these tests are not about."""
    monkeypatch.setattr(row_refusal, "_READ_SECONDS", 20.0)


async def _row(client, title: str) -> dict:
    rows = (await _tool(client, "query_records", {"collection": CID}))["rows"]
    return next(row for row in rows if row["title"] == title)


def _refused(reply: dict, code: str, values: dict, item_id: str) -> dict:
    """The refusal names the row's id now and `values`, and asks for no query."""
    error = reply["error"]
    assert error["code"] == code, error
    assert error.get("current_values") == values, error
    assert item_id in error["message"] and "Query it again" not in error["message"], error
    assert "retry" not in error, "the agent decides whether its change still fits"
    assert error["kept"]["ref"], "the save is kept, so that one id finishes it"
    return error


def _serve(run, monkeypatch, service):  # noqa: F811
    async def main():
        async with Client(server_module.build_server(require_auth=False)) as client:
            return await run(client)

    try:
        return asyncio.run(main())
    finally:
        write_intake.stop(service.root)


def test_the_id_from_either_refusal_makes_the_same_edit_land(served, service, monkeypatch) -> None:  # noqa: F811
    async def run(client):
        added = await _tool(client, "add_record", {**EDIT, "item": {"title": "Panel shipment", "count": 1}})
        moved = await _tool(client, "edit_record", {**EDIT, "record": added["id"], "changes": {"count": 2}})
        stale = await _tool(client, "edit_record", {**EDIT, "record": added["id"], "changes": {"count": 3}})
        _refused(stale, "STALE_ITEM", {"count": 2}, moved["id"])
        assert (await _row(client, "Panel shipment"))["count"] == 2
        second = await _tool(client, "edit_record", {**EDIT, "record": moved["id"], "changes": {"count": 3}})
        assert second["outcome"] == "committed", second

        key = (await _row(client, "Panel shipment"))["record_id"]
        by_key = await _tool(client, "edit_record", {
            **EDIT, "record": key, "changes": {"title": "Panel delivery"}, "options": {"delete_fields": ["count"]}})
        _refused(by_key, "ITEM_ID_IS_KEY", {"title": "Panel shipment", "count": 3}, second["id"])
        assert (await _row(client, "Panel shipment"))["id"] == second["id"]
        third = await _tool(client, "edit_record", {
            **EDIT, "record": second["id"], "changes": {"title": "Panel delivery"},
            "options": {"delete_fields": ["count"]}})
        assert third["outcome"] == "committed", third

    _serve(run, monkeypatch, service)


def test_the_kept_copy_of_an_edit_by_key_lands_with_the_id_from_the_refusal(served, service, monkeypatch) -> None:  # noqa: F811
    async def run(client):
        old = (await _row(client, "Canonical"))["id"]
        moved = await _tool(client, "edit_record", {**EDIT, "record": old, "changes": {"count": 2}})
        reply = await _tool(client, "edit_record", {**EDIT, "record": ROW, "changes": {"count": 3}})
        ref = _refused(reply, "ITEM_ID_IS_KEY", {"count": 2}, moved["id"])["kept"]["ref"]
        redeemed = await _tool(client, "manage_memory", {
            "operation": "review.redeem_save", "arguments": {"ref": ref, "overrides": {"record": moved["id"]}}})
        assert "error" not in redeemed, redeemed
        assert (await _row(client, "Canonical"))["count"] == 3, redeemed

    _serve(run, monkeypatch, service)


def test_a_file_row_and_a_plan_item_get_the_same_refusals(build) -> None:  # noqa: F811
    async def scenario(client):
        await _call(client, "manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH,
            "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT, "why": "Track published entries", "scaffold": True}})
        row = await _call(client, "add_record", {
            "collection": "Publications ledger", "item": record_fixtures.ledger_item(), "why": "Log the first entry"})
        edit = {"collection": "Publications ledger", "why": "Corrected count"}
        moved = await _call(client, "edit_record", {**edit, "record": row["id"], "changes": {"word_count": 50}})
        stale = await _call(client, "edit_record", {**edit, "record": row["id"], "changes": {"word_count": 60}})
        _refused(stale, "STALE_ITEM", {"word_count": 50}, moved["id"])
        again = await _call(client, "edit_record", {**edit, "record": moved["id"], "changes": {"word_count": 60}})
        assert again["outcome"] == "committed", again

        await _call(client, "manage_memory", {"operation": "plans.create", "arguments": {
            "manifest_path": PLANNING_PATH, "manifest_text": planning_manifest(), "why": "Plan the delivery",
            "scaffold": True}})
        item = await _call(client, "add_plan_item", {
            "collection": "Delivery plan", "item": {"title": "Ship the cutover"}, "why": "Capture the work"})
        change = {"collection": "Delivery plan", "why": "It is settled"}
        first = await _call(client, "edit_plan_item", {**change, "plan_item": item["id"], "status": "cancelled"})
        assert first["outcome"] == "committed", first
        late = await _call(client, "edit_plan_item", {**change, "plan_item": item["id"], "status": "completed"})
        _refused(late, "STALE_ITEM", {"status": "cancelled"}, first["id"])
        rows = (await _call(client, "query_plan_items", {"collection": "Delivery plan"}))["rows"]
        by_key = await _call(client, "edit_plan_item", {
            **change, "plan_item": rows[0]["plan_id"], "status": "completed"})
        _refused(by_key, "ITEM_ID_IS_KEY", {"status": "cancelled"}, first["id"])
        last = await _call(client, "edit_plan_item", {**change, "plan_item": first["id"], "status": "completed"})
        assert last["outcome"] == "committed", last

    _session(build(), scenario)


def _reading_call(error: dict) -> tuple[str, dict]:
    """The tool and the arguments of the call that the refusal says to make first."""
    (text,) = re.findall(r"First read the row with (\w+\(.*?\))\. ", error["message"])
    call = ast.parse(text, mode="eval").body
    return call.func.id, {word.arg: ast.literal_eval(word.value) for word in call.keywords}


def test_a_refused_text_edit_says_to_read_the_text_first(served, service, monkeypatch) -> None:  # noqa: F811
    """Defect: the refusal said to send the edit again and did not mention the text, which another session had
    replaced in the meantime, so the advice led to its loss."""
    async def run(client):
        first = await _tool(client, "add_record", {
            **EDIT, "item": {"title": "Panel shipment", "count": 1}, "body": "Two crates.\n"})
        other = await _tool(client, "edit_record", {
            **EDIT, "record": first["id"], "changes": {}, "body": "Two crates. One is broken.\n"})
        assert other["outcome"] == "committed", other
        key = (await _row(client, "Panel shipment"))["record_id"]
        for named, code in ((first["id"], "STALE_ITEM"), (key, "ITEM_ID_IS_KEY")):
            for changes in ({}, {"count": 2}):
                reply = await _tool(client, "edit_record", {
                    **EDIT, "record": named, "changes": changes, "body": "Three crates.\n"})
                error = reply["error"]
                assert error["code"] == code and "Not shown whole here: body." in error["message"], error
                assert "broken" not in str(error) and error.get("current_values", {}) == dict.fromkeys(changes, 1)
                tool, arguments = _reading_call(error)
                assert "One is broken." in str(await _tool(client, tool, arguments))
        assert "One is broken." in str(await _tool(client, tool, arguments)), "no refused edit wrote"
        landed = await _tool(client, "edit_record", {
            **EDIT, "record": other["id"], "changes": {}, "body": "Three crates. One is broken.\n"})
        assert landed["outcome"] == "committed", landed
        assert "Three crates. One is broken." in str(await _tool(client, tool, arguments))

    _serve(run, monkeypatch, service)


def test_a_text_edit_that_waits_in_the_queue_lands(served, service, monkeypatch) -> None:  # noqa: F811
    async def run(client):
        old = (await _row(client, "Canonical"))["id"]
        with _store_thread_held_with_intake_on(service, monkeypatch):
            queued = await _tool(client, "edit_record", {
                **EDIT, "record": old, "changes": {}, "body": "Three crates.\n"})
            assert queued.get("state") == "queued", queued
        deadline = time.monotonic() + 60
        while (await _row(client, "Canonical"))["id"] == old and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        assert "Three crates." in str(await _tool(client, "record_memory", {
            "action": "query", "collection": CID, "item_key": ROW}))

    _serve(run, monkeypatch, service)


def test_a_cut_value_is_read_before_the_edit_is_sent_again(served, service, monkeypatch) -> None:  # noqa: F811
    async def run(client):
        long = "Panel shipment " + "with a long name " * 30 + "for the hall"
        first = await _tool(client, "add_record", {**EDIT, "item": {"title": long, "count": 1}})
        moved = await _tool(client, "edit_record", {**EDIT, "record": first["id"], "changes": {"title": long + " upstairs"}})
        reply = await _tool(client, "edit_record", {
            **EDIT, "record": first["id"], "changes": {"title": "Panels", "count": 2}})
        error = reply["error"]
        assert "Not shown whole here: title." in error["message"], error
        assert "[cut:" in error["current_values"]["title"] and error["current_values"]["count"] == 1, error
        tool, arguments = _reading_call(error)
        assert "for the hall upstairs" in str(await _tool(client, tool, arguments))
        assert moved["id"] in error["message"]

    _serve(run, monkeypatch, service)


def test_an_empty_field_is_shown_as_empty_and_needs_no_read(served, service, monkeypatch) -> None:  # noqa: F811
    async def run(client):
        first = await _tool(client, "add_record", {**EDIT, "item": {"title": "Panel shipment"}})
        filled = await _tool(client, "edit_record", {**EDIT, "record": first["id"], "changes": {"title": "Panels", "count": 1}})
        moved = await _tool(client, "edit_record", {
            **EDIT, "record": filled["id"], "changes": {}, "options": {"delete_fields": ["count"]}})
        key = (await _row(client, "Panels"))["record_id"]
        by_key = await _tool(client, "edit_record", {**EDIT, "record": key, "changes": {"count": 2}})
        error = _refused(by_key, "ITEM_ID_IS_KEY", {"count": None}, moved["id"])
        assert "send it again" in error["message"] and "First read" not in error["message"], error

    _serve(run, monkeypatch, service)


def test_a_refused_text_edit_in_files_names_the_file_to_read(build) -> None:  # noqa: F811
    async def scenario(client):
        await _call(client, "manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH,
            "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT, "why": "Track published entries", "scaffold": True}})
        await _call(client, "manage_memory", {"operation": "plans.create", "arguments": {
            "manifest_path": PLANNING_PATH, "manifest_text": planning_manifest(), "why": "Plan the delivery",
            "scaffold": True}})
        for add, edit, named, collection, item in (
            ("add_record", "edit_record", "record", "Publications ledger", record_fixtures.ledger_item()),
            ("add_plan_item", "edit_plan_item", "plan_item", "Delivery plan", {"title": "Ship the cutover"}),
        ):
            common = {"collection": collection, "why": "Keep the text"}
            first = await _call(client, add, {**common, "item": item, "body": "The first text.\n"})
            empty = {"changes": {}} if edit == "edit_record" else {}
            other = await _call(client, edit, {**common, **empty, named: first["id"], "body": "The other text.\n"})
            assert other["outcome"] == "committed", other
            stale = await _call(client, edit, {**common, **empty, named: first["id"], "body": "My text.\n"})
            error = stale["error"]
            assert error["code"] == "STALE_ITEM" and "Not shown whole here: body." in error["message"], error
            tool, arguments = _reading_call(error)
            assert "The other text." in str(await _call(client, tool, arguments))
            mine = await _call(client, edit, {**common, **empty, named: other["id"], "body": "My text.\n"})
            assert mine["outcome"] == "committed", mine
            assert "My text." in str(await _call(client, tool, arguments))

    _session(build(), scenario)


def test_a_differing_plan_item_shows_what_the_item_holds(store) -> None:  # noqa: F811
    create(store, "planning")
    def add(**item):
        return fields_admission.tool(store, "plan_memory", action="add", collection=CID, why="plan it",
                                     item={"title": "Paint the hall", **item}, body="Two coats.\n")
    add()
    with pytest.raises(OpError) as refused:
        add(status="completed")
    assert refused.value.code == "PLAN_ID_CONFLICT"
    assert refused.value.details["current_values"] == {"status": "candidate"}
    assert "If it is another one, save it with a value in title that tells the two apart." in refused.value.remediation


def test_a_key_that_no_row_of_the_collection_has_names_no_id_and_no_value(served, service, monkeypatch) -> None:  # noqa: F811
    async def run(client):
        return [(await _tool(client, "edit_record", {**EDIT, "record": key, "changes": {"count": 3}}))["error"]
                for key in (NOBODY, CID)]

    for error in _serve(run, monkeypatch, service):
        assert error["code"] == "ITEM_NOT_FOUND" and "current_values" not in error, error
        assert "Nothing was saved" in error["message"] or error["message"].startswith("Not saved:"), error


def test_a_refused_edit_does_not_wait_behind_an_open_save(served, service, monkeypatch) -> None:  # noqa: F811
    """While the store works, a save waits in the queue. These two are refused at once, the key also behind another save."""
    async def run(client):
        old = (await _row(client, "Canonical"))["id"]
        moved = await _tool(client, "edit_record", {**EDIT, "record": old, "changes": {"count": 3}})
        with _store_thread_held_with_intake_on(service, monkeypatch):
            started = time.monotonic()
            stale = await _tool(client, "edit_record", {**EDIT, "record": old, "changes": {"count": 4}})
            queued = await _tool(client, "add_record", {**EDIT, "item": {"title": "Panel shipment"}})
            assert queued.get("state") == "queued", queued
            by_key = await _tool(client, "edit_record", {**EDIT, "record": ROW, "changes": {"count": 4}})
            assert time.monotonic() - started < 9, "the refusals waited for the store"
        for reply, code in ((by_key, "ITEM_ID_IS_KEY"), (stale, "STALE_ITEM")):
            assert "queued_write" not in reply, reply
            _refused(reply, code, {"count": 3}, moved["id"])
        assert (await _row(client, "Canonical"))["id"] == moved["id"]
        landed = await _tool(client, "edit_record", {**EDIT, "record": moved["id"], "changes": {"count": 4}})
        assert "error" not in landed, landed
        # It may take its turn after the add that still waits.
        deadline = time.monotonic() + 30
        while (await _row(client, "Canonical"))["count"] != 4 and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        assert (await _row(client, "Canonical"))["count"] == 4, landed

    _serve(run, monkeypatch, service)


def _change(store, key, body=None, **changes) -> None:  # noqa: F811
    """Write the fields once more since the row was added, so that an edit of them by key is refused."""
    _, version = store.current_guards(CID, key)
    fields_admission.tool(store, "record_memory", action="update", collection=CID,
                          item_id=page_ids.part_id(key, version), changes=changes, why="move it",
                          **({} if body is None else {"body": body}))


def _refusal(store, who, item_id, changes) -> OpError:  # noqa: F811
    with pytest.raises(OpError) as refused:
        fields_admission.tool(store, "record_memory", who=who, action="update", collection=CID, item_id=item_id,
                              changes=changes, why="try")
    return refused.value


def test_a_hidden_row_reads_as_no_row(store, tmp_path, monkeypatch) -> None:  # noqa: F811
    create(store)
    store.append_record(CID, item={"title": "Allowed"}, item_key=KEY, why="capture")
    store.append_record(CID, item={"title": "Protected"}, item_key=OTHER, why="capture")
    write_scope(store.root, paths=f"Records/**/{OTHER}.md")
    scope_id = next(iter(policy.load(store.root).scopes))
    config = tmp_path / "host-boundary.json"
    config.write_text(json.dumps({"version": 1, "default_denied_scope_ids": [scope_id], "clients": [{
        "issuer": "urn:fixture:issuer", "client_id": "configured-client", "denied_scope_ids": [scope_id]}]}))
    monkeypatch.setenv("EVERMATTER_CONNECTOR_BOUNDARY_CONFIG", str(config))
    limited = RequestPrincipal(
        "owner", surface="mcp", issuer_family="mcp-oauth:fixture", remote_owner=True,
        client_binding=ClientBinding("urn:fixture:issuer", "configured-client"),
        origin_session=OriginSessionBinding("fixture-session", "fixture-generation", "fixture-audience"))

    assert _refusal(store, limited, KEY, {"title": "x"}).code == "COLLECTION_CONNECTOR_LIMITED"
    for hidden, absent in ((OTHER, NOBODY), (page_ids.part_id(OTHER, "x"), page_ids.part_id(NOBODY, "x"))):
        seen, unseen = (_refusal(store, limited, item_id, {"title": "x"}) for item_id in (hidden, absent))
        assert "current_values" not in seen.details and "Protected" not in str(seen)
        assert (seen.code, seen.message.replace(hidden, "<id>"), seen.remediation) == (
            unseen.code, unseen.message.replace(absent, "<id>"), unseen.remediation)


def test_a_hidden_field_reads_like_a_field_that_no_row_has(store) -> None:  # noqa: F811
    """A field the caller may not see reads like a field that no row has."""
    fields_admission.create(store)
    _change(store, KEY, count=7, label="first-place")
    _change(store, KEY, count=1, label="invented-place")
    owner = _refusal(store, fields_admission.OWNER, KEY, {"count": 5, "label": "elsewhere"})
    assert owner.details["current_values"] == {"count": 1, "label": "invented-place"}

    (first, *_) = store.connection.execute("SELECT row_version,payload_hash FROM items WHERE item_key=?", (KEY,)).fetchall()
    old = page_ids.part_id(KEY, tokens.item_version(CID, KEY, *first))
    fields_admission.tool(store, "record_memory", action="update", collection=CID, item_id=old,
                          changes={"count": 2, "label": "moved-place"}, why="move it")
    stale = _refusal(store, fields_admission.OWNER, old, {"label": "elsewhere"})
    assert stale.code == "STALE_ITEM" and stale.details["current_values"] == {"label": "moved-place"}

    for item_id in (KEY, old):
        hidden, absent = (_refusal(store, fields_admission.GUEST, item_id, {"count": 5, name: "elsewhere"})
                          for name in ("label", "undeclared"))
        # Each refusal names the field as its caller sent it, and is otherwise the same.
        assert "-place" not in str(hidden) and "Not shown whole here: label." in hidden.remediation, hidden
        assert (hidden.code, hidden.message) == (absent.code, absent.message)
        assert hidden.remediation.replace("label", "undeclared") == absent.remediation
        assert hidden.details.get("current_values") == absent.details.get("current_values")


def test_a_long_value_is_cut_with_a_mark_that_says_so(store) -> None:  # noqa: F811
    create(store)
    store.append_record(CID, item={"title": "First", "count": 1}, item_key=KEY, why="capture")
    _change(store, KEY, title="long " * 200)
    values = _refusal(store, fields_admission.OWNER, KEY, {"title": "Short", "count": 2}).details["current_values"]
    assert values["count"] == 1
    assert values["title"].startswith("long long") and "[cut: 300 of 1000 characters]" in values["title"]
    assert len(values["title"]) < 350


def test_a_store_that_is_busy_for_a_moment_is_asked_again(store, monkeypatch) -> None:  # noqa: F811
    """The store publishes the save before this one, so the first reads of its row find it taken."""
    create(store)
    fields_admission.tool(store, "record_memory", action="append", collection=CID, item={"title": "One", "count": 1},
                          item_key=KEY, why="add it")
    _change(store, KEY, count=5)
    reads, read = [], write_intake_guard.current_row

    def busy_at_first(*arguments):
        reads.append(1)
        if len(reads) <= 2:  # the copy that the intake keeps reads the row too, once
            raise OpError("COLLECTION_STORE_BUSY", "collection store handoff is in progress")
        return read(*arguments)

    monkeypatch.setattr(write_intake_guard, "current_row", busy_at_first)
    refused = _refusal(store, fields_admission.OWNER, KEY, {"count": 2})
    assert refused.details["current_values"] == {"count": 5}


def test_a_row_that_cannot_be_read_leaves_the_refusal_as_it_was(store, monkeypatch) -> None:  # noqa: F811
    create(store)
    store.append_record(CID, item={"title": "First"}, item_key=KEY, why="capture")
    _change(store, KEY, title="Allowed", body="Theirs.\n")

    def unreadable(*_args, **_kwargs):
        raise OSError("the row cannot be read")

    monkeypatch.setattr(write_intake_guard, "current_row", unreadable)
    refused = _refusal(store, fields_admission.OWNER, KEY, {"title": "x"})
    assert refused.code == "ITEM_ID_IS_KEY" and "current_values" not in refused.details
    with pytest.raises(OpError) as text:
        fields_admission.tool(store, "record_memory", action="update", collection=CID, item_id=KEY, body="Mine.\n",
                              why="try")
    assert "Read the row's text too" in text.value.remediation and "send it again" not in str(text.value)
    assert refused.details["current_id"] in refused.message and "wrote title" in refused.message


@pytest.mark.parametrize("form", ["store", "files"])
def test_a_text_is_edited_as_a_field_is(request, tmp_path, form) -> None:
    """Defect: `edit_record` advertised a text, and the command behind it refused every update that sent one."""
    if form == "store":
        backend = request.getfixturevalue("store")
        create(backend)

        def call(action, **more):
            return fields_admission.tool(backend, "record_memory", action=action, collection=CID, **more)
    else:
        root = tmp_path / "files"
        (root / "Knowledge Base").mkdir(parents=True)
        (root / "Knowledge Base/log.md").write_text("# Log\n")
        records.create_collection(root, manifest_path(), manifest_text(), why="track shipments")

        def call(action, **more):
            return record_memory(root, action, collection=CID, **more)

    def item_id(receipt):
        return page_ids.part_id(receipt["item_key"], receipt["after_item_hash"])

    added = call("append", item={"title": "Panel shipment", "count": 1}, body="Two crates.\n", why="track it")
    texts = [item_id(added)]
    for body, more in (("Three crates.\n", {}), ("Four crates.\n", {"changes": {"count": 4}}), ("", {})):
        edited = call("update", item_id=texts[-1], body=body, why="correct the text", **more)
        assert edited["outcome"] == "committed"
        texts.append(item_id(edited))
    row = call("query")["rows"][0]
    assert (row["title"], row["count"]) == ("Panel shipment", 4)
    history = call("history", item_key=added["item_key"], limit=10)
    assert "Two crates." in str(history) and len(history["revisions"]) >= 3, history

    with pytest.raises(OpError) as stale:
        call("update", item_id=texts[0], body="Mine.\n", why="correct the text")
    assert stale.value.code == "STALE_ITEM"
    with pytest.raises(OpError) as nothing:
        call("update", item_id=texts[-1], why="change nothing")
    assert nothing.value.code == "INVALID_RECORD_ARGUMENTS" and "body" in nothing.value.message


def test_a_collection_that_holds_no_text_refuses_one(store) -> None:  # noqa: F811
    text = manifest_text(layout="markdown-log").replace(
        "  item: {level: 3, key: record_id}",
        "  item_heading: {level: 3, fields: [{name: title, type: string}], separator: ' · '}\n"
        "  child_rows: {prefix: '- ', delimiter: '|', fields: [field, value], container_field: details}\n"
        "  insertion: newest-first",
    ).replace("    count: {type: integer}", "    count: {type: integer}\n    details: {type: array, items: {type: object}}")
    store.create_collection(manifest_path(), text, why="track shipments", scaffold=False)
    added = fields_admission.tool(store, "record_memory", action="append", collection=CID, why="track it",
                                  item={"title": "Panel shipment", "count": 1})
    with pytest.raises(OpError) as refused:
        fields_admission.tool(store, "record_memory", action="update", collection=CID, body="A text.\n", why="add it",
                              item_id=page_ids.part_id(added["item_key"], added["after_item_hash"]))
    assert refused.value.code == "UNREPRESENTABLE_RECORD_BODY"


def test_the_advice_stays_within_the_bound_of_a_refusal() -> None:
    then = "If your change still fits, send it again with id aaaaaaa.bbbb."
    advice = row_refusal._advice([f"field_{number}" for number in range(200)], "read_memory(path='a.md')", then)
    assert "read_memory(path='a.md')" in advice and advice.endswith(then) and len(advice.encode()) <= 512
    longest = row_refusal._advice(["body"], f"read_memory(path='{'long name ' * 60}.md')", then)
    assert longest == f"First read the whole row. {then}"
