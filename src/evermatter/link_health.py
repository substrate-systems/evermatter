"""Link-health counts over one published graph snapshot.

The census's `links` section answers "how well is this vault interlinked?" with integers and the ratios
derived from them: how many links resolve, how many do not and why, how many links each page carries, how
many pages nothing links to. It reads the graph snapshot the census already holds open (`graph_nodes`,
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

from . import epistemic_graph, prior_claims, relation_registry, request_budget, vault
from .governance import trusted_views
from .graph_released import Released
from .kbdir import managed_join, managed_splitter

#: What the census counts, returned in the section so a reader of the numbers sees the unit.
UNIT_MEANING = (
    "link pair: a resolved pair joins one source page to one target page. A pair without a resolved "
    "edge is one source page and one authored spelling. Repeats on one page count once."
)
#: What each state means. The one definition: the section returns it, and no other text restates it.
STATE_MEANINGS = {
    "resolved": "the graph holds an edge joining the source page to the target page",
    "ambiguous": "the spelling matches several pages in the view, and the graph kept no edge for it",
    "forward_reference": "the spelling matches no page in the view and uses no Records or Planning path",
    "unresolved": "the spelling names one page in the view, or a Records or Planning path, and the graph holds no edge to it",
}
#: Forward-reference spellings listed in `keys` detail. A bound for a reader to scan; the total sits beside it.
FORWARD_REFERENCE_TOP = 25
#: Edge origins whose target a wikilink resolution always chose, so the dependency table names their spelling.
#: A frontmatter edge keeps the spelling of a wikilink and none of a plain path; a collection link has none.
_SPELLED_ORIGINS = frozenset({"wikilink", "markdown_relation", "semantic_relation"})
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
    claims: prior_claims.PriorClaims

    def lookup(self, axis: str, key: str) -> vault.WikilinkMatches:
        # The axes are `wikilink_lookup_stages`' closed protocol: path, stem and title.
        table = {"path": self.by_path, "stem": self.stems, "title": self.titles}[axis]
        found = {candidate.path: candidate for candidate in table.get(key, ())}
        if not (found and axis == "path"):
            # A page that was merged counts for the page that it was merged into (`vault.stage_candidates`).
            for page in self.claims.merged_named(axis, key):
                for candidate in self.by_path.get(vault.wikilink_keys(page, None)[0], ()):
                    found.setdefault(candidate.path, candidate)
        return vault.WikilinkMatches(tuple(found.values()), True)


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
        # targets of plain frontmatter paths or collection-link edges that the view does not reach
        edge_named: set[str] = set()
        for _source, dst_page_key, origin, raw_target in edge_rows:
            if not dst_page_key.startswith(_FILE_PREFIX):
                continue
            target = dst_page_key[len(_FILE_PREFIX) :]
            if target in admitted:
                if raw_target:
                    kept_raw.add(raw_target)
                if target != source:
                    reached.setdefault(target, set()).add(origin)
            elif (
                origin in relation_registry.WRITTEN_ORIGINS and origin not in _SPELLED_ORIGINS and not raw_target
            ):
                # A derived edge names nothing the page wrote, and its withheld target stays unnamed.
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
    detail: str,
    released: Released | None = None,
) -> dict[str, Any]:
    """The `links` section for the census view of one snapshot.

    `pages` maps a path to the census's page facts (`path`, `page_type`, `tags`, `admitted`); a page counts
    when the view admits it. `author_ok` says whether the view admits a page that authors an edge. With
    `released`, the statements read only the rows that a restricted store caller is released.
    """
    under = managed_splitter()
    population = sorted(
        path for path, page in pages.items() if page.admitted and under(path) is not None
    )
    matches = _name_maps(vault_root, connection, pages, released)
    roles = _role_labels(vault_root, pages, population)
    anchors = _anchor_labels(vault_root, pages, population)

    admitted = {path for path, page in pages.items() if page.admitted}
    tally = _Tally()
    for source, edge_rows, dependency_rows in _by_source(connection, author_ok, released):
        request_budget.checkpoint()
        tally.add_source(vault_root, source, edge_rows, dependency_rows, admitted, matches)
    states, reasons = tally.states, tally.unresolved_reasons

    total = tally.resolved + sum(states.values())
    section: dict[str, Any] = {
        "source": "graph snapshot: graph_nodes, graph_edges, graph_dependencies",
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
    }
    return section


# ---------------------------------------------------------------------------
# Reading the snapshot
# ---------------------------------------------------------------------------


def _name_maps(
    vault_root: Path, connection: sqlite3.Connection, pages: Mapping[str, Any], released: Released | None,
) -> _Matches:
    """The selector's tables over the pages the view admits, so a withheld page never explains a link."""
    by_path: dict[str, list[vault.WikilinkCandidate]] = {}
    stems: dict[str, list[vault.WikilinkCandidate]] = {}
    titles: dict[str, list[vault.WikilinkCandidate]] = {}
    nodes = trusted_views.source(connection, "graph_nodes")
    cut = "" if released is None else f" AND {released.node('n.node_key')}"
    for path, title in connection.execute(
        f"SELECT n.path, n.title FROM {nodes} AS n WHERE n.kind = 'file'{cut}"
    ):
        if path not in pages or not pages[path].admitted:
            continue
        path_key, stem, title_key = vault.wikilink_keys(path, title)
        candidate = vault.WikilinkCandidate(path, title_key, title)
        by_path.setdefault(path_key, []).append(candidate)
        stems.setdefault(stem, []).append(candidate)
        if title_key is not None:
            titles.setdefault(title_key, []).append(candidate)
    return _Matches(by_path, stems, titles, prior_claims.current(vault_root))


def _by_source(
    connection: sqlite3.Connection, author_ok: Callable[[str], bool], released: Released | None = None,
) -> Iterator[tuple[str, list[tuple[Any, ...]], list[tuple[Any, ...]]]]:
    """Each page that authors an edge or names a target, with its edge rows and dependency rows.

    Both reads stream in source order (an index serves each), so one page's rows are in memory at a time.
    With `released`, an author that the caller is not released has no rows here. An edge to such a page
    stays, so that its target counts as unresolved, the same as a target that does not exist.
    """
    edge_table = trusted_views.source(connection, "graph_edges")
    link_table = trusted_views.source(connection, "graph_dependencies")
    edge_cut = "" if released is None else f" AND {released.author('e')}"
    link_cut = "" if released is None else f" WHERE {released.author('d')}"
    edges = itertools.groupby(
        connection.execute(
            "SELECT e.source_path, e.dst_page_key, e.origin, e.raw_target "
            f"FROM {edge_table} AS e WHERE e.origin NOT IN (?, ?){edge_cut} ORDER BY e.source_path",
            relation_registry.STRUCTURAL_ORIGINS,
        ),
        key=operator.itemgetter(0),
    )
    dependencies = itertools.groupby(
        connection.execute(
            "SELECT d.source_path, d.lookup_key, d.raw_target "
            f"FROM {link_table} AS d{link_cut} ORDER BY d.source_path"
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
            # A derived name-mention row records a name the page mentions, not a link it wrote.
            dependency_rows = [
                (path, raw)
                for path, key, raw in next_dependencies[1]
                if not epistemic_graph.is_name_mention_dependency(key, raw)
            ]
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
    """Entity pages and how many a link reaches: the pages a turn resolves as entities."""
    from . import working_set_index

    if isinstance(anchors, _Unreadable):
        return unknown(str(anchors))
    # A turn resolves entities by activation's entity anchor kind, not by the note-type role, so the census
    # counts the same pages; `page_classes` keeps the role classes for the per-class link counts.
    entities = [
        path for path in population if anchors[path] == working_set_index.ENTITY_ANCHOR_KIND
    ]
    return {
        "scope": "pages whose activation anchor kind is entity, the pages a turn resolves as entities",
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
