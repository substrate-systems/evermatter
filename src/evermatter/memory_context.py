"""Bounded reasoning context assembled from canonical Markdown and derived indexes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from . import (
    capabilities,
    context_pack,
    epistemic_graph,
    get_page,
    memory_refs,
    note_types,
    page_log,
    source_corrections,
    vault,
)
from . import find as find_module
from .find_types import Hit, ParsedPage
from .governance import egress
from .graph_released import governed_reads

#: The newest changes of each page that a context shows; a read of the page gives the rest.
HISTORY_PER_PAGE = 10


def assemble_context(
    vault_root: Path,
    *,
    path: str | None = None,
    query: str | None = None,
    unit_ref: str | None = None,
    categories: list[str] | None = None,
    kinds: list[str] | None = None,
    depth: int = 1,
    relation_types: list[str] | None = None,
    node_types: list[str] | None = None,
    max_nodes: int = 40,
    max_edges: int = 80,
    traversal_profile: str | None = None,
    limit: int = 5,
    max_body_chars: int = 3000,
    entity_type_families: list[str] | None = None,
) -> dict[str, Any]:
    """Return a single bounded context envelope for one page or a query."""
    unit_controls = unit_ref is not None or bool(categories) or bool(kinds)
    if not path and not query and not unit_controls:
        raise ValueError(
            "INVALID_CONTEXT: provide `path`, `query`, `unit_ref`, `categories`, or `kinds`"
        )
    depth = max(0, min(int(depth), 5))
    max_nodes = max(1, min(int(max_nodes), 200))
    max_edges = max(0, min(int(max_edges), 400))
    limit = max(1, min(int(limit), 10))
    max_body_chars = max(500, min(int(max_body_chars), 6000))
    # A caller other than the owner gets a context assembled from the pages it
    # may see: seeds, packed pages and the neighbourhood are decided before
    # they are assembled, so nothing counted, ranked or packed rests on a
    # withheld page. The owner's assembly is unchanged (`keep` is None).
    keep = egress.restricted_release_filter(vault_root)
    # Whether the graph is current for this caller; `keep` filters what is read from it.
    reader = egress.visible_page_filter(vault_root)
    graph: dict[str, Any] | None = None
    if unit_controls:
        if path:
            path = _canonical_path(vault_root, path, keep)
        seed_keep = egress.unit_seed_parent_filter(vault_root)
        if unit_ref is not None and path:
            _validate_unit_parent_path(
                vault_root, unit_ref=unit_ref, path=path, keep=keep, seed_keep=seed_keep
            )
        # A restricted store caller reads the rows it is released, and a deadline cut refuses (D10).
        with governed_reads(vault_root) as governed:
            graph = epistemic_graph.graph_context(
                vault_root,
                path=path,
                query=query,
                unit_ref=unit_ref,
                categories=categories,
                kinds=kinds,
                depth=depth,
                relation_types=relation_types,
                node_types=node_types,
                entity_type_families=entity_type_families,
                max_nodes=max_nodes,
                max_edges=max_edges,
                traversal_profile=traversal_profile,
                keep=keep,
                seed_keep=seed_keep,
                reader=reader,
                governed=governed,
                refuse_deadline=governed,
            )
        if keep is not None:
            graph = egress.guard_graph_context(vault_root, graph)
        hits = _hits_for_graph_seeds(vault_root, graph, limit=limit)
    elif path or query:
        hits = _context_hits(vault_root, path=path, query=query, limit=limit, keep=keep)
    else:
        hits = []
    release = None
    if keep is not None:
        release = egress.annotate_hits(vault_root, hits, limit=limit)
        hits = release.hits
    pages = [
        page
        for hit in hits
        if (page := find_module._CACHE.get(vault_root / hit.path, vault_root)) is not None
    ]
    strip_for = egress.release_strip_resolver(vault_root)
    pack = context_pack.assemble_pack(
        vault_root,
        hits,
        max_hits=limit,
        max_neighbors=max_nodes,
        max_tension=min(max_edges, 20),
        strip_for=strip_for,
    )
    if release is not None:
        pack = egress.annotate_pack(pack, release, strip_for=strip_for) or pack
    ref_index = memory_refs.ReferenceIndex(vault_root)
    documents: list[dict[str, Any]] = []
    provenance: list[dict[str, Any]] = []
    supersession: list[dict[str, Any]] = []
    history: dict[str, list[dict[str, str]]] = {}
    keep_entries = egress.answered_entries(vault_root)
    truncation = list(pack.get("truncation", []))
    # Imported here: the readings reader loads the media stack, which a bare import must not.
    from . import media_readings

    # A restricted caller reads each reference field as a read of the page shows it: a hidden file reads as one that is gone.
    by_view = egress.stored_values_by_view(vault_root) if pages else None

    def named(page: Any, field: str) -> list[str]:
        value = page.frontmatter.get(field)
        if by_view is None:
            return _link_values(value)
        return [entry for entry in _link_values(by_view.frontmatter(field, value)) if not _no_visible_attachment(vault_root, entry)]

    for page in pages:
        prose = egress.text_by_view(
            vault_root, egress.prose_for_caller(vault_root, page.body, owner_path=page.rel_path))
        served = media_readings.served_body(prose, page.frontmatter)
        body, truncated = _bounded(prose if served is None else served, max_body_chars)
        document: dict[str, Any] = {
            "path": page.rel_path,
            "title": page.title,
            "type": page.listed_type,
            "status": page.status,
            "body": body,
        }
        if served is not None:
            document["readings_note"] = media_readings.LEFT_OUT
        if ref := ref_index.ref_for_path(page.rel_path):
            document["ref"] = ref
        if truncated:
            document["body_truncated"] = True
            truncation.append(f"body capped at {max_body_chars} characters: {page.rel_path}")
        documents.append(document)
        sources = named(page, "sources")
        evidence = []
        for field in ("evidence", "evidences", "evidence_paths", "evidence_file"):
            evidence.extend(named(page, field))
        provenance.append(
            {"path": page.rel_path, "sources": sources, "evidence": _dedupe(evidence)}
        )
        supersession.append(
            {
                "path": page.rel_path,
                "status": page.status,
                # Debt (K21): naming the field is sound; "a successor pointer means not current"
                # repeats here.
                "supersedes": named(page, "supersedes"),
                "superseded_by": named(page, "superseded_by"),
            }
        )
        page_history = vault.read_log_entries(vault_root, page.rel_path)
        if keep_entries is not None:
            page_history = keep_entries(page_history)
        if page_history:
            history[page.rel_path] = page_history[:HISTORY_PER_PAGE]
        if len(page_history) > HISTORY_PER_PAGE:
            call = capabilities.active_call_text("read_memory", {"path": page.rel_path, "include_history": True})
            truncation.append(f"history capped at {HISTORY_PER_PAGE} changes; {call} gives all of them")
    if documents and page_log.has_archives(vault_root):
        truncation.append(
            "history holds recent changes only; a read of one page with its history also gives the archived ones"
        )
    if graph is None:
        graph = _merge_graph_contexts(
            vault_root,
            pages,
            depth=depth,
            relation_types=relation_types,
            node_types=node_types,
            entity_type_families=entity_type_families,
            max_nodes=max_nodes,
            max_edges=max_edges,
            traversal_profile=traversal_profile,
            keep=keep,
            reader=reader,
        )
        if keep is not None:
            graph = egress.guard_graph_context(vault_root, graph)
    truncation.extend(str(item) for item in graph.get("truncation", []))
    resolved_seed_path = hits[0].path if path and hits else path
    seed: dict[str, Any] = {"path": resolved_seed_path, "query": query}
    if path:
        seed["ref"] = ref_index.ref_for_path(str(resolved_seed_path))
    # The entry filter can erase a withheld seed. A restricted caller gets
    # the same echo policy for a missing seed or an unproved graph.
    if unit_ref is not None and not (
        egress.caller_restricted(vault_root)
        and (graph.get("available") is not True or graph.get("unit_status") == "missing")
    ):
        seed["unit_ref"] = unit_ref
    if categories:
        seed["categories"] = list(categories)
    if kinds:
        seed["kinds"] = list(kinds)
    return {
        "available": bool(documents),
        "seed": seed,
        "documents": documents,
        "claims": pack.get("claims", {}),
        "semantic_blocks": pack.get("semantic_blocks", {}),
        "graph": graph,
        "provenance": provenance,
        "supersession": supersession,
        "history": history,
        "neighborhood": pack.get("neighborhood", []),
        "contradictions": pack.get("contradictions", {}),
        "truncation": _dedupe(truncation),
    }


def _canonical_path(vault_root: Path, path: str, keep: Any) -> str:
    """The page that speaks for `path`, refused exactly as a missing page when withheld."""
    try:
        canonical_path = get_page.get_page(vault_root, path=path).path
        # A corrected Source is answered by its replacement, as a page read is.
        canonical_path = source_corrections.speaking_path(vault_root, canonical_path)
    except get_page.GetError as exc:
        raise ValueError(f"{exc.code}: {exc.reason}") from exc
    except source_corrections.SourceCorrectionUnavailable:
        raise ValueError(
            f"NOT_FOUND: file does not exist: {get_page.missing_path_for(path)}"
        ) from None
    if keep is not None and not keep(canonical_path):
        raise ValueError(f"NOT_FOUND: file does not exist: {get_page.missing_path_for(path)}")
    return canonical_path


def _context_hits(
    vault_root: Path, *, path: str | None, query: str | None, limit: int, keep: Any = None
) -> list[Hit]:
    if path:
        canonical_path = _canonical_path(vault_root, path, keep)
        page = find_module._CACHE.get(vault_root / canonical_path, vault_root)
        if page is None:
            raise ValueError(f"NOT_FOUND: no readable page at {canonical_path}")
        return [_hit_for_page(page, note_types.Basis(vault_root))]
    return find_module.find(
        vault_root,
        query=query or "",
        # The same request-sized over-fetch `find` uses, so a withheld hit's
        # slot is backfilled rather than left short.
        limit=limit if keep is None else egress.pool_limit(limit),
        scope="kb",
        mode="hybrid",
        # No graph lane for a caller other than the owner: its hops follow
        # link resolution over the whole vault.
        graph=keep is None,
        rerank=False,
        prefer_compiled=True,
        prefer_active=True,
        prefer_used=False,
    )


def _hit_for_page(page: ParsedPage, type_basis: note_types.Basis) -> Hit:
    return Hit(
        path=page.rel_path,
        type=page.listed_type,
        scope=page.scope_under(type_basis),
        title=page.title,
        updated=page.updated,
        excerpt="",
        status=page.status,
        superseded_by=page.superseded_by,
    )


def _hits_for_graph_seeds(
    vault_root: Path, graph: dict[str, Any], *, limit: int
) -> list[Hit]:
    hits: list[Hit] = []
    paths: set[str] = set()
    type_basis = note_types.Basis(vault_root)
    for seed in graph.get("seeds", []):
        rel = str(seed.get("path") or "")
        if not rel or rel in paths:
            continue
        paths.add(rel)
        page = find_module._CACHE.get(vault_root / rel, vault_root)
        if page is not None:
            hits.append(_hit_for_page(page, type_basis))
        if len(hits) >= limit:
            break
    return hits


def _validate_unit_parent_path(
    vault_root: Path,
    *,
    unit_ref: str,
    path: str,
    keep: Callable[[str], bool] | None = None,
    seed_keep: Callable[[str], bool] | None = None,
) -> None:
    parent_paths, work_exhausted = epistemic_graph.indexed_unit_parent_path_resolution(
        vault_root, unit_ref, keep=keep, seed_keep=seed_keep
    )
    if work_exhausted:
        raise ValueError(
            "INVALID_CONTEXT: unit_ref parent validation work capped at "
            f"{epistemic_graph.UNIT_PARENT_REF_MAX_CANDIDATES}; cannot verify path"
        )
    if parent_paths and path not in parent_paths:
        raise ValueError(
            "INVALID_CONTEXT: unit_ref parent "
            f"{', '.join(parent_paths)} does not match path {path}"
        )


def _merge_graph_contexts(
    vault_root: Path,
    pages: list[ParsedPage],
    *,
    depth: int,
    relation_types: list[str] | None,
    node_types: list[str] | None,
    max_nodes: int,
    max_edges: int,
    traversal_profile: str | None = None,
    keep: Any = None,
    reader: Any = None,
    entity_type_families: list[str] | None = None,
) -> dict[str, Any]:
    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}
    seeds: dict[str, dict[str, Any]] = {}
    warnings: list[Any] = []
    truncation: list[str] = []
    dropped_nodes = 0
    dropped_edges = 0
    available = False
    resolved_profile: dict[str, Any] | None = None
    registry_metadata: dict[str, Any] | None = None
    included_families: set[str] = set()
    excluded = {"profile": 0, "scope_violation": 0, "unregistered": 0}
    with governed_reads(vault_root) as governed:
        contexts = [
            epistemic_graph.graph_context(
                vault_root,
                path=page.rel_path,
                depth=depth,
                relation_types=relation_types,
                node_types=node_types,
                entity_type_families=entity_type_families,
                max_nodes=max_nodes,
                max_edges=max_edges,
                traversal_profile=traversal_profile,
                keep=keep,
                reader=reader,
                governed=governed,
                refuse_deadline=governed,
            )
            for page in pages
        ]
    for context in contexts:
        if not context.get("available"):
            warnings.append(str(context.get("reason") or "graph unavailable"))
            continue
        available = True
        resolved_profile = resolved_profile or context.get("profile")
        registry_metadata = registry_metadata or context.get("registry")
        included_families.update(context.get("included_relation_families", []))
        for key in excluded:
            excluded[key] += int(context.get("excluded", {}).get(key, 0))
        for seed in context.get("seeds", []):
            seeds.setdefault(seed["node_key"], seed)
        for node in context.get("nodes", []):
            key = node["node_key"]
            if key in nodes:
                continue
            if len(nodes) < max_nodes:
                nodes[key] = node
            else:
                dropped_nodes += 1
        for edge in context.get("edges", []):
            key = edge["edge_key"]
            if key in edges:
                continue
            if len(edges) < max_edges:
                edges[key] = edge
            else:
                dropped_edges += 1
        truncation.extend(str(item) for item in context.get("truncation", []))
        warnings.extend(context.get("warnings", []))
    if dropped_nodes:
        truncation.append(f"merged nodes capped at {max_nodes} ({dropped_nodes} more not shown)")
    if dropped_edges:
        truncation.append(f"merged edges capped at {max_edges} ({dropped_edges} more not shown)")
    return {
        "available": available,
        "reason": None if available else (warnings[0] if warnings else "no graph seeds"),
        "seeds": list(seeds.values()),
        "nodes": list(nodes.values()),
        "edges": list(edges.values()),
        "truncation": _dedupe(truncation),
        "warnings": _dedupe(warnings),
        "profile": resolved_profile,
        "registry": registry_metadata,
        "included_relation_families": sorted(included_families),
        "excluded": excluded,
    }


def _bounded(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    marker = "\n\n[truncated]"
    return text[: max(0, limit - len(marker))].rstrip() + marker, True


def _no_visible_attachment(vault_root: Path, entry: str) -> bool:
    """Whether `entry` is the path of a file other than a page, and the bound caller sees no such file or archived original.

    The release gate drops the path of a hidden file and keeps that of a file that is gone, so both are left out here.
    """
    from . import originals
    from .governance import egress
    from .kbdir import managed_join
    from .vault_store import read as store_read

    path = entry.split("#", 1)[0]
    if "/" not in path or "://" in path or PurePosixPath(path).suffix.lower() in ("", ".md"):
        return False
    return not any(
        (store_read.holds_file(vault_root, place) or originals.available(vault_root, place))
        and not egress.write_target_withheld(vault_root, place)
        for place in (path, managed_join(path))
    )


def _link_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return _dedupe(item for child in value for item in _link_values(child))
    if isinstance(value, dict):
        return _dedupe(item for child in value.values() for item in _link_values(child))
    raw = str(value).strip()
    if raw.startswith("[[") and raw.endswith("]]"):
        raw = raw[2:-2].split("|", 1)[0]
    return [raw] if raw else []


def _dedupe(values) -> list:
    out: list[Any] = []
    for value in values:
        if value not in out:
            out.append(value)
    return out
