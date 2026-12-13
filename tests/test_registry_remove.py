"""Registry `remove`: the one-call undo of a vocabulary promotion.

The server decides from current usage. An unused vault key leaves the overlay; a
used one is deprecated so the pages that carry it keep resolving. Each case drives
the real tool over a vault whose graph projection has converged, because usage is
read from that projection.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from test_relation_endpoints import _page_path
from test_vocabulary_registries import _VENUE, _served

from evermatter import commands, graph_sync, relation_registry, working_set_currency
from evermatter.vocabulary import registry as vocabulary_registry


def _save(call, subject: str, proposal: dict, why: str, *, detail: str = "full") -> dict:
    current = call("schema_memory", {"subject": subject, "operation": "inspect"})
    result = call(
        "schema_memory",
        {
            "subject": subject,
            "operation": "save",
            "proposal": proposal,
            "expected_hash": current["content_hash"],
            "why": why,
            "response_detail": detail,
        },
    )
    # A full response keeps the registry's own report under `diagnostics`.
    return {**result, **result.get("diagnostics", {})}


def _venue_page(call, name: str) -> str:
    return _page_path(
        call(
            "connect_memory",
            {
                "operation": "create-entity",
                "entity_type": "venue",
                "name": name,
                "summary": "A concert hall by the harbour that hosts the spring series.",
                "response_detail": "full",
            },
        )
    )


def _entity_type_keys(call) -> dict[str, str]:
    """Status of the two vault-added types these tests use, as the registry lists them."""
    entries = call("schema_memory", {"subject": "entity-types", "operation": "inspect", "limit": 64})
    return {
        entry["key"]: entry["status"]
        for entry in entries["entries"]
        if entry["key"] in ("venue", "arena")
    }


def test_an_unused_key_is_removed_and_a_later_save_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _save(call, "entity-types", {"upsert": {"venue": _VENUE}}, "promote a place type")
    _save(
        call,
        "entity-types",
        {"upsert": {"arena": {**_VENUE, "label": "Arena", "attributes": {"folder": "Arenas"}}}},
        "a later save by another agent",
    )
    assert graph_sync.drain_active_rebuilds(timeout=60)

    removed = _save(call, "entity-types", {"remove": ["venue"]}, "the user undid the promotion")

    assert removed["valid"] is True
    assert removed["removal"]["venue"]["action"] == "removed"
    assert _entity_type_keys(call) == {"arena": "active"}, "only the reverted key left"
    history = call("schema_memory", {"subject": "entity-types", "operation": "history"})
    assert [version["why"] for version in history["versions"][:3]] == [
        "the user undid the promotion",
        "a later save by another agent",
        "promote a place type",
    ], "history keeps the promotion and its removal"


def test_an_unused_home_can_be_removed_through_its_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _save(
        call, "homes",
        {"upsert": {"workshop": {
            "label": "Workshop",
            "attributes": {"folder": "Notes/Workshop", "topics": ["equipment"]},
        }}},
        "Group equipment notes",
    )
    assert graph_sync.drain_active_rebuilds(timeout=60)

    removed = _save(call, "homes", {"remove": ["workshop"]}, "Undo the unused home")

    assert removed.get("valid") is True, removed
    assert removed["removal"]["workshop"]["action"] == "removed"
    current = call("schema_memory", {"subject": "homes", "operation": "inspect"})
    assert current["entries"] == []


def test_a_home_with_notes_is_deprecated_without_moving_its_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _save(
        call, "homes",
        {"upsert": {"workshop": {
            "label": "Workshop",
            "attributes": {"folder": "Notes/Workshop", "topics": ["equipment"]},
        }}},
        "Group equipment notes",
    )
    path = _page_path(call("create_note", {
        "note_type": "insight", "title": "Seal inspection", "topics": ["equipment"],
        "status": "draft", "content": "## Observations\n\n- [finding] The seal holds pressure.\n",
        "response_detail": "full",
    }))
    before = (vault / path).read_bytes()
    assert graph_sync.drain_active_rebuilds(timeout=60)

    removed = _save(call, "homes", {"remove": ["workshop"]}, "Stop filing notes in this home")

    outcome = removed["removal"]["workshop"]
    assert outcome["action"] == "deprecated"
    assert outcome["dependants"]["count"] == 1
    assert outcome["dependants"]["pages"] == [path]
    assert (vault / path).read_bytes() == before


def test_a_used_key_is_deprecated_and_its_pages_are_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _save(call, "entity-types", {"upsert": {"venue": _VENUE}}, "promote a place type")
    hall, pier = _venue_page(call, "Harbour Hall"), _venue_page(call, "Pier Stage")
    saved = {path: (vault / path).read_bytes() for path in (hall, pier)}
    assert graph_sync.drain_active_rebuilds(timeout=60)

    removed = _save(call, "entity-types", {"remove": ["venue"]}, "the user undid the promotion")

    outcome = removed["removal"]["venue"]
    assert outcome["action"] == "deprecated"
    assert outcome["dependants"]["count"] == 2
    assert sorted(outcome["dependants"]["pages"]) == sorted([hall, pier])
    assert _entity_type_keys(call) == {"venue": "deprecated"}
    assert {path: (vault / path).read_bytes() for path in (hall, pier)} == saved, "pages untouched"


def _author_edge(vault: Path, subject: str, bullet: str) -> None:
    from evermatter.vault import content_hash, parse_frontmatter

    _meta, body, _text = parse_frontmatter((vault / subject).read_text(encoding="utf-8"))
    commands.op_edit_memory(
        vault,
        subject,
        "Author a synthetic relation.",
        operation={
            "kind": "replace_body",
            "new_body": f"{body.rstrip()}\n\n## Relations\n{bullet}\n",
            "expected_hash": content_hash((vault / subject).read_text(encoding="utf-8")),
        },
    )


def test_an_unused_relation_is_removed_although_definitions_are_normally_permanent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    proposal = {"upsert": {"vault.hosts": {"parent": "relates_to", "description": "A host."}}}
    _save(call, "relations", proposal, "promote a relation")
    assert graph_sync.drain_active_rebuilds(timeout=60)

    removed = _save(call, "relations", {"remove": ["vault.hosts"]}, "the user undid it")

    assert removed["valid"] is True, removed.get("findings")
    assert removed["removal"]["vault.hosts"]["action"] == "removed"
    keys = {entry["key"] for entry in call("schema_memory", {"subject": "relations", "operation": "inspect"})["entries"]}
    assert "vault.hosts" not in keys


def test_a_used_relation_is_deprecated_to_its_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    proposal = {"upsert": {"vault.hosts": {"parent": "supports", "description": "A host."}}}
    _save(call, "relations", proposal, "promote a relation")
    hall, pier = _venue_page_pair(call, vault)
    _author_edge(vault, hall, f"- vault.hosts [[{pier.removesuffix('.md')}]]")
    assert graph_sync.drain_active_rebuilds(timeout=60)

    removed = _save(call, "relations", {"remove": ["vault.hosts"]}, "the user undid it")

    outcome = removed["removal"]["vault.hosts"]
    assert outcome["action"] == "deprecated"
    assert outcome["replaced_by"] == "supports"
    assert outcome["dependants"]["pages"] == [hall]


def test_a_used_relation_under_the_generic_one_is_deprecated_with_no_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reverting a root relation keeps its edges, without continuing to hide their targets."""
    vault, call = _served(tmp_path, monkeypatch)
    proposal = {"upsert": {"vault.overrules": {
        "parent": "relates_to", "description": "An earlier decision this decision overrides.",
        "attributes": {"behaviours": ["replaces"]},
    }}}
    _save(call, "relations", proposal, "promote a relation")
    hall, pier = _venue_page_pair(call, vault)
    _author_edge(vault, hall, f"- vault.overrules [[{pier.removesuffix('.md')}]]")
    assert graph_sync.drain_active_rebuilds(timeout=60)

    edge = [{"kind": "vault.overrules", "target": pier}]
    before = relation_registry.load_registry(vault)
    assert working_set_currency.relation_targets(edge, registry=before) == (pier,)

    removed = _save(call, "relations", {"remove": ["vault.overrules"]}, "the user undid it")

    assert removed["valid"] is True, removed.get("findings")
    outcome = removed["removal"]["vault.overrules"]
    assert outcome["action"] == "deprecated"
    assert outcome["replaced_by"] is None
    assert outcome["dependants"]["pages"] == [hall]
    entries = call("schema_memory", {"subject": "relations", "operation": "inspect", "limit": 64})["entries"]
    assert {entry["key"]: entry["status"] for entry in entries}["vault.overrules"] == "deprecated"
    after = relation_registry.load_registry(vault)
    assert working_set_currency.relation_targets(edge, registry=after) == ()
    assert "vault.overrules" in (vault / hall).read_text(encoding="utf-8")


def test_a_renamed_relation_keeps_the_replacement_behaviour_of_its_existing_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    first, second = "vault.overrules", "vault.overrides"
    definition = {
        "parent": "relates_to", "description": "An earlier decision this decision overrides.",
        "attributes": {"behaviours": ["replaces"]},
    }
    _save(call, "relations", {"upsert": {first: definition}}, "promote a relation")

    current = call("schema_memory", {"subject": "relations", "operation": "inspect"})
    renamed = call("schema_memory", {
        "subject": "relations",
        "operation": "save-relations",
        "proposal": {
            "upsert": {second: {
                "parent": definition["parent"], "description": definition["description"],
                "behaviours": ["replaces"],
            }},
            "deprecate": {first: second},
        },
        "expected_hash": current["content_hash"],
        "why": "rename the relation",
    })

    assert "error" not in renamed, renamed
    renamed_registry = relation_registry.load_registry(vault)
    assert working_set_currency.relation_targets(
        [{"kind": first, "target": "earlier-decision"}], registry=renamed_registry,
    ) == ("earlier-decision",)


def test_the_deprecate_verb_still_needs_a_replacement_for_a_root_relation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the revert's relaxation leaking into the verb an agent calls by hand."""
    _vault, call = _served(tmp_path, monkeypatch)
    proposal = {"upsert": {"vault.mentors": {"parent": "relates_to", "description": "A mentor."}}}
    _save(call, "relations", proposal, "promote a relation")

    refused = _save(call, "relations", {"deprecate": {"vault.mentors": None}}, "retire it")

    assert refused["error"]["code"] == "MISSING_REPLACEMENT"


def test_save_relations_keeps_a_reverted_root_relation_but_adds_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the reviewed-delta route deprecating a root relation with no replacement, which
    only a revert may do, and a fix that then refuses every later save after a revert."""
    from evermatter.governance.principal import library_scope
    from evermatter.vocabulary import usage

    vault, call = _served(tmp_path, monkeypatch)
    _save(
        call, "relations",
        {"upsert": {
            "vault.mentors": {"parent": "relates_to", "description": "A mentor."},
            "vault.coaches": {"parent": "relates_to", "description": "A coach."},
        }},
        "promote two relations",
    )

    def save_relations(delta: dict) -> dict:
        with library_scope():
            current = commands.op_schema_memory(vault, subject="relations", operation="inspect")
            return commands.op_schema_memory(
                vault, subject="relations", operation="save-relations", proposal=delta,
                expected_hash=current["content_hash"], why="a reviewed change",
            )

    with pytest.raises(ValueError, match="MISSING_REPLACEMENT"):
        save_relations({"deprecate": {"vault.mentors": None}})

    counted = usage.Usage(available=True, counts={"vault.coaches": 2}, source="test")
    monkeypatch.setattr(usage, "relations", lambda *_args: counted)
    reverted = _save(call, "relations", {"remove": ["vault.coaches"]}, "the user undid it")
    assert reverted["removal"]["vault.coaches"]["replaced_by"] is None

    guides = {"parent": "supports", "description": "A guide."}
    saved = save_relations({"upsert": {"vault.guides": guides}})

    assert saved["valid"] is True
    assert {
        key: definition.status
        for key, definition in relation_registry.load_registry(vault).extensions.items()
    } == {"vault.mentors": "active", "vault.coaches": "deprecated", "vault.guides": "active"}


def test_a_full_category_save_keeps_a_reverted_category_but_adds_none(tmp_path: Path) -> None:
    """Catches the categories document route deprecating a category with no replacement, which
    only a revert may do, and a fix that refuses a document keeping a reverted one."""
    from evermatter import semantic_language_registry as slr

    def document(**categories: dict) -> dict:
        return {"schema_version": 1, "categories": categories, "kinds": {}}

    field_note = {"description": "A note made in the field."}
    created = slr.save_registry(tmp_path, document(field_note=field_note))

    with pytest.raises(ValueError, match="MISSING_REPLACEMENT"):
        slr.save_registry(
            tmp_path, document(field_note={**field_note, "status": "deprecated"}),
            expected_hash=created["content_hash"],
        )

    # The bytes a revert writes: the category deprecated with no replacement.
    reverted = {**field_note, "status": "deprecated"}
    slr.registry_path(tmp_path).write_text(
        yaml.safe_dump(document(field_note=reverted)), encoding="utf-8"
    )
    current = vocabulary_registry.load(slr.CATEGORY_SPEC, tmp_path).content_hash
    saved = slr.save_registry(
        tmp_path,
        document(field_note=reverted, site_visit={"description": "A visit to a site."}),
        expected_hash=current,
    )

    assert saved["created"] is False
    assert slr.load_registry(tmp_path).categories["field_note"].status == "deprecated"


def test_a_used_category_is_deprecated_with_no_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the stored-registry validator refusing a deprecated category that names no replacement."""
    from evermatter.vocabulary import usage

    _vault, call = _served(tmp_path, monkeypatch)
    _save(
        call, "categories", {"upsert": {"field_note": {"description": "A note made in the field."}}},
        "promote a category",
    )
    counted = usage.Usage(available=True, counts={"field_note": 4}, source="test")
    monkeypatch.setattr(usage, "categories", lambda *_args: counted)

    removed = _save(call, "categories", {"remove": ["field_note"]}, "the user undid it")

    assert removed["valid"] is True, removed.get("findings")
    assert removed["removal"]["field_note"]["action"] == "deprecated"
    assert removed["removal"]["field_note"]["replaced_by"] is None
    entries = call("schema_memory", {"subject": "categories", "operation": "inspect", "limit": 64})["entries"]
    assert {entry["key"]: entry["status"] for entry in entries}["field_note"] == "deprecated"


def test_a_saved_kind_deprecated_with_no_replacement_loads_clean(tmp_path: Path) -> None:
    """Catches the stored-registry validator reporting a reverted kind as an error, so a read of
    the saved file would refuse it."""
    from evermatter import semantic_language_registry as slr
    from evermatter.vocabulary import registry as vocabulary_registry

    overlay = slr.registry_path(tmp_path)
    overlay.parent.mkdir(parents=True)
    overlay.write_text(
        "schema_version: 1\ncategories: {}\nkinds:\n  protocol:\n"
        "    description: A written procedure.\n    status: deprecated\n",
        encoding="utf-8",
    )

    kinds = vocabulary_registry.load(slr.KIND_SPEC, tmp_path)

    assert [item for item in kinds.findings if item["severity"] == "error"] == []
    assert kinds.entries["protocol"].status == "deprecated"
    assert kinds.entries["protocol"].replaced_by is None


def _venue_page_pair(call, vault: Path) -> tuple[str, str]:
    _save(call, "entity-types", {"upsert": {"venue": _VENUE}}, "promote a place type")
    return _venue_page(call, "Harbour Hall"), _venue_page(call, "Pier Stage")


def test_a_promoted_status_reverts_to_its_classs_shipped_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.lifecycle_statuses import pack_status_for_class

    _vault, call = _served(tmp_path, monkeypatch)
    _save(
        call, "statuses", {"upsert": {"awaiting-review": {"attributes": {"class": "pending"}}}},
        "add a status",
    )

    removed = _save(call, "statuses", {"remove": ["awaiting-review"]}, "undo")

    assert removed["valid"] is True, removed.get("findings")
    outcome = removed["removal"]["awaiting-review"]
    assert outcome["action"] == "deprecated"
    assert outcome["replaced_by"] == pack_status_for_class("pending")
    assert "dependants" not in outcome, "a registry without a usage check counts nothing"
    entries = call("schema_memory", {"subject": "statuses", "operation": "inspect", "limit": 64})["entries"]
    assert {entry["key"]: entry["status"] for entry in entries}["awaiting-review"] == "deprecated"


def test_a_reverted_document_form_is_deprecated_with_no_dependants_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, call = _served(tmp_path, monkeypatch)
    _save(call, "document-forms", {"upsert": {"field-log": {"label": "Field log"}}}, "add a form")

    removed = _save(call, "document-forms", {"remove": ["field-log"]}, "undo")

    assert removed["valid"] is True, removed.get("findings")
    assert removed["removal"]["field-log"] == {"action": "deprecated", "replaced_by": None}
    assert "dependants" not in removed["vocabulary_receipt"][0]
    entries = call("schema_memory", {"subject": "document-forms", "operation": "inspect", "limit": 64})["entries"]
    assert {entry["key"]: entry["status"] for entry in entries}["field-log"] == "deprecated"


def test_every_registry_offers_remove_in_the_save_contract_an_agent_reads() -> None:
    """Catches a save contract that hides `remove` from a registry whose revert runs through it."""
    from evermatter.vocabulary import contract, registry_specs

    hidden = [
        name for name, spec in registry_specs().items()
        if "remove" not in contract.save_contract(spec)["verbs"]
    ]

    assert hidden == []


def test_a_key_that_ships_with_exomem_cannot_be_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, call = _served(tmp_path, monkeypatch)
    assert graph_sync.drain_active_rebuilds(timeout=60)

    refused = _save(call, "entity-types", {"remove": ["concept"]}, "undo")

    assert refused["error"]["code"] == "PACK_ENTRY_FIXED"


def test_removal_waits_for_usage_counts_instead_of_treating_unknown_as_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.vocabulary import usage

    vault, call = _served(tmp_path, monkeypatch)
    _save(call, "entity-types", {"upsert": {"venue": _VENUE}}, "promote a place type")
    assert graph_sync.drain_active_rebuilds(timeout=60)
    # The projection is warming, which `_graph_rows` reports as a reason and never as rows.
    monkeypatch.setattr(usage, "_graph_rows", lambda *_args: "graph_warming")

    refused = _save(call, "entity-types", {"remove": ["venue"]}, "undo")

    assert refused["error"]["code"] == "USAGE_UNAVAILABLE"
    assert "graph_warming" in refused["error"]["message"]
    assert _entity_type_keys(call) == {"venue": "active"}


def test_the_item_context_hands_over_the_registry_hash_and_the_call_that_reverts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_promotion_revert import _entry_ref

    vault, call = _served(tmp_path, monkeypatch)
    _save(call, "entity-types", {"upsert": {"venue": _VENUE}}, "promote a place type")
    assert graph_sync.drain_active_rebuilds(timeout=60)
    ref = _entry_ref(vault, "registry")

    context = call("review_item_context", {"ref": ref})

    current = call("schema_memory", {"subject": "entity-types", "operation": "inspect"})
    assert context["revert_fingerprint"] == current["content_hash"]
    assert context["dependants"] == [{"key": "venue", "action": "removed"}]
    def with_why(route: dict) -> dict:
        """The door call that the served revert route names, with the user's reason added."""
        return {**route["arguments"], "arguments": {**route["arguments"]["arguments"], "why": "the user undid it"}}

    assert context["revert"]["tool"] == "manage_memory"
    arguments = with_why(context["revert"])
    assert "vocabulary_ref" not in arguments["arguments"]
    assert "vocabulary_fingerprint" not in arguments["arguments"]

    # A later save changes the hash, so the hash the user was shown no longer applies.
    _save(
        call, "entity-types",
        {"upsert": {"arena": {**_VENUE, "label": "Arena", "attributes": {"folder": "Arenas"}}}},
        "a later save",
    )
    stale = call("manage_memory", arguments)
    assert stale["error"]["code"] == "STALE_REGISTRY"
    assert _entity_type_keys(call) == {"venue": "active", "arena": "active"}

    fresh = call("review_item_context", {"ref": ref})["revert"]
    done = call("manage_memory", with_why(fresh))
    assert "error" not in done, done
    assert _entity_type_keys(call) == {"arena": "active"}, "the later save stays"
    assert call("review_item_context", {"ref": ref})["revert_fingerprint"] is None, "settled"


@pytest.mark.parametrize("use", ["topic", "home", "tie", "unused"])
def test_domain_removal_counts_topic_and_home_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use: str,
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    _save(call, "domains", {"upsert": {"hydraulics": {
        "label": "Hydraulics", "description": "Pressure systems.",
        "attributes": {"path_label": "Hydraulics"},
    }}}, "Create a topic")
    if use == "topic":
        page = call("create_note", {
            "note_type": "insight", "title": "Seal pressure", "topics": ["hydraulics"],
            "status": "draft", "content": "## Claim\n\nA pressure finding.\n",
        })
        assert "error" not in page, page
    elif use == "home":
        _save(call, "homes", {"upsert": {"workshop": {
            "label": "Workshop", "attributes": {
                "folder": "Notes/Workshop", "topics": ["hydraulics"],
            },
        }}}, "Group pressure-system notes")
    elif use == "tie":
        _save(call, "vocabulary-topics", {"upsert": {"supports-hydraulics": {
            "description": "Support claims about pressure systems.",
            "attributes": {"registry": "relations", "key": "supports", "topics": ["hydraulics"]},
        }}}, "Rank support claims under pressure systems")

    removed = _save(call, "domains", {"remove": ["hydraulics"]}, "Undo topic promotion")

    assert removed["valid"], removed
    expected = "removed" if use == "unused" else "deprecated"
    assert removed["removal"]["hydraulics"]["action"] == expected
    if use == "tie":
        # Removing a domain shows each tie it unties, not only that something uses it.
        assert [page.rsplit("/", 1)[-1] for page in removed["removal"]["hydraulics"]["dependants"]["pages"]] == [
            "vocabulary-topics.yaml#supports-hydraulics"
        ]
