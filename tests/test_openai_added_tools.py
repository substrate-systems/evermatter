"""The tools that only the list of OpenAI's apps has: their calls, their help, and the texts written for that list."""

from __future__ import annotations

import hashlib
import json

import pytest
from record_fixtures import (
    LEDGER_COLLECTION_PATH,
    LEDGER_MANIFEST_TEXT,
    ledger_item,
    setup_ledger_collection,
)
from test_cloud_upload_bridge import LOGIN_A, _mcp_origin, _run
from test_cloud_upload_bridge import cell as cell  # noqa: F401 - the fixture, by name
from test_openai_tool_list import _ask

from evermatter import (
    adoption_run,
    capabilities,
    cloud_cell,
    commands,
    openai_added_tools,
    upload_handoff,
)
from evermatter.public_surface import _CONTEXT, DOORS, help_for, public_surface

#: Calls of each added tool, one or more for each thing that it does.
CALLS = {
    "find_entity": [{"name": "Example Person"}],
    "query_data_file": [{"file": "a.csv"}],
    "read_review_item": [{"review_item": "r"}],
    "create_entity": [{"name": "Example Person", "kind": "person", "summary": "s", "relationship": "dentist"}],
    "add_records": [{"collection": "L", "why": "w", "rows": [{"item": {"a": 1}, "source": "s"}],
                     "expected_container_hash": "h"}],
    "delete_page": [{"page": "a.md"}],
    "restore_page": [{"trash_path": "t"}],
    "save_skill_file": [{"skill": "s", "file": "references/a.md", "text": "t"}],
    "name_speakers": [{"recording": "a.m4a", "names": {"S1": "Example Person"}}],
    "file_import": [{"path": "Knowledge Base/x"}],
    "cancel_import": [{"id": "x"}],
    "finish_kept_save": [{"save_id": "evermatter://queued-write/0"}],
    "check_progress": [{"of": of, "id": "upload-0123456789abcdef"}
                       for of in ("upload", "save", "recording", "folder_import")],
    "list_pages": [{"show": "folder"}, {"show": "deleted"}],
    "show_sharing": [{"show": "rules"}, {"show": "one_page", "pages": ["a"]},
                     {"show": "several_pages", "pages": ["a", "b"]}],
    "change_sharing": [{"do": "undo"}, {"do": "undo", "proposal_id": "p"}, {"do": "pause", "rule_ids": ["r"]},
                       {"do": "resume", "rule_ids": ["r"]}],
    "find_linked_pages": [{"page": "a.md"}, {"page": "a.md", "show": "linking_here"}, {"page": "a.md", "show": "related"}],
    "show_history": [{"of": "subject", "subject": "x"}, {"of": "subject", "page": "a.md"},
                     {"of": "record", "collection": "L", "item": "i"}, {"of": "plan", "collection": "L", "item": "i"}],
    "describe_collection": [{"kind": "records", "collection": "L"}, {"kind": "plan", "collection": "L"}],
    "move_page": [{"page": "a.md", "new_path": "b.md"}, {"page": "a.md", "kind": "receipt", "reason": "r"},
                  {"page": "a.md", "kind": "receipt", "reason": "r", "preview": True}],
    "set_page_sensitivity": [{"page": "a.md", "sensitivity": ["health"], "reason": "r"},
                             {"page": "a.md", "sensitivity": ["health"], "reason": "r", "preview": True},
                             {"page": "a.md", "revert_record": "x", "reason": "r"}],
    "remove_record": [{"collection": "L", "record": "r", "why": "w"}, {"collection": "L", "held": "h", "why": "w"}],
    "transcribe_recording": [{"recording": "a"}, {"recording": "a", "run": "retry"}, {"recording": "a", "run": "again"}],
    "create_plan": [{"title": "House"}],
    "change_collection": [{"kind": "records", "collection": "L", "why": "w", "title": "M"},
                          {"kind": "plan", "collection": "L", "why": "w", "title": "M"}],
}


@pytest.fixture
def served(monkeypatch):
    """Serve the block's texts and calls as a Cloud login with the given list gets them."""
    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda *args, **kwargs: True)
    offered = commands.product_commands_for("mcp", cloud=True, upload_bridge=True)

    def as_list(tool_list):
        return capabilities.active_surface(capabilities.ActiveSurfaceDescriptor(
            "cloud", "full", True, tuple(command.name for command in offered), tool_shape="public", tool_list=tool_list))

    return offered, as_list


def test_a_call_of_each_added_tool_is_written_back_as_it_was_sent(served):
    """A reply names the next step with the same tool and fields, so the way from call to operation has a way back."""
    _, as_list = served
    assert {tool.name for tool in openai_added_tools.TOOLS} == set(CALLS)
    with as_list(capabilities.OPENAI_LIST):
        for tool in openai_added_tools.TOOLS:
            for wire in CALLS[tool.name]:
                body = tool.model.model_validate(wire).model_dump(exclude_none=True)
                called = tool.translate(body, _CONTEXT)
                name, spelled = capabilities.active_spell_call(*called)
                if tool.name == "change_collection":
                    # A step that names this tool never repeats what was changed, so only the tool is compared.
                    assert name == tool.name
                    continue
                # A field at its default is left out, so the operation is compared and not the spelling.
                back = tool.model.model_validate(spelled).model_dump(exclude_none=True)
                assert (name, tool.translate(back, _CONTEXT)) == (tool.name, called), wire


@pytest.mark.parametrize("tool_list", [capabilities.FULL_LIST, capabilities.OPENAI_LIST])
def test_read_instructions_answers_for_every_tool_of_its_own_list(served, tool_list):
    offered, as_list = served
    with as_list(tool_list):
        names = public_surface().listed_names(offered)
        answers = {name: json.dumps(help_for(name, offered)) for name in names}
    assert {"search_memory", "read_page", "read_instructions"} <= set(answers)
    if tool_list == capabilities.OPENAI_LIST:
        named = {name for name, text in answers.items() for door in DOORS.values() if door in text}
        assert not named and not set(DOORS.values()) & set(names)


def test_a_step_written_for_the_short_list_names_a_tool_that_it_has(served):
    _, as_list = served
    with as_list(capabilities.FULL_LIST):
        full = upload_handoff._status_step("upload-0123456789abcdef"), adoption_run.continue_text("run-1")  # noqa: SLF001
    with as_list(capabilities.OPENAI_LIST):
        step, text = upload_handoff._status_step("upload-0123456789abcdef"), adoption_run.continue_text("run-1")  # noqa: SLF001
        assert public_surface().resolve(step["tool"], step["arguments"], served[0], strict=True, passthrough=frozenset())
    assert (step["tool"], step["arguments"]) == ("check_progress", {"of": "upload", "id": "upload-0123456789abcdef"})
    assert "another app" not in text and "an app that can do it" in text and "run-1" in text
    assert full[0]["tool"] == DOORS["read"] and "submit structured proposals via" in full[1]


def test_codex_on_cloud_is_offered_no_way_to_keep_a_secret_and_leaves_no_copy(cell):
    """Defect: the reply named an option that this list does not have, and the refused call kept the whole text."""
    key, app, vault = cell
    headers = _mcp_origin(key, LOGIN_A) | {cloud_cell.GATEWAY_CLIENT_HEADER: "Codex"}
    sent = {"title": "Harbour locker", "source_kind": "note"}

    async def scenario(client):
        async def call(**more):
            arguments = {"name": "save_source", "arguments": {**sent, **more}}
            return json.dumps((await _ask(client, "tools/call", arguments, headers))["result"])

        cut = await call(content="The harbour card is 4111 1111 1111 1111.")
        assert "Removed a card number" in cut and "keep_secret" not in cut

        refused = await call(content="The locker opens with brontosaur-lantern.", options={"keep_secret": True})
        assert "error" in refused and "kept" not in json.loads(json.loads(refused)["content"][0]["text"])["error"]
        rows = b"".join(path.read_bytes() for path in vault.rglob("*write-intake*") if path.is_file())
        assert b"brontosaur-lantern" not in rows

        page = vault / "Knowledge Base/Sources/Notes/2027-01-01-locker.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text("---\ntype: source\nkept_on_request: true\n---\n\n# Locker\n\nfirst-word\n", encoding="utf-8")
        corrected = await call(content="The locker opens with brontosaur-lantern.", options={"correction": {
            "supersedes": "Knowledge Base/Sources/Notes/2027-01-01-locker.md", "reason": "the word changed",
            "expected_hash": hashlib.sha256(page.read_bytes()).hexdigest()}})
        assert "KEEP_SECRET_NOT_ALLOWED" in corrected, corrected

    _run(app, scenario)


def test_either_list_finds_and_finishes_a_kept_save_and_an_unlisted_one_stays_kept(cell):
    """One client can meet both lists: a login that the gateway names Codex gets the short one."""
    key, app, vault = cell
    setup_ledger_collection(vault)
    named = {cloud_cell.GATEWAY_CLIENT_HEADER: "Codex"}

    async def scenario(client):
        async def call(tool, arguments, short):
            headers = _mcp_origin(key, LOGIN_A) | (named if short else {})
            result = (await _ask(client, "tools/call", {"name": tool, "arguments": arguments}, headers))["result"]
            payload = json.loads(result["content"][0]["text"])
            return payload if "error" in payload else payload.get("result", payload)

        async def kept(tool, arguments, short):
            answer = await call(tool, arguments, short)
            assert "kept" in answer.get("error", {}), answer
            return answer["error"]["kept"]

        add = {"collection": LEDGER_COLLECTION_PATH, "why": "Log an entry", "hold": False}
        from_full = await kept("add_record", {**add, "item": ledger_item(slug="first", word_count="many")}, False)
        from_short = await kept("add_record", {**add, "item": ledger_item(slug="second", word_count="many")}, True)
        unlisted = await kept(DOORS["write"], {"operation": "records.create", "arguments": {
            "scaffold": True, "manifest_path": LEDGER_COLLECTION_PATH.replace("Publications", "Readings"),
            "manifest_text": LEDGER_MANIFEST_TEXT.replace("collection_version: 1", "collection_version: one"),
            "why": "Keep a list"}}, False)
        assert from_short["redeem"] == {"tool": "finish_kept_save", "args": {"save_id": from_short["ref"]}}
        found = json.dumps(await call("check_progress", {"of": "save"}, True))
        assert from_full["ref"] in found and not [door for door in DOORS.values() if door in found]

        # The collection now takes words there, so the same save can go through.
        page = vault / LEDGER_COLLECTION_PATH
        page.write_text(page.read_text(encoding="utf-8").replace("type: integer", "type: string"), encoding="utf-8")
        refused = await call("finish_kept_save", {"save_id": unlisted["ref"]}, True)
        assert "The save stays kept" in json.dumps(refused)
        done = await call("finish_kept_save", {"save_id": from_full["ref"]}, True)
        assert done["redeemed"] == {"ref": from_full["ref"], "state": "applied"}
        done = await call(DOORS["write"], {"operation": "review.redeem_save",
                                           "arguments": {"ref": from_short["ref"]}}, False)
        assert done["redeemed"] == {"ref": from_short["ref"], "state": "applied"}
        waiting = await call(DOORS["read"], {"operation": "review.queued_write", "arguments": {}}, False)
        assert unlisted["ref"] in json.dumps(waiting) and from_full["ref"] not in json.dumps(waiting)

    _run(app, scenario)
