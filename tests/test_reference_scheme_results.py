"""After the writer switch, a tool result names references in the new scheme.

A result may carry the old scheme only where it echoes the caller's own input
(rename-stored-identifiers-to-evermatter D4, task 4.1). Stored data keeps the old
spelling, so this drives the main write and read tools over MCP on a vault that
holds an older page and scans every result.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from exomem import context_refs
from exomem import server as server_module
from exomem.governance.principal import local_owner_principal, request_scope

OLD, NEW = (f"{scheme}://" for scheme in context_refs.SCHEMES)
OLDER_PAGE_ID = "0c6f3a2e-5b1d-4e7a-9c84-1d2e3f4a5b6c"
_OLD_REFERENCE = re.compile(re.escape(OLD) + r"[^\s\"'<>)\]\\]+")


def _call(mcp, tool: str, arguments: dict) -> tuple[dict, str]:
    with request_scope(local_owner_principal(surface="mcp")):
        result = asyncio.run(mcp.call_tool(tool, arguments, run_middleware=True))
    payload = result.structured_content or json.loads(result.content[0].text)
    return payload, json.dumps(payload, ensure_ascii=False)


def _old_references_not_sent(text: str, arguments: dict) -> set[str]:
    sent = json.dumps(arguments, ensure_ascii=False)
    return {found for found in _OLD_REFERENCE.findall(text) if found not in sent}


@pytest.fixture
def mcp(vault: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EXOMEM_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EXOMEM_DISABLE_FILE_WATCHER", "1")
    # A page that a release before the switch wrote: it holds the old identity key.
    older = vault / "Knowledge Base" / "Notes" / "Meadow flooding.md"
    older.parent.mkdir(parents=True, exist_ok=True)
    older.write_text(
        "---\ntype: note\ntitle: Meadow flooding\n"
        f"exomem_id: {OLDER_PAGE_ID}\n---\n\n# Meadow flooding\n\nThe north meadow floods every spring.\n",
        encoding="utf-8",
    )
    return server_module.build_server(require_auth=False)


def test_tool_results_name_references_in_the_new_scheme_and_echo_only_what_the_caller_sent(mcp) -> None:
    created, created_text = _call(mcp, "create_note", {
        "title": "Spring planting",
        "content": "# Spring planting\n\n## Decision\n\nPlant the beans after the meadow drains.\n",
        "unlinked_reason": "the first planting note",
    })
    read, read_text = _call(mcp, "read_page", {"page": created["id"]})
    new_ref = read.get("ref")
    assert isinstance(new_ref, str) and new_ref.startswith(f"{NEW}memory/"), read_text

    calls = [
        ("read_page", {"page": new_ref}),
        ("read_page", {"page": "Knowledge Base/Notes/Meadow flooding.md"}),
        ("read_page", {"page": f"{OLD}memory/{OLDER_PAGE_ID}"}),
        ("search_memory", {"query": "meadow floods spring"}),
        ("recall_context", {"turn": "When does the north meadow flood?"}),
        ("list_review_items", {}),
        ("edit_note", {"note": new_ref, "why": "add the second crop", "action": "append",
                       "body": "Sow the peas in May."}),
        ("save_episode", {"summary": "Planned the spring planting around the flooding.",
                          "about": [new_ref, f"{OLD}memory/{OLDER_PAGE_ID}"]}),
    ]
    emitted = created_text.count(NEW) + read_text.count(NEW)
    for tool, arguments in calls:
        _payload, text = _call(mcp, tool, arguments)
        assert not _old_references_not_sent(text, arguments), (tool, text)
        emitted += text.count(NEW)

    # The older page, read by its path, is named in the new scheme too.
    _payload, by_path = _call(mcp, "read_page", {"page": "Knowledge Base/Notes/Meadow flooding.md"})
    assert f"{NEW}memory/{OLDER_PAGE_ID}" in by_path
    assert emitted > len(calls)
