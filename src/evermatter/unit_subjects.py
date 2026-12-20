"""An admitted, ordered page of unit occurrences that concern a subject."""

from __future__ import annotations

import heapq
import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping
from contextlib import closing
from itertools import groupby, islice
from pathlib import Path
from typing import Any

from . import (
    context_views,
    currency_boundary,
    date_precision,
    entity_recurrence,
    find,
    lifecycle_statuses,
    page_names,
    relation_registry,
    request_budget,
    semantic_index,
    semantic_units,
    vault,
    working_set,
    working_set_currency,
)
from . import epistemic_graph as graph
from .governance import egress
from .vault_store import derivation, mode, read, rederive

_MAX_KEYS = 32
_PAGE = 50
_Pair = tuple[str, str]


def _seek(conn, table: str, column: str, key: str, after: _Pair, size: int) -> Iterator[_Pair]:
    """Seek the next distinct occurrences, regardless of the number of origins on each."""
    source = graph.trusted_source(conn, table)
    typed = " AND origin = 'semantic_relation'" if table == "graph_edges" else ""
    while True:
        request_budget.checkpoint()
        rows = conn.execute(
            f"SELECT DISTINCT source_path, src_key FROM {source} WHERE {column} = ?{typed} "
            "AND (source_path, src_key) > (?, ?) ORDER BY source_path, src_key LIMIT ?",
            (key, *after, size),
        ).fetchall()
        yield from rows
        if len(rows) < size:
            return
        after = rows[-1]


def _keys(path, names, reasons):
    keys = {}
    if path:
        keys["subject_path", path] = None
    for name in names:
        for key in (graph.subject_link_key(name), graph.name_mention_dependency_key(name)):
            keys["subject_key", key] = None
        if len(keys) > _MAX_KEYS:
            reasons.add("subject exceeds the lookup key limit")
            break
    return tuple(islice(keys, _MAX_KEYS))


def _candidates(conn, path, keys, after, size):
    streams = [_seek(conn, graph.UNIT_SUBJECTS, column, key, after, size) for column, key in keys]
    if path:
        streams.append(_seek(conn, "graph_edges", "dst_page_key", graph.file_node_key(path), after, size))
    return (pair for pair, _ in groupby(heapq.merge(*streams)))


def _aliases(conn, spellings):
    """Two indexed witnesses suffice to disprove unique ownership."""
    table = graph.trusted_source(conn, graph.UNIT_SUBJECTS)
    keys = {graph.subject_alias_key(name) for name in spellings}
    return {
        key: paths[0] for key, raw in conn.execute(
            f"SELECT k.value, (SELECT json_group_array(source_path) FROM (SELECT source_path FROM {table} "
            "WHERE subject_key = k.value LIMIT 2)) FROM json_each(?) k", (json.dumps(sorted(keys)),)
        ) if len(paths := json.loads(raw)) == 1
    }


def _land(root, name, resolver, aliases):
    """A retained alias can land only a name that no current path, stem or title claims."""
    candidates = vault.wikilink_candidate_paths(name, root, resolver)
    if not candidates:
        return aliases.get(graph.subject_alias_key(name))
    try:
        canonical, warning = vault.normalize_wikilink(name, root, resolver=resolver, strict=False)
    except (ValueError, vault.WikilinkError):
        return None
    if warning:
        return None
    return canonical.removesuffix(".md") + ".md"


def admitted_units(view, paths, caller, basis, reasons, *, pages=None, report_unreadable=()):
    """Select and release complete pages before computing any unit's currency.

    `report_unreadable` names the pages whose every unit the read serves. Only there does a
    visible unit with authoring errors make the answer incomplete; elsewhere it was never selected.
    """
    root = view.vault_root
    if read.request_memo(root) is not None:
        view.admit(paths)
    paths = [path for path in paths if view.allowed(path)]
    view.prefetch(paths)
    read.prefetch_pages(root, paths)
    states = {}
    for path in paths:
        request_budget.checkpoint()
        parent = view.parent(path)
        if parent is None:
            reasons.add("page interpretation unavailable")
            continue
        state = semantic_index.selected_parent_index_state(root, path, bind_references=False)
        if parent.metadata.get("parent_source_hash") != state.parent_source_hash:
            reasons.add("page changed during the read")
            continue
        if state.definitions_unavailable:
            reasons.add("selected definitions unavailable")
            continue
        states[path] = state
    if pages is not None:
        pages.update(states)
    owned = read.serves_many(root, states)
    stored = semantic_index.bind_stored_unit_refs(root, {
        path: (state.parent_source_hash, state.document) for path, state in states.items() if owned[path]
    })
    items = []
    units = {}
    carriers = set()
    unreadable = set()
    for path, state in states.items():
        front = state.frontmatter
        label = lifecycle_statuses.effective_page_status(
            front.get("status"), has_successor=bool(front.get("superseded_by")),
        )
        cuts = (state.prose_carriers or {}).get(
            "withheld" if egress.projects_origin_for_caller(root) else "owned", (),
        )
        document = stored.get(path, state.document)
        registry = view.registry_for(path)
        for unit in document.units:
            if not unit.unit_ref:
                continue
            item = working_set.LaneItem(
                role="", level="unit", ref=unit.unit_ref, path=path, title="", text=unit.content,
                lifecycle=label, updated=unit.as_of or working_set_currency.own_time(unit.context),
                anchor=path, provenance=currency_boundary.unit_provenance(unit, registry=registry),
                categories=unit.resolved_categories,
            )
            items.append(item)
            if any(start < unit.span.end_offset and unit.span.start_offset < end for start, end in cuts):
                carriers.add((path, item.ref))
            if document.has_errors_in(unit):
                # Classified like any unit, so only a unit this caller may see is counted as left out.
                unreadable.add((path, item.ref))
                continue
            units[path, item.ref] = unit
    verdicts = egress.classify_units(
        root, [working_set._served_unit(item) for item in items], purpose=caller.purpose, whole_pages=True,
    )
    visible = {(item.path, item.ref) for item, verdict in zip(items, verdicts, strict=True)
               if verdict == egress.UNIT_KEPT and (item.path, item.ref) not in carriers}
    for path in sorted({path for path, _ in visible & unreadable} & set(report_unreadable)):
        reasons.add(f"units with authoring errors left out on {path}; part=units lists them")
    currency = _currency([item for item in items if (item.path, item.ref) not in unreadable],
                         visible, basis, caller, reasons)
    selected = {}
    for (path, ref), unit in units.items():
        if (path, ref) not in visible:
            continue
        occurrence = semantic_units.occurrence_key(unit.form, unit.span, unit.source_hash)
        key = graph.unit_node_key(path, occurrence, unit.form)
        entry = {
            "unit_ref": ref, "parent": path, "text": unit.content,
            "categories": list(unit.resolved_categories), **date_precision.stated(unit),
            **({"occurred_at": unit.occurred_at} if unit.occurred_at else {}),
            **currency.get((path, ref), {}),
        }
        selected[path, key] = unit, entry
    return selected


def _currency(items, visible, basis, caller, reasons):
    try:
        annotated, pairs = working_set_currency.annotate(
            items, status_basis=basis, visible=caller.visible, pairs=True,
        )
    except working_set_currency.CurrencyUnavailable:
        # Only the exceptional path needs to isolate a page whose catalogue could not be read.
        groups = defaultdict(list)
        for item in items:
            groups[item.path].append(item)
        if len(groups) <= 1:
            reasons.add("unit currency unavailable")
            return {}
        return {key: value for group in groups.values()
                for key, value in _currency(group, visible, basis, caller, reasons).items()}
    successors = defaultdict(list)
    for path, successor, predecessor in pairs:
        if (path, successor) in visible:
            successors[path, predecessor].append(successor)
    result = {}
    for item in annotated:
        key = item.path, item.ref
        if key not in visible:
            continue
        label = basis.classify(item.lifecycle, path=item.path).lifecycle_class
        if label is None:
            reasons.add("unit currency unavailable")
            continue
        history, review = working_set_currency.state(item, status_basis=basis)
        result[key] = {"lifecycle": label, "history": history, "review_date": review,
                       "superseded_by": successors[key]}
    return result


def _evidence(view, selected, path, names, resolver, reasons):
    """Bound each contributing unit's origins and sources separately, even at a hub."""
    if not selected:
        return
    conn = view.conn
    target = graph.file_node_key(path) if path else None
    text = graph.trusted_source(conn, graph.UNIT_SUBJECTS)
    edges = graph.trusted_source(conn, "graph_edges")
    keys = json.dumps(list(selected))
    front = [graph.file_node_key(p) for p in dict.fromkeys(p for p, _ in selected)]
    origins = defaultdict(dict)
    citations = defaultdict(dict)
    # A full probe can include repeated or filtered evidence. Count the rows before deduplication.
    limits = defaultdict(set)
    # Each unit has at most one row per resolved path and origin. Limit spelling matches separately.
    rows = conn.execute(
        f"SELECT s.src_key, s.origin, s.subject_path, s.spelling, s.line FROM json_each(?) w "
        f"CROSS JOIN {text} s ON s.source_path=w.value->>0 AND s.src_key=w.value->>1 "
        f"AND s.ordinal IN (SELECT ordinal FROM {text} t WHERE t.source_path=w.value->>0 "
        "AND t.src_key=w.value->>1 AND t.subject_path=? "
        f"UNION ALL SELECT ordinal FROM (SELECT ordinal FROM {text} t WHERE t.source_path=w.value->>0 "
        "AND t.src_key=w.value->>1 AND t.subject_key IN (SELECT value FROM json_each(?)) "
        "ORDER BY ordinal LIMIT ?))",
        (keys, path, json.dumps(sorted(names)), _PAGE + 1),
    ).fetchall()
    for key, count in Counter(row[0] for row in rows).items():
        if count > _PAGE:
            limits[key].add("origins")
    spellings = {name for _, kind, _, name, _ in rows if kind == "wikilink"}
    aliases = _aliases(conn, spellings)
    landed = {name: _land(view.vault_root, name, resolver, aliases) for name in spellings}
    for key, origin, destination, spelling, line in rows:
        if origin == "wikilink":
            destination = landed[spelling]
        if destination == path:
            origins[key].setdefault(origin, {"origin": origin, "line": line})

    # Select the exact subject independently of the citation page. Unrelated fan-out cannot hide it.
    if target:
        examined = Counter()
        for row in conn.execute(
            f"SELECT {graph.EDGE_COLUMNS} FROM json_each(?) w CROSS JOIN {edges} e ON "
            f"e.edge_key IN (SELECT edge_key FROM {edges} WHERE dst_page_key=? AND source_path=w.value->>0 "
            "AND src_key=w.value->>1 AND dst_key=dst_page_key AND origin='semantic_relation' LIMIT ?)",
            (keys, target, _PAGE + 1),
        ):
            examined[row[1]] += 1
            if examined[row[1]] > _PAGE:
                limits[row[1]].add("origins")
            edge = view.edge_row(row)
            if (not edge or edge["dst_key"] != target or not edge["relation_type"]
                    or not relation_registry.traversable_resolution_status(edge["registry_status"])
                    or view.has(edge, "sources")):
                continue
            metadata = edge["metadata"]
            if metadata.get("target_resolution") == "unresolved" or metadata.get("target_fragment"):
                continue
            origin = "relation:" + edge["relation_type"]
            stored = bool(metadata.get("stored_relationship"))
            location = {"stored": True} if stored else {"line": metadata["line"]}
            origins[edge["src_key"]].setdefault((origin, stored), {"origin": origin, **location})

    source_keys = {}
    for parent, _ in selected:
        if parent not in source_keys:
            registry = view.registry_for(parent)
            source_keys[parent] = [label for label in (*registry.keys, *registry.aliases)
                                   if registry.has_label(label, "sources")]
    wanted = [(parent, key, source_keys[parent]) for parent, key in selected]
    wanted.extend((key.removeprefix("file:"), key, source_keys[key.removeprefix("file:")]) for key in front)
    cited = conn.execute(
        f"SELECT {graph.EDGE_COLUMNS} FROM json_each(?) w CROSS JOIN {edges} e ON e.edge_key IN "
        f"(SELECT edge_key FROM {edges} WHERE src_key=w.value->>1 AND source_path=w.value->>0 "
        "AND origin IN ('semantic_relation', 'frontmatter') AND raw_relation IN "
        "(SELECT value FROM json_each(w.value->2)) LIMIT ?)",
        (json.dumps(wanted), _PAGE + 1),
    ).fetchall()
    destinations = {row[2].removeprefix("file:") for row in cited if row[2].startswith("file:")}
    if read.request_memo(view.vault_root) is not None:
        view.admit(destinations)
    view.prefetch(destinations)
    # Withholding a unit citation must not change its grain to page.
    source_counts = Counter(row[1] for row in cited)
    for row in cited:
        key = row[1]
        edge = view.edge_row(row)
        if not edge or not view.has(edge, "sources"):
            continue
        dest = edge["dst_key"]
        if not dest.startswith("file:"):
            continue
        rel = dest.removeprefix("file:")
        if view.allowed(rel) and view.parent(rel) is not None:
            citations[key][rel] = {"path": rel, "grain": "page" if key.startswith("file:") else "unit"}

    for pair, entry in selected.items():
        parent, key = pair
        if not origins[key]:
            if limits[key]:
                reasons.add("origins truncated")
            continue
        source_key = key if key in source_counts else graph.file_node_key(parent)
        if source_counts[source_key] > _PAGE:
            limits[key].add("sources")
        for label, records in (("origins", origins[key]), ("sources", citations[source_key])):
            if len(records) > _PAGE:
                limits[key].add(label)
            entry[label] = list(islice(records.values(), _PAGE))
        if limits[key]:
            entry["incomplete"] = sorted(limits[key])
            reasons.update(label + " truncated" for label in limits[key])
        if path is None:
            entry["unresolved"] = True


def _lookup(root, subject, caller, conn, limit, after, answer):
    view = graph.GraphView(root, conn, keep=caller.visible, check=request_budget.checkpoint)
    resolver = find.recall_resolver_snapshot(root)
    if isinstance(subject, Mapping):
        path = subject["path"]
        if not view.allowed(path):
            return {"status": "unavailable"}
        front = subject.get("frontmatter") or {}
        title = vault.resolve_display_title(front, subject.get("body", ""), path)
        names = [title, Path(path).stem, *entity_recurrence.alias_values(front.get("aliases"))]
    else:
        try:
            path = page_names.resolve_page(root, subject, by_stem=True, resolver_for=lambda: resolver)
        except page_names.AmbiguousTitle:
            return {**answer, "status": "unavailable", "reasons": ["use the page reference for an ambiguous title"]}
        node = conn.execute(
            f"SELECT title FROM {graph.trusted_source(conn, 'graph_nodes')} WHERE node_key=?",
            (graph.file_node_key(path),),
        ).fetchone()
        if node is None:
            names = [subject]
            path = None
        else:
            if not view.allowed(path):
                return {"status": "unavailable"}
            # A structural summary omits aliases, which live on the page even outside the Entity tree.
            source, _ = vault.read_guarded_text(root, root / path)
            front, _, _ = vault.parse_frontmatter(source)
            names = [node[0] or Path(path).stem, Path(path).stem,
                     *entity_recurrence.alias_values(front.get("aliases"))]
    reasons = set()
    pending = False
    if path:
        walks = graph.EpistemicGraphIndex._entity_name_walks(conn, path)
        pending = bool(walks)
        if any(walk.attempts for walk in walks):
            reasons.add("name derivation failed")
    if read.derived_registry(conn) is not None:
        queued, failed, _ = derivation.lag(conn)
        pending |= bool(queued)
        if failed:
            reasons.add("page derivation failed")
    basis = lifecycle_statuses.Basis(root)
    lookups = _keys(path, names, reasons)
    names = [name for column, name in lookups if column == "subject_key"]
    keys = _candidates(conn, path, lookups, after, limit)
    entries = answer["units"]
    last = None
    try:
        # After a full page, hydrate only the next witness needed for the continuation.
        while batch := list(islice(keys, min(limit, limit + 1 - len(entries)))):
            paths = list(dict.fromkeys(source for source, _ in batch))
            pages = admitted_units(view, paths, caller, basis, reasons)
            selected = {pair: pages[pair][1] for pair in batch if pair in pages}
            _evidence(view, selected, path, names, resolver, reasons)
            for pair, entry in selected.items():
                if not entry.get("origins"):
                    continue
                if len(entries) == limit:
                    answer["next_after"] = list(last)
                    break
                entries.append(entry)
                last = pair
            if "next_after" in answer:
                break
    except request_budget.ReadBudgetExhausted:
        reasons.add("read budget exhausted")
        if last:
            answer["next_after"] = list(last)
    if pending:
        answer["status"] = "pending"
    if reasons:
        answer["reasons"] = sorted(reasons)
        answer["status"] = "incomplete"
        if entries and not any("lifecycle" in entry for entry in entries):
            answer["status"] = "unavailable"
    return answer


def validate_window(limit: int, after: _Pair | None) -> None:
    if type(limit) is not int or not 1 <= limit <= _PAGE:
        raise ValueError(f"INVALID_LIMIT: use a page size between 1 and {_PAGE}")
    if after is not None and (not isinstance(after, (tuple, list)) or len(after) != 2
                              or not all(isinstance(part, str) for part in after)):
        raise ValueError("INVALID_RELATIONSHIP_CURSOR: use next_after from the previous page")


def units_concerning(
    root: Path, subject: str | Mapping[str, Any], *, caller: context_views.CallerView,
    limit: int = _PAGE, after: _Pair | None = None,
) -> dict[str, Any]:
    """Read an authorized page result, a page reference or an unlanded plain name."""
    from . import observe_memory

    # A store filters every walk, even when the owner can list exact unit references.
    if egress.caller_restricted(root, purpose=caller.purpose):
        return observe_memory.restricted_listing()
    validate_window(limit, after)
    answer = {"status": "available", "units": [],
              "diagnostics": {"vault_mode": "store" if mode.store_mode_for_reads(root) else "file"}}
    try:
        with read.request_snapshot(root), egress.release_decision_context(root):
            index = graph.EpistemicGraphIndex(root)
            refused = []
            conn = index._open_read_snapshot(check=request_budget.checkpoint, refusal_out=refused)
            if conn is None:
                answer["status"] = "unavailable" if "graph_disabled" in refused else "pending"
                return answer
            with closing(conn):
                stamp = read.derived_registry(conn)
                if stamp is not None and ((stamp.owner_schema_version or 0) < rederive.UNIT_SUBJECTS_OWNER_VERSION
                                          or read.parser_withheld(conn)):
                    answer["status"] = "pending"
                    return answer
                if conn.execute(
                    "SELECT 1 FROM main.sqlite_schema WHERE name=?", (graph.UNIT_SUBJECTS,),
                ).fetchone() is None:
                    answer["status"] = "pending"
                    return answer
                return _lookup(root, subject, caller, conn, limit, after or ("", ""), answer)
    except request_budget.ReadBudgetExhausted:
        return {**answer, "status": "incomplete", "reasons": ["read budget exhausted"]}
    except find.RetrievalIndexWarming:
        return {**answer, "status": "pending", "reasons": ["page resolution is warming"]}
    except (OSError, sqlite3.Error, graph.GraphSnapshotUnavailable):
        return {**answer, "status": "unavailable", "reasons": ["graph snapshot unavailable"]}
