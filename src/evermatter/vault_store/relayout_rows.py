"""Move the derived rows of a relayout without rereading unchanged pages."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import PurePosixPath
from sqlite3 import Connection

from .. import (
    epistemic_graph,
    memory_refs,
    relation_registry,
    semantic_index,
    semantic_language_registry,
    vault,
)
from ..cli_ops import OpError
from ..kbdir import Managed
from . import name_mention_pass, sensitivity_lineage


def rekey(conn: Connection, paths: Mapping[str, str], source: Managed, destination: Managed) -> None:
    """Move all declared path-bearing projections inside the canonical relayout commit."""
    with path_map(conn, paths):
        generations = rekey_catalogue(conn)
        rekey_graph(conn, generations, destination)
        rekey_admission(conn)
        _update_path(conn, "store_derivation_queue", "path")
    sensitivity_lineage.move_pages(conn, paths, source=source, destination=destination)


def stored_relationship_sources(conn: Connection) -> list[str]:
    """The pages that state a stored relationship, at the paths that the store's own rows give them now.

    A relationship's graph row names its target's path and both pages' references inside it, which only its
    source's derivation writes, so a relayout derives these pages again. The relationships are read, not the graph
    rows: a row can be absent, when its unit is lost, or keyed otherwise by an earlier relayout.
    """
    return [path for (path,) in conn.execute(
        "SELECT DISTINCT u.parent_path FROM store_relationships r "
        "JOIN store_unit_ids u ON u.id = r.source_unit_id JOIN store_pages p ON p.path = u.parent_path "
        "WHERE r.retired_revision IS NULL"
    )]


def record_projection_mtimes(conn: Connection, revision: int) -> None:
    """Settle the catalogue timestamps for pages projected at the relayout revision."""
    # A byte-identical rename can retain a catalogue row derived before the source file finished projecting.
    conn.execute(
        "UPDATE pages SET mtime_ns = stored.mtime_ns FROM store_pages stored "
        "WHERE stored.revision = ? AND pages.path = stored.path AND pages.mtime_ns <> stored.mtime_ns",
        (revision,),
    )


@contextmanager
def path_map(conn: Connection, paths: Mapping[str, str]) -> Iterator[None]:
    """Share one indexed map among the row owners in the writer's transaction."""
    conn.execute("CREATE TEMP TABLE relayout_paths(old_path TEXT PRIMARY KEY, new_path TEXT NOT NULL UNIQUE)")
    try:
        conn.executemany(
            "INSERT INTO relayout_paths VALUES (?, ?)",
            ((old, new) for old, new in paths.items() if old != new),
        )
        yield
    finally:
        conn.execute("DROP TABLE temp.relayout_paths")


def _update_path(conn: Connection, table: str, column: str) -> None:
    # Each caller supplies identifiers from the packaged store schema. Vault paths enter the temporary table as data.
    conn.execute(
        f"UPDATE {table} AS target SET {column} = moves.new_path FROM relayout_paths AS moves "
        f"WHERE target.{column} = moves.old_path"
    )


def rekey_catalogue(conn: Connection) -> dict[str, str]:
    """Relocate catalogue and inbound rows, retaining their full-text row IDs."""
    rows = conn.execute(
        "SELECT move.old_path, move.new_path, page.title, page.structure_json "
        "FROM relayout_paths move JOIN pages page ON page.path = move.old_path"
    )
    language = semantic_language_registry.core_registry()
    relations = relation_registry.core_registry()
    language_hash, relation_hash = semantic_index._registry_hashes(language, relations)
    generations = {}

    def updates():
        for old, new, title, raw_structure in rows:
            structure = json.loads(raw_structure) if raw_structure is not None else None
            generation = None
            if structure is not None and not structure["parent_ref"]:
                # Identified pages keep their portable generation. Legacy generations include the path.
                generation = semantic_index.parent_generation(
                    parent_path=new, parent_ref=None, parent_source_hash=structure["parent_source_hash"],
                    language_registry_hash=language_hash, relation_registry_hash=relation_hash,
                    parser_version=structure["parser_version"],
                )
                generations[old] = generation
                structure["parent_generation"] = generation
                raw_structure = json.dumps(structure, sort_keys=True)
            yield old, new, *vault.wikilink_keys(new, title), raw_structure, generation

    conn.execute("""
        CREATE TEMP TABLE relayout_catalogue(
            old_path TEXT PRIMARY KEY, new_path TEXT NOT NULL, path_key TEXT NOT NULL, stem_key TEXT NOT NULL,
            title_key TEXT, structure TEXT, generation TEXT
        )
    """)
    try:
        conn.executemany("INSERT INTO relayout_catalogue VALUES (?, ?, ?, ?, ?, ?, ?)", updates())
        conn.execute("""
            UPDATE pages SET path = moved.new_path, structure_json = moved.structure
            FROM relayout_catalogue moved WHERE pages.path = moved.old_path
        """)
        conn.execute("""
            UPDATE wikilink_keys SET path = moved.new_path, path_key = moved.path_key,
                stem_key = moved.stem_key, title_key = moved.title_key
            FROM relayout_catalogue moved WHERE wikilink_keys.path = moved.old_path
        """)
        conn.execute("""
            UPDATE semantic_units SET parent_generation = moved.generation FROM relayout_catalogue moved
            WHERE semantic_units.parent_path = moved.old_path AND moved.generation IS NOT NULL
        """)
    finally:
        conn.execute("DROP TABLE temp.relayout_catalogue")
    _update_path(conn, "pages", "emitted_parent_path")
    _update_path(conn, "semantic_units", "parent_path")
    _update_path(conn, "unit_row_keys", "parent_path")
    _update_path(conn, "unit_categories", "parent_path")
    conn.execute(
        "INSERT OR IGNORE INTO unit_revisions(parent_path, revision) "
        "SELECT move.new_path, revisions.revision FROM relayout_paths move "
        "JOIN unit_revisions revisions ON revisions.parent_path = move.old_path"
    )
    conn.execute("DELETE FROM unit_revisions WHERE parent_path IN (SELECT old_path FROM relayout_paths)")
    _update_path(conn, "inbound_links", "source_path")
    conn.executemany(
        "UPDATE inbound_sources SET path = ?, stem = ? WHERE path = ?",
        ((new, PurePosixPath(new).stem, old) for old, new in conn.execute("SELECT old_path, new_path FROM relayout_paths")),
    )
    return generations


def rekey_graph(conn: Connection, generations: Mapping[str, str], destination: Managed) -> None:
    """Rekey graph nodes, edges and occurrences while keeping each target identity."""
    conn.execute("""
        CREATE TEMP TABLE relayout_nodes(old_key TEXT PRIMARY KEY, new_key TEXT NOT NULL, new_path TEXT, metadata TEXT)
    """)
    conn.execute("""
        CREATE TEMP TABLE relayout_edges(
            old_key TEXT PRIMARY KEY, new_key TEXT NOT NULL,
            source_path TEXT NOT NULL, src_key TEXT NOT NULL, dst_key TEXT NOT NULL, dst_page_key TEXT NOT NULL,
            metadata TEXT NOT NULL, review_evidence TEXT NOT NULL
        )
    """)
    try:
        paths = conn.execute("SELECT old_path, new_path FROM relayout_paths").fetchall()
        conn.executemany(
            "INSERT INTO relayout_nodes(old_key, new_key) VALUES (?, ?)",
            ((epistemic_graph.file_node_key(old), epistemic_graph.file_node_key(new)) for old, new in paths),
        )
        _rekey_nodes(conn, generations)
        _rekey_edges(conn, generations, dict(paths))
        _update_path(conn, "graph_parent_refs", "path")
        _update_path(conn, "graph_dependency_coverage", "source_path")
        _update_path(conn, "graph_dependencies", "source_path")
        _rekey_dependency_lookups(conn, destination)
        _update_path(conn, "graph_unit_links", "source_path")
        _update_path(conn, "graph_unit_links", "target_path")
        conn.execute("""
            UPDATE graph_unit_links AS link SET src_key = nodes.new_key FROM relayout_nodes nodes
            WHERE link.src_key = nodes.old_key
        """)
        conn.execute("""
            UPDATE graph_unit_links AS link SET dst_key = nodes.new_key FROM relayout_nodes nodes
            WHERE link.dst_key = nodes.old_key
        """)
        _update_path(conn, "graph_unit_categories", "path")
        conn.execute("""
            UPDATE graph_unit_categories AS category SET node_key = nodes.new_key FROM relayout_nodes nodes
            WHERE category.node_key = nodes.old_key
        """)
    finally:
        conn.execute("DROP TABLE temp.relayout_edges")
        conn.execute("DROP TABLE temp.relayout_nodes")


def _rekey_dependency_lookups(conn: Connection, destination: Managed) -> None:
    """Change the layout-dependent keys without rereading the pages that hold the targets."""
    conn.execute("""
        CREATE TEMP TABLE relayout_dependency_groups AS
        SELECT source_path, raw_target, max(body_link) AS body_link, json_group_array(lookup_key) AS keys
        FROM graph_dependencies GROUP BY source_path, raw_target
    """)
    conn.execute("""
        CREATE TEMP TABLE relayout_dependency_edits(
            source_path TEXT NOT NULL, raw_target TEXT NOT NULL, lookup_key TEXT NOT NULL,
            body_link INTEGER NOT NULL, add_key INTEGER NOT NULL
        )
    """)

    def updates():
        for path, target, body_link, encoded in conn.execute("SELECT * FROM relayout_dependency_groups"):
            old = set(json.loads(encoded))
            authored = {key for key in old if key and not epistemic_graph.is_name_mention_dependency(key, target)}
            if not authored:
                continue  # Local anchors and derived name mentions have no layout-dependent lookup key.
            keys = epistemic_graph._dependency_lookup_keys(target, managed=destination)
            yield from ((path, target, key, body_link, 0) for key in authored - keys)
            yield from ((path, target, key, body_link, 1) for key in keys - old)

    try:
        conn.executemany("INSERT INTO relayout_dependency_edits VALUES (?, ?, ?, ?, ?)", updates())
        conn.execute("""
            DELETE FROM graph_dependencies WHERE (source_path, lookup_key, raw_target) IN (
                SELECT source_path, lookup_key, raw_target FROM relayout_dependency_edits WHERE add_key = 0
            )
        """)
        conn.execute("""
            INSERT INTO graph_dependencies(source_path, lookup_key, raw_target, body_link)
            SELECT source_path, lookup_key, raw_target, body_link FROM relayout_dependency_edits WHERE add_key = 1
        """)
        conn.execute("""
            UPDATE graph_dependency_coverage AS covered SET expected_count = (
                SELECT count(*) FROM graph_dependencies WHERE source_path = covered.source_path
            ) WHERE source_path IN (SELECT source_path FROM relayout_dependency_edits)
        """)
    finally:
        conn.execute("DROP TABLE temp.relayout_dependency_edits")
        conn.execute("DROP TABLE temp.relayout_dependency_groups")


def _rekey_nodes(conn: Connection, generations: Mapping[str, str]) -> None:
    rows = conn.execute("""
        SELECT node.node_key, node.kind, move.old_path, move.new_path, node.metadata
        FROM relayout_paths move JOIN graph_nodes node ON node.path = move.old_path
    """)

    def updates():
        for old_key, kind, old_path, new_path, raw in rows:
            generation = generations.get(old_path)
            metadata = json.loads(raw)
            if kind == "file":
                new_key = epistemic_graph.file_node_key(new_path)
                structure = metadata.get(epistemic_graph.STRUCTURAL_METADATA)
                if generation is not None and isinstance(structure, dict):
                    structure["parent_generation"] = generation
            elif kind == epistemic_graph.CANDIDATE_KIND:
                new_key = epistemic_graph.unit_node_key(new_path, metadata["occurrence_key"], metadata["form"])
                if generation is not None:
                    metadata["parent_generation"] = generation
            else:
                raise OpError("RELAYOUT_GRAPH_ROW_UNKNOWN", f"The stored graph cannot relocate a {kind} node at {old_path}.")
            yield old_key, new_key, new_path, json.dumps(metadata, sort_keys=True)

    conn.executemany("""
        INSERT INTO relayout_nodes VALUES (?, ?, ?, ?)
        ON CONFLICT(old_key) DO UPDATE SET new_key = excluded.new_key, new_path = excluded.new_path, metadata = excluded.metadata
    """, updates())
    conn.execute("""
        UPDATE graph_nodes SET path = moved.new_path, node_key = moved.new_key, metadata = moved.metadata,
               text = CASE WHEN kind = 'file' AND coalesce(title, '') = '' THEN moved.new_path ELSE text END
        FROM relayout_nodes moved WHERE graph_nodes.node_key = moved.old_key AND moved.new_path IS NOT NULL
    """)


def _rekey_edges(conn: Connection, generations: Mapping[str, str], paths: Mapping[str, str]) -> None:
    rows = conn.execute("""
        SELECT edge.edge_key, coalesce(path.new_path, edge.source_path),
               coalesce(source.new_key, edge.src_key), coalesce(target.new_key, edge.dst_key),
               coalesce(page.new_key, edge.dst_page_key), edge.raw_relation, edge.origin, edge.source_anchor,
               edge.source_path, edge.metadata, edge.review_evidence
        FROM graph_edges edge LEFT JOIN relayout_paths path ON edge.source_path = path.old_path
        LEFT JOIN relayout_nodes source ON edge.src_key = source.old_key
        LEFT JOIN relayout_nodes target ON edge.dst_key = target.old_key
        LEFT JOIN relayout_nodes page ON edge.dst_page_key = page.old_key
        WHERE path.old_path IS NOT NULL OR source.old_key IS NOT NULL
           OR target.old_key IS NOT NULL OR page.old_key IS NOT NULL
    """)
    def updates():
        for old_key, path, src, dst, page, relation, origin, anchor, old_path, metadata, evidence in rows:
            generation = generations.get(old_path)
            if generation is not None:
                document = json.loads(metadata)
                if "parent_generation" in document:
                    document["parent_generation"] = generation
                    metadata = json.dumps(document, sort_keys=True)
            if origin == "wikilink":
                document = json.loads(evidence)
                if shown := document.get("evidence"):
                    shown["source_path"] = path
                if internal := document.get("internal"):
                    target = internal.get("target_path")
                    if target in paths:
                        internal["target_path"] = paths[target]
                evidence = json.dumps(document, ensure_ascii=False, sort_keys=True)
            key = (
                old_key if old_key.startswith(epistemic_graph.STORED_EDGE_PREFIX)
                else epistemic_graph._edge_key(src, dst, relation, origin, path, anchor)
            )
            yield old_key, key, path, src, dst, page, metadata, evidence

    conn.executemany("INSERT INTO relayout_edges VALUES (?, ?, ?, ?, ?, ?, ?, ?)", updates())
    conn.execute("""
        UPDATE graph_edges SET edge_key = moved.new_key, source_path = moved.source_path,
               src_key = moved.src_key, dst_key = moved.dst_key, dst_page_key = moved.dst_page_key,
               metadata = moved.metadata, review_evidence = moved.review_evidence
        FROM relayout_edges moved WHERE graph_edges.edge_key = moved.old_key
    """)


def rekey_admission(conn: Connection) -> None:
    """Keep the moved pages' identity claims and their proved governance facts."""
    rows = conn.execute("""
        SELECT move.old_path, move.new_path, admission.subject
        FROM relayout_paths move JOIN page_admission admission ON admission.path = move.old_path
    """)

    def updates():
        for old, new, text in rows:
            subject = json.loads(text)
            if subject is not None:
                subject["path"] = new
            yield old, new, json.dumps(subject, sort_keys=True, separators=(",", ":"))

    conn.execute("CREATE TEMP TABLE relayout_subjects(old_path TEXT PRIMARY KEY, new_path TEXT NOT NULL, subject TEXT NOT NULL)")
    try:
        conn.executemany("INSERT INTO relayout_subjects VALUES (?, ?, ?)", updates())
        conn.execute("""
            UPDATE page_admission SET path = moved.new_path, subject = moved.subject
            FROM relayout_subjects moved WHERE page_admission.path = moved.old_path
        """)
    finally:
        conn.execute("DROP TABLE temp.relayout_subjects")
    _update_path(conn, "page_scope_set", "path")
    _update_path(conn, "page_scope_set", "inherit_path")
    _update_path(conn, "scope_set_queue", "path")
    conn.execute("""
        UPDATE page_scope_set AS member SET inherit_sha256 = parent.sha256
        FROM store_pages parent JOIN relayout_paths move ON parent.path = move.new_path
        WHERE member.inherit_path = parent.path
    """)
    _update_path(conn, "identities", "path")
    _update_path(conn, "prior_paths", "path")
    conn.executemany(
        "INSERT OR IGNORE INTO prior_paths(prior_path, path, prior_stem) VALUES (?, ?, ?)",
        (
            (old, new, memory_refs.prior_stem(old))
            for old, new in conn.execute("""
                SELECT move.old_path, move.new_path FROM relayout_paths move
                JOIN identities identity ON identity.path = move.new_path
            """)
        ),
    )
    _update_path(conn, "store_unit_block_names", "path")
    _update_path(conn, "store_unit_block_conflicts", "path")
    _update_path(conn, name_mention_pass.ENTITIES, "path")
