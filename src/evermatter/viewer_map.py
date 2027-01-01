"""A bounded, request-local page reduction of one admitted graph snapshot."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from heapq import merge
from pathlib import Path
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from . import epistemic_graph as graph
from . import (
    find,
    freshness,
    memory_refs,
    recall_policy,
    request_budget,
    source_corrections,
    state_paths,
    traversal_profiles,
)
from .governance import egress, trusted_views
from .governance.principal import effective_principal
from .retrieval_models import ToolFailureEnvelope
from .vault_store import mode as store_mode
from .vault_store import read as store_read

# These ceilings bound work and delivery under the viewer bridge's five-second timeout.
# A false early stop costs the reader a visibly partial map, rather than a failed call.
_SECONDS = 3.5
_DELIVERY_SECONDS = 0.5
# The inspection leaves this share of the budget to the drawing, so a map cut short still has its nodes.
_DRAWING_SHARE = 0.3
# A page list that will not finish leaves this share of the inspection to the links, so a map cut short still has
# lines between its nodes.
_LINKS_SHARE = 0.5
_MAX_PAGES = 8000
_MAX_EDGES = 32000
_BATCH = 64
# The node keys of pages: `file:` and a path. Units and unresolved targets sort outside this range.
# A query for them writes `+kind`: the index on the kind would read and sort the keys of every page for each batch.
_PAGE_KEYS = ("file:", "file;")
# These per-author protocol bounds preserve the bridge deadline; false misses cost partial edges.
_SOURCE_BYTES = 64 * 1024
_SUMMARY_BYTES = 256 * 1024
_PREPARATION_BYTES = 4 * 1024 * 1024


class MapCounts(TypedDict):
    eligible_nodes: int | None
    eligible_edges: int | None
    observed_nodes: int
    observed_edges: int
    drawn_nodes: int
    drawn_edges: int


class MapTruncation(TypedDict):
    stage: str
    reason: str
    limit: int | float | None


class ViewerMap(TypedDict):
    # OpenSpec's bounded viewer map fixes these three coverage states.
    state: Literal["complete", "partial", "unavailable"]
    available: bool
    reason: str | None
    snapshot: dict[str, str] | None
    observed_at: str
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    vocabulary: list[dict[str, Any]]
    counts: MapCounts
    ranking_complete: bool
    truncation: list[MapTruncation]
    notice: NotRequired[str]
    lag: NotRequired[dict[str, Any]]
    degraded: NotRequired[list[str]]


def _limit(name: str, default: float) -> float:
    """An operator can shorten a bound, but cannot remove its hard ceiling."""
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return min(default, value) if math.isfinite(value) and value >= 1 else default


def op_viewer_map(
    vault_root: Path,
    max_nodes: int = 200,
    max_edges: int = 400,
    purpose: str | None = None,
) -> ViewerMap | ToolFailureEnvelope:
    """Return a bounded global map of admitted current graph pages. Read-only.

    Rank pages by admitted incoming cross-page edges, then graph node key.
    Include isolated pages and collapse semantic-unit endpoints to their pages.
    Relation vocabulary retains source instance and definition identities.

    Complete scans report exact eligible totals even when drawing is capped.
    Partial scans report observed counts, unknown exact totals and provisional
    ranking. A restricted store read that reaches its deadline returns a retry
    refusal. Missing, stale, unproven or incompatible snapshots are unavailable.
    No interactive request builds or proves a cold graph snapshot.

    Args:
        max_nodes: Drawing cap, from 1 to 200.
        max_edges: Drawing cap, from 0 to 400.
        purpose: Declared purpose under the existing disclosure policy.

    Returns:
        Coverage state, snapshot identity, observation time, admitted page nodes
        and edges, drawn vocabulary, counts, ranking completeness and structured
        truncation. Graph keys identify the current snapshot; memory_ref carries
        a persistent identity when known. Path keys do not promise rename stability.
    """
    started = time.monotonic()
    # One request reads the host configuration once: without the scope each page decision rereads
    # it. Freshness and page reads are evidence, so the scope never holds them.
    with state_paths.resolution_scope(), store_read.request_snapshot(vault_root), store_read.serving_answers():
        return _viewer_map(vault_root, max_nodes, max_edges, purpose, started)


def released_file_nodes(
    governed: sqlite3.Connection, nodes: str, pages: str, after: str, size: int,
) -> list[tuple[str, str | None, int | None]]:
    """The next `size` page nodes after `after` in key order, each with its path and how the caller may have it.

    1 is a page that the caller's view releases, 0 one that the store does not own, and no path one that the view
    withholds. The keys are cut to one batch before the view decides, so a batch costs the same in a vault of any size.
    """
    return governed.execute(
        f"""
        WITH batch AS MATERIALIZED (
            SELECT node_key, path FROM {nodes} WHERE +kind = 'file' AND node_key > ? AND node_key < ?
            ORDER BY node_key LIMIT ?
        ), decided AS MATERIALIZED (
            SELECT b.node_key, b.path, CASE
                WHEN EXISTS (SELECT 1 FROM released_nodes AS r WHERE r.node_key = b.node_key) THEN 1
                WHEN NOT EXISTS (SELECT 1 FROM {pages} AS p WHERE p.path = b.path) THEN 0 END AS released
            FROM batch AS b
        )
        SELECT node_key, CASE WHEN released IS NOT NULL THEN path END, released FROM decided ORDER BY node_key
        """, (after, _PAGE_KEYS[1], size),
    ).fetchall()


def drawn_file_nodes(conn: sqlite3.Connection, nodes: str, keys: list[str]) -> dict[str, list[Any]]:
    """What the map draws of the page nodes in ``keys``, each looked up by its key (`_PAGE_KEYS` says why `+kind`)."""
    return {
        key: row for key, *row in conn.execute(
            f"""
            SELECT node_key, path, title, source_hash, exomem_id, page_type, origin_date, updated_date
            FROM {nodes}
            WHERE +kind = 'file' AND node_key IN (SELECT value FROM json_each(?))
            """, (json.dumps(keys),),
        )
    }


def _decides_by_page(vault_root: Path, purpose: str | None) -> bool:
    """Whether the request's caller reads the map through its released views (`governed_views.decides_by_page`)."""
    from .vault_store import governed_views

    with store_read.snapshot(vault_root) as snapshot:
        if governed_views.admission_rows_behind(snapshot.connection):
            return False
        with snapshot.governed(principal=effective_principal(), purpose=purpose) as governed:
            return governed_views.decides_by_page(governed)


def _viewer_map(
    vault_root: Path, max_nodes: int, max_edges: int, purpose: str | None, started: float,
) -> ViewerMap | ToolFailureEnvelope:
    from . import extraction_parts

    seconds = _limit("EVERMATTER_VIEWER_MAP_BUDGET_SECONDS", _SECONDS)
    budget = request_budget.RequestBudget(seconds=seconds, entry=started)
    outer = request_budget.current()
    if outer is not None:
        budget.deadline = min(budget.deadline, outer.deadline)
    page_limit = int(_limit("EVERMATTER_VIEWER_MAP_MAX_INSPECTED_PAGES", _MAX_PAGES))
    edge_limit = int(_limit("EVERMATTER_VIEWER_MAP_MAX_INSPECTED_EDGES", _MAX_EDGES))
    max_nodes = min(max(1, int(max_nodes)), traversal_profiles.MAX_NODES)
    max_edges = min(max(0, int(max_edges)), traversal_profiles.MAX_EDGES)
    result: ViewerMap = {
        "state": "unavailable", "available": False, "reason": None, "snapshot": None,
        "observed_at": datetime.now(UTC).isoformat(), "nodes": [], "edges": [],
        "vocabulary": [], "counts": {
            "eligible_nodes": None, "eligible_edges": None, "observed_nodes": 0,
            "observed_edges": 0, "drawn_nodes": 0, "drawn_edges": 0,
        }, "ranking_complete": False, "truncation": [],
    }
    stored = store_mode.store_mode_for_reads(vault_root)
    restricted_store_read = stored and egress.caller_restricted(vault_root, purpose=purpose)

    refusals: list[str] = []
    outcomes: list[str] = []
    index = graph.EpistemicGraphIndex(vault_root, prove_cold_snapshots=False)
    conn = index._open_read_snapshot(
        prove=False, allow_cold_projection=False, outcome_out=outcomes, refusal_out=refusals,
    )
    if conn is None:
        if restricted_store_read and not budget.can_afford(_DELIVERY_SECONDS):
            raise graph.graph_deadline_error()
        result["reason"] = next(iter(outcomes or refusals), "graph_snapshot_unavailable")
        return result

    def stop(stage: str, reason: str, limit: int | float | None) -> None:
        item: MapTruncation = {"stage": stage, "reason": reason, "limit": limit}
        if item not in result["truncation"]:
            result["truncation"].append(item)

    kept_back = _DELIVERY_SECONDS
    if not restricted_store_read:
        # Time to draw what an inspection that is cut short has seen. A restricted store read is refused when it
        # is cut, so it inspects for as long as it can.
        kept_back += max(0.0, budget.remaining() - _DELIVERY_SECONDS) * _DRAWING_SHARE

    def in_time() -> bool:
        return budget.can_afford(kept_back)

    def expired(stage: str) -> bool:
        if in_time():
            return False
        stop(stage, "deadline", seconds)
        if outer is not None:
            outer.note_truncated("viewer_map")
        return True

    def preparation_check() -> None:
        if expired("inspection_edges"):
            raise TimeoutError("viewer preparation deadline")

    @contextmanager
    def cut_at_the_deadline(stage: str) -> Iterator[None]:
        """End one inspection stage at the deadline and keep what it observed for the drawing."""
        try:
            yield
        except TimeoutError:
            stop(stage, "deadline", seconds)
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
                raise
            stop(stage, "deadline", seconds)

    vocabulary: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        # Interrupt expensive SQLite reads too; Python boundaries alone cannot bound SQL work.
        metadata = store_read.snapshot_identity(
            conn, ("schema_version", "generation", "instance", "recall_projection_identity"),
        )
        result["snapshot"] = metadata
        result["available"] = True
        result["reason"] = None
        if store_read.parser_pass_serving(conn):
            # Unseen edges can change both ranking and totals, even if the bounded scan finishes.
            stop("inspection_edges", store_read.PARSER_PASS_LANE, None)
            notice = store_read.request_registry_notice(vault_root, restricted=restricted_store_read)
            if notice:
                notice = store_read.notice_for_caller(notice, restricted=restricted_store_read)
                result["notice"] = notice["notice"]
                result["degraded"] = notice["degraded"]
                if "lag" in notice:
                    result["lag"] = notice["lag"]
        conn.set_progress_handler(lambda: int(not in_time()), 1000)
        keep = egress.release_walk_filter(vault_root, purpose=purpose)
        # Borrow exact resident topology: a false miss costs partial edges, never a cold corpus walk.
        def current_checkpoint():
            return (store_read.recall_checkpoint(vault_root, "vault") if stored
                    else freshness.live_recall_checkpoint(vault_root, "vault"))

        checkpoint = current_checkpoint()
        projection = ((checkpoint.triple, checkpoint.policy_version, checkpoint.access_policy_fingerprint)
                      if checkpoint is not None else None)
        borrowed = (find.recall_resolver_publication_at_checkpoint(vault_root, checkpoint)
                    if checkpoint is not None and projection is not None
                    and (stored or metadata.get("recall_projection_identity") == graph._availability_freshness_value(projection))
                    else None)
        if checkpoint != current_checkpoint():
            borrowed = None
        resolver, publication = borrowed if borrowed is not None else (None, None)

        def resolver_patched() -> bool:
            # A store commit patches the shared resolver in place and drops its token, while a pinned
            # request keeps reading its own revision, so only the token shows that the maps moved.
            # Only a restricted reader resolves links through the resolver.
            return stored and keep is not None and resolver.publication is not publication

        edge_coverage = keep is None or resolver is not None
        if not edge_coverage:
            stop("inspection_edges", "resolver_unavailable", None)
        replaced = source_corrections.silence(vault_root)
        admitted: dict[str, bool] = {}
        view = graph.GraphView(
            vault_root, conn, keep=keep, resolver=resolver, reads_placeholders=False,
            admitted=admitted,
            check=preparation_check, checkpoint=checkpoint, source_limit=_SOURCE_BYTES,
            summary_limit=_SUMMARY_BYTES, preparation_limit=_PREPARATION_BYTES, replaced=replaced,
        )
        profiles: dict[str, traversal_profiles.TraversalProfile] = {}
        degrees: dict[str, int] = {}
        paths: dict[str, str] = {}
        owned_paths: set[str] = set()
        inspected_pages = 0
        after = _PAGE_KEYS[0]
        store_conn = getattr(conn, "governed_slot", None) is not None
        node_source = trusted_views.source(conn, "graph_nodes") if store_conn else "graph_nodes"
        edge_table = trusted_views.source(conn, "graph_edges") if store_conn else "graph_edges"
        # The released views serve the map only where the caller's view decides each page; otherwise the map reads
        # the trusted sources and `view.allowed` decides each page, as in file mode.
        store_nodes = store_conn and _decides_by_page(vault_root, purpose)
        after_the_pages, at_the_start = kept_back, budget.remaining()
        for_the_pages = max(0.0, at_the_start - kept_back)
        read_pages = all_pages = 0
        with cut_at_the_deadline("inspection_pages"):
            if not restricted_store_read:
                all_pages = conn.execute(f"SELECT COUNT(*) FROM {node_source} WHERE kind = 'file'").fetchone()[0]
            while not expired("inspection_pages"):
                if read_pages and all_pages > read_pages:
                    # A list that finishes at its pace so far may use the whole inspection: its map can be complete.
                    whole = all_pages / read_pages
                    finishes = ((at_the_start - budget.remaining()) * whole <= for_the_pages
                                and inspected_pages * whole <= page_limit)
                    kept_back = after_the_pages + (0.0 if finishes else for_the_pages * _LINKS_SHARE)
                    if expired("inspection_pages"):
                        break
                if store_nodes:
                    with store_read.snapshot(vault_root) as snapshot, snapshot.governed(
                        principal=effective_principal(), purpose=purpose,
                    ) as governed:
                        pages = trusted_views.source(governed, "store_pages_meta")
                        rows = released_file_nodes(governed, node_source, pages, after, _BATCH)
                    owned = [path for _key, path, released in rows if released]
                    recallable = recall_policy.admitted_among(vault_root, owned) if owned else frozenset()
                    admitted.update((path, path in recallable and not replaced.covers(path)) for path in owned)
                    unowned_paths = [path for _key, path, released in rows if released == 0]
                    if unowned_paths:
                        owned_as_pages = store_read.owned_as_pages(vault_root, unowned_paths)
                        admitted.update((path, False) for path in unowned_paths if owned_as_pages[path])
                        view.admit(path for path in unowned_paths if not owned_as_pages[path])
                else:
                    rows = conn.execute(
                        f"SELECT node_key, path, 0 FROM {node_source} WHERE +kind = 'file' "
                        "AND node_key > ? AND node_key < ? ORDER BY node_key LIMIT ?",
                        (after, _PAGE_KEYS[1], _BATCH),
                    ).fetchall()
                if not rows:
                    break
                read_pages += len(rows)
                for key, path, released in rows:
                    after = str(key)
                    if expired("inspection_pages"):
                        break
                    if path is None:
                        continue  # a page that the caller's view withholds
                    if not view.allowed(str(path)):
                        continue
                    if extraction_parts.source_page_for(Path(str(path))) is not None:
                        # A hidden part is the text of its Source, not a page of the map.
                        continue
                    # Only an extra admitted page can exhaust semantic coverage.
                    if inspected_pages == page_limit:
                        stop("inspection_pages", "work_limit", page_limit)
                        break
                    inspected_pages += 1
                    degrees[str(key)] = 0
                    paths[str(path)] = str(key)
                    if released:
                        owned_paths.add(str(path))
                    result["counts"]["observed_nodes"] = len(degrees)
                if any(t["stage"] == "inspection_pages" for t in result["truncation"]):
                    break

        kept_back = after_the_pages
        # Retain degrees, not a materialized graph. A second bounded read draws only selected edges.
        observed_edges = 0
        edge_after = ("", 0)
        changed: dict[str, list[dict[str, Any]]] = {}
        authors = sorted(paths)
        with cut_at_the_deadline("inspection_edges"):
            for offset in range(0, len(authors), _BATCH):
                if expired("inspection_edges"):
                    break
                view.preflight(authors[offset:offset + _BATCH])
            if keep is not None and edge_coverage:
                for offset in range(0, len(authors), _BATCH):
                    if expired("inspection_edges"):
                        break
                    batch = [path for path in authors[offset:offset + _BATCH] if path not in view.interrupted]
                    dependencies = None
                    if store_nodes and batch:
                        dependencies = {path: [] for path in batch}
                        with store_read.snapshot(vault_root) as snapshot, snapshot.governed(
                            principal=effective_principal(), purpose=purpose,
                        ) as governed:
                            unowned_links = trusted_views.source(governed, "graph_dependencies")
                            for path, key, target in governed.execute(
                                f"""
                                SELECT source_path, lookup_key, raw_target FROM released_links
                                WHERE source_path IN (SELECT value FROM json_each(?))
                                UNION ALL
                                SELECT source_path, lookup_key, raw_target FROM {unowned_links}
                                WHERE source_path IN (SELECT value FROM json_each(?))
                                ORDER BY source_path, raw_target
                                """, (
                                    json.dumps([path for path in batch if path in owned_paths]),
                                    json.dumps([path for path in batch if path not in owned_paths]),
                                ),
                            ):
                                dependencies[path].append((key, target))
                    for author in batch:
                        if expired("inspection_edges"):
                            break
                        # Ambiguous links can have dependencies without any stored edge row.
                        replacement = view.authored_edges(
                            author, dependencies=dependencies[author] if dependencies is not None else None,
                        )
                        if replacement is not None:
                            changed[author] = replacement
        observed_after = ("", 0)
        observed_replacements: dict[str, int] = {}
        unowned_path_keys = json.dumps(sorted(paths.keys() - owned_paths))

        def store_edge_rows(
            after: tuple[str, int], *, endpoints: str, authors: str,
            through: tuple[str, int] | None = None,
        ) -> list[tuple]:
            with store_read.snapshot(vault_root) as snapshot, snapshot.governed(
                principal=effective_principal(), purpose=purpose,
            ) as governed:
                edge_source = trusted_views.source(governed, "graph_edges")
                upper = "AND (e.source_path, e.rowid) <= (?, ?)" if through is not None else ""
                return governed.execute(
                    f"""
                    WITH endpoints AS (SELECT value FROM json_each(?)),
                         unowned AS (SELECT value FROM json_each(?))
                    SELECT e.source_path, e.rowid, {graph.EDGE_COLUMNS}
                    FROM {edge_source} AS e
                    JOIN {node_source} AS s ON s.node_key = e.src_key
                    JOIN {node_source} AS d ON d.node_key = e.dst_key
                    WHERE e.source_path IN (SELECT value FROM json_each(?))
                    AND s.path IN endpoints AND d.path IN endpoints
                    AND (e.source_path, e.rowid) > (?, ?) {upper}
                    AND (e.source_path IN unowned OR s.path IN unowned OR d.path IN unowned
                         OR EXISTS (SELECT 1 FROM released_edges AS r WHERE r.edge_key = e.edge_key))
                    ORDER BY e.source_path, e.rowid LIMIT ?
                    """, (endpoints, unowned_path_keys, authors, *after, *(through or ()), _BATCH),
                ).fetchall()

        def admitted_edge(row: dict[str, Any]) -> dict[str, Any] | None:
            author = str(row.get("source_path") or "")
            if author not in paths or author in view.interrupted or not view.allowed(author):
                return None
            source = view.node_path(str(row.get("src_key") or ""))
            target = view.node_path(str(row.get("dst_key") or ""))
            if source not in paths or target not in paths or source == target:
                return None
            served = view.edge(row)
            if served is None:
                return None
            # GraphView interprets candidates before the graph protocol's scope-status exclusion.
            if served.get("registry_status") in {"unregistered", "scope_violation"}:
                return None
            if any(view.node(str(served[field])) is None for field in ("src_key", "dst_key")):
                return None
            parent = view.parent(author)
            if parent is None:
                return None
            registry = parent.relations
            definition = registry.definition(str(served.get("relation_type") or ""))
            if definition is None:
                return None
            instance = "core" if definition.core else str(parent.instance_id)
            profile_key = str(parent.instance_id)
            if profile_key not in profiles:
                profiles[profile_key] = traversal_profiles.load_profiles(
                    vault_root, registry=registry,
                ).resolve(None)
            if not traversal_profiles.relation_allowed(profiles[profile_key], definition):
                return None
            return {
                **served, "src_key": paths[source], "dst_key": paths[target],
                "relation_identity": {"instance": instance, "definition_key": definition.key},
            }

        def raw_edges() -> Iterator[tuple[str, bool, int, dict[str, Any]]]:
            nonlocal edge_after
            if not edge_coverage:
                return
            admitted_authors = json.dumps([author for author in authors if author not in view.interrupted])
            endpoints = json.dumps(list(paths)) if store_nodes else ""
            while not expired("inspection_edges"):
                if store_nodes:
                    rows = store_edge_rows(edge_after, endpoints=endpoints, authors=admitted_authors)
                else:
                    rows = conn.execute(
                        f"SELECT source_path, rowid, {graph.edge_columns('')} FROM {edge_table} "
                        "WHERE source_path IN (SELECT value FROM json_each(?)) "
                        "AND (source_path, rowid) > (?, ?) ORDER BY source_path, rowid LIMIT ?",
                        (admitted_authors, *edge_after, _BATCH),
                    ).fetchall()
                if not rows:
                    return
                for author, position, *columns in rows:
                    edge_after = str(author), int(position)
                    if expired("inspection_edges"):
                        return
                    if author not in paths or not view.allowed(str(author)):
                        continue
                    edge = graph._edge_row_to_dict(columns)
                    if author not in changed or graph._is_stored_relationship(edge):
                        yield str(author), True, int(position), edge

        def replacement_edges() -> Iterator[tuple[str, bool, int, dict[str, Any]]]:
            for author in sorted(changed):
                for position, edge in enumerate(changed[author]):
                    if expired("inspection_edges"):
                        return
                    yield author, False, position, edge

        with cut_at_the_deadline("inspection_edges"):
            for author, stored_row, position, raw in merge(
                raw_edges(), replacement_edges(), key=lambda row: row[:3],
            ):
                if expired("inspection_edges"):
                    break
                edge = admitted_edge(raw)
                if edge is not None and observed_edges == edge_limit:
                    stop("inspection_edges", "work_limit", edge_limit)
                    break
                if stored_row:
                    observed_after = author, position
                else:
                    observed_replacements[author] = position + 1
                if edge is not None:
                    observed_edges += 1
                    result["counts"]["observed_edges"] = observed_edges
                    degrees[str(edge["dst_key"])] += 1

        kept_back = _DELIVERY_SECONDS
        selected = sorted(degrees, key=lambda key: (-degrees[key], key))[:max_nodes]
        selected_nodes = drawn_file_nodes(conn, node_source, selected) if selected and not expired("drawing") else {}
        for key in selected:
            if expired("drawing"):
                break
            row = selected_nodes.get(key)
            if row is None:
                continue
            path, title, source_hash, identity, page_type, origin_date, updated_date = row
            result["nodes"].append({
                "node_key": key, "kind": "file", "path": path,
                "title": str(graph._served(path, title) or "")[:240],
                "source_hash": source_hash,
                "incoming_edges": degrees[key] if edge_coverage else None,
                "memory_ref": memory_refs.memory_ref(identity) if identity else None,
                "page_type": page_type, "origin_date": origin_date, "updated_date": updated_date,
            })
        chosen_paths = [str(node["path"]) for node in result["nodes"]]
        chosen_keys = {str(node["node_key"]) for node in result["nodes"]}
        draw_candidates = 0

        def draw(raw: dict[str, Any]) -> None:
            nonlocal draw_candidates
            edge = admitted_edge(raw)
            if edge is None or edge["src_key"] not in chosen_keys or edge["dst_key"] not in chosen_keys:
                return
            draw_candidates += 1
            if len(result["edges"]) == max_edges:
                return
            identity = edge["relation_identity"]
            registry = view.registry_for(str(edge["source_path"]))
            definition = registry.definition(str(identity["definition_key"]))
            assert definition is not None
            result["edges"].append({
                "edge_key": edge["edge_key"], "src_key": edge["src_key"],
                "dst_key": edge["dst_key"], "relation_type": edge["relation_type"],
                "source_path": edge["source_path"], "relation_identity": identity,
            })
            vocabulary[(str(identity["instance"]), definition.key)] = {
                **identity, "description": definition.description[:1000],
                "family": definition.family, "direction": definition.direction,
                "presentation_role": definition.presentation_role,
            }

        # The draw query excludes endpoints outside the selected page set, including unit parents.
        def drawing_rows() -> Iterator[tuple[str, bool, int, dict[str, Any]]]:
            encoded_paths = json.dumps(chosen_paths)
            encoded_authors = json.dumps([author for author in authors if author not in view.interrupted])
            cursor = ("", 0)
            while not expired("drawing"):
                if store_nodes:
                    rows = store_edge_rows(
                        cursor, endpoints=encoded_paths, authors=encoded_authors, through=observed_after,
                    )
                else:
                    rows = conn.execute(
                        f"SELECT e.source_path, e.rowid, {graph.EDGE_COLUMNS} FROM {edge_table} e "
                        f"JOIN {node_source} s ON s.node_key = e.src_key "
                        f"JOIN {node_source} d ON d.node_key = e.dst_key "
                        "WHERE s.path IN (SELECT value FROM json_each(?)) "
                        "AND d.path IN (SELECT value FROM json_each(?)) "
                        "AND e.source_path IN (SELECT value FROM json_each(?)) "
                        "AND (e.source_path, e.rowid) > (?, ?) "
                        "AND (e.source_path, e.rowid) <= (?, ?) "
                        "ORDER BY e.source_path, e.rowid LIMIT ?",
                        (encoded_paths, encoded_paths, encoded_authors, *cursor, *observed_after, _BATCH),
                    ).fetchall()
                if not rows:
                    break
                for author, position, *columns in rows:
                    cursor = str(author), int(position)
                    edge = graph._edge_row_to_dict(columns)
                    if author not in changed or graph._is_stored_relationship(edge):
                        yield str(author), True, int(position), edge

        def drawing_replacements() -> Iterator[tuple[str, bool, int, dict[str, Any]]]:
            for author in sorted(changed):
                for position, edge in enumerate(changed[author][:observed_replacements.get(author, 0)]):
                    yield author, False, position, edge

        if chosen_paths and not expired("drawing"):
            # Both streams keep author order before the cap, including authors with no stored row.
            for _author, _stored_row, _position, raw in merge(
                drawing_rows(), drawing_replacements(), key=lambda row: row[:3],
            ):
                if expired("drawing"):
                    break
                draw(raw)
                if draw_candidates > max_edges:
                    break
        if view.unavailable:
            stop("inspection", "selected_interpretation_unavailable", None)
        for reason in sorted(set(view.interrupted.values())):
            limit = {"source_work_limit": _SOURCE_BYTES, "summary_work_limit": _SUMMARY_BYTES,
                     "preparation_work_limit": _PREPARATION_BYTES}.get(reason)
            stop("inspection_edges", reason, limit)
        if resolver is not None and (checkpoint != current_checkpoint() or resolver_patched()):
            # Publishers can advance shared topology during a read; withhold mixed edges, retain partial pages.
            stop("inspection_edges", "resolver_checkpoint_changed", None)
            result["edges"] = []
            for node in result["nodes"]:
                node["incoming_edges"] = None
        complete = not result["truncation"]
        if len(degrees) > max_nodes:
            stop("output_nodes", "drawing_limit", max_nodes)
        if observed_edges > len(result["edges"]):
            stop("output_edges", "drawing_limit" if draw_candidates > max_edges
                 else "endpoints_not_drawn", max_edges if draw_candidates > max_edges else None)
        result["state"] = "complete" if complete else "partial"
        result["ranking_complete"] = complete
        result["counts"].update({
            "eligible_nodes": len(degrees) if complete else None,
            "eligible_edges": observed_edges if complete else None,
            "observed_nodes": len(degrees), "observed_edges": observed_edges,
        })
    except TimeoutError:
        stop("inspection", "deadline", seconds)
        result["state"] = "partial"
        result["ranking_complete"] = False
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
            raise
        stop("inspection", "deadline", seconds)
        result["state"] = "partial"
        result["ranking_complete"] = False
    finally:
        conn.set_progress_handler(None, 0)
        conn.close()
    if restricted_store_read and any(item["reason"] == "deadline" for item in result["truncation"]):
        raise graph.graph_deadline_error()
    if not result["ranking_complete"]:
        result["counts"]["eligible_nodes"] = None
        result["counts"]["eligible_edges"] = None
        for node in result["nodes"]:
            node["incoming_edges"] = None
    # Interrupted SQL reaches the same disclosure guard and truthful drawn counts.
    guarded = egress.guard_graph_context(vault_root, result, purpose=purpose)
    result.update(guarded)
    drawn_meanings = {(e["relation_identity"]["instance"], e["relation_identity"]["definition_key"])
                     for e in result["edges"]}
    result["vocabulary"] = [vocabulary[key] for key in sorted(drawn_meanings)]
    result["counts"]["drawn_nodes"] = len(result["nodes"])
    result["counts"]["drawn_edges"] = len(result["edges"])
    return result
