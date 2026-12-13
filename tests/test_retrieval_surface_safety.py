from __future__ import annotations

import asyncio
import json
import typing
from pathlib import Path

import pytest
from _public_call import public_call
from pydantic import TypeAdapter

from evermatter import commands, epistemic_graph, index_sync
from evermatter import find as find_module
from evermatter import server as server_module
from evermatter.governance import principal as principal_module


def _build_server(monkeypatch: pytest.MonkeyPatch, vault: Path):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    return server_module.build_server(require_auth=False)


def _mcp_tools(mcp) -> dict[str, dict]:
    tools = asyncio.run(mcp.list_tools())
    return {t.name: t.to_mcp_tool().model_dump(mode="json", by_alias=True) for t in tools}


def test_find_compact_has_no_signals_or_page_body(vault: Path) -> None:
    out = commands.op_find(vault, query="metabolism", detail="compact")

    assert isinstance(out, list)
    assert out, "fixture vault should match 'metabolism'"
    for hit in out:
        assert {"path", "type", "scope", "title", "updated"} <= set(hit)
        assert not {"signals", "body", "content"} & set(hit)


def test_public_inbound_and_graph_context_label_name_mentions(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entity = "Knowledge Base/Entities/Libraries/Sable Register.md"
    (vault / entity).parent.mkdir(parents=True, exist_ok=True)
    (vault / entity).write_text(
        "---\ntitle: Sable Register\ntype: entity\nentity_type: library\nstatus: active\n---\n", encoding="utf-8",
    )
    source = "Knowledge Base/Notes/Insights/register-note.md"
    (vault / source).write_text("---\ntype: insight\n---\n\nSable Register replied.\n", encoding="utf-8")
    other = "Knowledge Base/Notes/Insights/second-register-note.md"
    (vault / other).write_text("---\ntype: insight\n---\n\nSable Register opened.\n", encoding="utf-8")
    linker = vault / "Knowledge Base/Notes/Insights/authored-register-note.md"
    linker.write_text("---\ntype: insight\n---\n\nSee [[Sable Register]].\n", encoding="utf-8")
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    server = _build_server(monkeypatch, vault)

    def connect(operation: str, **fields):
        with principal_module.request_scope(principal_module.owner_principal(surface="mcp")):
            result = asyncio.run(server.call_tool(
                *public_call("connect_memory", {"operation": operation, **fields}), run_middleware=True,
            )).structured_content
        return result.get("result", result)

    links = connect("inbound-links", target=entity, limit=1)
    assert [row["origin"] for row in links["inbound"]] == ["wikilink"]
    assert [(row["path"], row["origin"]) for row in links["derived_mentions"]["mentions"]] == [
        (source, "name_mention"),
    ]
    next_page = connect("inbound-links", target=entity, limit=1,
                        continuation=links["derived_mentions"]["continuation"])
    assert "inbound" not in next_page
    assert [row["path"] for row in next_page["derived_mentions"]["mentions"]] == [other]
    context = connect("graph-context", path=entity)
    assert any(edge["origin"] == "name_mention" and edge["source_path"] == source
               for edge in context["graph"]["edges"])


def test_entity_name_changes_through_the_mcp_door_move_the_mention(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    entities = "Knowledge Base/Entities/Libraries"
    note = "Knowledge Base/Notes/Insights/register-note.md"
    (vault / note).write_text("---\ntype: insight\n---\n\nSable Register replied.\n", encoding="utf-8")
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    server = _build_server(monkeypatch, vault)

    def answer(tool: str, arguments: dict) -> dict:
        with principal_module.request_scope(principal_module.owner_principal(surface="mcp")):
            result = asyncio.run(server.call_tool(*public_call(tool, arguments), run_middleware=True)).structured_content
        index_sync.drain_graph_work(vault)
        return result.get("result", result)

    def call(tool: str, arguments: dict) -> dict:
        result = answer(tool, arguments)
        assert "error" not in result, json.dumps(result)
        return result

    def mentioning(target: str) -> list[str]:
        links = call("connect_memory", {"operation": "inbound-links", "target": target})
        return [row["path"] for row in links.get("derived_mentions", {}).get("mentions", [])]

    call("connect_memory", {
        "operation": "create-entity", "entity_type": "library", "name": "Sable Register",
        "summary": "A register office.",
    })
    entity = f"{entities}/Sable Register.md"
    assert note in mentioning(entity)

    renamed = f"{entities}/Sable Register Office.md"
    call("manage_memory_file", {"operation": "move", "old_path": entity, "new_path": renamed})
    assert note in mentioning(renamed)

    sharing = {
        "operation": "create-entity", "entity_type": "library", "name": "Quartz Hall",
        "summary": "A second office that answers to the same name.", "aliases": ["Sable Register"],
    }
    refused = answer("connect_memory", sharing)["error"]["message"]
    fingerprint = refused.split("candidate_fingerprint: ")[1][:64]
    call("connect_memory", {**sharing, "identity_decision": {"outcome": "distinct", "candidate_fingerprint": fingerprint}})
    assert mentioning(renamed) == []


def test_get_can_return_bounded_body(vault: Path) -> None:
    path = vault / "Knowledge Base" / "Notes" / "Insights" / "long-safe-get.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "type: insight\n"
        "title: Long Safe Get\n"
        "status: active\n"
        "created: 2026-07-08\n"
        "updated: 2026-07-08\n"
        "sources: []\n"
        "tags: [chatgpt-safe]\n"
        "---\n\n"
        + ("alpha beta gamma delta\n" * 200),
        encoding="utf-8",
    )
    find_module.clear_cache()

    out = commands.op_get(
        vault,
        path="Knowledge Base/Notes/Insights/long-safe-get.md",
        max_body_chars=600,
    )

    assert out["path"] == "Knowledge Base/Notes/Insights/long-safe-get.md"
    assert len(out["body"]) <= 600
    assert out["body"].endswith("[truncated]")
    assert out["body_truncated"] is True
    assert out["body_chars"] == len(out["body"])


def test_product_mcp_retrieval_schemas_are_safe(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = _mcp_tools(_build_server(monkeypatch, vault))

    assert "find" not in tools
    assert "get" not in tools

    assert {"options", "deep"} <= set(tools["search_memory"]["inputSchema"]["properties"])
    assert {"page", "part", "options"} <= set(tools["read_page"]["inputSchema"]["properties"])

    with principal_module.request_scope(
        principal_module.owner_principal(surface="mcp")
    ):
        result = asyncio.run(
            _build_server(monkeypatch, vault).call_tool(
                "search_memory",
                {
                    "query": "metabolism",
                    "options": {"mode": "keyword", "scope": "kb-only", "explain": True},
                },
                run_middleware=True,
            )
        ).structured_content
    result = result.get("result", result)
    assert result["retrieval_profile"]["effective_mode"] == "keyword"
    assert result["hits"][0]["ranking_explanation"]["final_rank"] == 1


def test_retrieval_return_annotation_models_page_unit_mixed_and_explanation() -> None:
    annotation = typing.get_type_hints(commands.op_ask_memory)["return"]
    schema = TypeAdapter(annotation).json_schema()
    encoded = json.dumps(schema, sort_keys=True)

    assert "FindEnvelope" in encoded
    assert "PageHit" in encoded
    assert "SemanticUnitHit" in encoded
    assert "RetrievalProfile" in encoded
    assert "RankingExplanation" in encoded
    assert all(
        field in encoded
        for field in (
            "unit_ref",
            "parent_path",
            "source_anchor",
            "retrieval_profile",
            "ranking_explanation",
        )
    )


def test_the_retired_compatibility_switch_lists_no_old_name(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_MCP_LEGACY_COMPAT", "1")
    tools = _mcp_tools(_build_server(monkeypatch, vault))

    assert not {"note", "create_file", "change_files", "manage_memory_file"} & tools.keys()
