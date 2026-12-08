"""Public store queries preserve governed metadata when selection excludes rows."""

import pytest
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_collection_store_writer import store as store
from test_governance_egress import _external

from evermatter import record_governance
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope


@pytest.mark.parametrize("restricted", [False, True])
def test_store_query_keeps_columns_established_by_excluded_rows(store, restricted):
    """Selecting first would lose a column or order it before its first visible witness. For a restricted
    reader, a link that names no page witnesses nothing; the owner would read it as text, so it is left out."""
    text = manifest_text().replace(
        "    count: {type: integer}\n",
        "    count: {type: integer}\n"
        "    one_link: {type: link}\n"
        "    two_link: {type: link}\n",
    )
    store.create_collection(manifest_path(), text, why="capture", scaffold=False)
    target = store.root / "Knowledge Base/Notes/visible.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Visible\n")
    link = "[[Knowledge Base/Notes/visible]]"
    missing = {"one_link": "[[Knowledge Base/Notes/missing]]"} if restricted else {}
    store.append_record(CID, item={"title": "Excluded", "count": 0, **missing, "two_link": link}, why="observe")
    store.append_record(CID, item={"title": "Returned", "count": 1,
                                  "one_link": link}, why="observe")
    store.reconcile_views()

    who = _external() if restricted else owner_principal(surface="mcp")
    with request_scope(who), preview_store(store.root, store.handle):
        result = record_governance.query_collection(
            store.root, CID, filters=[{"column": "count", "op": "eq", "value": 1}], limit=1,
        )

    assert result.total_matched == 1 and result.returned == 1
    assert result.rows[0]["title"] == "Returned" and result.rows[0]["one_link"] == link
    assert "two_link" not in result.rows[0]
    assert result.columns.index("two_link") < result.columns.index("one_link")


@pytest.mark.parametrize("field_spec, value, who, matched", [
    # The owner reads a link that names no page as its saved text, so a filter on that text matches;
    # a restricted reader reads no such value, so the same filter matches nothing.
    ("{type: link}", "[[Knowledge Base/Notes/missing]]", "owner", 1),
    ("{type: link}", "[[Knowledge Base/Notes/missing]]", "external", 0),
    ("{type: array, items: {type: string}}", [], "owner", 0),
])
def test_store_query_filters_on_governed_values(store, field_spec, value, who, matched):
    """A raw predicate would disagree with the read: it would count an array that projection removes."""
    text = manifest_text().replace(
        "    count: {type: integer}\n", f"    count: {{type: integer}}\n    target: {field_spec}\n",
    )
    store.create_collection(manifest_path(), text, why="capture", scaffold=False)
    store.append_record(CID, item={"title": "Example", "target": value}, why="observe")
    store.reconcile_views()

    reader = _external() if who == "external" else owner_principal(surface="mcp")
    with request_scope(reader), preview_store(store.root, store.handle):
        result = record_governance.query_collection(
            store.root, CID, filters=[{"column": "target", "op": "eq", "value": value}],
        )

    assert result.total_matched == matched and result.returned == matched


def test_optional_schema_collision_cannot_remove_synthesized_store_metadata(store):
    """A declared but absent link field must not govern the query's collection identity."""
    text = manifest_text().replace(
        "    count: {type: integer}\n",
        "    count: {type: integer}\n    collection_id: {type: link}\n",
    )
    store.create_collection(manifest_path(), text, why="capture", scaffold=False)
    store.append_record(CID, item={"title": "Example"}, why="observe")
    store.reconcile_views()

    with request_scope(owner_principal(surface="mcp")), preview_store(store.root, store.handle):
        result = record_governance.query_collection(store.root, CID)

    assert result.returned == 1 and result.rows[0]["collection_id"] == CID


def test_store_staged_pages_keep_source_versions_and_string_comparisons(store):
    """Column selection must not lose page identity, source versions, or declared string matching."""
    store.create_collection(manifest_path(), manifest_text(), why="capture", scaffold=False)
    paths = {}
    for title in ["01", "1"]:
        receipt = store.append_record(CID, item={"title": title, "count": 1}, why="observe")
        paths[title] = receipt["affected_paths"][0]
    store.reconcile_views()

    with request_scope(owner_principal(surface="mcp")), preview_store(store.root, store.handle):
        first = record_governance.query_collection(
            store.root, CID, columns=["title"], sort_by="count", limit=1,
        )
        second = record_governance.query_collection(
            store.root, CID, columns=["title"], sort_by="count", limit=1,
            continuation=first.continuation,
        )
        exact = record_governance.query_collection(
            store.root, CID, filters=[{"column": "title", "value": "1"}],
        )

    assert first.total_matched == second.total_matched == 2
    assert first.continuation is not None and second.continuation is None
    assert {first.rows[0]["title"], second.rows[0]["title"]} == {"01", "1"}
    for page in [first, second]:
        expected = {manifest_path(), paths[page.rows[0]["title"]]}
        assert {version.path for version in page.source_versions} == expected
        assert "record_id" in page.rows[0] and "item_version" in page.rows[0]
    assert exact.total_matched == 1 and exact.rows[0]["title"] == "1"
