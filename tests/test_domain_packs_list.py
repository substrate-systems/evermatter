"""The one pack list that bootstrap and the TUI backend show: guidance packs and installed domain packs, read-only."""

from __future__ import annotations

from evermatter import commands
from evermatter.domain_packs import record
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.tui.backend import EvermatterBackend

CAPABILITY = {
    "id": "reading-history", "description": "An e-reader that reports what you read.", "optional": True,
    "used_by": ["reading"], "without_it": "Reading sessions come only from what you tell the assistant.",
}


def install_record(vault, state=record.DISABLED):
    """A record that holds one installed pack, as an install leaves it."""
    current = record.read(vault, "reading-list")
    current.entry = record.PackRecord(
        id="reading-list", version="1.0.0", state=state, plan_id="p" * 64, plan={"parts": []},
        capabilities=[CAPABILITY], source=record.source_rel("reading-list", "1.0.0"),
    )
    record.write(vault, current)
    return (vault / record.record_rel("reading-list")).read_bytes()


def test_bootstrap_lists_the_selected_guidance_pack_and_a_disabled_domain_pack_and_changes_neither(vault):
    before = install_record(vault)

    with request_scope(owner_principal(surface="mcp")):
        listing = commands.op_bootstrap(vault, section="all")["knowledge_packs"]["list"]

    assert listing["packs"] == [
        {"kind": "guidance", "id": "personal-records", "name": "Personal records", "state": "selected"},
        {"kind": "domain", "id": "reading-list", "version": "1.0.0", "state": "disabled"},
    ]
    assert (vault / record.record_rel("reading-list")).read_bytes() == before


def test_the_full_profile_lists_every_guidance_pack_with_whether_it_is_selected(vault):
    install_record(vault)

    packs = commands.op_bootstrap(vault, profile="full")["knowledge_packs"]["list"]["packs"]

    guidance = {entry["id"]: entry["state"] for entry in packs if entry["kind"] == "guidance"}
    assert len(guidance) > 1
    assert [name for name, state in guidance.items() if state == "selected"] == ["personal-records"]


def test_a_record_that_does_not_read_is_a_warning_not_an_empty_list_of_installed_packs(vault):
    path = vault / record.record_rel("reading-list")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")

    with request_scope(owner_principal(surface="mcp")):
        listing = commands.op_bootstrap(vault, section="all")["knowledge_packs"]["list"]

    assert [entry["kind"] for entry in listing["packs"]] == ["guidance"]
    assert "installed pack summary is incomplete" in " ".join(listing["warnings"])


def test_a_directory_at_the_pack_record_path_makes_bootstrap_incomplete(vault):
    (vault / record.record_rel("reading-list")).mkdir(parents=True)

    with request_scope(owner_principal(surface="mcp")):
        listing = commands.op_bootstrap(vault, section="all")["knowledge_packs"]["list"]

    assert "installed pack summary is incomplete" in " ".join(listing["warnings"])


def test_full_bootstrap_keeps_installed_pack_ids_private(vault):
    install_record(vault)
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        listing = commands.op_bootstrap(vault, profile="full")["knowledge_packs"]["list"]

    assert listing["packs"]
    assert {entry["kind"] for entry in listing["packs"]} == {"guidance"}


def test_setup_bootstrap_and_sparse_review_page_the_installed_records(vault, monkeypatch):
    from evermatter import workflow_skills
    from evermatter.domain_packs import held, pack_list

    expected = {f"pack-{index:02}" for index in range(20)}
    last = max(expected, key=record.record_key)
    for key in expected:
        current = record.read(vault, key)
        current.entry = record.PackRecord(
            id=key, version="1.0.0", state=record.INSTALLED, plan_id="p" * 64, plan={"parts": []},
            capabilities=[CAPABILITY], source=record.source_rel(key, "1.0.0"),
        )
        if key == last:
            current.entry.parts["reading"] = record.PartRecord(
                "reading", "skill", record.CREATED, "Knowledge Base/Skills/reading/SKILL.md",
                held={"reason": "edited_by_you"},
            )
        record.write(vault, current)

    reads = []
    read = record.read_document

    def track(root, key, **kwargs):
        reads.append(key)
        return read(root, key, **kwargs)

    monkeypatch.setattr(record, "read_document", track)
    with request_scope(owner_principal(surface="mcp")):
        listing = commands.op_bootstrap(vault, profile="session", skill_contract=workflow_skills.skill_contract())["knowledge_packs"]["list"]

        reads.clear()
        installed, warnings, cursor = pack_list.domain_packs(vault)
        assert len(reads) == len(installed) == record.PAGE_SIZE and cursor and not warnings
        remaining, warnings, end = pack_list.domain_packs(vault, cursor)
        assert end is None and not warnings and {item["id"] for item in installed + remaining} == expected

        mixed = commands.op_review_memory(vault, mode="attention", limit=1)
        assert mixed["total"] is None and mixed["meta"]["pack_worklist"] == held.CATEGORY
        assert "list_review_items" in mixed["note"] and "continuation" not in mixed["meta"]

        reads.clear()
        empty = commands.op_review_memory(vault, mode="attention", categories=[held.CATEGORY], limit=1)
        assert len(reads) == record.PAGE_SIZE and empty["items"] == [] and empty["total"] is None
        assert "list_review_items" in empty["note"]
        more = commands.op_review_memory(vault, mode="attention", limit=1, continuation=empty["meta"]["continuation"])
        assert [item["ref"].split("/")[-2] for item in more["items"]] == [last]
        assert len(reads) == len(expected) and not more["meta"].get("continuation")

        page = commands.op_manage_packs(vault, action="list")
        assert 0 < len(page["packs"]) < len(expected) and page["next_cursor"]
        tail = commands.op_manage_packs(vault, action="list", cursor=page["next_cursor"])
        assert tail["next_cursor"] is None
        shown = [item["id"] for item in page["packs"] + tail["packs"]]
        assert len(shown) == len(expected) and set(shown) == expected

    domains = [item for item in listing["packs"] if item["kind"] == "domain"]
    assert 0 < len(domains) < len(expected)
    assert "installed pack summary is incomplete" in " ".join(listing["warnings"])


def test_a_mixed_queue_can_reach_a_hold_ranked_out_even_on_the_last_record_page(vault):
    from evermatter.domain_packs import held

    install_record(vault, record.INSTALLED)
    current = record.read(vault, "reading-list")
    current.entry.parts["reading"] = record.PartRecord(
        "reading", "skill", record.CREATED, "Knowledge Base/Skills/reading/SKILL.md", held={"reason": "edited_by_you"},
    )
    record.write(vault, current)
    backend = EvermatterBackend(str(vault))
    backend.resolve_vault()
    mixed = backend.attention(limit=1)
    assert mixed["shown"] == 1 and held.CATEGORY not in mixed["items"][0]["categories"]
    assert "list_review_items" in mixed["note"]
    dedicated = backend.attention(limit=1, categories=[mixed["meta"]["pack_worklist"]])
    assert [item["ref"].split("/")[-2:] for item in dedicated["items"]] == [["reading-list", "reading"]]
    assert dedicated["total"] == 1 and not (dedicated.get("meta") or {}).get("continuation")


def test_the_tui_backend_returns_the_installed_domain_pack_beside_the_catalogue(vault):
    install_record(vault, record.INSTALLED)

    backend = EvermatterBackend(str(vault))
    backend.resolve_vault()
    state = backend.packs_state()

    assert [(pack["id"], pack["version"], pack["state"]) for pack in state["domain_packs"]] == [("reading-list", "1.0.0", "installed")]
    assert state["selected"] == ["personal-records"] and state["catalog"]
