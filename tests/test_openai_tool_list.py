"""ChatGPT and Codex get a tool list of their own on Evermatter Cloud, and every other login keeps the full one.

The gateway here is the stand-in of `test_cloud_upload_bridge`, so each request goes through a server's real HTTP app.
`scripts/dump-tool-schemas.py` writes the fixture of the list.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from test_cloud_upload_bridge import LOGIN_A, TOKEN, _mcp_origin, _run
from test_cloud_upload_bridge import cell as cell

from evermatter import (
    capabilities,
    cloud_address,
    cloud_cell,
    commands,
    openai_added_tools,
    openai_serving,
    openai_tools,
    server,
)
from evermatter.cli_ops import OpError
from evermatter.public_surface import DOORS, help_for, public_surface

FIXTURE = Path(__file__).parent / "fixtures" / "mcp_openai_tool_list.json"
#: What Codex keeps of one plugin's tools, and of one description.
LIST_BYTES, DESCRIPTION_BYTES, TOOL_BYTES = 62_000, 1_000, 8_000
CHATGPT = {**LOGIN_A, "client_id": "https://chatgpt.com/oauth/synthetic/client.json"}

_KEPT_BY_CODEX = {"type", "description", "enum", "items", "properties", "required", "additionalProperties", "anyOf",
                  "oneOf", "allOf", "$ref", "$defs", "definitions", "encrypted", "prefixItems"}


def _as_codex_reads(schema):
    """An input schema as Codex sends it to the model: `const` becomes `enum`, and the keys that it lacks go."""
    if isinstance(schema, bool):
        return {"type": "string"}
    read = {}
    for key, value in schema.items():
        if key == "const":
            read["enum"] = [value]
        elif key in {"properties", "$defs", "definitions"}:
            read[key] = {name: _as_codex_reads(part) for name, part in value.items()}
        elif key in {"anyOf", "oneOf", "allOf", "prefixItems"}:
            read[key] = [_as_codex_reads(part) for part in value]
        elif key == "items" or (key == "additionalProperties" and not isinstance(value, bool)):
            read[key] = _as_codex_reads(value)
        elif key in _KEPT_BY_CODEX:
            read[key] = value
    if read.get("type") == "object":
        read.setdefault("properties", {})
    if read.get("type") == "array":
        read.setdefault("items", {"type": "string"})
    return read


def _bytes_in_codex(instructions, name, tool) -> int:
    """The bytes that one tool takes of the space that Codex gives a plugin: its server's instructions count again."""
    function = {"type": "function", "name": name, "description": tool["description"], "strict": False,
                "parameters": _as_codex_reads(tool["inputSchema"])}
    space = {"type": "namespace", "name": "mcp__evermatter", "description": instructions, "tools": [function]}
    return len(json.dumps(space, separators=(",", ":"), ensure_ascii=False).encode())


async def _ask(client, method, params=None, headers=None):
    response = await client.post(
        "/mcp", headers={"accept": "application/json, text/event-stream", "content-type": "application/json",
                         "authorization": f"Bearer {TOKEN}", "mcp-protocol-version": "2025-11-25", **(headers or {})},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    assert response.status_code == 200, response.text
    return response.json()


async def _names(client, headers=None) -> set[str]:
    return {tool["name"] for tool in (await _ask(client, "tools/list", headers=headers))["result"]["tools"]}


def _initialize():
    return {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "ChatGPT", "version": "1"}}


def test_a_chatgpt_login_gets_the_committed_list_and_codex_shows_all_of_it(cell):
    key, app, _ = cell
    committed = json.loads(FIXTURE.read_text(encoding="utf-8"))

    async def listed(client):
        headers = _mcp_origin(key, CHATGPT)
        start = (await _ask(client, "initialize", _initialize(), headers))["result"]
        return start["instructions"], (await _ask(client, "tools/list", headers=headers))["result"]["tools"]

    instructions, tools = _run(app, listed)
    assert instructions == committed["instructions"]
    assert {tool["name"]: {name: tool[name] for name in committed["tools"].get(tool["name"], {})}
            for tool in tools} == committed["tools"]
    assert {tool["name"] for tool in tools if (tool.get("_meta") or {}).get("openai/fileParams") == ["files"]} == {
        "save_source", "save_evidence", "upload_files"}, "ChatGPT hands over an attachment only through these fields"
    sizes = {name: _bytes_in_codex(instructions, name, tool) for name, tool in committed["tools"].items()}
    assert sum(sizes.values()) <= LIST_BYTES, sum(sizes.values())
    assert max(sizes.values()) <= TOOL_BYTES
    assert {name for name, tool in committed["tools"].items()
            if len(tool["description"].encode()) > DESCRIPTION_BYTES} == set()


def test_only_a_login_of_openais_apps_at_todays_address_gets_the_short_list(cell):
    key, app, _ = cell
    named = {cloud_cell.GATEWAY_CLIENT_HEADER: "Codex"}

    async def lists(client):
        return {
            "signed": await _names(client, _mcp_origin(key, CHATGPT)),
            "named": await _names(client, _mcp_origin(key, LOGIN_A) | named),
            "no proof": await _names(client),
            "another app": await _names(client, _mcp_origin(key, LOGIN_A) | {
                cloud_cell.GATEWAY_CLIENT_HEADER: "ChatGPT helper", "user-agent": "openai-mcp/1.0.0"}),
            "a lookalike": await _names(client, _mcp_origin(
                key, {**LOGIN_A, "client_id": "https://chatgpt.com.example/client.json"})),
            "the retired address": await _names(client, _mcp_origin(
                key, {**CHATGPT, "resource": cloud_address.LEGACY_MCP_URL}) | named),
        }

    seen = _run(app, lists)
    short = set(json.loads(FIXTURE.read_text(encoding="utf-8"))["tools"])
    assert seen.pop("signed") == seen.pop("named") == short
    full = seen["no proof"]
    assert set(DOORS.values()) <= full and not set(DOORS.values()) & short
    assert all(names == full for names in seen.values())


def test_a_door_call_from_chatgpt_runs_nothing_and_names_the_tool_that_does_it(cell):
    key, app, vault = cell
    before = {path: path.stat().st_mtime_ns for path in vault.rglob("*.md")}

    async def call(client, name, arguments, headers):
        result = (await _ask(client, "tools/call", {"name": name, "arguments": arguments}, headers))["result"]
        assert json.loads(result["content"][0]["text"])["error"]["code"] == "INVALID_OPERATION"
        return result["content"][0]["text"]

    async def calls(client):
        chatgpt = _mcp_origin(key, CHATGPT)
        carried = await call(client, "manage_memory", {"operation": "connections.create_entity", "arguments": {
            "entity_type": "person", "canonical_name": "Example Person", "summary": "A synthetic person."}}, chatgpt)
        left_out = await call(client, "manage_memory", {"operation": "schema.refresh", "arguments": {}}, chatgpt)
        return carried, left_out

    carried, left_out = _run(app, calls)
    assert "create_entity" in carried and "refresh" in carried
    assert "another app" in left_out and "Nothing ran" in left_out
    assert {path: path.stat().st_mtime_ns for path in vault.rglob("*.md")} == before


def test_the_list_names_no_door():
    committed = json.dumps(json.loads(FIXTURE.read_text(encoding="utf-8")))
    left = [name for name in DOORS.values() if name in committed]
    assert not left and len(openai_tools.INSTRUCTIONS.encode()) <= 120


def test_a_cloud_memory_offers_no_face_operation_and_names_none(cell):
    key, app, vault = cell
    faces = {"faces.status", "faces.set", "faces.name", "faces.delete"}

    async def answers(client):
        listed = await _ask(client, "tools/list")
        described = await _ask(client, "tools/call", {"name": "read_instructions", "arguments": {}})
        refused = [await _ask(client, "tools/call", {"name": door, "arguments": {
            "operation": name, "arguments": {"state": "on"} if name == "faces.set" else {}}})
            for door, name in ((DOORS["read"], "faces.status"), (DOORS["write"], "faces.set"),
                               (DOORS["write"], "faces.name"), (DOORS["write"], "faces.delete"))]
        search = [await _ask(client, "tools/call", {"name": "search_memory", "arguments": {
            "query": "", "people": ["Example Person"]}}, _mcp_origin(key, login)) for login in (LOGIN_A, CHATGPT)]
        return listed, described, refused, search

    listed, described, refused, search = _run(app, answers)
    assert not [name for name in faces if name in json.dumps([listed, described, search])]
    for answer in refused:
        assert json.loads(answer["result"]["content"][0]["text"])["error"]["code"] == "INVALID_OPERATION"
    assert "People in pictures are not recognised here" in json.dumps(search[0])
    # OpenAI's list has no field for people, so the key is refused and never dropped in silence.
    assert "people" in json.dumps(search[1]) and "INVALID_ARGUMENT" in json.dumps(search[1])
    cloud = commands.product_commands_for("mcp", cloud=True, upload_bridge=True)
    local = commands.product_commands_for("mcp")
    full = public_surface(capabilities.FULL_LIST)
    assert not faces & {found.name for door in DOORS.values() for found in full.door_operations(door, cloud)}
    assert faces <= {found.name for door in DOORS.values() for found in full.door_operations(door, local)}
    with pytest.raises(OpError):
        help_for("faces.set", cloud, vault_root=vault)
    assert help_for("faces.set", local, vault_root=vault)


def _sample(schema, defs):
    """The least value that a field's schema takes, so that a call reaches the checks behind the schema."""
    schema = defs[schema["$ref"].rsplit("/", 1)[1]] if "$ref" in schema else schema
    if "const" in schema or schema.get("enum"):
        return schema.get("const", (schema.get("enum") or [None])[0])
    if options := schema.get("anyOf") or schema.get("oneOf"):
        return _sample(options[0], defs)
    if schema.get("type") == "object":
        return {name: _sample(schema["properties"][name], defs) for name in schema.get("required", ())}
    if schema.get("type") == "array":
        return [_sample(schema["items"], defs)]
    return {"integer": 1, "number": 1, "boolean": True}.get(schema.get("type"), "example")


def _names_of_the_other_list(value) -> set[str]:
    """What a reply names that this list does not have: a tool of the other list, a command, or a route to either."""
    short, full = public_surface(capabilities.OPENAI_LIST), public_surface(capabilities.FULL_LIST)
    listed = set(json.loads(FIXTURE.read_text(encoding="utf-8"))["tools"])
    other = {*DOORS.values(), *full.tools, *(command.name for command in commands.PRODUCT_COMMANDS)} - listed
    text = json.dumps(value)
    assert set(short.tools) <= listed
    return {name for name in other if "_" in name and re.search(rf"(?<![\w.]){name}(?!\w)", text)}


def _asked_as_chatgpt(cell, calls):
    """The replies to `calls`, which gets this list's tools and a function that calls one of them."""
    key, app, _ = cell
    headers = _mcp_origin(key, CHATGPT)

    async def scenario(client):
        async def call(name, arguments):
            return (await _ask(client, "tools/call", {"name": name, "arguments": arguments}, headers))["result"]

        return await calls((await _ask(client, "tools/list", headers=headers))["result"]["tools"], call)

    return _run(app, scenario)


@pytest.mark.timeout(300)
def test_every_form_of_the_instructions_answers_and_names_only_this_list(cell):
    async def calls(tools, call):
        index = await call("read_instructions", {"section": "index"})
        given = [{}, *({"profile": name} for name in ("compact", "full", "diagnostics", "session")),
                 *({"section": name} for name in index["structuredContent"]["sections"]),
                 *({"topic": tool["name"]} for tool in tools)]
        return {str(arguments): await call("read_instructions", arguments) for arguments in given}

    replies = _asked_as_chatgpt(cell, calls)
    assert not {name for name, reply in replies.items()
                if reply.get("isError") or "error" in json.loads(reply["content"][0]["text"])}
    found = {name: other for name, reply in replies.items() if (other := _names_of_the_other_list(reply))}
    assert not found, found


@pytest.mark.timeout(300)
def test_no_refused_call_names_a_tool_of_the_other_list(cell):
    """Each tool called with nothing, with the least that its schema takes, and with one of those fields missing."""
    async def calls(tools, call):
        replies = {}
        for tool in tools:
            schema = tool["inputSchema"]
            least = _sample(schema | {"type": "object"}, schema.get("$defs", {}))
            for given in ({}, least, *({key: value for key, value in least.items() if key != left} for left in least)):
                replies[f"{tool['name']} {sorted(given)}"] = await call(tool["name"], given)
        return replies

    replies = _asked_as_chatgpt(cell, calls)
    refused = [name for name, reply in replies.items() if reply.get("isError") or '"error":' in json.dumps(
        reply.get("structuredContent") or json.loads(reply["content"][0]["text"]))]
    assert len(refused) > len(replies) / 2, refused
    found = {name: other for name, reply in replies.items() if (other := _names_of_the_other_list(reply))}
    assert not found, found


@pytest.mark.parametrize(("reply", "logged"), [
    ({"error": {"redeem": {"tool": "triage_memory", "args": {"ref": "a private word"}}}}, ["triage_memory"]),
    ({"text": "Call manage_memory about a private word."}, ["manage_memory"]),
    ({"next": {"tool": "preserve_evidence", "args": {"page": "a private word"}}}, ["preserve_evidence"]),
    ({"rows": [{"tool": "a private word", "args": "x"}, {"tool": "private_word", "arguments": "x"}]}, None),
    ({"rows": [{"tool": "private_word", "args": {"tool": "triage_memory", "args": {}}}]}, ["triage_memory"]),
    ({"next": {"tool": "read_page", "args": {"page": "a private word"}}}, None),
])
def test_the_report_of_a_missing_tool_reaches_the_cloud_log_without_a_word_of_the_reply(
        cell, caplog, monkeypatch, reply, logged):
    """The Cloud log blanks a plain line, so the report is an event. A person's row can have a field `tool` too."""
    key, app, _ = cell
    monkeypatch.setattr(openai_serving, "_tool_reply", lambda result: reply)

    async def read(client):
        return await _ask(client, "tools/call", {"name": "list_pages", "arguments": {}}, _mcp_origin(key, CHATGPT))

    _run(app, read)
    events = [record for record in caplog.records if getattr(record, "event", "") == "unlisted_tool_named"]
    assert [record.fields for record in events] == ([{"call": "tool", "named": logged}] if logged else [])
    assert "private" not in str([vars(record) for record in events]) + caplog.text


def test_no_prompt_or_resource_names_a_general_tool_to_chatgpt(cell, caplog):
    key, app, _ = cell
    headers = _mcp_origin(key, CHATGPT)

    async def read(client):
        prompts = (await _ask(client, "prompts/list", headers=headers))["result"]["prompts"]
        texts = {"prompts": prompts}
        for prompt in prompts:
            texts[prompt["name"]] = await _ask(client, "prompts/get", {"name": prompt["name"], "arguments": {
                each["name"]: "run-1" for each in prompt.get("arguments") or ()}}, headers)
        for listed, field in (("resources/list", "resources"), ("resources/templates/list", "resourceTemplates")):
            texts[field] = (await _ask(client, listed, headers=headers))["result"][field]
        for resource in texts["resources"]:
            texts[resource["uri"]] = await _ask(client, "resources/read", {"uri": resource["uri"]}, headers)
        return texts

    texts = _run(app, read)
    assert texts["prompts"] and texts["resources"]
    assert not {name: door for name, text in texts.items() for door in DOORS.values() if door in json.dumps(text)}
    assert not [record for record in caplog.records if getattr(record, "event", "") == "unlisted_tool_named"]


def test_a_personal_server_keeps_the_general_tools_whoever_asks(vault):
    personal = server.build_server(require_auth=False)
    try:
        names = {tool.name for tool in asyncio.run(personal.list_tools())}
    finally:
        personal._evermatter_local_runtime_activation._shutdown.set()  # noqa: SLF001
    assert personal.openai_surface is None
    assert set(DOORS.values()) <= names and not names & {tool.name for tool in openai_added_tools.TOOLS}


@pytest.mark.reads_repository_docs
def test_the_public_page_lists_every_operation_that_the_list_leaves_out_with_its_reason():
    page = (Path(__file__).parents[1] / "docs" / "openai-tool-list.md").read_text(encoding="utf-8")
    listed = {}
    for entry in page.split("\n- ")[1:]:
        reason, _, names = entry.partition("\n")
        listed[reason] = sorted(re.findall(r"`([a-z_]+\.[a-z_]+)`", names))
    assert {reason: sorted(names) for reason, names in openai_tools.LEFT_OUT.items()}.items() <= listed.items()


def test_a_choice_keeps_the_order_of_its_own_table():
    # Failure caught: `typing` holds two unions of the same values as one, so the listed order of a setting's values
    # followed whichever tool was built first, and the listed bytes changed with the Python version.
    from typing import Literal

    from pydantic import TypeAdapter

    from evermatter.openai_tools import _choice

    assert Literal["later", "sooner"] | None  # another tool's union of the same values
    schema = TypeAdapter(_choice(("sooner", "later"))).json_schema()

    assert schema["anyOf"][0]["enum"] == ["sooner", "later"]


#: The fields whose keys the list does not publish. The requirement "A field with free keys is explained" names them.
OPEN_FIELDS = {
    "search_memory.filters", "query_records.options.query", "change_collection.overview.query", "create_entity.facts",
    "name_speakers.names", "memory_settings.change.notices", "memory_settings.change.sensitivity_lineage",
    "create_note.fields", "edit_note.fields", "supersede_note.fields",
    "add_record.item", "edit_record.changes", "add_records.rows.item", "add_plan_item.item", "edit_plan_item.changes",
    "add_record.new_collection.references", "add_record.options.references", "edit_record.options.references",
}


def _open_fields(schema, path):
    if schema.get("type") == "object" and not schema.get("properties") and path.count("."):
        yield path
    for name, field in (schema.get("properties") or {}).items():
        yield from _open_fields(field, f"{path}.{name}")
    for part in (schema.get("items"), *schema.get("anyOf", ())):
        if isinstance(part, dict):
            yield from _open_fields(part, path)


def test_no_other_field_leaves_its_keys_open():
    # Failure caught: a new free object, which OpenAI's rule on unpublished operations can object to, went in unseen.
    tools = json.loads(FIXTURE.read_text(encoding="utf-8"))["tools"]

    assert {path for name, tool in tools.items() for path in _open_fields(tool["inputSchema"], name)} == OPEN_FIELDS


@pytest.mark.parametrize("seen", ["/work/orchard.png", "orchard.png", "file:///work/orchard.png"])
def test_an_attached_file_whose_address_did_not_come_names_the_upload(cell, seen):
    """Codex with a direct connection hands over the path it sees; only the hosted app puts an address there."""
    key, app, _ = cell

    async def go(client):
        return [await _ask(client, "tools/call", {"name": tool, "arguments": arguments}, _mcp_origin(key, CHATGPT))
                for tool, arguments in (
                    ("save_source", {"title": "Orchard map", "source_kind": "map", "files": [
                        {"file_id": seen, "download_url": seen}]}),
                    ("save_source", {"title": "Orchard map", "source_kind": "map", "upload": {"path": "/work/orchard.png"}}))]

    refused, offered = (answer["result"]["content"][0]["text"] for answer in _run(app, go))
    assert "the app sent no web address for this file" in refused and "upload={path}" in refused
    # An assistant with no shell hands the same file to the person, by a link.
    assert "upload={}" in refused and "give the person the link" in refused
    assert json.loads(offered)["send"]["ticket"]
