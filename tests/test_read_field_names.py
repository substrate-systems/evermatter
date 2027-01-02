"""A read that cannot run without one field takes that field under a longer or shorter name, and says so."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastmcp.tools import ToolResult
from mcp.types import ImageContent, TextContent
from starlette.testclient import TestClient
from test_agent_tool_surface import _call, _session
from test_agent_tool_surface import build as build

from evermatter import commands, public_surface
from evermatter import server as server_module
from evermatter.governance import authorization_transport
from evermatter.governance.credential_carrier import CredentialCarrier

READ, WRITE = public_surface.DOORS["read"], public_surface.DOORS["write"]


def _read_as(operation: str, arguments: dict, *, door: str = READ, **more):
    return public_surface.public_surface().read_by_its_one_field(
        door, {"operation": operation, "arguments": arguments, **more}, commands.product_commands_for("mcp"),
        strict=True, passthrough=frozenset())


@pytest.mark.parametrize(("operation", "sent", "read", "note"), [
    ("media.preview", {"file_path": "Plans/shed.png"}, {"path": "Plans/shed.png"}, "'file_path' was read as 'path'"),
    ("media.audio", {"Audio Path": "tune.ogg"}, {"path": "tune.ogg"}, "'Audio Path' was read as 'path'"),
    ("review.item", {"item_ref": "abc"}, {"ref": "abc"}, "'item_ref' was read as 'ref'"),
    ("review.item", {"item_ref": "abc", "limit": 3}, {"ref": "abc", "limit": 3}, "'item_ref' was read as 'ref'"),
    ("imports.work_item", {"run": "abc"}, {"run_id": "abc"}, "'run' was read as 'run_id'"),
])
def test_the_one_field_of_a_read_is_taken_under_a_longer_or_shorter_name(operation, sent, read, note) -> None:
    _, flat, said = _read_as(operation, sent)
    assert {name: value for name, value in flat.items() if name in read} == read and note in said


@pytest.mark.parametrize(("operation", "sent"), [
    # Another spelling of a field of this operation is refused, and the refusal names the field.
    ("media.preview", {"paths": "a.png"}), ("media.preview", {"Path": "a.png"}), ("media.preview", {"pth": "a.png"}),
    ("imports.work_item", {"runid": "abc"}), ("imports.work_item", {"run-id": "abc"}), ("review.item", {"refs": "abc"}),
    # A word that shares nothing with the field, or that another operation or tool takes.
    ("media.preview", {"format": "png"}), ("media.preview", {"parent": "a"}), ("review.item", {"status": "open"}),
    ("review.item", {"more": "abc"}), ("review.item", {"project": "Shed"}), ("review.item", {"audience": "owner"}),
    ("review.item", {"item_id": "abc"}), ("media.preview", {"old_path": "a.png"}), ("media.preview", {"Old-Path": "a.png"}),
    # Two names, no text, or the field itself beside it.
    ("review.item", {"item_ref": "a", "review_ref": "b"}), ("review.item", {"item_ref": ["a"]}),
    ("review.item", {"item_ref": " "}), ("review.item", {"ref": "a", "item_ref": "b"}), ("review.item", {}),
    # A list read that works without the field, and a read that links or relations are suggested from.
    ("records.inspect", {"collection_name": "Lent tools"}), ("review.queued_write", {"write_ref": "abc"}),
    ("connections.suggest_links", {"page_path": "Ladder"}), ("connections.suggest_relations", {"page_path": "Ladder"}),
    # A read that previews or checks a write.
    ("files.reclassify", {"file_path": "a.md"}), ("files.create", {"file_path": "a.md"}),
    ("schema.preview_binding", {"target_path": "a"}), ("plans.validate", {"text": "a"}),
    ("records.import", {"request": "a"}), ("nothing.here", {"file_path": "a"}),
])
def test_every_other_call_keeps_its_refusal(operation, sent) -> None:
    assert _read_as(operation, sent) is None


def test_no_call_that_writes_is_read_this_way() -> None:
    surface, served = public_surface.public_surface(), commands.product_commands_for("mcp")
    for operation in surface.door_operations(WRITE, served):
        for name in ("file_path", "item_ref", "run", "collection_name", "record_ref"):
            assert _read_as(operation.name, {name: "abc"}, door=WRITE) is None
    assert _read_as("media.preview", {"file_path": "a.png"}, door="save_note") is None


def test_the_reads_that_are_taken_this_way_write_and_preview_nothing() -> None:
    served = {command.name: command for command in commands.product_commands_for("mcp")}
    for command, kind in public_surface._ONE_FIELD_READS:
        selector = public_surface.operation_entries.register_operations(command)
        flat = {} if selector is None or selector.selector is None else {selector.selector: kind}
        assert commands.invocation_is_read_only(served[command], flat)
        assert not commands.invocation_previews_write(served[command], flat)


def test_a_client_is_told_the_reading_and_gets_the_ordinary_refusal_when_the_value_names_nothing(build, vault) -> None:
    async def scenario(client):
        queue = await _call(client, "list_review_items", {"queue": "activation", "limit": 1})
        assert queue.get("items"), queue
        item = queue["items"][0]

        async def ask(**arguments):
            return await _call(client, READ, {"operation": "review.item", "arguments": arguments})

        return (await ask(ref=item["ref"]), await ask(item_ref=item["ref"]),
                await ask(item_ref="evermatter://review/relation/nothing"), await ask(shelf="evermatter://review/a"))

    exact, read, nothing, unread = _session(build(), scenario)
    assert "error" not in exact, exact
    assert read == {"argument_note": "Argument 'item_ref' was read as 'ref'.", **exact}
    assert nothing["error"]["code"] == unread["error"]["code"] == "INVALID_OPERATION_ARGUMENTS"
    assert "Unexpected for item: item_ref" in nothing["error"]["message"]
    assert "requires ref" in nothing["error"]["message"] and "argument_note" not in nothing


@pytest.mark.parametrize("presented", [False, True])
def test_a_call_with_a_credential_is_not_read_under_another_name(build, vault, monkeypatch, presented) -> None:
    """A session credential over HTTP verifies once, so a read that fails would leave none for the ordinary refusal."""
    reads = []

    async def read_as(*_args):
        reads.append("read")

    monkeypatch.setattr(server_module.PublicCommandNameMiddleware, "_read_as", read_as)
    if presented:
        monkeypatch.setattr(authorization_transport, "take_presented_carrier",
                            lambda *_args: CredentialCarrier.from_value("not-a-credential"))

    async def scenario(client):
        return await _call(client, READ, {"operation": "review.item", "arguments": {"item_ref": "abc"}})

    refused = _session(build(), scenario)
    assert reads == ([] if presented else ["read"])
    assert refused.get("is_error") if presented else refused["error"]["code"] == "INVALID_OPERATION_ARGUMENTS"


@pytest.mark.parametrize("sent", [{"item_ref": "abc"}, {"shelf": "abc"}])
def test_a_caller_without_a_credential_gets_the_ordinary_refusal_over_http(build, vault, monkeypatch, sent) -> None:
    """One request holds one carrier for the read and for the refusal after it, and an absent one is never used up."""
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "the-key-of-this-service")
    headers = {"accept": "application/json, text/event-stream", "authorization": "Bearer the-key-of-this-service"}
    app = build().http_app(stateless_http=True, json_response=True)
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": READ, "arguments": {"operation": "review.item", "arguments": sent}}}
    with TestClient(app, base_url="http://127.0.0.1") as client:
        answer = client.post("/mcp", json=call, headers=headers)

    assert answer.status_code == 200, answer.text
    assert "INVALID_OPERATION_ARGUMENTS" in answer.text and "authorization session" not in answer.text


@pytest.mark.parametrize("failure", [ToolResult(content=[], is_error=True), RuntimeError("the read stopped")])
def test_a_picture_carries_the_note_as_a_text_and_a_failed_read_carries_nothing(failure) -> None:
    picture = ImageContent(type="image", data="aGk=", mimeType="image/png")
    message = SimpleNamespace(model_copy=lambda update: update)

    async def tool(_name):
        return SimpleNamespace(output_schema=None)

    context = SimpleNamespace(message=message, copy=lambda message: message,
                              fastmcp_context=SimpleNamespace(fastmcp=SimpleNamespace(get_tool=tool)))
    middleware = server_module.PublicCommandNameMiddleware([], None)

    def answered(reply):
        async def call_next(_message):
            if isinstance(reply, Exception):
                raise reply
            return reply

        return asyncio.run(middleware._read_as(
            context, call_next, READ, SimpleNamespace(name="read_media"), {"path": "a.png"}, "Read as path."))

    assert answered(ToolResult(content=[picture])).content == [picture, TextContent(type="text", text="Read as path.")]
    assert answered(failure) is None
