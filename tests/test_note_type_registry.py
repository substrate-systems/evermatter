"""The note-type registry, end to end (`add-note-type-registry`, S4a).

An owner registers a vault-defined compiled type with its own folder. Ranking,
the semantic write gate and activation then treat its page as compiled. A
restore removes the type again; the page keeps its bytes and becomes
unregistered note-type debt.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from evermatter import activation, commands, layout, lexstore, note_types, server
from evermatter import find as find_module
from evermatter import vault as vault_module
from evermatter.governance.principal import library_scope

MEETING_PAGE = "Knowledge Base/Notes/Meetings/2026-10-quillwort-sync.md"
MEETING_SOURCE = (
    "---\ntype: meeting-note\nstatus: active\ncreated: 2026-10-01\nupdated: 2026-10-01\n---\n\n"
    "# Quillwort sync\n\nThe quillwort crew agreed the tide schedule.\n"
)
MEETING_TYPE = {
    "label": "Meeting note",
    "description": "The agreed outcome of one meeting.",
    "attributes": {"role": "compiled", "folder": "Notes/Meetings"},
}


def _type_factor(vault: Path) -> float:
    explained = commands.op_find(
        vault,
        query="quillwort",
        mode="hybrid",
        graph=False,
        rerank=False,
        scope="kb-only",
        detail="compact",
        explain=True,
    )
    [hit] = [hit for hit in explained["hits"] if hit["path"] == MEETING_PAGE]
    [step] = [step for step in hit["ranking_explanation"]["multipliers"] if step["name"] == "type"]
    return step["factor"]


def _gate_codes(vault: Path) -> set[str]:
    validation = commands.op_manage_memory_file(
        vault,
        operation="create",
        path="Knowledge Base/Notes/Meetings/2026-10-second-sync.md",
        content="# Second sync\n\nThe crew met again.\n",
        frontmatter={"type": "meeting-note", "status": "active"},
        validate_only=True,
    )
    return {finding["code"] for finding in validation["contract_result"]["blocking_findings"]}


def _eligible(vault: Path) -> bool:
    page = find_module._parse_page(vault / MEETING_PAGE, 0.0, vault)
    return activation.is_eligible_compiled_page(vault, page)


def _debt(vault: Path) -> set[str]:
    # maintain_memory's audit is owner-only, so a restricted caller reaches the
    # audit library entry; every case reads debt the same way.
    from evermatter import audit

    return {
        finding.path
        for finding in audit.audit(vault, categories=["frontmatter_compliance"]).findings
        if (finding.meta or {}).get("code") == "unregistered_note_type"
    }


def test_a_vault_compiled_type_takes_compiled_behaviour_until_restored(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance.principal import library_scope

    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")
    page = vault / MEETING_PAGE
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(MEETING_SOURCE, encoding="utf-8")
    original = page.read_bytes()

    with library_scope():
        assert _type_factor(vault) == 1.0
        assert "missing_semantic_unit" not in _gate_codes(vault)
        assert not _eligible(vault)
        assert MEETING_PAGE in _debt(vault)

        catalogue = lexstore.catalog_semantic_identity(vault)
        inspected = commands.op_schema_memory(vault, subject="note-types", operation="inspect")
        saved = commands.op_schema_memory(
            vault,
            subject="note-types",
            operation="save",
            proposal={"upsert": {"meeting-note": MEETING_TYPE}},
            expected_hash=inspected["content_hash"],
            why="meeting outcomes are compiled conclusions",
        )
        assert saved["valid"] and saved["saved"]
        assert lexstore.catalog_semantic_identity(vault) != catalogue
        # Bootstrap lists no note-type keys, but it still announces a new one.
        announced = commands.op_bootstrap(vault, section="vocabulary")["vocabulary"]
        assert announced["note-types"] == {
            "new": ["meeting-note"],
            "new_descriptions": {"meeting-note": MEETING_TYPE["description"]},
        }

        assert _type_factor(vault) == pytest.approx(1.15)
        assert "missing_semantic_unit" in _gate_codes(vault)
        assert _eligible(vault)
        assert MEETING_PAGE not in _debt(vault)

        history = commands.op_schema_memory(vault, subject="note-types", operation="history")
        restored = commands.op_schema_memory(
            vault,
            subject="note-types",
            operation="restore",
            version=history["versions"][0]["version"],
            expected_hash=history["content_hash"],
            why="the owner keeps meetings as plain pages",
        )
        assert restored["removed_keys"] == ["meeting-note"]
        assert lexstore.catalog_semantic_identity(vault) == catalogue
        assert "note-types" not in commands.op_bootstrap(vault, section="vocabulary")["vocabulary"]

        assert _type_factor(vault) == 1.0
        assert "missing_semantic_unit" not in _gate_codes(vault)
        assert not _eligible(vault)
        assert MEETING_PAGE in _debt(vault)
    assert page.read_bytes() == original


def _save(vault: Path, delta: dict, why: str) -> dict:
    from evermatter.governance.principal import library_scope

    with library_scope():
        inspected = commands.op_schema_memory(vault, subject="note-types", operation="inspect")
        return commands.op_schema_memory(
            vault,
            subject="note-types",
            operation="save",
            proposal=delta,
            expected_hash=inspected["content_hash"],
            why=why,
        )


@pytest.mark.parametrize(("overlay", "expected"), [(False, "insight"), (True, "note")])
def test_create_note_accepts_the_short_type_and_respects_the_vaults_own_type(
    vault: Path, overlay: bool, expected: str,
) -> None:
    if overlay:
        _save(vault, {"upsert": {"note": MEETING_TYPE}}, "keep meeting notes in their own area")
    mcp = server.build_server(require_auth=False)
    arguments = {
        "type": "note", "title": "Lantern fittings",
        "content": "## Observations\n\n- [finding] The fittings fit both lanterns.\n",
        "unlinked_reason": "This fixture has no related material.",
    }

    with library_scope():
        response = asyncio.run(mcp.call_tool("create_note", arguments))
        result = response.structured_content
        assert "error" not in result, result
        hits = commands.op_find(
            vault, query="Lantern fittings", mode="keyword", graph=False, detail="compact",
        )
        entries = commands.op_schema_memory(vault, subject="note-types", operation="inspect")["entries"]

    assert ("note" in {entry["key"] for entry in entries}) is overlay
    [hit] = [hit for hit in hits if hit["title"] == arguments["title"]]
    assert hit["type"] == expected
    frontmatter, _, _ = vault_module.parse_frontmatter((vault / hit["path"]).read_text(encoding="utf-8"))
    assert frontmatter["type"] == expected


def test_the_short_type_never_makes_an_insight_while_the_vaults_types_cannot_be_read(vault: Path) -> None:
    # The vault may hold its own type `note`, so an unreadable registry refuses the save.
    path = vault / "Knowledge Base" / "_Schema" / "note-types.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("entries: [", encoding="utf-8")

    with library_scope():
        with pytest.raises(note_types.NoteTypeUnavailable):
            note_types.Basis(vault).resolve_input("note").require()
        result = asyncio.run(server.build_server(require_auth=False).call_tool("create_note", {
            "type": "note", "title": "Lantern fittings",
            "content": "## Observations\n\n- [finding] The fittings fit both lanterns.\n",
            "unlinked_reason": "This fixture has no related material.",
        })).structured_content

    assert "error" in result, result
    assert not list(vault.rglob("Lantern fittings.md"))


@pytest.mark.parametrize("filter_arg", [{"types": ["note"]}, {"filters": {"page.type": {"$eq": "note"}}}])
def test_search_filters_by_the_exact_stored_note_type(
    vault: Path, filter_arg: dict,
) -> None:
    legacy = "Knowledge Base/Products/Brass fittings.md"
    insight = "Knowledge Base/Notes/Insights/Brass fittings.md"
    for path, page_type in ((legacy, "note"), (insight, "insight")):
        page = vault / path
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(
            f"---\ntype: {page_type}\nstatus: active\n---\n\n# Brass fittings\n\nThe clasps fit.\n",
            encoding="utf-8",
        )

    with library_scope():
        result = commands.op_find(
            vault, query="Brass fittings", **filter_arg,
            mode="keyword", graph=False, rerank=False, detail="compact",
        )

    assert [(hit["path"], hit["type"]) for hit in result] == [(legacy, "note")]


def test_a_saved_type_keeps_its_role_folder_and_period(vault: Path) -> None:
    from evermatter.vocabulary import registry

    _save(vault, {"upsert": {"meeting-note": MEETING_TYPE}}, "meetings are conclusions")
    overlay = note_types.registry_path(vault).read_bytes()

    for attributes in (
        {"role": "entity"},
        {"folder": "Notes/Minutes"},
        {"time_bounded": True},
    ):
        with pytest.raises(registry.RegistryError, match="IMMUTABLE_REGISTRY_MEANING"):
            _save(vault, {"upsert": {"meeting-note": {"attributes": attributes}}}, "rewrite")
    assert note_types.registry_path(vault).read_bytes() == overlay


@pytest.mark.parametrize(
    ("delta", "code"),
    [
        ({"memo": {"attributes": {"role": "summary"}}}, "INVALID_NOTE_TYPE_ROLE"),
        # Only the shipped pack declares the role of a collection's manifest page.
        ({"memo": {"attributes": {"role": "collection"}}}, "INVALID_NOTE_TYPE_ROLE"),
        (
            {"minutes": {"attributes": {"role": "compiled", "folder": "Notes/Meetings"}}},
            "NOTE_TYPE_FOLDER_TAKEN",
        ),
        (
            {"minutes": {"attributes": {"role": "compiled", "folder": "Notes/Insights"}}},
            "NOTE_TYPE_FOLDER_TAKEN",
        ),
        ({"minutes": {"attributes": {"role": "compiled"}}}, "INVALID_NOTE_TYPE_FOLDER"),
        (
            {"minutes": {"attributes": {"role": "compiled", "folder": "Notes/Meetings/Weekly"}}},
            "INVALID_NOTE_TYPE_FOLDER",
        ),
        ({"memo": {"attributes": {"folder": "Notes/Memos"}}}, "INVALID_NOTE_TYPE_FOLDER"),
        # The write gate never routes `data`, so no page of the type could be written.
        (
            {"data-note": {"attributes": {"role": "compiled", "folder": "Notes/Data"}}},
            "NOTE_TYPE_FOLDER_RESERVED",
        ),
        ({"memo": {"attributes": {"multiplier": 2.0}}}, "INVALID_REGISTRY_DELTA"),
        ({"insight": {"attributes": {"role": "entity"}}}, "IMMUTABLE_REGISTRY_MEANING"),
    ],
)
def test_a_save_refuses_a_meaning_outside_the_closed_schema(
    vault: Path, delta: dict, code: str
) -> None:
    from evermatter.vocabulary import registry

    _save(vault, {"upsert": {"meeting-note": MEETING_TYPE}}, "meetings are conclusions")
    overlay = note_types.registry_path(vault).read_bytes()

    with pytest.raises(registry.RegistryError, match=code):
        _save(vault, {"upsert": delta}, "attempt a meaning the schema does not hold")
    assert note_types.registry_path(vault).read_bytes() == overlay


def test_a_registered_folder_routes_like_a_shipped_one(vault: Path) -> None:
    from evermatter.governance.principal import library_scope

    def filed_codes(frontmatter: dict[str, str]) -> set[str]:
        with library_scope():
            validation = commands.op_manage_memory_file(
                vault,
                operation="create",
                path="Knowledge Base/Notes/Meetings/2026-10-filed.md",
                content="# Filed\n\nA page filed with the meetings.\n",
                frontmatter=frontmatter,
                validate_only=True,
            )
        return {finding["code"] for finding in validation["contract_result"]["blocking_findings"]}

    # An insight is valid in any Notes folder, so the unregistered folder does not refuse it.
    insight = {"type": "insight", "status": "active"}
    assert not {"COMPILED_TYPE_MISMATCH", "COMPILED_DESTINATION_MISMATCH"} & filed_codes(insight)
    _save(vault, {"upsert": {"meeting-note": MEETING_TYPE}}, "meetings are conclusions")
    # After the save the folder holds the type's pages, so a page without a compiled type is refused.
    assert not {"COMPILED_TYPE_MISMATCH", "COMPILED_DESTINATION_MISMATCH"} & filed_codes(insight)
    assert "COMPILED_TYPE_MISMATCH" in filed_codes({"type": "memo", "status": "active"})


def test_the_shipped_pack_reproduces_each_former_type_set() -> None:

    compiled = {
        "research-note",
        "insight",
        "failure",
        "pattern",
        "experiment",
        "production-log",
        "procedure",
        "profile",
    }
    former_sets = {
        note_types.ranks_as_compiled: compiled | {"entity"},
        note_types.compiled: compiled,
        note_types.governed_endpoint: compiled | {"entity"},
        note_types.connectable: compiled | {"entity", "source"},
        note_types.stale_reviewed: {
            "research-note",
            "insight",
            "failure",
            "pattern",
            "procedure",
            "profile",
            "entity",
        },
        note_types.sources_required: {"research-note", "insight", "failure", "pattern"},
        note_types.ranks_as_source: {"source"},
        note_types.raw: {"source", "evidence"},
        note_types.profile: {"profile"},
        note_types.titled_name: compiled | {"entity", "source"},
        # A manifest page has this role and no other, so no predicate above selects it.
        note_types.collection_manifest: {"collection"},
    }
    for predicate, members in former_sets.items():
        assert {note_type.key for note_type in note_types.shipped(predicate)} == members, predicate
    assert {
        note_type.key: layout.area_folder(note_type, "nested")
        for note_type in note_types.shipped(note_types.compiled)
    } == {
        "research-note": "Notes/Research",
        "insight": "Notes/Insights",
        "failure": "Notes/Failures",
        "pattern": "Notes/Patterns",
        "experiment": "Notes/Experiments",
        "production-log": "Notes/Productions",
        "procedure": "Notes/Procedures",
        "profile": "Notes/Profiles",
    }


def _withhold_note_types(vault: Path) -> None:
    """A governed policy that withholds the note-type overlay from `external`."""
    from evermatter import find as find_module
    from evermatter.governance import egress, membership, policy

    governance = vault / "Knowledge Base" / "_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(parents=True, exist_ok=True)
    (governance / "scopes" / "note-types.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Note types\n"
        'paths: ["_Schema/note-types.yaml"]\n',
        encoding="utf-8",
    )
    (governance / "rules" / "note-types-external.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        f"audience: external\nceiling: {egress.LEVEL_NONE}\n",
        encoding="utf-8",
    )
    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()
    find_module.clear_cache()


def test_shipped_types_classify_the_same_under_any_overlay(vault: Path) -> None:
    from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope

    shipped_insight = note_types.shipped_registry().types["insight"]
    overlay = note_types.registry_path(vault)
    _withhold_note_types(vault)
    outsider = RequestPrincipal(audience_id="external", surface="mcp")

    with library_scope():
        absent = note_types.Basis(vault).resolve("insight")
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(
        "schema_version: 1\nentries:\n  insight:\n    attributes: {role: entity}\n",
        encoding="utf-8",
    )
    with library_scope():
        invalid_basis = note_types.Basis(vault)
        invalid = invalid_basis.resolve("insight")
        inspected = commands.op_schema_memory(vault, subject="note-types", operation="inspect")
    with request_scope(outsider):
        denied_basis = note_types.Basis(vault)
        denied = denied_basis.resolve("insight")

    assert absent.note_type == invalid.note_type == denied.note_type == shipped_insight
    assert inspected["findings"][0]["code"] == "invalid_note_type_registry"
    # A shipped type never reads the overlay, so no private identity enters a result.
    assert invalid_basis.dependency[0] == denied_basis.dependency[0] == "public"


def test_an_invalid_overlay_refuses_a_vault_type_write_until_fixed(vault: Path) -> None:
    from evermatter import capabilities, note_types
    from evermatter.cli_ops import OpError
    from evermatter.governance.principal import library_scope

    def _public_surface():
        return capabilities.ActiveSurfaceDescriptor(
            surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public"
        )

    overlay = note_types.registry_path(vault)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text("schema_version: 1\nentries: [meeting-note]\n", encoding="utf-8")

    with library_scope(), pytest.raises(OpError) as refused:
        _gate_codes(vault)

    # The owner can fix the overlay, so the refusal points at its findings.
    assert refused.value.code == "NOTE_TYPE_DEFINITION_UNAVAILABLE"
    assert "schema_memory(subject='note-types', operation='inspect')" in refused.value.remediation

    # An agent on the public surface is told the tool it can call, not the grouped name.
    with library_scope(), capabilities.active_surface(_public_surface()), pytest.raises(OpError) as public:
        _gate_codes(vault)
    assert "inspect_memory(operation='schema.inspect', arguments={'subject': 'note-types'})" in public.value.remediation
    assert "schema_memory" not in public.value.remediation


def test_an_invalid_overlay_never_refuses_a_move_for_a_page_it_only_relinks(vault: Path) -> None:
    from evermatter.governance.principal import library_scope

    target = vault / "Knowledge Base" / "Projects" / "tide-table.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("---\nstatus: active\n---\n\n# Tide table\n\nThe tides.\n", encoding="utf-8")
    page = vault / MEETING_PAGE
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(MEETING_SOURCE + "\nSee [[tide-table]].\n", encoding="utf-8")
    overlay = note_types.registry_path(vault)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text("schema_version: 1\nentries: [meeting-note]\n", encoding="utf-8")

    with library_scope():
        commands.op_manage_memory_file(
            vault,
            operation="move",
            old_path="Knowledge Base/Projects/tide-table.md",
            new_path="Knowledge Base/Projects/tide-schedule.md",
        )

    # The meeting page needs the broken overlay, but the move only rewrites its link.
    assert "[[tide-schedule]]" in page.read_text(encoding="utf-8")


def test_a_denied_caller_cannot_tell_a_private_type_from_an_unknown_one(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance.principal import RequestPrincipal, request_scope

    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")
    page = vault / MEETING_PAGE
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(MEETING_SOURCE, encoding="utf-8")
    # An untyped twin that sorts first on a tie: a boosted meeting page would overtake it.
    twin = vault / "Knowledge Base" / "Inbox" / "quillwort-twin.md"
    twin.parent.mkdir(parents=True, exist_ok=True)
    twin.write_text(MEETING_SOURCE.replace("type: meeting-note\n", ""), encoding="utf-8")
    _withhold_note_types(vault)
    outsider = RequestPrincipal(audience_id="external", surface="mcp")

    observed = []
    for delta in (None, {"upsert": {"meeting-note": MEETING_TYPE}}):
        if delta is not None:
            _save(vault, delta, "meetings are conclusions")
        with request_scope(outsider):
            read = commands.op_read_memory(vault, path=MEETING_PAGE)
            # A restricted find serves no explanation, so compare what it ranks.
            ranked = [
                (hit["path"], hit.get("score"))
                for hit in commands.op_find(vault, query="quillwort", mode="hybrid", graph=False)
            ]
            # A restricted writer's draft is refused before the contract judges it, so the
            # registry never answers it, whether the type is private or unknown.
            with pytest.raises(ValueError, match="WRITE_REFUSED: target is unavailable"):
                _gate_codes(vault)
            debt = _debt(vault)
        observed.append((ranked, debt))
        assert "quillwort crew" in read["body"]
        assert [path for path, _score in ranked][:2] == [
            "Knowledge Base/Inbox/quillwort-twin.md",
            MEETING_PAGE,
        ]

    assert observed[0] == observed[1]
    assert observed[0][1] == set()


def test_note_type_usage_is_unavailable_without_a_graph(vault: Path) -> None:
    inspected = commands.op_schema_memory(vault, subject="note-types", operation="inspect")

    assert inspected["counts"] == "unavailable"
    assert inspected["reason"]
    assert all("count" not in entry for entry in inspected["entries"])


def test_product_page_types_are_never_note_type_debt(vault: Path) -> None:
    from evermatter import collection_profiles, records
    from evermatter.collection_store import summary

    # Every `type:` value a product writer emits, and an untyped page. Writers
    # that hold their type in a constant are read from it, so a new collection
    # profile, held-record type or generated collection page fails here until
    # the pack defines it.
    product_types = (
        "research-note",
        "insight",
        "failure",
        "pattern",
        "experiment",
        "production-log",
        "procedure",
        "entity",
        "source",
        "evidence",
        "collection",
        summary.SUMMARY_PAGE_TYPE,
        summary.SAVED_VIEW_PAGE_TYPE,
        "dataset",
        "adoption-manifest",
        "adoption-run-manifest",
        *(profile.item_type for profile in collection_profiles.PROFILES.values()),
        records._HELD_TYPE,
        None,
    )
    folder = vault / "Knowledge Base" / "Projects" / "Typed"
    folder.mkdir(parents=True, exist_ok=True)
    for index, page_type in enumerate(product_types):
        frontmatter = f"type: {page_type}\n" if page_type else "status: active\n"
        (folder / f"page-{index}.md").write_text(
            f"---\n{frontmatter}---\n\nA product page.\n", encoding="utf-8"
        )

    assert _debt(vault) == set()


def test_a_type_spelled_with_case_and_padding_is_the_same_type(vault: Path) -> None:
    from evermatter import claims, note_types
    from evermatter.find_types import ParsedPage

    body = "## Claim\n\nThe tide table is the authority.\n"

    def checksum(spelling: str) -> str | None:
        page = ParsedPage(
            vault / "page.md", "page.md", {"type": spelling, "status": "active"}, body, "page", 0.0
        )
        return claims.claim_checksum_for_page(page, vault_root=vault)

    assert checksum("Insight ") is not None
    assert checksum("Insight ") == checksum("insight")
    assert note_types.Basis(vault).selects(" INSIGHT", note_types.compiled)


def test_a_line_category_asked_for_as_a_page_type_is_sent_to_its_line(vault: Path) -> None:
    """Defect: create_note with note_type 'decision' got only the page-type list, and agents fell back to a plain note.

    A stated decision belongs on its subject's page as a [decision] line, where recall's standing rules read it.
    """

    basis = note_types.Basis(vault)
    refusal = note_types.write_refusal(basis, "decision", basis.resolve("decision").note_type)
    assert refusal is not None
    assert "line category 'decision'" in refusal
    assert "[decision] line on the page of what it is about" in refusal

    plain = note_types.write_refusal(basis, "entity", basis.resolve("entity").note_type)
    assert plain is not None and "line category" not in plain
    # The type list alone sent an agent to the owner's own profile page for a fact about another person.
    assert "connections.resolve_entity" in plain and "connections.create_entity" in plain
    assert "profile" not in plain
    assert "stated ages in birth_date" in plain


def test_an_entity_type_asked_for_as_a_page_type_is_sent_to_the_entity(vault: Path) -> None:
    """Defect: create_note with note_type 'person' got the page-type list, and agents wrote the owner's `profile` page.

    The refusal is the only text such an agent reads, so it also says where a birthday, an age or a death goes.
    """
    from evermatter import note_types

    basis = note_types.Basis(vault)
    person = note_types.write_refusal(basis, "person", basis.resolve("person").note_type)
    assert person is not None and "profile" not in person
    assert "entity_type: 'person'" in person and "facets" in person
    assert "stated ages in birth_date" in person and "deaths in death_date" in person
    library = note_types.write_refusal(basis, "library", basis.resolve("library").note_type)
    assert library is not None and "entity_type: 'library'" in library
    assert "birth_date" not in library
    unknown = note_types.write_refusal(basis, "spaceship", basis.resolve("spaceship").note_type)
    assert unknown is not None and "is not supported. Valid:" in unknown
