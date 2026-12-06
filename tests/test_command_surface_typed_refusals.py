"""Domain refusals reach MCP clients as the coded envelope, not a bare ToolError."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from _public_call import public_call

from exomem import server


def test_edit_refusal_over_mcp_carries_its_code(
    vault: Path, monkeypatch
) -> None:
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EXOMEM_VAULT_PATH", str(vault))
    monkeypatch.setenv("EXOMEM_DISABLE_FILE_WATCHER", "1")
    rel = "Knowledge Base/Notes/Research/Taste/scratch-taste.md"
    page = vault / rel
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "---\ntype: research-note\nproject: taste\nstatus: active\n"
        "created: 2026-05-29\nupdated: 2026-05-29\ntags: [taste]\n---\n# Scratch\n\nbody.\n",
        encoding="utf-8",
    )
    mcp = server.build_server(require_auth=False)

    result = asyncio.run(
        mcp.call_tool(
            *public_call("edit_memory",
            {
                "path": rel,
                "why": "fix a typo",
                "operation": {
                    "kind": "replace_string",
                    "old_string": "text that is not on the page",
                    "new_string": "x",
                },
            }),
            run_middleware=True,
        )
    )

    error = result.structured_content["error"]
    assert error["code"] == "STRING_NOT_FOUND"
    assert error["message"].startswith("Not saved:")
    assert error["message"].endswith(f"Your input is kept as {error['kept']['ref']}.")


def test_unknown_filter_field_over_mcp_is_a_refusal_naming_its_path(
    vault: Path, monkeypatch
) -> None:
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EXOMEM_VAULT_PATH", str(vault))
    monkeypatch.setenv("EXOMEM_DISABLE_FILE_WATCHER", "1")
    mcp = server.build_server(require_auth=False)

    result = asyncio.run(
        mcp.call_tool(
            "search_memory",
            {"query": "anything", "filters": {"scope": "kb"}},
            run_middleware=True,
        )
    )

    content = result.structured_content
    error = content.get("result", content)["error"]
    assert error["code"] == "INVALID_FILTER_FIELD"
    assert "'scope'" in error["message"]


def _serve(tmp_path: Path, monkeypatch):
    """An initialized vault and a `call(tool, arguments)` that goes through the MCP middleware."""
    from conftest import initialize_vault_state_offline

    from exomem.init import init_vault

    vault = tmp_path / "vault"
    init_vault(vault)
    initialize_vault_state_offline(vault, source="typed refusal tests")
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EXOMEM_VAULT_PATH", str(vault))
    monkeypatch.setenv("EXOMEM_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    for switch in ("EMBEDDINGS", "MEDIA_EXTRACTION", "CLIP", "FILE_WATCHER"):
        monkeypatch.setenv(f"EXOMEM_DISABLE_{switch}", "1")
    mcp = server.build_server(require_auth=False)

    def call(tool: str, arguments: dict) -> dict:
        content = asyncio.run(mcp.call_tool(*public_call(tool, arguments), run_middleware=True)).structured_content
        return content["result"] if set(content) == {"result"} else content

    return vault, call


def _merge_retry(arguments: dict, retry_arguments: dict) -> dict:
    """What an agent sends: its call with `retry.arguments` laid over it, key by key and through nested objects."""
    merged = dict(arguments)
    for key, value in retry_arguments.items():
        current = merged.get(key)
        merged[key] = (
            _merge_retry(current, value) if isinstance(value, dict) and isinstance(current, dict) else value
        )
    return merged


@pytest.mark.parametrize("missing", ["category", "text"])
def test_an_existing_observation_preview_names_only_its_missing_public_field(
    tmp_path: Path, monkeypatch, missing: str,
) -> None:
    """An agent can follow a missing-field retry without losing its unit or preview."""
    _, call = _serve(tmp_path, monkeypatch)
    call("save_source", {
        "title": "Release timing source", "source_kind": "session",
        "content": "The release ships on Friday.",
    })
    call("create_note", {
        "title": "Release timing", "type": "insight",
        "content": "## Claim\n- id: release-day\n\nThe release ships on Friday.\n",
        "sources": ["Release timing source"],
        "unlinked_reason": "No other conclusion concerns this release schedule.",
    })
    before = call("read_page", {"page": "Release timing", "part": "units"})
    proposal = {
        "note": before["id"], "why": "The release day changed.",
        "action": "edit_observation", "observation": before["units"][0]["id"],
        "category": "claim", "text": "The release ships on Monday.", "preview": True,
        "unlinked_reason": "No other conclusion concerns this release schedule.",
    }
    value = proposal.pop(missing)

    refused = call("edit_note", proposal)["error"]

    assert refused["code"] == "INVALID_OBSERVE_INPUT"
    retry = refused["retry"]
    assert retry["tool"] == "edit_note"
    assert set(retry["arguments"]) == {missing}
    corrected = _merge_retry(proposal, retry["arguments"])
    corrected[missing] = value
    preview = call(retry["tool"], corrected)
    assert "error" not in preview, preview
    unchanged = call("read_page", {"page": "Release timing", "part": "units"})
    assert unchanged["units"][0]["text"] == "The release ships on Friday."
    corrected["preview"] = False
    saved = call(retry["tool"], corrected)
    assert "error" not in saved, saved
    reread = call("read_page", {"page": "Release timing", "part": "units"})
    assert reread["units"][0]["text"] == "The release ships on Monday."


def test_a_refused_observe_commits_when_its_retry_is_followed_as_written(
    tmp_path: Path, monkeypatch
) -> None:
    """The retry names the tool and places its arguments where that tool takes them.

    `add_observation` takes the reviewed-none decision as `unlinked_reason`, so the retry
    spells that field and following it as written commits the observation.
    """
    _, call = _serve(tmp_path, monkeypatch)

    def note(title: str, **extra) -> dict:
        call(
            "save_source",
            {
                "title": f"{title} source",
                "source_kind": "session",
                "content": f"{title} was discussed.",
            },
        )
        return call(
            "create_note",
            {
                "title": title,
                "type": "insight",
                "content": "## Observations\n\n- [operating constraint] Keep retries bounded #reliability\n",
                "sources": [f"{title} source"],
                "detail": "full",
                **extra,
            },
        )

    first = note("First")
    note("Second", unlinked_reason="Nothing in the vault fits the second page.")
    arguments = {"note": "First", "category": "rule", "text": "Opens at nine."}

    refused = call("add_observation", arguments)["error"]

    assert refused["code"] == "RELATION_DISPOSITION_STALE"
    retry = refused["retry"]
    assert retry["tool"] == "add_observation"
    followed = _merge_retry(arguments, retry["arguments"])
    followed["unlinked_reason"] = "The page stands alone: no other page covers its opening hours."
    result = call(retry["tool"], followed)
    assert "error" not in result, result
    written = tmp_path / "vault" / first["diagnostics"]["operational"]["path"]
    assert "Opens at nine." in written.read_text(encoding="utf-8")


def test_a_refused_record_append_names_its_fields_and_resumes_the_held_candidate(
    tmp_path: Path, monkeypatch
) -> None:
    """A refusal that keeps a held candidate says so, names the fields at fault and carries the resume call."""
    from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection

    vault, call = _serve(tmp_path, monkeypatch)
    setup_ledger_collection(vault)
    arguments = {
        "collection": LEDGER_COLLECTION_PATH,
        "item": ledger_item(unlisted_channel="digest"),
        "why": "record a published entry",
    }

    refused = call("add_record", arguments)["error"]

    assert refused["code"] == "SCHEMA_UNKNOWN_FIELD"
    assert "unlisted_channel" in refused["message"]
    assert "Nothing was saved" not in refused["message"]
    assert "held candidate" in refused["message"]
    retry = refused["retry"]
    assert retry["tool"] == "add_record"
    resumed = call(retry["tool"], _merge_retry(arguments, retry["arguments"]))
    assert "error" not in resumed, resumed


def test_a_refusal_carries_diagnostics_when_the_commands_own_default_is_full() -> None:
    """A call that omits `response_detail` means the command's default, and `govern_memory` defaults to `full`."""
    from exomem import command_surface

    refusal = {"code": "CLOUD_GATEWAY_REQUIRED", "message": "the gateway answers this tool"}

    by_default = command_surface.agent_refusal_result(
        refusal, None, "govern_memory", {}, (), write=False, default_detail="full"
    )
    by_cell_default = command_surface.agent_refusal_result(
        refusal, None, "record_memory", {}, (), write=True, default_detail="compact"
    )

    assert by_default["diagnostics"]["error"]["code"] == "CLOUD_GATEWAY_REQUIRED"
    assert "diagnostics" not in by_cell_default


def test_a_refused_write_whose_message_says_nothing_was_saved_does_not_say_it_twice() -> None:
    """The refusal of a check that cannot yet answer says in its own words that nothing was saved
    or changed, and a refused write adds that sentence by default: an agent read it twice."""
    from exomem import command_surface
    from exomem.vault_store import read

    error = read.backlog_too_large()

    refused = command_surface.agent_refusal_result(
        error.as_public_dict(), error, "manage_memory_file", {}, (), write=True
    )["error"]

    assert refused["code"] == read.DERIVED_BEHIND
    assert refused["message"].casefold().count("nothing was saved") == 1


def _refused(code: str, command: str, *, write: bool, extra: dict | None = None) -> dict:
    from exomem import command_surface

    refusal = {"code": code, "message": "the producer said why in its own words", **(extra or {})}
    return command_surface.agent_refusal_result(refusal, None, command, {}, (), write=write)["error"]


def test_a_busy_store_read_says_nothing_was_read_or_changed() -> None:
    refused = _refused("COLLECTION_STORE_BUSY", "query_records", write=False)

    assert refused["message"] == (
        "Records are busy with other work right now. Try again in about 5 seconds. "
        "Nothing was read or changed."
    )
    assert "saved" not in refused["message"].casefold()
    assert refused["retry"]["after_s"] == 5
    assert refused["diagnostics"]["producer_message"].startswith("The producer said")


def test_a_busy_store_write_says_nothing_was_saved() -> None:
    refused = _refused("COLLECTION_STORE_BUSY", "add_record", write=True)

    assert refused["message"] == (
        "Records are busy with other work right now. Try again in about 5 seconds. "
        "Nothing was saved."
    )
    assert refused["retry"]["after_s"] == 5


def test_a_mutation_busy_refusal_uses_the_producers_wait() -> None:
    refused = _refused("MUTATION_BUSY", "edit_note", write=True, extra={"retry_after_ms": 2500})

    assert refused["message"] == (
        "Memory is busy with another change right now. Try again in about 3 seconds. "
        "Nothing was saved."
    )
    assert refused["retry"]["after_s"] == 3


def test_a_retry_after_hint_that_is_not_finite_degrades_to_the_default() -> None:
    refused = _refused("MUTATION_BUSY", "edit_note", write=True, extra={"retry_after_ms": float("nan")})

    assert refused["message"] == (
        "Memory is busy with another change right now. Try again in about 5 seconds. "
        "Nothing was saved."
    )
    assert refused["retry"]["after_s"] == 5


def test_a_warming_refusal_defaults_to_ten_seconds() -> None:
    refused = _refused("MUTATION_WARMING", "recall_context", write=False)

    assert refused["message"] == (
        "Memory is still starting up. Try again in about 10 seconds. "
        "Nothing was read or changed."
    )
    assert refused["retry"]["after_s"] == 10


def test_a_pending_acknowledgement_says_the_save_is_unknown() -> None:
    refused = _refused("MUTATION_ACKNOWLEDGEMENT_PENDING", "create_note", write=True)

    assert refused["message"] == (
        "The change was sent, but memory has not confirmed it yet. "
        "Whether it was saved is not known."
    )


def test_composed_refusal_text_passes_the_identifier_gate() -> None:
    from test_agent_text_plain import _all_tool_allowed, _check
    from exomem import commands, public_surface

    ctx = {
        "surface": public_surface.public_surface(),
        "registry": {c.name: c for c in commands.PRODUCT_COMMANDS},
    }
    allowed = _all_tool_allowed(ctx)
    messages = {
        f"{code}-{'write' if write else 'read'}": _refused(
            code, "add_record" if write else "query_records", write=write
        )["message"]
        for code in (
            "COLLECTION_STORE_BUSY", "MUTATION_BUSY",
            "MUTATION_WARMING", "MUTATION_ACKNOWLEDGEMENT_PENDING",
        )
        for write in (False, True)
    }

    assert _check(messages, allowed, "refusal") == []


def test_an_invalid_record_audit_refusal_names_the_repair(tmp_path: Path, monkeypatch) -> None:
    """A forged audit head reaches the seam as INVALID_RECORD_AUDIT with the plain wording."""
    from record_fixtures import setup_ledger_collection

    vault, call = _serve(tmp_path, monkeypatch)
    manifest = setup_ledger_collection(vault)
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "type: collection",
            "type: collection\nrecord_audit: {version: 1, head: 'not-an-audit-head'}",
        ),
        encoding="utf-8",
    )

    result = call("query_records", {"collection": "Knowledge Base/Records/Publications/_collection.md"})

    error = result["error"]
    assert error["code"] == "INVALID_RECORD_AUDIT"
    assert error["message"] == (
        "This collection's change history failed its integrity check, so it cannot be used "
        "until it is repaired. Nothing was read or changed."
    )
    assert "retry" not in error
    assert error["diagnostics"]["producer_message"].casefold() == "collection audit head is invalid."

    from test_agent_text_plain import _all_tool_allowed, _check
    from exomem import commands, public_surface

    ctx = {
        "surface": public_surface.public_surface(),
        "registry": {c.name: c for c in commands.PRODUCT_COMMANDS},
    }
    assert _check({"invalid_record_audit": error["message"]}, _all_tool_allowed(ctx), "refusal") == []


def test_a_plain_read_refusal_says_nothing_was_read_or_changed() -> None:
    """The producer text stays, and the message ends with the read fate."""
    refused = _refused("INVALID_FILTER_FIELD", "query_records", write=False)

    assert "The producer said why in its own words." in refused["message"]
    assert refused["message"].endswith("Nothing was read or changed.")


def test_a_gateway_refusal_to_a_write_command_reports_the_write_fate() -> None:
    from types import SimpleNamespace

    from exomem import command_surface

    def leaf(vault, **kwargs):  # noqa: ANN001, ANN003, ARG001
        raise AssertionError("control_plane commands never reach the leaf")

    command = SimpleNamespace(
        name="cloud_write", leaf=leaf, read_only=False, executor="control_plane"
    )
    from exomem.governance import principal as principal_module

    with principal_module.request_scope(
        principal_module.RequestPrincipal(audience_id="owner", surface="mcp")
    ):
        result = command_surface.bind_vault(leaf, object(), command=command)()

    assert result["error"]["message"].endswith("Nothing was saved.")


def test_a_composed_refusal_keeps_the_producer_remediation_in_diagnostics() -> None:
    refused = _refused(
        "COLLECTION_STORE_BUSY", "query_records", write=False,
        extra={"remediation": "retry the read when the lock clears"},
    )

    assert refused["diagnostics"]["producer_remediation"] == "Retry the read when the lock clears."


def test_a_source_saved_without_a_kind_is_refused_before_it_waits_for_the_store(
    tmp_path: Path, monkeypatch
) -> None:
    """Behind a long write, a refusal raised on the store thread reaches the agent as an unknown outcome."""
    from exomem.collection_store import runtime as store_runtime

    _, call = _serve(tmp_path, monkeypatch)

    def no_route(*_args, **_kwargs):
        raise AssertionError("the save was routed toward the store queue")

    monkeypatch.setattr(store_runtime, "route_with_proof", no_route)
    monkeypatch.setattr(store_runtime, "route", no_route)

    refused = call("save_source", {"title": "Pasted terms", "content": "The terms."})["error"]

    assert refused["code"] == "SOURCE_KIND_REQUIRED"
    # The early refusal is the leaf's own: it still lists the kinds the agent can choose.
    assert "article" in refused["candidates"]


def test_a_note_its_own_arguments_refuse_is_refused_before_it_waits_for_the_store(
    tmp_path: Path, monkeypatch
) -> None:
    """Every refusal the arguments settle, not only a missing kind, answers before the store queue."""
    from exomem.collection_store import runtime as store_runtime

    _, call = _serve(tmp_path, monkeypatch)

    def no_route(*_args, **_kwargs):
        raise AssertionError("the save was routed toward the store queue")

    monkeypatch.setattr(store_runtime, "route_with_proof", no_route)
    monkeypatch.setattr(store_runtime, "route", no_route)

    refused = call("create_note", {
        "title": "Release timing", "type": "insight", "summary": "Ships Friday.\nOr Monday.",
        "content": "The release ships on Friday.\n",
    })["error"]

    assert refused["code"] == "INVALID_NOTE"


def test_an_add_with_no_kind_is_refused_before_it_waits_for_the_store(tmp_path: Path, monkeypatch) -> None:
    """`add` applies the source-kind rule too, so its refusal also answers before the store queue."""
    from exomem import commands, writer_lease
    from exomem.cli_ops import OpError
    from exomem.collection_store import runtime as store_runtime

    vault, _ = _serve(tmp_path, monkeypatch)

    def no_route(*_args, **_kwargs):
        raise AssertionError("the save was routed toward the store queue")

    monkeypatch.setattr(store_runtime, "route_with_proof", no_route)
    monkeypatch.setattr(store_runtime, "route", no_route)
    add = next(command for command in commands.COMMANDS if command.name == "add")

    with pytest.raises(OpError) as refused:
        writer_lease.invoke_command(add, vault, content="The terms.", title="Pasted terms")

    assert refused.value.code == "SOURCE_KIND_REQUIRED"


def _spelled_refusal(called: dict, retry_with: dict) -> dict:
    """The agent-facing refusal of an `observe_memory` call whose producer states `retry_with`, as a typed surface spells it."""
    from exomem import agent_refusal, capabilities

    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="test", tier2_enabled=False,
        product_commands=("observe_memory",), tool_shape="public",
    )
    refusal = {"code": "INVALID_OBSERVE_INPUT", "message": "The observation is not valid.", "retry_with": retry_with}
    with capabilities.active_surface(descriptor):
        return agent_refusal.reply(
            refusal, ValueError(), command="observe_memory", called=called, parameters=(),
            write=True, full=False, envelope={},
        )["error"]


def test_a_retry_that_lists_only_changes_tells_the_agent_to_resend_its_call_with_them() -> None:
    # The retry holds a delta for the tool that was called; an agent that sends only the delta loses the rest of its call.
    call = {"operation": "add", "path": "Notes/page.md", "content": "A line.", "category": "rule"}

    refused = _spelled_refusal(call, {"category": "decision"})

    assert refused["retry"] == {"tool": "add_observation", "arguments": {"category": "decision"}}
    assert "Send the same call again" in refused["message"]


def test_a_retry_to_another_tool_does_not_tell_the_agent_to_resend_its_call() -> None:
    # The retry is that other tool's whole call, so "the same call again" would send the agent to the wrong tool.
    call = {"operation": "insert", "path": "Notes/page.md", "content": "A line.", "category": "rule"}

    refused = _spelled_refusal(call, {"operation": "validate"})

    assert refused["retry"]["tool"] == "add_observation" and refused["retry"]["arguments"]["preview"] is True
    assert "same call" not in refused["message"]
