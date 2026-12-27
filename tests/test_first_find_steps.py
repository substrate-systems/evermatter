"""Each quick step of a first find gives what the general step gives.

The first relation-filtered find of a service reads a hub's edges, admits the pages at their other ends and reads the
neighbours of its hits. These steps read less than the general form does; that form is written out here.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import CLAIM, INSIGHTS, PAGES, UNIT_PAGES, write_pages
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401

from evermatter import (
    epistemic_graph,
    find_policy,
    recall_policy,
    relation_registry,
    source_corrections,
    warmup,
)
from evermatter.collection_store import connection, schema
from evermatter.kbdir import Layout, Managed
from evermatter.vault_store import ownership, read, store_guard
from evermatter.vocabulary import registry as vocabulary_registry

CIRCLE = f"{INSIGHTS}/Circle.md"
#: A page whose units relate to each other, to a page and to the page itself, and one label no registry has.
EXTRA = {
    CIRCLE: (
        "---\ntitle: Circle\ntype: insight\n---\n# Circle\n\n"
        "## Claim\n- id: one\n- relations: supports: [[#two]]\n\nThe first lantern claim.\n\n"
        "## Claim\n- id: two\n- relations: supports: [[Lantern Claim]]\n\nThe second lantern claim.\n\n"
        "## Relations\n\n- supports [[Lamp Analysis]]\n- keeps_the_oil_of [[Lantern Claim]]\n"
        "- supports [[Nowhere At All]]\n"
    ),
}


def a_graph(root: Path) -> epistemic_graph.EpistemicGraphIndex:
    write_pages(root, {**PAGES, **UNIT_PAGES, **EXTRA})
    index = epistemic_graph.EpistemicGraphIndex(root)
    index.rebuild_all()
    return index


def joined_anchor_rows(conn, keys, anchor):
    """The general form: both ends joined to their node rows, less the edges inside the anchor page."""
    marks = ",".join("?" for _ in keys)
    return {
        row for row in conn.execute(
            f"SELECT s.path, d.path, e.rowid, {epistemic_graph._RELATION_MATCH_COLUMNS} FROM graph_edges e "
            "JOIN graph_nodes s ON s.node_key = e.src_key JOIN graph_nodes d ON d.node_key = e.dst_key "
            "WHERE (e.relation_type IS NOT NULL OR e.registry_status = ?) "
            f"AND NOT {epistemic_graph.derived_edge_sql('e')} "
            f"AND (e.src_key IN ({marks}) OR e.dst_key IN ({marks}))",
            (epistemic_graph.CANDIDATE_STATUS, *keys, *keys),
        ) if not row[0] == row[1] == anchor
    }


def test_the_edges_of_an_anchor_are_those_of_the_joined_read(tmp_path):
    index = a_graph(tmp_path / "vault")
    conn = index._open_read_snapshot()
    seen = {"unit end": 0, "candidate": 0, "outbound": 0, "inbound": 0}
    try:
        for anchor in {**PAGES, **UNIT_PAGES, **EXTRA}:
            keys = [key for key, in conn.execute("SELECT node_key FROM graph_nodes WHERE path = ?", (anchor,))]
            if not keys:
                continue
            rows = epistemic_graph._anchor_rows(conn, anchor, keys, ",".join("?" for _ in keys))
            assert len(rows) == len(set(rows)), "an edge is one row"
            assert set(rows) == joined_anchor_rows(conn, keys, anchor)
            for src, dst, rowid, _source, _relation, _parent, status in rows:
                far = conn.execute(
                    f"SELECT {'dst_key' if src == anchor else 'src_key'} FROM graph_edges WHERE rowid = ?", (rowid,),
                ).fetchone()[0]
                seen["unit end"] += not far.startswith("file:")
                seen["candidate"] += status == epistemic_graph.CANDIDATE_STATUS
                seen["outbound"] += src == anchor
                seen["inbound"] += dst == anchor
    finally:
        conn.close()
    assert all(seen.values()), seen


def test_an_edge_names_the_path_that_the_far_node_holds():
    """Defect: a path rebuilt from the node's key, which leaves out outer spaces, names another page to admission."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(
            "CREATE TABLE graph_nodes(node_key TEXT PRIMARY KEY, path TEXT NOT NULL);"
            "CREATE TABLE graph_edges(src_key, dst_key, source_path, relation_type, parent_relation, registry_status, origin);"
            "INSERT INTO graph_nodes VALUES ('file:Hub.md', 'Hub.md'), ('file:Far.md', ' Far.md');"
            "INSERT INTO graph_edges VALUES ('file:Hub.md', 'file:Far.md', 'Hub.md', 'links_to', NULL, 'core', 'wikilink'),"
            " ('file:Far.md', 'file:Hub.md', ' Far.md', 'links_to', NULL, 'core', 'wikilink');"
        )
        rows = epistemic_graph._anchor_rows(conn, "Hub.md", ["file:Hub.md"], "?")
        assert [row[:2] for row in rows] == [("Hub.md", " Far.md"), (" Far.md", "Hub.md")]
        assert set(rows) == joined_anchor_rows(conn, ["file:Hub.md"], "Hub.md")


def test_a_hub_read_fetches_one_node_row_for_an_edge(tmp_path):
    """Defect: the read of a hub's edges fetches the wide node row of both ends of every edge for a path it knows."""
    index = a_graph(tmp_path / "vault")
    conn = index._open_read_snapshot()
    statements = []
    try:
        keys = [key for key, in conn.execute("SELECT node_key FROM graph_nodes WHERE path = ?", (CLAIM,))]
        conn.set_trace_callback(statements.append)
        epistemic_graph._anchor_rows(conn, CLAIM, keys, ",".join("?" for _ in keys))
        conn.set_trace_callback(None)
        edge_reads = [sql for sql in statements if "JOIN" in sql]
        assert len(edge_reads) == 2
        for sql in edge_reads:
            plan = [row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}")]
            assert len([step for step in plan if step.startswith("SEARCH n ")]) == 1, plan
            assert sql.count("JOIN") == 1 and not any(step.startswith("SCAN") for step in plan), plan
    finally:
        conn.close()


@pytest.mark.parametrize("direction", ["any", "outbound", "inbound"])
@pytest.mark.parametrize("relations", [[], ["supports"], ["keeps_the_oil_of"]])
def test_an_anchored_filter_answers_from_the_edges_of_the_joined_read(tmp_path, monkeypatch, direction, relations):
    index = a_graph(tmp_path / "vault")
    quick = {
        anchor: index.relation_participants(relations, anchor=anchor, direction=direction)
        for anchor in (CLAIM, CIRCLE, *UNIT_PAGES)
    }

    monkeypatch.setattr(
        epistemic_graph, "_anchor_rows", lambda conn, anchor, keys, _marks: list(joined_anchor_rows(conn, keys, anchor)),
    )
    assert quick == {
        anchor: index.relation_participants(relations, anchor=anchor, direction=direction) for anchor in quick
    }
    if not relations:
        assert quick[CLAIM].paths


def test_a_process_keeps_a_bounded_number_of_ownership_configurations():
    """Defect: each list of unmanaged entries that a process ever saw stays in memory until it ends."""
    ownership._binding_of.cache_clear()
    kept = ownership._binding_of.cache_info().maxsize
    assert kept is not None
    seen = [Managed(Layout.ROOT, (f"Left {number}",)) for number in range(kept + 5)]
    for _ in range(2):
        for number, managed in enumerate(seen):
            assert ownership.classify(f"Left {number}/a.md", managed) is ownership.Ownership.NONE
            assert ownership.classify("Left/a.md", managed) is ownership.Ownership.PAGE
    assert ownership._binding_of.cache_info().currsize == kept


ODD = ["a.md", "", ".", "..", "/a.md", "a.md/", "a//b.md", "./a.md", "a/./b.md", "a/../b.md", "a/..", "..a/b..md",
       "a\\b.md", "a\x00b.md", "a\n/b.md", "a/\nb.md", "...", "a/.../b.md", ".hidden/a.md"]


def test_a_batch_of_spellings_is_canonical_when_each_one_is():
    for rel in ODD:
        alone = recall_policy._canonical_relative(rel)
        assert recall_policy._all_canonical_relative([rel]) == alone, repr(rel)
        assert recall_policy._all_canonical_relative(["x/y.md", rel, "z.md"]) == alone, repr(rel)
    assert {recall_policy._canonical_relative(rel) for rel in ODD} == {True, False}


@pytest.mark.parametrize("with_odd", [False, True])
def test_a_batch_admits_what_each_path_alone_is_admitted(vault, with_odd):  # noqa: F811
    write_pages(vault, {**PAGES, "Knowledge Base/_archive/Old.md": "# Old\n", "Knowledge Base/Private/Diary.md": "# D\n"})
    (vault / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Private\n", encoding="utf-8")
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    paths = [*PAGES, "Knowledge Base/_archive/Old.md", "Knowledge Base/Private/Diary.md", "Knowledge Base/Notes/None.md"]
    if with_odd:
        paths += [f"Knowledge Base/Notes/../{CLAIM.removeprefix('Knowledge Base/')}", f"./{CLAIM}", *ODD]
    with read.request_snapshot(vault):
        batch = recall_policy.admitted_among(vault, paths)
    with read.request_snapshot(vault):
        assert batch == {path for path in paths if recall_policy.is_recall_candidate(vault, vault / path)}
    assert CLAIM in batch and "Knowledge Base/Private/Diary.md" not in batch


def test_an_owner_reads_neighbours_without_deciding_or_interpreting_page_by_page(vault, monkeypatch):  # noqa: F811
    """Defect: the owner's neighbour read admits the page of every edge alone, and interprets the page that wrote a
    core relation although every registry gives that relation the same meaning."""
    write_pages(vault, {**PAGES, **UNIT_PAGES, **EXTRA})
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    index = epistemic_graph.EpistemicGraphIndex(vault)
    alone, interpreted = [], []
    single, registry_for = recall_policy.is_recall_candidate, epistemic_graph.GraphView.registry_for
    monkeypatch.setattr(
        recall_policy, "is_recall_candidate", lambda root, path, **k: alone.append(path) or single(root, path, **k),
    )
    monkeypatch.setattr(
        epistemic_graph.GraphView, "registry_for", lambda view, rel: interpreted.append(rel) or registry_for(view, rel),
    )
    seeds = [CLAIM, CIRCLE]
    with read.request_snapshot(vault):
        quick = index.neighbors_for(seeds)
    ends = {(neighbor.seed_rel, neighbor.other_rel) for neighbor in quick}
    assert len(ends) > 4
    assert len(alone) <= len(seeds), "only a seed is decided alone"
    assert set(interpreted) <= {CIRCLE}, "only the page with an unregistered label is interpreted"
    interpreted.clear()
    # A caller that asks which pages could not be read still has every page interpreted; the answer is the same.
    with read.request_snapshot(vault):
        assert index.neighbors_for(seeds, unread=set()) == quick
    assert CLAIM in interpreted


def test_the_revision_check_passes_the_store_guard_and_leaves_the_views_of_a_reader_unread(tmp_path):
    """Defect: the revision check of each opened reader makes SQLite resolve every temporary view it holds, or takes
    a form that the guard of a reader refuses."""
    path = tmp_path / "collections.sqlite"
    connection.open_writer(path, lease_check=lambda: True).close()
    with closing(connection.open_reader(path)) as reader:
        views = {name for name, in reader.execute("SELECT name FROM temp.sqlite_master WHERE type = 'view'")}
        guard, inside = store_guard._GUARDED[reader], set()

        def seen(*action):
            inside.add(action[4])
            return guard(*action)

        reader.set_authorizer(seen)
        assert schema.schema_version(reader) == schema.SCHEMA_VERSION
        assert views and inside and not views & inside
        pages = next(name for name in views if name.endswith("_store_pages"))
        reader.execute(f"SELECT 1 FROM temp.{pages} LIMIT 0")
        assert views & inside, "control: a view that is read is seen"


def test_the_revision_check_refuses_a_revision_table_that_is_not_strict():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(
        "CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT) STRICT;"
        f"INSERT INTO store_meta VALUES ('{schema.META_SCHEMA_VERSION}', '{schema.SCHEMA_VERSION}');"
        "CREATE TABLE alembic_version(version_num TEXT PRIMARY KEY) STRICT;"
        f"INSERT INTO alembic_version VALUES ('{schema.SCHEMA_VERSION}');"
    )
    assert schema.schema_version(conn) == schema.SCHEMA_VERSION
    conn.execute("DROP TABLE alembic_version")
    conn.execute("CREATE TABLE alembic_version(version_num TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO alembic_version VALUES (?)", (str(schema.SCHEMA_VERSION),))
    with pytest.raises(schema.SchemaMetadataError, match="malformed installation revision table"):
        schema.schema_version(conn)
    conn.close()


def test_the_warm_up_holds_the_fixed_vocabularies_of_a_first_find(vault, monkeypatch):  # noqa: F811
    """Defect: the first find with a query and a relation filter builds the stems of the function words and the
    relation registry, which are the same for every find."""
    write_pages(vault)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    relation_registry.clear_cache()
    monkeypatch.setattr(find_policy, "_FUNCTION_WORD_STEMS", None)
    warmup.warm_store_reads(vault)
    assert find_policy._FUNCTION_WORD_STEMS
    monkeypatch.setattr(vocabulary_registry, "_build", lambda *_a, **_k: pytest.fail("the registry is built again"))
    assert relation_registry.load_registry(vault).core


def test_a_set_of_paths_loses_the_replaced_sources_only():
    pages = ["Sources/a.md", "Sources/b.md", "Sources/a/part.md"]
    assert source_corrections.Silence().without(iter(pages)) == set(pages)
    replaced = source_corrections.Silence(
        identities=frozenset({"one"}), pages=frozenset({pages[0]}), folders=frozenset({"Sources/a"}),
    )
    assert replaced.without(iter(pages)) == {"Sources/b.md"}
