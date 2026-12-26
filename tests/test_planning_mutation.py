from __future__ import annotations

from pathlib import Path

import pytest
from test_collection_store_wire import paired as paired
from test_collection_store_wire import paired_create
from test_collection_store_writer import CID
from test_collection_store_writer import store as store

from evermatter import capabilities, collection_profiles
from evermatter import structured_collections as collections
from evermatter.governance.principal import RequestPrincipal, request_scope
from evermatter.structured_collections import CollectionError


def _manifest(*, human_owned: bool = False) -> str:
    representation = (
        ""
        if not human_owned
        else """item_filename:
  version: 1
  fields: [title]
item_presentation:
  version: 1
  title: title
  summary: [kind, status, lifecycle, priority, commitment, horizon]
"""
    )
    return f"""---
type: collection
exomem_id: 2db90f18-70df-4e41-986e-2d7d7db1caca
title: Planning work
semantic_profile: planning
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: Items
  format_version: 1
item_schema:
  natural_key: [title]
  fields:
    title:
      type: string
      required: true
    kind:
      type: string
    status:
      type: string
    lifecycle:
      type: string
    priority:
      type: string
    commitment:
      type: string
    horizon:
      type: string
    health:
      type: string
    area:
      type: string
    parent:
      type: string
{representation}---
"""


def test_planning_create_uses_the_shared_guarded_writer_and_planning_receipt(
    tmp_path: Path,
) -> None:
    from evermatter.planning import create_collection

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")

    receipt = create_collection(
        tmp_path,
        "Knowledge Base/Planning/Work/_collection.md",
        _manifest(),
        why="capture intended work",
    )

    assert receipt["_plan_receipt"] == "exomem.planning-mutation"
    assert receipt["operation"] == "create"
    assert (tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items").is_dir()
    created = collections.load_manifest(
        tmp_path, tmp_path / "Knowledge Base/Planning/Work/_collection.md"
    )
    assert created.item_filename is not None
    assert created.item_filename.fields == ("title",)
    assert created.item_presentation is not None
    assert set(created.views) == {"inbox", "week", "month", "quarter", "year", "multi-year"}


def test_planning_create_gates_candidate_path_before_parsing_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import planning

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    parsed = False

    def refuse_candidate(*_args: object) -> None:
        raise CollectionError("COLLECTION_NOT_FOUND", "collection was not found")

    def fail_if_parsed(*_args: object, **_kwargs: object) -> object:
        nonlocal parsed
        parsed = True
        raise AssertionError("Planning parsed caller bytes before candidate admission")

    monkeypatch.setattr(
        planning.record_governance, "require_candidate_manifest_visibility", refuse_candidate
    )
    monkeypatch.setattr(planning.collections, "parse_manifest_bytes", fail_if_parsed)

    with pytest.raises(CollectionError, match="^COLLECTION_NOT_FOUND:"):
        planning.create_collection(
            tmp_path,
            "Knowledge Base/Planning/Hidden/_collection.md",
            "---\nnot: [valid\n---\n",
            why="hidden candidate",
        )

    assert not parsed


def test_planning_create_hides_malformed_candidate_bytes_like_a_missing_collection(
    tmp_path: Path,
) -> None:
    from evermatter import planning

    root = tmp_path / "Knowledge Base" / "_Governance"
    (root / "scopes").mkdir(parents=True)
    (root / "rules").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    (root / "scopes" / "planning.yaml").write_text(
        "governance_version: 1\n"
        "id: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n"
        "name: Hidden planning\n"
        'paths: ["Planning/**"]\n',
        encoding="utf-8",
    )
    (root / "rules" / "external.yaml").write_text(
        "governance_version: 1\n"
        "id: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        "audience: external\n"
        "ceiling: 0\n",
        encoding="utf-8",
    )
    malformed = "---\nnot: [valid\n---\n"
    outcomes: list[tuple[str, str]] = []

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        for path in (
            "Knowledge Base/Planning/Hidden/_collection.md",
            "Knowledge Base/Planning/Missing/_collection.md",
        ):
            with pytest.raises(CollectionError) as raised:
                planning.create_collection(tmp_path, path, malformed, why="hidden candidate")
            outcomes.append((raised.value.code, raised.value.reason))

    assert outcomes == [("COLLECTION_NOT_FOUND", "collection was not found")] * 2


def test_planning_add_applies_capture_defaults_and_writes_a_plan_item(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")

    receipt = add(
        tmp_path,
        manifest_path,
        item={"title": "Keep this for later"},
        plan_id="991acdd4-16b9-4396-8220-2cb37b7e8516",
        why="capture future work",
    )

    item = (
        tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items" / "Keep this for later.md"
    ).read_text(encoding="utf-8")
    assert receipt["operation"] == "add"
    assert receipt["plan_id"] == "991acdd4-16b9-4396-8220-2cb37b7e8516"
    assert "status: candidate" in item
    assert "# exomem-plan-audit:" in item


def test_planning_human_representation_is_written_atomically_and_path_stays_stable(
    tmp_path: Path,
) -> None:
    from evermatter import record_formats
    from evermatter.planning import add, create_collection, update

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(
        tmp_path,
        manifest_path,
        _manifest(human_owned=True),
        why="create readable planning collection",
    )

    added = add(
        tmp_path,
        manifest_path,
        item={"title": "Ship the customer graph"},
        plan_id="991acdd4-16b9-4396-8220-2cb37b7e8516",
        why="capture visible product work",
    )
    path = (
        tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items" / "Ship the customer graph.md"
    )
    first = path.read_text(encoding="utf-8")
    assert added["affected_paths"] == [path.relative_to(tmp_path).as_posix()]
    assert "# Ship the customer graph" in first
    assert "**Status:** candidate" in first
    assert "exomem-item-presentation:v1" in first

    snapshot = record_formats.load_adapter(
        tmp_path,
        collections.load_manifest(tmp_path, tmp_path / manifest_path),
    ).read()
    record = snapshot.records[0]
    changed = update(
        tmp_path,
        manifest_path,
        plan_id=record.identity.key,
        changes={"title": "Offer the customer graph"},
        expected_container_hash=added["after_container_hash"],
        expected_item_version=record.source.hash,
        why="rename the outcome without moving its identity projection",
    )

    assert changed["affected_paths"] == [path.relative_to(tmp_path).as_posix()]
    assert path.is_file()
    assert not path.with_name("Offer the customer graph.md").exists()
    second = path.read_text(encoding="utf-8")
    assert "# Offer the customer graph" in second
    assert second.count("exomem-item-presentation:v1") == 2


def test_planning_inspection_projects_human_representation_drift(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, inspect

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(
        tmp_path,
        manifest_path,
        _manifest(human_owned=True),
        why="create readable planning collection",
    )
    added = add(
        tmp_path,
        manifest_path,
        item={"title": "Ship the customer graph"},
        why="capture visible product work",
    )
    item_path = tmp_path / added["affected_paths"][0]
    item_path.write_text(
        item_path.read_text(encoding="utf-8").replace(
            "# Ship the customer graph", "# Changed generated heading", 1
        ),
        encoding="utf-8",
    )

    inspected = inspect(tmp_path, manifest_path)

    assert inspected["presentation"]["counts"]["authored_presentation"] == 1


def test_planning_manifest_lifecycle_validates_revises_and_publishes_profile_audit(
    tmp_path: Path,
) -> None:
    from evermatter import record_formats, records, vault
    from evermatter.planning import create_collection, inspect, revise, validate

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_validation = validate(
        tmp_path,
        mode="create",
        manifest_path=manifest_path,
        manifest_text=_manifest(human_owned=True),
    )
    assert create_validation["valid"] is True
    assert not (tmp_path / manifest_path).exists()
    create_collection(
        tmp_path,
        manifest_path,
        _manifest(human_owned=True),
        why="create readable planning collection",
    )
    current = collections.load_manifest(tmp_path, tmp_path / manifest_path)
    snapshot = record_formats.load_adapter(tmp_path, current).read()
    proposal = (
        (tmp_path / manifest_path)
        .read_text(encoding="utf-8")
        .replace("title: Planning work", "title: Product programme", 1)
    )

    revision = validate(
        tmp_path,
        mode="revision",
        collection=manifest_path,
        manifest_text=proposal,
    )
    assert revision["lifecycle_guards"] == records.lifecycle_guards(current, snapshot)
    receipt = revise(
        tmp_path,
        manifest_path,
        manifest_text=proposal,
        **revision["lifecycle_guards"],
        why="give the programme its reader-facing name",
    )

    assert receipt["_plan_receipt"] == "exomem.planning-mutation"
    assert receipt["operation"] == "revise"
    frontmatter, _body, _marker = vault.parse_frontmatter(
        (tmp_path / manifest_path).read_text(encoding="utf-8")
    )
    assert frontmatter["plan_audit"]["version"] == 2
    assert inspect(tmp_path, manifest_path)["audit"]["status"] == "ok"
    assert (
        records.agent_audit_history(tmp_path, manifest_path)["events"][0]["operation"]
        == "plan_revise"
    )


def test_a_planning_revise_that_rewrites_many_item_files_keeps_its_full_receipt(tmp_path: Path) -> None:
    """A revise of a file collection can rewrite every item file, so its receipt names that many paths.

    Adding 300 items takes minutes, so the test pads the paths of a real receipt to the length such a revise returns.
    """
    from evermatter import mutation_terminal
    from evermatter.planning import create_collection, revise, validate

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    proposal = (tmp_path / manifest_path).read_text(encoding="utf-8").replace("title: Planning work", "title: Programme", 1)
    guards = validate(tmp_path, mode="revision", collection=manifest_path, manifest_text=proposal)["lifecycle_guards"]
    receipt = revise(tmp_path, manifest_path, manifest_text=proposal, **guards, why="rename the programme")
    item_paths = [f"Knowledge Base/Planning/Work/item-{number:04d}.md" for number in range(300)]

    assert mutation_terminal.valid_planning_receipt({**receipt, "affected_paths": item_paths})


def test_planning_revision_and_rebaseline_require_exact_current_guards_and_gaps(
    tmp_path: Path,
) -> None:
    from evermatter import record_formats
    from evermatter.planning import add, create_collection, inspect, rebaseline, revise, validate

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    proposal = (
        (tmp_path / manifest_path)
        .read_text(encoding="utf-8")
        .replace("title: Planning work", "title: Revised planning", 1)
    )
    revision = validate(
        tmp_path,
        mode="revision",
        collection=manifest_path,
        manifest_text=proposal,
    )
    add(tmp_path, manifest_path, item={"title": "New work"}, why="change the container")
    with pytest.raises(CollectionError, match="STALE_RECORD"):
        revise(
            tmp_path,
            manifest_path,
            manifest_text=proposal,
            **revision["lifecycle_guards"],
            why="refuse stale revision",
        )

    current = collections.load_manifest(tmp_path, tmp_path / manifest_path)
    snapshot = record_formats.load_adapter(tmp_path, current).read()
    item_path = tmp_path / snapshot.records[0].source.path
    item_path.write_text(
        item_path.read_text(encoding="utf-8").replace("title: New work", "title: Direct work", 1),
        encoding="utf-8",
    )
    gap = inspect(tmp_path, manifest_path)
    assert gap["audit"]["gaps"]
    with pytest.raises(CollectionError, match="STALE_RECORD"):
        rebaseline(
            tmp_path,
            manifest_path,
            **gap["lifecycle_guards"],
            acknowledged_gap_codes=[*gap["audit"]["gaps"], "invented-gap"],
            why="do not bless an invented gap",
        )
    receipt = rebaseline(
        tmp_path,
        manifest_path,
        **gap["lifecycle_guards"],
        acknowledged_gap_codes=gap["audit"]["gaps"],
        why="acknowledge the exact direct edit",
    )
    assert receipt["operation"] == "rebaseline"
    checkpoint = inspect(tmp_path, manifest_path)
    assert checkpoint["audit"]["status"] == "acknowledged_gap"

    proposal = (tmp_path / manifest_path).read_text(encoding="utf-8").replace(
        "title: Planning work", "title: Reader friendly planning", 1
    )
    revision = validate(
        tmp_path,
        mode="revision",
        collection=manifest_path,
        manifest_text=proposal,
    )
    revised = revise(
        tmp_path,
        manifest_path,
        manifest_text=proposal,
        **revision["lifecycle_guards"],
        why="make the collection title reader friendly",
    )

    restarted = inspect(tmp_path, manifest_path)
    assert revised["operation"] == "revise"
    assert restarted["audit"]["status"] == "acknowledged_gap"
    assert restarted["audit"]["discontinuities"] == checkpoint["audit"]["discontinuities"]


@pytest.mark.parametrize("horizon", ["now", "next", "later"])
def test_planning_manifest_validation_refuses_noncanonical_horizon_views(
    tmp_path: Path, horizon: str
) -> None:
    from evermatter.planning import validate

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest = _manifest().removesuffix("---\n") + (
        "views:\n"
        "  focus:\n"
        "    query:\n"
        "      filters:\n"
        "        - {column: horizon, op: eq, value: " + horizon + "}\n"
        "---\n"
    )

    with pytest.raises(CollectionError, match="INVALID_SAVED_VIEW"):
        validate(
            tmp_path,
            mode="create",
            manifest_path="Knowledge Base/Planning/Views/_collection.md",
            manifest_text=manifest,
        )


def test_planning_manifest_validation_accepts_canonical_horizon_views(tmp_path: Path) -> None:
    from evermatter.planning import validate

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest = _manifest().removesuffix("---\n") + (
        "views:\n"
        "  focus:\n"
        "    query:\n"
        "      filters:\n"
        "        - {column: horizon, op: in, value: [week, quarter]}\n"
        "---\n"
    )

    result = validate(
        tmp_path,
        mode="create",
        manifest_path="Knowledge Base/Planning/Views/_collection.md",
        manifest_text=manifest,
    )

    assert result["valid"] is True


def test_planning_update_requires_current_hashes_and_replaces_authored_properties(
    tmp_path: Path,
) -> None:
    from evermatter.planning import add, create_collection, update

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    added = add(
        tmp_path,
        manifest_path,
        item={"title": "Keep this for later"},
        plan_id="991acdd4-16b9-4396-8220-2cb37b7e8516",
        why="capture future work",
    )

    receipt = update(
        tmp_path,
        manifest_path,
        plan_id="991acdd4-16b9-4396-8220-2cb37b7e8516",
        changes={"priority": "high"},
        expected_container_hash=added["after_container_hash"],
        expected_item_version=added["after_item_hash"],
        why="prioritize intended work",
    )

    assert receipt["operation"] == "update"
    item = (
        tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items" / "Keep this for later.md"
    ).read_text(encoding="utf-8")
    assert "priority: high" in item
    assert item.count("# exomem-plan-audit:") == 1
    assert "exomem-record-audit" not in item


def test_planning_update_deletes_optional_values_and_replaces_complete_body(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, update

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    added = add(
        tmp_path,
        manifest_path,
        item={"title": "Keep this for later"},
        plan_id="991acdd4-16b9-4396-8220-2cb37b7e8516",
        body="old body",
        why="capture future work",
    )

    update(
        tmp_path,
        manifest_path,
        plan_id="991acdd4-16b9-4396-8220-2cb37b7e8516",
        changes={"health": None},
        body="complete new body",
        expected_container_hash=added["after_container_hash"],
        expected_item_version=added["after_item_hash"],
        why="replace authored intent",
    )

    item = (
        tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items" / "Keep this for later.md"
    ).read_text(encoding="utf-8")
    assert "health:" not in item
    assert item.endswith("\ncomplete new body")


def test_planning_extension_strings_reject_surrogates_before_rendering(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection
    from evermatter.structured_collections import CollectionError

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    manifest = _manifest().replace(
        "    health:\n      type: string\n",
        "    health:\n      type: string\n    domain:\n      type: string\n",
    )
    create_collection(tmp_path, manifest_path, manifest, why="create planning collection")

    with pytest.raises(CollectionError, match="^INVALID_PLAN:"):
        add(
            tmp_path,
            manifest_path,
            item={"title": "intent", "domain": "bad\ud800text"},
            why="capture intent",
        )


def test_planning_triage_allows_only_explicit_transition_fields(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, triage

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    added = add(
        tmp_path,
        manifest_path,
        item={"title": "Keep this for later"},
        plan_id="991acdd4-16b9-4396-8220-2cb37b7e8516",
        why="capture future work",
    )

    receipt = triage(
        tmp_path,
        manifest_path,
        plan_id="991acdd4-16b9-4396-8220-2cb37b7e8516",
        transition={"status": "planned", "commitment": "considering", "horizon": "quarter"},
        expected_container_hash=added["after_container_hash"],
        expected_item_version=added["after_item_hash"],
        why="triage intended work",
    )

    assert receipt["operation"] == "triage"


def test_planning_compatibility_updated_frontmatter_round_trips_all_operations(
    tmp_path: Path,
) -> None:
    from evermatter.planning import add, create_collection, inspect, query, triage, update

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    collection = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, collection, _manifest(), why="create planning collection")
    added = add(tmp_path, collection, item={"title": "Legacy planning item"}, why="capture intent")
    item_path = next((tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items").glob("*.md"))
    original = item_path.read_text(encoding="utf-8").replace(
        "schema_version: 1\n",
        'schema_version: 1\nupdated: "2024-05-06T07:08:09Z"\n',
        1,
    )
    item_path.write_text(original, encoding="utf-8")

    snapshot = query(tmp_path, collection)
    assert [row["plan_id"] for row in snapshot["rows"]] == [added["plan_id"]]
    assert "updated" not in snapshot["rows"][0]
    assert inspect(tmp_path, collection)["diagnostics"] == []

    new_item = add(
        tmp_path, collection, item={"title": "New planning item"}, why="capture more intent"
    )
    new_path = tmp_path / new_item["affected_paths"][0]
    assert "updated:" not in new_path.read_text(encoding="utf-8")
    current = query(tmp_path, collection)
    legacy = next(row for row in current["rows"] if row["plan_id"] == added["plan_id"])
    updated = update(
        tmp_path,
        collection,
        plan_id=added["plan_id"],
        changes={"priority": "high"},
        expected_container_hash=current["snapshot"],
        expected_item_version=legacy["item_version"],
        why="raise the authored priority",
    )
    assert updated["operation"] == "update"
    assert 'updated: "2024-05-06T07:08:09Z"\n' in item_path.read_text(encoding="utf-8")

    current = query(tmp_path, collection)
    legacy = next(row for row in current["rows"] if row["plan_id"] == added["plan_id"])
    triaged = triage(
        tmp_path,
        collection,
        plan_id=added["plan_id"],
        transition={"status": "planned", "commitment": "considering", "horizon": "quarter"},
        expected_container_hash=current["snapshot"],
        expected_item_version=legacy["item_version"],
        why="triage the intended work",
    )
    assert triaged["operation"] == "triage"
    assert 'updated: "2024-05-06T07:08:09Z"\n' in item_path.read_text(encoding="utf-8")

    with pytest.raises(CollectionError, match="SCHEMA_UNKNOWN_FIELD"):
        add(
            tmp_path,
            collection,
            item={"title": "Caller timestamp", "updated": "2025-01-01"},
            why="attempt to author compatibility metadata",
        )


def test_planning_rejects_unknown_frontmatter_beside_compatibility_updated(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    collection = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, collection, _manifest(), why="create planning collection")
    add(tmp_path, collection, item={"title": "Unknown legacy field"}, why="capture intent")
    item_path = next((tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items").glob("*.md"))
    item_path.write_text(
        item_path.read_text(encoding="utf-8").replace(
            "schema_version: 1\n", "schema_version: 1\nlegacy_unknown: rejected\n", 1
        ),
        encoding="utf-8",
    )

    with pytest.raises(CollectionError, match="SCHEMA_UNKNOWN_FIELD"):
        query(tmp_path, collection)


def test_planning_manifest_declared_updated_remains_authored_schema_data(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, query, update

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    collection = "Knowledge Base/Planning/Work/_collection.md"
    manifest = _manifest().replace(
        "    health:\n      type: string\n", "    health:\n      type: string\n    updated:\n      type: string\n"
    )
    create_collection(tmp_path, collection, manifest, why="create planning collection")
    added = add(
        tmp_path,
        collection,
        item={"title": "Authored timestamp", "updated": "2025-01-01"},
        why="capture authored metadata",
    )

    snapshot = query(tmp_path, collection)
    assert snapshot["rows"][0]["updated"] == "2025-01-01"
    update(
        tmp_path,
        collection,
        plan_id=added["plan_id"],
        changes={"updated": "2025-02-01"},
        expected_container_hash=snapshot["snapshot"],
        expected_item_version=snapshot["rows"][0]["item_version"],
        why="update authored metadata",
    )
    assert query(tmp_path, collection)["rows"][0]["updated"] == "2025-02-01"


def test_planning_inspection_reports_a_direct_edit_without_repairing_it(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, inspect

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    add(tmp_path, manifest_path, item={"title": "Keep this for later"}, why="capture future work")
    item = next((tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items").glob("*.md"))
    original = item.read_text(encoding="utf-8")
    item.write_text(original.replace("priority: none", "priority: high"), encoding="utf-8")

    result = inspect(tmp_path, manifest_path)

    assert result["audit"]["status"] == "gap"
    assert item.read_text(encoding="utf-8") == original.replace("priority: none", "priority: high")


def test_planning_update_refuses_crossing_the_area_boundary(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, update

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    collection = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, collection, _manifest(), why="create planning collection")
    added = add(tmp_path, collection, item={"title": "Keep this for later"}, why="capture intent")

    with pytest.raises(CollectionError, match="INVALID_PLAN"):
        update(
            tmp_path,
            collection,
            plan_id=added["plan_id"],
            changes={
                "kind": "area",
                "status": None,
                "priority": None,
                "commitment": None,
                "horizon": None,
            },
            expected_container_hash=added["after_container_hash"],
            expected_item_version=added["after_item_hash"],
            why="attempt invalid conversion",
        )


# --- Planning inherits the derived identity (design D3) -------------------------


def test_planning_add_without_a_plan_id_derives_the_title_natural_key(tmp_path: Path) -> None:
    """Planning declares `natural_key: [title]` and goes through the same writer.

    Nothing here is Planning-specific: `add` forwards `plan_id` as `item_key`, so a
    capture with no caller-chosen id must land on the derived identity rather than a
    fresh `uuid4` that makes the same intent captureable twice.
    """
    from evermatter import structured_collections as collections
    from evermatter.planning import add, create_collection

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    manifest = create_collection(
        tmp_path, manifest_path, _manifest(), why="create planning collection"
    )

    added = add(
        tmp_path,
        manifest_path,
        item={"title": "Keep this for later"},
        why="capture future work",
    )

    assert added["plan_id"] == collections.inferred_item_key(
        manifest["collection_id"],
        collections.natural_key_serialization(
            1, ["title"], {"title": "Keep this for later"}, field_types={"title": "string"}
        ),
    )


def test_planning_add_of_the_same_title_with_different_fields_refuses(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    added = add(
        tmp_path,
        manifest_path,
        item={"title": "Keep this for later"},
        why="capture future work",
    )

    with pytest.raises(CollectionError, match="RECORD_ID_CONFLICT"):
        add(
            tmp_path,
            manifest_path,
            item={"title": "Keep this for later", "priority": "high"},
            expected_container_hash=added["after_container_hash"],
            why="capture the same intent differently",
        )


def test_native_preparation_reaches_history_and_preserves_planning_hierarchy(tmp_path, monkeypatch):
    """Preparing a Planning correction must run history admission without replacing its hierarchy callback."""
    from evermatter import planning, record_history

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base/log.md").write_text("# Log\n")
    collection = "Knowledge Base/Planning/Work/_collection.md"
    planning.create_collection(tmp_path, collection, _manifest(), why="Create the collection.")
    current = planning.inspect(tmp_path, collection)
    prepared = planning.prepare(tmp_path, "add", {"collection": collection, "plan_id": "991acdd4-16b9-4396-8220-2cb37b7e8516", "item": {"title": "Review the account"}, "why": "Retain intended work.", "expected_container_hash": current["snapshot"]})
    assert not (tmp_path / prepared["path"]).exists()
    added = planning.add(tmp_path, collection, plan_id="991acdd4-16b9-4396-8220-2cb37b7e8516", item={"title": "Review the account"}, why="Retain intended work.", expected_container_hash=current["snapshot"])
    before = {path.relative_to(tmp_path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    def history_refuses(*_args, **_kwargs):
        raise CollectionError("HISTORY_UNAVAILABLE", "history cannot retain this correction")

    monkeypatch.setattr(record_history, "plan_entry", history_refuses)
    with pytest.raises(CollectionError, match="HISTORY_UNAVAILABLE"):
        planning.prepare(tmp_path, "update", {"collection": collection, "plan_id": "991acdd4-16b9-4396-8220-2cb37b7e8516", "changes": {"title": "Review the corrected account"}, "why": "Correct intended work.", "expected_container_hash": added["after_container_hash"], "expected_item_version": added["after_item_hash"]})
    assert {path.relative_to(tmp_path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


def test_a_plan_item_named_as_json_text_of_its_key_and_version_is_edited(tmp_path: Path) -> None:
    """Defect (2026-11-30): a plan item edit whose row came as the JSON text of the query row's
    key and version failed with ITEM_NOT_FOUND, though it names one version of one item."""
    import json

    from evermatter.governance.principal import owner_principal
    from evermatter.plan_memory import plan_memory
    from evermatter.planning import add, create_collection

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    key = "991acdd4-16b9-4396-8220-2cb37b7e8516"
    add(tmp_path, manifest_path, item={"title": "Keep this for later"}, plan_id=key,
        why="capture future work")

    with request_scope(owner_principal()):
        query = plan_memory(tmp_path, "query", collection=manifest_path,
                            columns=["plan_id", "item_version"])
        (row,) = query["rows"]
        plan_memory(tmp_path, "update", collection=manifest_path,
                    item_id=json.dumps({"plan_id": key, "item_version": row["item_version"]}),
                    changes={"priority": "high"}, why="prioritize intended work")

    item = (
        tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items" / "Keep this for later.md"
    ).read_text(encoding="utf-8")
    assert "priority: high" in item


def _minimal_manifest() -> str:
    """The one-field Planning draft an author hands `scaffold: true`."""
    return """---
type: collection
exomem_id: 2db90f18-70df-4e41-986e-2d7d7db1caca
title: Planning work
semantic_profile: planning
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: Items
  format_version: 1
item_schema:
  natural_key: [title]
  fields:
    title:
      type: string
      required: true
---

One file per intended item.
"""


def _log_vault(root: Path) -> None:
    (root / "Knowledge Base").mkdir()
    (root / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")


def test_planning_refusal_names_each_failing_core_field(tmp_path: Path) -> None:
    """INVALID_PLAN must list every core-field problem and the change that fixes it."""
    from evermatter import planning

    _log_vault(tmp_path)
    broken = _manifest().replace(
        "    lifecycle:\n      type: string\n", "", 1
    ).replace(
        "    kind:\n      type: string\n",
        "    kind:\n      type: enum\n      enum: [work-item]\n",
        1,
    ).replace(
        "    title:\n      type: string\n      required: true\n",
        "    title:\n      type: string\n",
        1,
    )

    with pytest.raises(CollectionError) as raised:
        planning.validate(
            tmp_path,
            mode="create",
            manifest_path="Knowledge Base/Planning/Work/_collection.md",
            manifest_text=broken,
            scaffold=False,
        )

    assert raised.value.code == "INVALID_PLAN"
    reason = raised.value.reason
    assert "add `lifecycle: {type: string}`" in reason
    assert "`kind` is enum; declare `type: string`" in reason
    assert "`title` is not required; declare `required: true`" in reason
    # Only `kind` is governed by the values registry, so only it is named as such.
    assert "registry governs the values of kind)" in reason
    named = {problem["field"] for problem in raised.value.details["fields"]}
    assert named == {"title", "kind", "lifecycle"}


def test_planning_refusal_of_ungoverned_fields_cites_no_values_registry(tmp_path: Path) -> None:
    """`title` and `lifecycle` are not registry families, so their refusal must not send the author there."""
    from evermatter import planning

    _log_vault(tmp_path)
    broken = _manifest().replace(
        "    lifecycle:\n      type: string\n", "    lifecycle:\n      type: integer\n", 1
    ).replace(
        "    title:\n      type: string\n      required: true\n",
        "    title:\n      type: string\n",
        1,
    )

    with pytest.raises(CollectionError) as raised:
        planning.validate(
            tmp_path,
            mode="create",
            manifest_path="Knowledge Base/Planning/Work/_collection.md",
            manifest_text=broken,
            scaffold=False,
        )

    assert "`lifecycle` is integer; declare `type: string`" in raised.value.reason
    assert "registry" not in raised.value.reason


def test_planning_scaffold_supplies_the_core_fields_a_manifest_omits(tmp_path: Path) -> None:
    """`scaffold: true` adds the Planning core fields before the profile check, on validate and create."""
    from evermatter import planning
    from evermatter.plan_memory import plan_memory

    _log_vault(tmp_path)
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    minimal = _minimal_manifest()

    checked = plan_memory(
        tmp_path, "validate", manifest_path=manifest_path, manifest_text=minimal
    )
    assert checked["valid"] is True
    receipt = planning.create_collection(
        tmp_path, manifest_path, minimal, why="capture intended work"
    )
    assert receipt["operation"] == "create"
    # Both results name the seven fields the scaffold added: every core field but the declared `title`.
    for result in (checked, receipt):
        (note,) = [w for w in result["warnings"] if "PLANNING_CORE_FIELDS_ADDED" in str(w)]
        assert all(f"`{name}`" in str(note) for name in planning.PLANNING_CORE_FIELDS if name != "title")
        assert "`title`" not in str(note)
    added = plan_memory(
        tmp_path,
        "add",
        collection=manifest_path,
        item={"title": "Keep this for later"},
        why="capture future work",
    )
    assert added["operation"] == "add"
    created = collections.load_manifest(tmp_path, tmp_path / manifest_path)
    assert set(planning.PLANNING_CORE_FIELDS) <= set(created.schema.fields)
    assert (
        tmp_path / "Knowledge Base" / "Planning" / "Work" / "Items" / "Keep this for later.md"
    ).exists()
    assert (tmp_path / manifest_path).read_text(encoding="utf-8").endswith(
        "---\n\nOne file per intended item.\n"
    )


def test_planning_scaffold_never_retypes_a_declared_field(tmp_path: Path) -> None:
    """A field the caller declared with a wrong type is still refused, never silently retyped."""
    from evermatter import planning

    _log_vault(tmp_path)
    manifest = _minimal_manifest().replace(
        "      required: true\n",
        "      required: true\n    kind:\n      type: integer\n",
        1,
    )

    with pytest.raises(CollectionError) as raised:
        planning.create_collection(
            tmp_path,
            "Knowledge Base/Planning/Work/_collection.md",
            manifest,
            why="capture intended work",
        )

    assert raised.value.code == "INVALID_PLAN"
    assert "`kind` is integer; declare `type: string`" in raised.value.reason


def test_planning_scaffold_supplies_core_fields_on_a_store_create(paired) -> None:
    """The store vault's Planning create supplies the core fields, as the file vault's does."""
    invoke, _, _ = paired
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    minimal = _minimal_manifest()

    checked = invoke(1, "planning", "validate", manifest_path=manifest_path, manifest_text=minimal)
    assert checked["valid"] is True
    receipt = invoke(
        1, "planning", "create", manifest_path=manifest_path, manifest_text=minimal,
        why="capture intended work",
    )
    assert receipt["operation"] == "create"
    for result in (checked, receipt):
        assert any("PLANNING_CORE_FIELDS_ADDED" in str(w) for w in result["warnings"])
    added = invoke(
        1, "planning", "add", collection=CID, item={"title": "Keep this for later"},
        why="capture future work",
    )
    assert added["operation"] == "add"


def test_planning_scaffold_supplies_the_fields_a_view_and_a_presentation_name(tmp_path: Path) -> None:
    """A view or presentation naming an omitted core field is scaffolded, not refused, and gets no second `views`."""
    from evermatter import planning
    from evermatter.plan_memory import plan_memory

    _log_vault(tmp_path)
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    draft = _minimal_manifest().replace(
        "---\n\nOne file",
        """item_presentation:
  version: 1
  title: title
  summary: [kind]
views:
  this-week:
    query:
      filters:
        - column: horizon
          op: eq
          value: week
---

One file""",
        1,
    )

    assert plan_memory(tmp_path, "validate", manifest_path=manifest_path, manifest_text=draft)["valid"] is True
    planning.create_collection(tmp_path, manifest_path, draft, why="capture intended work")
    added = plan_memory(
        tmp_path, "add", collection=manifest_path, item={"title": "Keep this for later"},
        why="capture future work",
    )
    assert added["operation"] == "add"
    created = collections.load_manifest(tmp_path, tmp_path / manifest_path)
    assert set(created.views) == {"this-week"}
    assert set(planning.PLANNING_CORE_FIELDS) <= set(created.schema.fields)


def test_planning_scaffold_does_not_declare_views_a_draft_already_declared_empty(tmp_path: Path) -> None:
    """A draft's own `views: {}` stays the one `views` key; the scaffold adds no horizon views beside it."""
    from evermatter import planning

    _log_vault(tmp_path)
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    draft = _minimal_manifest().replace("---\n\nOne file", "views: {}\n---\n\nOne file", 1)

    planning.create_collection(tmp_path, manifest_path, draft, why="capture intended work")

    stored = (tmp_path / manifest_path).read_text(encoding="utf-8")
    assert stored.count("\nviews:") == 1
    assert collections.load_manifest(tmp_path, tmp_path / manifest_path).views == {}


def test_the_described_planning_example_validates_creates_and_takes_an_item(
    tmp_path: Path,
) -> None:
    """`describe` must ship a Planning manifest that validates, creates and takes an item."""
    from evermatter.plan_memory import plan_memory

    _log_vault(tmp_path)
    example = collections.manifest_authoring_contract()["examples"]["planning_work"]

    checked = plan_memory(
        tmp_path,
        "validate",
        manifest_path=example["manifest_path"],
        manifest_text=example["manifest_text"],
    )
    assert checked["valid"] is True
    created = plan_memory(
        tmp_path,
        "create",
        manifest_path=example["manifest_path"],
        manifest_text=example["manifest_text"],
        why="capture intended work",
    )
    assert created["operation"] == "create"
    assert not any("PLANNING_CORE_FIELDS_ADDED" in str(w) for w in created.get("warnings", ()))
    added = plan_memory(
        tmp_path,
        "add",
        collection=example["manifest_path"],
        item=example["append_item"],
        why="capture future work",
    )
    assert added["operation"] == "add"


def test_the_described_planning_example_creates_in_a_store_vault(store) -> None:
    """The Planning example's store form validates and creates through the store writer."""
    example = collections.manifest_authoring_contract(store=True)["examples"]["planning_work"]
    text, assigned = collections.assign_missing_id(example["manifest_text"])
    # The profile that preview.py's `_validate_create` and `dispatch` set once the Planning tool reaches a store
    # vault; a sqlite create needs a served enrolment, which the dispatch fixtures do not stand up.
    store._facade_profile = "planning"

    store.validate_create(example["manifest_path"], text)
    receipt = store.create_collection(
        example["manifest_path"], text, why="capture intended work", scaffold=True
    )
    assert receipt["operation"] == "create"
    added = store.append_record(
        assigned,
        item=example["append_item"],
        item_key="11111111-1111-4111-8111-111111111111",
        why="capture future work",
    )
    assert added["outcome"] == "committed"


def _public_surface():
    """The public tool shape, which spells each operation as its own tool rather than a grouped action."""
    return capabilities.active_surface(
        capabilities.ActiveSurfaceDescriptor(
            surface="mcp",
            profile="product",
            tier2_enabled=True,
            product_commands=("plan_memory", "record_memory"),
            tool_shape="public",
        )
    )


def _call(profile: str, action: str) -> str:
    """One operation of `profile`'s tool, spelled for the surface serving this call."""
    return capabilities.active_call_text(collection_profiles.profile_for(profile).tool, {"action": action})


def test_records_validate_of_a_planning_manifest_names_the_planning_route(
    tmp_path: Path,
) -> None:
    """A Planning manifest refused by the Records route must be told the matching Planning operation."""
    from evermatter.cli_ops import OpError
    from evermatter.record_memory import record_memory

    with pytest.raises(OpError) as raised:
        record_memory(
            tmp_path,
            "validate",
            manifest_path="Knowledge Base/Planning/Work/_collection.md",
            manifest_text=_manifest(),
        )

    assert raised.value.code == "RECORDS_PROFILE_REQUIRED"
    message = str(raised.value)
    assert _call("planning", "validate") in message
    assert "semantic_profile: records" in message


def test_a_records_append_to_a_planning_collection_names_the_planning_add(paired) -> None:
    """An item action on the wrong profile names the item action to use, in the serving surface's spelling."""
    from evermatter.cli_ops import OpError

    invoke, _, _ = paired
    paired_create(paired, "planning")

    for mode in (0, 1):
        with _public_surface(), pytest.raises(OpError) as raised:
            invoke(mode, "records", "append", collection=CID, item={"title": "x"}, why="capture")
        message = str(raised.value)
        with _public_surface():
            expected = _call("planning", "add")
        assert raised.value.code == "RECORDS_PROFILE_REQUIRED"
        assert expected in message
        assert expected != _call("planning", "add")
        assert "validate" not in message


def test_a_planning_add_to_a_records_collection_names_the_records_append(paired) -> None:
    """The store writer's refusal of a Planning item action names the Records item action."""
    from evermatter.cli_ops import OpError

    invoke, _, _ = paired
    paired_create(paired, "records")

    for mode in (0, 1):
        with _public_surface(), pytest.raises(OpError) as raised:
            invoke(mode, "planning", "add", collection=CID, item={"title": "x"}, why="capture")
        message = str(raised.value)
        with _public_surface():
            expected = _call("records", "append")
        assert raised.value.code == "PLANNING_PROFILE_REQUIRED"
        assert expected in message
        assert "validate" not in message
