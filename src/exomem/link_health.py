"""Link-health counts over one published graph snapshot.

The census's `links` section answers "how well is this vault interlinked?" with integers and the ratios
derived from them: how many links resolve, how many do not and why, how many links each page carries, how
many pages nothing links to. It reads the graph sidecar the census already holds open (`graph_nodes`,
`graph_edges`, `graph_dependencies`), parses no Markdown, builds no index and writes nothing.

What a link pair is. The sidecar stores a resolved link as one edge per source page and target page, and an
authored target as one dependency row per source page and spelling. It keeps no per-occurrence count, so the
census counts distinct link pairs, never occurrences: writing `[[Beta]]` three times on one page is one pair.
`UNIT_MEANING` and `STATE_MEANINGS` define the unit and the four states once; the section returns both beside
the counts. A link from a page to itself is not counted.

How a state is read. The graph decides what resolved: a pair is resolved when an edge joins the two pages in
the census view. A spelling with no such edge is explained by the product's own selector over the view's
pages (`vault.select_wikilink`), and a name that is a Records or Planning path has no graph node today.
Limit: the sidecar keeps one spelling for an edge, so a second spelling of the same target on one page that
only a later resolution stage resolves counts as a forward reference here. A link to a page outside the
managed tree counts as one too, because the sidecar indexes the managed tree only.

Memory follows the page count: the page facts and the selector's name maps hold one row per page, never a
page's text. Edges and dependencies stream in source order, one page's rows at a time. A count that cannot
be computed is reported as `unknown` with its reason, never as 0.
"""

from __future__ import annotations

import itertools
import operator
import sqlite3
import statistics
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from . import relation_registry, request_budget, vault
from .kbdir import managed_join, managed_splitter

#: What the census counts, returned in the section so a reader of the numbers sees the unit.
UNIT_MEANING = (
    "link pair: a resolved pair joins one source page to one target page; an unresolved pair is one "
    "source page and one authored spelling; repeats on one page count once"
)
#: What each state means. The one definition: the section returns it, and no other text restates it.
STATE_MEANINGS = {
    "resolved": "the graph holds an edge joining the source page to the target page",
    "ambiguous": "the spelling matches several pages in the view, and the graph kept no edge for it",
    "forward_reference": "the spelling names no page in the view: the target is not written yet, or lies outside the managed tree",
    "unresolved": "the spelling names one page in the view, or a Records or Planning path, and the graph holds no edge to it",
}
#: Forward-reference spellings listed in `keys` detail. A bound for a reader to scan; the total sits beside it.
FORWARD_REFERENCE_TOP = 25
#: Edge origins whose target a wikilink resolution chose, so the dependency table names their spelling.
#: Frontmatter and collection-link edges name their target outright.
_SPELLED_ORIGINS = frozenset({"wikilink", "markdown_relation", "semantic_relation"})
#: The indexer's own `derived_from` edges from a unit or block to its page: structure, never a link.
_STRUCTURAL_ORIGINS = ("semantic_unit", "semantic_block")
_FILE_PREFIX = "file:"
_NO_ROLE = "no_role"
_NO_ANCHOR = "none"
_APPEND_ONLY = "append_only"
_OTHER_TREE = "other"


def unknown(reason: str) -> dict[str, str]:
    """A count that could not be computed: visibly unknown, never 0."""
    return {"state": "unknown", "reason": reason}


def share(count: int, of: int) -> dict[str, Any]:
    return {"count": count, "of": of, "share": round(count / of, 4) if of else None}


class _Matches(NamedTuple):
    """The selector's lookup tables: one row per indexed page, keyed as the resolver keys a page."""

    by_path: dict[str, list[vault.WikilinkCandidate]]
    stems: dict[str, list[vault.WikilinkCandidate]]
    titles: dict[str, list[vault.WikilinkCandidate]]

    def lookup(self, axis: str, key: str) -> vault.WikilinkMatches:
        # The axes are `wikilink_lookup_stages`' closed protocol: path, stem and title.
        table = {"path": self.by_path, "stem": self.stems, "title": self.titles}[axis]
        return vault.WikilinkMatches(tuple(table.get(key, ())), True)


class _Tally:
    """What the walk over source pages has counted so far; it holds one row per page, never per link pair."""

    def __init__(self) -> None:
        self.inbound: set[str] = set()
        # source page -> [resolved, written, derived] counts of its link pairs
        self.outbound: dict[str, list[int]] = {}
        self.states = Counter[str]()
        self.unresolved_reasons = Counter[str]()
        self.forward: Counter[str] = Counter()
        self.resolved = 0

    def add_source(
        self,
        vault_root: Path,
        source: str,
        edge_rows: Sequence[tuple[Any, ...]],
        dependency_rows: Sequence[tuple[Any, ...]],
        admitted: set[str],
        matches: _Matches,
    ) -> None:
        # target page -> origins of the edges that join it
        reached: dict[str, set[str]] = {}
        # spellings the graph kept for an edge to a page in view
        kept_raw: set[str] = set()
        # targets of frontmatter or collection-link edges that the view does not reach
        edge_named: set[str] = set()
        for _source, dst_page_key, origin, raw_target in edge_rows:
            if not dst_page_key.startswith(_FILE_PREFIX):
                continue
            target = dst_page_key[len(_FILE_PREFIX) :]
            if target in admitted:
                if raw_target and origin in _SPELLED_ORIGINS:
                    kept_raw.add(raw_target)
                if target != source:
                    reached.setdefault(target, set()).add(origin)
            elif origin not in _SPELLED_ORIGINS:
                edge_named.add(vault.wikilink_page_key(target))
        kept_spellings = {_page_part(raw) for raw in kept_raw}
        written = sum(
            bool(origins & relation_registry.WRITTEN_ORIGINS) for origins in reached.values()
        )
        derived = sum(
            bool(origins - relation_registry.WRITTEN_ORIGINS) for origins in reached.values()
        )
        self.inbound.update(reached)
        if source in admitted:
            self.outbound[source] = [len(reached), written, derived]
        self.resolved += len(reached)
        spellings = {_page_part(raw) for _source, raw in dependency_rows} | edge_named
        for spelling in sorted(spellings - kept_spellings - {""}):
            outcome = vault.select_wikilink(spelling, matches.lookup)
            if outcome.status == "ambiguous":
                self.states["ambiguous"] += 1
            elif outcome.status == "resolved":
                target = outcome.candidate.path if outcome.candidate is not None else None
                if target != source and target not in reached:
                    self.states["unresolved"] += 1
                    self.unresolved_reasons["page_not_reached"] += 1
            elif _structured_layer(vault_root, spelling):
                self.states["unresolved"] += 1
                self.unresolved_reasons["structured_layer"] += 1
            else:
                self.states["forward_reference"] += 1
                self.forward[spelling] += 1


def measure(
    vault_root: Path,
    connection: sqlite3.Connection,
    pages: Mapping[str, Any],
    *,
    author_ok: Callable[[str], bool],
    generation: int | None,
    detail: str,
    duplicate_facts: bool,
    whole: bool,
) -> dict[str, Any]:
    """The `links` section for the census view of one snapshot.

    `pages` maps a path to the census's page facts (`path`, `page_type`, `tags`, `admitted`); a page counts
    when the view admits it. `author_ok` says whether the view admits a page that authors an edge.
    `generation` is the graph generation read, or None where the census withholds it.
    """
    under = managed_splitter()
    population = sorted(
        path for path, page in pages.items() if page.admitted and under(path) is not None
    )
    matches = _name_maps(connection, pages)
    roles = _role_labels(vault_root, pages, population)
    anchors = _anchor_labels(vault_root, pages, population)

    admitted = {path for path, page in pages.items() if page.admitted}
    tally = _Tally()
    for source, edge_rows, dependency_rows in _by_source(connection, author_ok):
        request_budget.checkpoint()
        tally.add_source(vault_root, source, edge_rows, dependency_rows, admitted, matches)
    states, reasons = tally.states, tally.unresolved_reasons

    total = tally.resolved + sum(states.values())
    section: dict[str, Any] = {
        "source": "graph sidecar: graph_nodes, graph_edges, graph_dependencies",
        "graph_generation": generation,
        "unit": UNIT_MEANING,
        "states": STATE_MEANINGS,
        "link_pairs": {
            "total": total,
            "resolved": tally.resolved,
            "resolved_by_alias": unknown(
                "the stored edge does not record which resolution stage chose its target"
            ),
            "ambiguous": states["ambiguous"],
            "forward_reference": states["forward_reference"],
            "unresolved": states["unresolved"],
            "unresolved_reasons": {
                "page_not_reached": reasons["page_not_reached"],
                "structured_layer": reasons["structured_layer"],
            },
        },
        "forward_references": _forward_references(tally.forward, detail),
        "page_classes": _page_classes(roles, anchors, population, tally.outbound, tally.inbound),
        "entity_pages": _entity_pages(anchors, population, tally.inbound),
        "collection_manifests": _manifests(vault_root, pages, tally.inbound),
        "duplicate_facts": _duplicate_facts(
            vault_root, connection, population, requested=duplicate_facts, whole=whole
        ),
    }
    return section


# ---------------------------------------------------------------------------
# Reading the snapshot
# ---------------------------------------------------------------------------


def _name_maps(connection: sqlite3.Connection, pages: Mapping[str, Any]) -> _Matches:
    """The selector's tables over the pages the view admits, so a withheld page never explains a link."""
    by_path: dict[str, list[vault.WikilinkCandidate]] = {}
    stems: dict[str, list[vault.WikilinkCandidate]] = {}
    titles: dict[str, list[vault.WikilinkCandidate]] = {}
    for path, title in connection.execute(
        "SELECT path, title FROM graph_nodes WHERE kind = 'file'"
    ):
        if path not in pages or not pages[path].admitted:
            continue
        path_key, stem, title_key = vault.wikilink_keys(path, title)
        candidate = vault.WikilinkCandidate(path, title_key, title)
        by_path.setdefault(path_key, []).append(candidate)
        stems.setdefault(stem, []).append(candidate)
        if title_key is not None:
            titles.setdefault(title_key, []).append(candidate)
    return _Matches(by_path, stems, titles)


def _by_source(
    connection: sqlite3.Connection, author_ok: Callable[[str], bool]
) -> Iterator[tuple[str, list[tuple[Any, ...]], list[tuple[Any, ...]]]]:
    """Each page that authors an edge or names a target, with its edge rows and dependency rows.

    Both reads stream in source order (an index serves each), so one page's rows are in memory at a time.
    """
    edges = itertools.groupby(
        connection.execute(
            "SELECT source_path, dst_page_key, origin, raw_target FROM graph_edges "
            "WHERE origin NOT IN (?, ?) ORDER BY source_path",
            _STRUCTURAL_ORIGINS,
        ),
        key=operator.itemgetter(0),
    )
    dependencies = itertools.groupby(
        connection.execute(
            "SELECT DISTINCT source_path, raw_target FROM graph_dependencies ORDER BY source_path"
        ),
        key=operator.itemgetter(0),
    )
    next_edges = next(edges, None)
    next_dependencies = next(dependencies, None)
    while next_edges is not None or next_dependencies is not None:
        # SQLite's default text order is byte order, which for UTF-8 is Python's code point order.
        source = min(group[0] for group in (next_edges, next_dependencies) if group is not None)
        edge_rows: list[tuple[Any, ...]] = []
        dependency_rows: list[tuple[Any, ...]] = []
        if next_edges is not None and next_edges[0] == source:
            edge_rows = list(next_edges[1])
            next_edges = next(edges, None)
        if next_dependencies is not None and next_dependencies[0] == source:
            dependency_rows = list(next_dependencies[1])
            next_dependencies = next(dependencies, None)
        if author_ok(source):
            yield source, edge_rows, dependency_rows


def _page_part(raw_target: str) -> str:
    """The page a link names, as resolution keys it: no anchor, label, `.md` or edge slashes."""
    return vault.wikilink_page_key(vault.split_wikilink_target(raw_target)[0])


def _structured_layer(vault_root: Path, spelling: str) -> bool:
    from . import recall_policy

    return any(
        recall_policy.is_structured_only_path(vault_root, candidate)
        for candidate in (spelling, managed_join(spelling))
    )


# ---------------------------------------------------------------------------
# Reductions
# ---------------------------------------------------------------------------


def _forward_references(forward: Counter[str], detail: str) -> dict[str, Any]:
    section: dict[str, Any] = {
        "link_pairs": sum(forward.values()),
        "distinct_spellings": len(forward),
        "top_limit": FORWARD_REFERENCE_TOP,
        "top": None,
        "top_note": "spellings name vault content; ask for detail=keys to list them",
    }
    if detail == "keys":
        ranked = sorted(forward.items(), key=lambda item: (-item[1], item[0]))
        section["top"] = [
            {"spelling": spelling, "referrer_pages": count}
            for spelling, count in ranked[:FORWARD_REFERENCE_TOP]
        ]
        section["top_note"] = (
            "referrer_pages is the number of distinct pages that write the spelling"
        )
    return section


def _spread(values: list[int]) -> dict[str, Any]:
    return {
        "mean": round(statistics.fmean(values), 4),
        "median": statistics.median(values),
        "share_none": share(sum(value == 0 for value in values), len(values)),
    }


class _Unreadable(Exception):
    """A registry that decides a page class could not be read; the dimension is reported unknown."""


Labels = dict[str, str] | _Unreadable


def _page_classes(
    roles: Labels,
    anchors: Labels,
    population: list[str],
    outbound: Mapping[str, list[int]],
    inbound: set[str],
) -> dict[str, Any]:
    """Per-class link counts, each class dimension a partition of the managed-tree pages."""
    trees: Labels = {
        path: _APPEND_ONLY if vault.in_append_only_tree(path) is not None else _OTHER_TREE
        for path in population
    }
    result: dict[str, Any] = {}
    for dimension, assigned in (
        ("note_type_role", roles),
        ("anchor_kind", anchors),
        ("tree", trees),
    ):
        if isinstance(assigned, _Unreadable):
            result[dimension] = unknown(str(assigned))
            continue
        groups: dict[str, list[str]] = {}
        for path in population:
            groups.setdefault(assigned[path], []).append(path)
        result[dimension] = {
            label: _class_counts(groups[label], outbound, inbound) for label in sorted(groups)
        }
    return result


def _class_counts(
    members: list[str], outbound: Mapping[str, list[int]], inbound: set[str]
) -> dict[str, Any]:
    counts = [outbound.get(path, (0, 0, 0)) for path in members]
    return {
        "pages": len(members),
        "resolved_link_pairs": _spread([row[0] for row in counts]),
        "written_link_pairs": _spread([row[1] for row in counts]),
        "derived_link_pairs": _spread([row[2] for row in counts]),
        "orphans": share(sum(path not in inbound for path in members), len(members)),
        "isolated": share(
            sum(path not in inbound and not outbound.get(path, (0,))[0] for path in members),
            len(members),
        ),
    }


def _role_labels(vault_root: Path, pages: Mapping[str, Any], population: list[str]) -> Labels:
    from . import note_types

    try:
        basis = note_types.Basis(vault_root).reading()
        labels = {}
        for path in population:
            note_type = basis.resolve(pages[path].page_type).note_type
            labels[path] = note_type.role if note_type is not None and note_type.role else _NO_ROLE
        return labels
    except Exception as error:  # noqa: BLE001 - a registry that cannot load leaves one dimension unknown
        return _Unreadable(f"the note-type registry could not be read ({type(error).__name__})")


def _anchor_labels(vault_root: Path, pages: Mapping[str, Any], population: list[str]) -> Labels:
    from . import activation_conventions, working_set_index

    try:
        conventions = activation_conventions.load_conventions(vault_root).conventions
        return {
            path: working_set_index.page_anchor_kind(
                path,
                page_type=pages[path].page_type,
                tags=pages[path].tags,
                conventions=conventions,
            )
            or _NO_ANCHOR
            for path in population
        }
    except Exception as error:  # noqa: BLE001 - a registry that cannot load leaves one dimension unknown
        return _Unreadable(f"the anchor conventions could not be read ({type(error).__name__})")


def _entity_pages(anchors: Labels, population: list[str], inbound: set[str]) -> dict[str, Any]:
    """Entity pages and how many a link reaches: the pages recall's backlink lane can start from."""
    from . import working_set_index

    if isinstance(anchors, _Unreadable):
        return unknown(str(anchors))
    # Recall's backlink lane starts from activation's entity anchor kind, not from the note-type role, so the
    # census counts the same pages; `page_classes` keeps the role classes for the per-class link counts.
    entities = [
        path for path in population if anchors[path] == working_set_index.ENTITY_ANCHOR_KIND
    ]
    return {
        "scope": "pages whose activation anchor kind is entity, the pages recall's backlink lane starts from",
        "pages": len(entities),
        "with_inbound": share(sum(path in inbound for path in entities), len(entities)),
    }


def _manifests(vault_root: Path, pages: Mapping[str, Any], inbound: set[str]) -> dict[str, Any]:
    """Collection manifests that are graph nodes, and how many of them a link reaches."""
    from . import recall_policy
    from .structured_collections import MANIFEST_FILENAME

    manifests = [
        path
        for path, page in pages.items()
        if page.admitted
        and path.rpartition("/")[2] == MANIFEST_FILENAME
        and recall_policy.is_structured_only_path(vault_root, path)
    ]
    return {
        "scope": "collection manifests that are graph nodes in this view",
        "manifests": len(manifests),
        "with_inbound": share(sum(path in inbound for path in manifests), len(manifests)),
    }


def _duplicate_facts(
    vault_root: Path,
    connection: sqlite3.Connection,
    population: list[str],
    *,
    requested: bool,
    whole: bool,
) -> dict[str, Any]:
    """Duplicate-fact candidates over the pages a Records row links, or why they cannot be counted.

    Counts only: candidates, the pages that hold one, and the pages a row cites. No rate is derived, so no
    denominator is chosen for a reader.
    """
    if not requested:
        return unknown("this caller did not ask for the scan, which reads the collection store")
    if not whole:
        return unknown(
            "the view is narrower than the vault, and the scan reads every page a row links"
        )
    from . import duplicate_facts, memory_refs, page_citations

    try:
        if not page_citations.applies(vault_root):
            return {
                "state": "measured",
                "pages_cited": 0,
                "candidates": 0,
                "note": "no collection store",
            }
        if not duplicate_facts.indexes_ready(vault_root):
            return unknown(
                "the collection store cannot be read, or its link indexes are still building"
            )
        keep = set(population)
        cited = candidates = pages_with = incomplete = unreadable = 0
        # One row per page, as the page facts are; the probe then reads the store once per batch, not per page.
        linked_pages: list[tuple[str, str]] = []
        for path, exomem_id in connection.execute(
            "SELECT path, exomem_id FROM graph_nodes WHERE kind = 'file' AND exomem_id IS NOT NULL"
        ):
            identity = memory_refs.normalize_id(exomem_id)
            if path in keep and identity is not None:
                linked_pages.append((path, memory_refs.memory_ref(identity)))
        for start in range(0, len(linked_pages), duplicate_facts.PROBE_BATCH):
            request_budget.checkpoint()
            batch = linked_pages[start : start + duplicate_facts.PROBE_BATCH]
            linked = duplicate_facts.cited_refs(vault_root, [ref for _path, ref in batch])
            if linked is None:
                unreadable += len(batch)
                continue
            for path, ref in batch:
                if ref not in linked:
                    continue
                request_budget.checkpoint()
                cited += 1
                found = duplicate_facts.candidates(vault_root, path, ref)
                if found is None:
                    unreadable += 1
                    continue
                candidates += len(found.items)
                pages_with += bool(found.items)
                incomplete += not found.complete
    except Exception as error:  # noqa: BLE001 - an optional scan must not fail the census
        return unknown(f"the scan could not run ({type(error).__name__})")
    return {
        "state": "partial" if unreadable else "measured",
        "pages_cited": cited,
        "pages_with_candidates": pages_with,
        "candidates": candidates,
        "pages_compared_on_a_partial_row_set": incomplete,
        "pages_unreadable": unreadable,
    }
