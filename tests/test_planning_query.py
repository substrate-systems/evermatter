from __future__ import annotations

from pathlib import Path

import pytest
from test_planning_mutation import _manifest

from evermatter.structured_collections import CollectionError


def test_planning_query_uses_the_authored_horizon_without_rebucketing(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    add(
        tmp_path,
        manifest_path,
        item={
            "title": "Quarterly intent",
            "status": "planned",
            "commitment": "considering",
            "horizon": "quarter",
        },
        why="capture quarterly intent",
    )

    result = query(
        tmp_path, manifest_path, filters=[{"column": "horizon", "op": "eq", "value": "quarter"}]
    )

    assert result["total_matched"] == 1
    assert result["rows"][0]["plan_id"]
    assert result["rows"][0]["horizon"] == "quarter"
    assert result["hierarchy"] is None
    assert result["agent_history"] is None
    assert result["generated_at"].endswith("Z")


def test_a_filter_without_an_op_matches_by_equality(tmp_path: Path) -> None:
    # The query grammar defaults a missing op to equality; the answer must not be refused.
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    for title, horizon in (("Quarterly intent", "quarter"), ("Weekly intent", "week")):
        add(
            tmp_path,
            manifest_path,
            item={"title": title, "status": "planned", "commitment": "considering", "horizon": horizon},
            why="capture intent",
        )

    result = query(tmp_path, manifest_path, filters=[{"column": "horizon", "value": "week"}])

    assert result["total_matched"] == 1
    assert result["rows"][0]["title"] == "Weekly intent"


def test_planning_default_horizon_view_selects_the_authored_bucket(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    added = add(
        tmp_path,
        manifest_path,
        item={
            "title": "Quarterly intent",
            "status": "planned",
            "commitment": "considering",
            "horizon": "quarter",
        },
        why="capture quarterly intent",
    )

    result = query(tmp_path, manifest_path, view="quarter")

    assert [row["plan_id"] for row in result["rows"]] == [added["plan_id"]]


def test_planning_query_returns_bounded_descendant_edges(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    outcome_id = "991acdd4-16b9-4396-8220-2cb37b7e8516"
    initiative_id = "d9e3e787-3799-4e52-9f66-aef6f6075d28"
    add(
        tmp_path,
        manifest_path,
        item={"title": "Desired outcome", "kind": "outcome"},
        plan_id=outcome_id,
        why="capture outcome",
    )
    add(
        tmp_path,
        manifest_path,
        item={
            "title": "Initiative",
            "kind": "initiative",
            "parent": f"exomem://plan/2db90f18-70df-4e41-986e-2d7d7db1caca/{outcome_id}",
        },
        plan_id=initiative_id,
        why="capture initiative",
    )

    result = query(
        tmp_path,
        manifest_path,
        filters=[{"column": "plan_id", "op": "eq", "value": outcome_id}],
        hierarchy_mode="descendants",
    )

    assert result["hierarchy"]["roots"] == [outcome_id]
    assert result["hierarchy"]["edges"] == [{"parent": outcome_id, "child": initiative_id}]


def test_planning_query_returns_only_ancestor_edges_from_a_work_item(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    outcome_id = "991acdd4-16b9-4396-8220-2cb37b7e8516"
    initiative_id = "d9e3e787-3799-4e52-9f66-aef6f6075d28"
    work_item_id = "ae83f23c-3882-4ed1-80cb-ff9024b39f5e"
    add(
        tmp_path,
        manifest_path,
        item={"title": "Desired outcome", "kind": "outcome"},
        plan_id=outcome_id,
        why="capture outcome",
    )
    add(
        tmp_path,
        manifest_path,
        item={
            "title": "Initiative",
            "kind": "initiative",
            "parent": f"exomem://plan/2db90f18-70df-4e41-986e-2d7d7db1caca/{outcome_id}",
        },
        plan_id=initiative_id,
        why="capture initiative",
    )
    add(
        tmp_path,
        manifest_path,
        item={
            "title": "Work item",
            "parent": f"exomem://plan/2db90f18-70df-4e41-986e-2d7d7db1caca/{initiative_id}",
        },
        plan_id=work_item_id,
        why="capture work item",
    )

    result = query(
        tmp_path,
        manifest_path,
        filters=[{"column": "plan_id", "op": "eq", "value": work_item_id}],
        hierarchy_mode="ancestors",
    )

    assert result["hierarchy"]["roots"] == [work_item_id]
    assert result["hierarchy"]["edges"] == [
        {"parent": initiative_id, "child": work_item_id},
        {"parent": outcome_id, "child": initiative_id},
    ]
    assert {"parent": initiative_id, "child": outcome_id} not in result["hierarchy"]["edges"]


def test_planning_saved_views_refuse_conflicting_filters_or_lifecycle(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    collection = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, collection, _manifest(), why="create planning collection")
    add(tmp_path, collection, item={"title": "active inbox"}, why="capture intent")

    with pytest.raises(CollectionError, match="INVALID_PLAN_ARGUMENTS"):
        query(
            tmp_path,
            collection,
            view="inbox",
            filters=[{"column": "title", "op": "eq", "value": "other"}],
        )
    with pytest.raises(CollectionError, match="INVALID_PLAN_ARGUMENTS"):
        query(tmp_path, collection, view="inbox", lifecycle="archived")


def test_a_finished_or_cancelled_item_leaves_the_inbox_view_at_once(tmp_path: Path) -> None:
    """Defect: an item closed by its status alone came back in every later look at the inbox."""
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    collection = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, collection, _manifest(), why="create planning collection")
    for title, status in (("Open", "candidate"), ("Finished", "completed"), ("Dropped", "cancelled")):
        add(tmp_path, collection, item={"title": title, "status": status}, why="capture intent")

    assert [row["title"] for row in query(tmp_path, collection, view="inbox")["rows"]] == ["Open"]
    assert query(tmp_path, collection)["total_matched"] == 3


def test_planning_hierarchy_caps_roots_as_well_as_expanded_nodes(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    collection = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, collection, _manifest(), why="create planning collection")
    for index in range(3):
        add(tmp_path, collection, item={"title": f"root {index}"}, why="capture intent")

    result = query(
        tmp_path,
        collection,
        hierarchy_mode="descendants",
        hierarchy_limit=1,
        limit=20,
    )

    assert len(result["hierarchy"]["nodes"]) == 1
    assert result["hierarchy"]["truncated"] is True


def test_a_plan_in_files_answers_by_a_row_id_and_leaves_out_a_column_it_does_not_have(tmp_path: Path) -> None:
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    for title in ("Oil the gate", "Book the ferry"):
        add(tmp_path, manifest_path, item={"title": title, "status": "planned", "commitment": "considering", "horizon": "week"},
            why="capture intent")
    first = query(tmp_path, manifest_path, columns=["id", "Title", "owner"], sort_by="title")

    named = query(tmp_path, manifest_path, filters=[{"column": "id", "value": first["rows"][1]["id"]}])

    assert "no column 'owner'" in first["column_note"] and [row["title"] for row in first["rows"]] == [
        "Book the ferry", "Oil the gate"]
    assert [row["title"] for row in named["rows"]] == ["Oil the gate"] and "column_note" not in named


def test_finding_rows_by_their_ids_reads_a_plan_in_files_once_however_many_ids(tmp_path: Path, monkeypatch) -> None:
    from evermatter import record_formats
    from evermatter.planning import add, create_collection, query

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    manifest_path = "Knowledge Base/Planning/Work/_collection.md"
    create_collection(tmp_path, manifest_path, _manifest(), why="create planning collection")
    for title in ("Oil the gate", "Book the ferry", "Sort the seeds"):
        add(tmp_path, manifest_path, item={"title": title, "status": "planned", "commitment": "considering", "horizon": "week"},
            why="capture intent")
    ids = [row["id"] for row in query(tmp_path, manifest_path, columns=["title"])["rows"]]
    reads = []
    read = record_formats.MarkdownItemsAdapter.read
    monkeypatch.setattr(record_formats.MarkdownItemsAdapter, "read", lambda self: reads.append(1) or read(self))

    def whole_reads(column: str, asked: list[str], found: int) -> int:
        reads.clear()
        answer = query(tmp_path, manifest_path, filters=[{"column": column, "op": "in", "value": asked}])
        assert answer["total_matched"] == found
        return len(reads)

    plain = whole_reads("title", ["Oil the gate"], 1)
    assert whole_reads("id", ids[:1], 1) == plain + 1
    assert whole_reads("id", [*ids, *(f"aaaaaa{letter}.aaaa" for letter in "bcdefghijk")], 3) == plain + 1
