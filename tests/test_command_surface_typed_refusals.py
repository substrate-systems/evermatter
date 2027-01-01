"""Domain refusals reach MCP clients as the coded envelope, not a bare ToolError."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from _public_call import public_call

from evermatter import server, serving_vault, write_intake_kept


def test_edit_refusal_over_mcp_carries_its_code(
    vault: Path, monkeypatch
) -> None:
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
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
    assert error["message"].endswith(f"{write_intake_kept.INPUT_KEPT} {serving_vault.FAILED_WRITE_RULE}")
    assert error["kept"]["ref"] not in error["message"]


def test_unknown_filter_field_over_mcp_is_a_refusal_naming_its_path(
    vault: Path, monkeypatch
) -> None:
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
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

    from evermatter.init import init_vault

    vault = tmp_path / "vault"
    init_vault(vault)
    initialize_vault_state_offline(vault, source="typed refusal tests")
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    for switch in ("EMBEDDINGS", "MEDIA_EXTRACTION", "CLIP", "FILE_WATCHER"):
        monkeypatch.setenv(f"EVERMATTER_DISABLE_{switch}", "1")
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


def test_an_existing_observation_preview_names_only_its_missing_public_field(
    tmp_path: Path, monkeypatch,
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
        "category": "claim", "preview": True,
        "unlinked_reason": "No other conclusion concerns this release schedule.",
    }

    refused = call("edit_note", proposal)["error"]

    assert refused["code"] == "INVALID_OBSERVE_INPUT"
    retry = refused["retry"]
    assert retry["tool"] == "edit_note"
    assert set(retry["arguments"]) == {"text"}
    corrected = _merge_retry(proposal, retry["arguments"])
    corrected["text"] = "The release ships on Monday."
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
    from evermatter import command_surface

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
    from evermatter import command_surface
    from evermatter.vault_store import read

    error = read.backlog_too_large()

    refused = command_surface.agent_refusal_result(
        error.as_public_dict(), error, "manage_memory_file", {}, (), write=True
    )["error"]

    assert refused["code"] == read.DERIVED_BEHIND
    assert refused["message"].casefold().count("nothing was saved") == 1


def _refused(code: str, command: str, *, write: bool, extra: dict | None = None) -> dict:
    from evermatter import command_surface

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
        "Nothing was saved. " + serving_vault.FAILED_WRITE_RULE
    )
    assert refused["retry"]["after_s"] == 5


def test_a_mutation_busy_refusal_uses_the_producers_wait() -> None:
    refused = _refused("MUTATION_BUSY", "edit_note", write=True, extra={"retry_after_ms": 2500})

    assert refused["message"] == (
        "Memory is busy with another change right now. Try again in about 3 seconds. "
        "Nothing was saved. " + serving_vault.FAILED_WRITE_RULE
    )
    assert refused["retry"]["after_s"] == 3


def test_a_retry_after_hint_that_is_not_finite_degrades_to_the_default() -> None:
    refused = _refused("MUTATION_BUSY", "edit_note", write=True, extra={"retry_after_ms": float("nan")})

    assert refused["message"] == (
        "Memory is busy with another change right now. Try again in about 5 seconds. "
        "Nothing was saved. " + serving_vault.FAILED_WRITE_RULE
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
        "Whether it was saved is not known. " + serving_vault.FAILED_WRITE_RULE
    )


def test_composed_refusal_text_passes_the_identifier_gate() -> None:
    from test_agent_text_plain import _all_tool_allowed, _check

    from evermatter import commands, public_surface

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

    from evermatter import commands, public_surface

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

    from evermatter import command_surface

    def leaf(vault, **kwargs):  # noqa: ANN001, ANN003, ARG001
        raise AssertionError("control_plane commands never reach the leaf")

    command = SimpleNamespace(
        name="cloud_write", leaf=leaf, read_only=False, executor="control_plane"
    )
    from evermatter.governance import principal as principal_module

    with principal_module.request_scope(
        principal_module.RequestPrincipal(audience_id="owner", surface="mcp")
    ):
        result = command_surface.bind_vault(leaf, object(), command=command)()

    assert result["error"]["message"].endswith(f"Nothing was saved. {serving_vault.FAILED_WRITE_RULE}")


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
    from evermatter.collection_store import runtime as store_runtime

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
    from evermatter.collection_store import runtime as store_runtime

    _, call = _serve(tmp_path, monkeypatch)

    def no_route(*_args, **_kwargs):
        raise AssertionError("the save was routed toward the store queue")

    monkeypatch.setattr(store_runtime, "route_with_proof", no_route)
    monkeypatch.setattr(store_runtime, "route", no_route)

    refused = call("create_note", {
        "title": "Release timing", "type": "insight", "summary": "Ships Friday. " * 100,
        "content": "The release ships on Friday.\n",
    })["error"]

    assert refused["code"] == "INVALID_NOTE"


def test_an_add_with_no_kind_is_refused_before_it_waits_for_the_store(tmp_path: Path, monkeypatch) -> None:
    """`add` applies the source-kind rule too, so its refusal also answers before the store queue."""
    from evermatter import commands, writer_lease
    from evermatter.cli_ops import OpError
    from evermatter.collection_store import runtime as store_runtime

    vault, _ = _serve(tmp_path, monkeypatch)

    def no_route(*_args, **_kwargs):
        raise AssertionError("the save was routed toward the store queue")

    monkeypatch.setattr(store_runtime, "route_with_proof", no_route)
    monkeypatch.setattr(store_runtime, "route", no_route)
    add = next(command for command in commands.COMMANDS if command.name == "add")

    with pytest.raises(OpError) as refused:
        writer_lease.invoke_command(add, vault, content="The terms.", title="Pasted terms")

    assert refused.value.code == "SOURCE_KIND_REQUIRED"


def test_a_refusal_of_a_typed_note_tool_names_its_fields_as_the_tool_spells_them(
    tmp_path: Path, monkeypatch
) -> None:
    """Defect: create_note refused an unsupported `type` in the command's words (`note_type`), so an agent moved
    the type into `fields`, was refused again, and needed a third call. The same leak named `path` for edit_note's
    `note` and `old_path` for supersede_note's `note`; an unmatched edit named `old_string` for edit_note's
    `old_text`, and a missing experiment field was named bare where create_note takes it inside `fields`."""
    _, call = _serve(tmp_path, monkeypatch)
    page = {"title": "Retry policy", "type": "procedure", "content": "## Observations\n\n- [step] Retry twice.\n"}
    assert "error" not in call("create_note", page)
    wrong_type = {"title": "Retry policy v2", "type": "memo-of-no-kind", "content": page["content"]}

    created = call("create_note", wrong_type)["error"]
    superseded = call("supersede_note", {**wrong_type, "note": "Retry policy", "why": "The policy changed."})["error"]
    edited = call("edit_note", {
        "note": "Missing page", "why": "A typo.", "action": "replace_text", "old_text": "a", "new_text": "b",
    })["error"]

    for refusal in (created, superseded):
        assert refusal["code"] == "INVALID_NOTE"
        assert "note_type" not in refusal["message"]
        assert "(missing: ['type'])" in refusal["message"]
    assert edited["code"] == "NOT_FOUND"
    assert "(missing: ['note'])" in edited["message"]

    experiment = call("create_note", {"title": "Cache test", "type": "experiment", "content": page["content"]})["error"]
    unmatched = call("edit_note", {
        "note": "Retry policy", "why": "A typo.", "action": "replace_text", "old_text": "Absent text", "new_text": "b",
    })["error"]

    assert "fields.domain" in experiment["message"]
    assert "'domain'" not in experiment["message"]
    assert unmatched["code"] == "STRING_NOT_FOUND"
    assert "old_string" not in unmatched["message"]
    assert "(missing: ['old_text'])" in unmatched["message"]

    no_op = call("edit_note", {
        "note": "Retry policy", "why": "A typo.", "action": "replace_text", "old_text": "twice", "new_text": "twice",
    })["error"]
    assert "`new_text` equals `old_text`" in no_op["message"]
    assert "old_string" not in no_op["message"] and "new_string" not in no_op["message"]


def test_a_research_note_sent_one_project_in_the_plural_list_files_under_that_project(
    tmp_path: Path, monkeypatch
) -> None:
    """Defect: a research note files by its one `project`; sent `projects` with that one key, it was refused as
    missing the project it named, and the kept save could not be redeemed without rewriting it. Two keys still name
    no single project, so that save keeps its refusal."""
    vault, call = _serve(tmp_path, monkeypatch)
    note = {"title": "Pump findings", "type": "research-note", "content": "## Observations\n\n- [finding] It holds.\n"}

    saved = call("create_note", {**note, "projects": ["project-alpha"]})
    refused = call("create_note", {**note, "title": "Valve findings", "projects": ["project-alpha", "project-beta"]})

    assert "error" not in saved, saved
    page = vault / "Knowledge Base/Notes/Research/Project Alpha/Pump findings.md"
    assert "project: project-alpha" in page.read_text(encoding="utf-8")
    assert any("was applied as project: project-alpha" in warning for warning in saved["warnings"])
    assert refused["error"]["code"] == "INVALID_NOTE"
    assert "(missing: ['project'])" in refused["error"]["message"]


def test_a_recap_sent_one_line_as_text_instead_of_a_list_is_saved_as_that_line(tmp_path: Path, monkeypatch) -> None:
    """Defect: a recap whose `decided`, `open` or `said` held one line as text was refused as not a list, and the
    whole recap was lost with it, though the one line was plain."""
    vault, call = _serve(tmp_path, monkeypatch)

    saved = call("save_episode", {
        "summary": "Planned the garden beds.", "subject": "garden beds",
        "decided": "Raise the north bed first.", "open": "Which soil mix to buy.", "said": "The north bed floods.",
    })

    assert "error" not in saved, saved
    recap = "\n".join(path.read_text(encoding="utf-8") for path in (vault / "Knowledge Base").rglob("*.md"))
    for line in ("- Raise the north bed first.", "- Which soil mix to buy.", "- The north bed floods."):
        assert line in recap


def test_a_recap_section_sent_as_the_text_of_a_list_is_saved_as_its_items(tmp_path: Path, monkeypatch) -> None:
    """Defect: a section sent as the JSON text or the Markdown text of a list was saved as one garbled line. Its items
    are saved; text of several lines that is no list, or of a list that is no JSON, can mean one item or several, so it
    is refused."""
    vault, call = _serve(tmp_path, monkeypatch)

    saved = call("save_episode", {
        "summary": "Planned the garden beds.", "subject": "garden beds",
        "worked_on": "- Measured the plot.\n- Drew the beds.", "decided": '["Raise the north bed.", "Buy soil."]',
        "open": "- Which soil mix to buy.", "said": "2026. was a dry year.",
    })
    unclear = [call("save_episode", {"summary": "Planned the paths.", "subject": "garden paths", "decided": decided})
               for decided in ("Lay the gravel\nUse the old stones", "['Lay the gravel', 'Use the old stones']")]

    assert "error" not in saved, saved
    recap = "\n".join(path.read_text(encoding="utf-8") for path in (vault / "Knowledge Base").rglob("*.md"))
    lines = recap.splitlines()
    for item in ("Measured the plot.", "Drew the beds.", "Raise the north bed.", "Buy soil.",
                 "Which soil mix to buy.", "2026. was a dry year."):
        assert f"- {item}" in lines, item
    assert all("error" in reply for reply in unclear) and "Lay the gravel" not in recap


def test_a_missing_or_blank_title_and_a_rejected_edit_each_name_their_argument(
    tmp_path: Path, monkeypatch,
) -> None:
    """An agent told only 'title is empty' or 'invalid edit' resent the same call, because no argument was named."""
    vault, call = _serve(tmp_path, monkeypatch)
    rel = "Knowledge Base/Notes/Research/Taste/scratch-taste.md"
    page = vault / rel
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "---\ntype: research-note\nproject: taste\nstatus: active\ncreated: 2026-05-29\nupdated: 2026-05-29\n"
        "tags: [taste]\n---\n# Scratch\n\n## Intro\n\nbody text here.\n",
        encoding="utf-8",
    )
    content = "## Observations\n\n- [decision] Retry twice.\n"

    titles = [
        call("create_note", {"type": "procedure", "content": content, "preview": True}),
        call("create_note", {"title": "   ", "type": "procedure", "content": content, "preview": True}),
        call("save_source", {"title": "", "content": "The terms.", "source_kind": "session"}),
    ]
    edit = {"note": rel, "why": "A typo.", "preview": True}
    edits = [
        call("edit_note", {**edit, "action": "replace_section", "heading": "A\nB", "new_text": "x", "create_missing": True}),
        call("edit_note", {**edit, "why": "  ", "action": "replace_text", "old_text": "body", "new_text": "text"}),
    ]

    # A blank title is a missing one: the same code that the absent title gets, naming the argument.
    assert [reply["error"]["code"] for reply in titles] == ["MISSING_ARGUMENT"] * 3
    assert all("`title`" in reply["error"]["message"] for reply in titles)
    assert [reply["error"]["code"] for reply in edits] == ["INVALID_EDIT", "INVALID_EDIT"]
    assert "`heading`" in edits[0]["error"]["message"]
    assert "`why`" in edits[1]["error"]["message"]
