"""A store vault armed with a vocabulary assignment still serves its pages.

Defect (released 2026-11-24): a store projection decision reads the Planning values overlay server-side,
and reading an assigned registry ran the caller's admission, which is itself a store release decision.
Every registry read and every store-routed release then recursed without end, for the owner too.
The file-mode vocabulary tests could not see it, because only a store-bound writer reaches that decision.
"""

from __future__ import annotations

from granted_writer import grant_writer
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_surface import answer
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands, schema
from evermatter.governance import connector_boundary
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.vault_store import derivation, write

PAGE = "Knowledge Base/Notes/Insights/anchor.md"
_COMMANDS = {command.name: command for command in commands.PRODUCT_COMMANDS}


def test_the_owner_reads_a_page_of_a_store_vault_armed_with_a_vocabulary(served, writer, tmp_path, monkeypatch):  # noqa: F811
    write.commit(writer, put(PAGE, b"---\ntype: insight\nstatus: active\n---\n# Anchor\n\nShared anchor text.\n"))
    with library_scope():
        derivation.drain(served, writer)
    grant_writer(served, tmp_path, monkeypatch, writable_paths=["Notes/Inbox/writer/**"],
                 capture_paths=["Knowledge Base/Notes/Inbox/writer"], vocabulary=True)
    assert connector_boundary.read_requirement(served)["version"] == 2

    with request_scope(owner_principal(surface="mcp")):
        read_back = answer(_COMMANDS["read_memory"], served, {"path": PAGE}, schema.load_source_schema(served),
                           store=True)

    assert "Shared anchor text." in str(read_back), read_back


def test_a_class_policy_leaves_the_class_registry_readable_to_the_owner_and_the_store_thread(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    scopes = served / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "health.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC1\nsensitivity: [health]\ndefault_deny: true\n")
    source = "Knowledge Base/Sources/Lab.md"
    write.commit(writer, put(source, b"---\ntype: source\n---\n# Lab\n\nA lab result.\n"))
    with library_scope():
        derivation.drain(served, writer)
    grant_writer(served, tmp_path, monkeypatch, writable_paths=["Notes/Inbox/writer/**"],
                 capture_paths=["Knowledge Base/Notes/Inbox/writer"], protected=["01ARZ3NDEKTSV4RRFFQ69G5FC1"],
                 vocabulary=True)

    # The registry overlays hold no content and no Evidence page proves them, so a class proof never releases them.
    with request_scope(owner_principal(surface="mcp")):
        classified = answer(_COMMANDS["manage_memory_file"], served,
                            {"operation": "classify", "path": source, "sensitivity": ["health"], "reason": "a lab"},
                            schema.load_source_schema(served), store=True)
    with library_scope():
        derivation.drain(served, writer)

    assert "health" in str(classified) and "REGISTRY" not in str(classified), classified
